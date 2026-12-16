import os
from threading import Event
from uuid import uuid4

import anyio
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.argon2_queue import Argon2Queue
from app.core.errors import APIError
from app.core.security import hash_password
from app.data.session import engine
from app.main import app
from app.schemas.users.models import User
from app.services.users.authentication import begin_login, finish_login


def test_argon2_queue_bounds_waiting_and_releases_slots():
    entered = Event()
    release = Event()

    def hold():
        entered.set()
        assert release.wait(5)

    async def exercise():
        queue = Argon2Queue(workers=1, waiting=1, timeout=0.15)
        result = []

        async def waiter():
            with pytest.raises(APIError) as error:
                await queue.run(lambda: pytest.fail("A timed-out request must never hash"))
            result.append(error.value.code)

        async with anyio.create_task_group() as tasks:
            tasks.start_soon(queue.run, hold)
            try:
                assert await anyio.to_thread.run_sync(entered.wait, 2)
                tasks.start_soon(waiter)
                with anyio.fail_after(2):
                    while queue.threads.borrowed_tokens < 2:
                        await anyio.sleep(0)
                with pytest.raises(APIError) as error:
                    await queue.run(lambda: pytest.fail("An over-capacity request must never hash"))
                assert error.value.status == 503
                assert error.value.headers == {"Retry-After": "1"}
                with anyio.fail_after(2):
                    while not result:
                        await anyio.sleep(0.01)
            finally:
                release.set()
        assert result == ["AUTH_BUSY"]
        assert await queue.run(lambda: 42) == 42

    anyio.run(exercise)


@pytest.mark.skipif(not os.getenv("BASALAM_DATABASE_URL") or not os.getenv("BASALAM_JWT_SECRET"),
                    reason="requires migrated disposable PostgreSQL")
def test_signup_token_and_login_rechecks_credentials_and_active_state():
    mobile = f"09{uuid4().int % 10**9:09d}"
    payload = {"mobile": mobile, "full_name": "Queue fixture", "password": "Queue fixture password"}

    with TestClient(app) as client:
        created = client.post("/api/v1/users", json=payload)
        assert created.status_code == 201, created.text
        assert created.headers["cache-control"] == "private, no-store"
        data = created.json()["data"]
        assert data["user"]["role"] == "customer"
        access_token = data["session"]["access_token"]
        profile = client.get("/api/v1/users/me", headers={"Authorization": f"Bearer {access_token}"})
        assert profile.json()["data"]["id"] == data["user"]["id"]
        duplicate = client.post("/api/v1/users", json=payload)
        assert duplicate.status_code == 409 and "session" not in duplicate.json().get("data", {})

        another_mobile = f"09{uuid4().int % 10**9:09d}"
        account_only = client.post("/api/v1/users", params={"sign_in": "false"},
                                   json={**payload, "mobile": another_mobile})
        assert account_only.status_code == 201
        assert "session" not in account_only.json()["data"]

    with Session(engine()) as reader:
        user_id, verified_hash = begin_login(reader, mobile)
        assert not reader.in_transaction()
        with Session(engine()) as writer, writer.begin():
            user = writer.scalar(select(User).where(User.id == user_id))
            user.is_active = False
        with pytest.raises(APIError) as inactive:
            finish_login(reader, user_id, verified_hash)
        assert inactive.value.status == 403
        assert not reader.in_transaction()

        with Session(engine()) as writer, writer.begin():
            user = writer.get(User, user_id)
            user.is_active = True
            user.password_hash = hash_password("Brand new fixture password")
        with pytest.raises(APIError) as stale:
            finish_login(reader, user_id, verified_hash)
        assert stale.value.status == 401
        assert not reader.in_transaction()


def _hold_shared_slot(queue, entered, release):
    def hold():
        entered.set()
        assert release.wait(15)

    anyio.run(queue.run, hold)


def test_spawned_worker_shares_admission_and_execution_limits():
    from multiprocessing import get_context

    ctx = get_context("spawn")
    queue = Argon2Queue(workers=1, waiting=1, timeout=0.25)
    entered, release = ctx.Event(), ctx.Event()
    child = ctx.Process(target=_hold_shared_slot, args=(queue, entered, release))
    child.start()

    async def verify():
        async def wait_for_slot():
            with pytest.raises(APIError) as error:
                await queue.run(lambda: pytest.fail("The other worker owns the only slot"))
            assert error.value.code == "AUTH_BUSY"

        async with anyio.create_task_group() as tasks:
            tasks.start_soon(wait_for_slot)
            with anyio.fail_after(2):
                while queue.threads.borrowed_tokens < 1:
                    await anyio.sleep(0)
            with pytest.raises(APIError) as error:
                await queue.run(lambda: pytest.fail("Admission limit exceeded"))
            assert error.value.status == 503
            assert error.value.headers == {"Retry-After": "1"}

    try:
        assert entered.wait(10)
        anyio.run(verify)
    finally:
        release.set()
        child.join(10)
        if child.is_alive():
            child.terminate()
            child.join(5)
    assert child.exitcode == 0
    assert anyio.run(queue.run, lambda: 42) == 42


def test_hashing_exception_returns_both_permits():
    def failed_hash():
        raise ValueError("fixture")

    async def exercise():
        queue = Argon2Queue(workers=1, waiting=0, timeout=1)
        with pytest.raises(ValueError, match="fixture"):
            await queue.run(failed_hash)
        assert await queue.run(lambda: 42) == 42

    anyio.run(exercise)


@pytest.mark.skipif(not os.getenv("BASALAM_DATABASE_URL"), reason="requires migrated disposable PostgreSQL")
def test_provision_is_one_statement_and_rolls_back_all_inserts():
    from sqlalchemy import event

    from app.schemas.users.models import Cart, Wallet, WalletTransaction
    from app.services.users.provision import provision_user_with_hash

    mobile = f"09{uuid4().int % 10**9:09d}"
    statements = []

    def count_statement(conn, cursor, statement, params, context, many):
        statements.append(statement)

    with Session(engine()) as session:
        with pytest.raises(RuntimeError, match="rollback fixture"):
            with session.begin():
                connection = session.connection()
                event.listen(connection, "before_cursor_execute", count_statement)
                user, wallet = provision_user_with_hash(session, mobile, "Signup fixture", "test fixture")
                user_id, wallet_id = user.id, wallet.id
                assert user.role == "customer" and user.is_active
                assert wallet.balance == 1_000_000 and wallet.user_id == user_id
                assert len(statements) == 1
                assert session.scalar(select(Cart.id).where(Cart.user_id == user_id))
                credit = session.scalars(
                    select(WalletTransaction).where(WalletTransaction.wallet_id == wallet_id)
                ).one()
                assert credit.reason == "initial_credit"
                assert credit.amount == credit.balance_after == wallet.balance
                raise RuntimeError("rollback fixture")

        assert session.get(User, user_id) is None
        assert session.get(Wallet, wallet_id) is None
        assert session.scalar(select(Cart.id).where(Cart.user_id == user_id)) is None
        assert session.scalar(select(WalletTransaction.id).where(WalletTransaction.wallet_id == wallet_id)) is None
