from sqlalchemy import bindparam, select
from sqlalchemy.orm import Session

from app.api.representations import user_data, wallet_data
from app.core.config import settings
from app.core.errors import APIError
from app.core.security import issue_token
from app.schemas.users.models import User
from app.services.users.provision import provision_user_with_hash


# Reuse the statement shapes and fetch plain rows without an ORM identity-map lookup.
_users = User.__table__.c
_LOGIN = select(_users.id, _users.password_hash).where(_users.mobile == bindparam("mobile"))
_RECHECK = select(
    _users.id, _users.mobile, _users.full_name, _users.role,
    _users.is_active, _users.created_at, _users.password_hash,
).where(_users.id == bindparam("user_id"))


def begin_login(session: Session, mobile: str) -> tuple[int, str]:
    with session:
        account = session.execute(_LOGIN, {"mobile": mobile}).one_or_none()
        if account is None:
            raise APIError(401, "INVALID_CREDENTIALS", "Invalid credentials.")
        return account.id, account.password_hash


def finish_login(session: Session, user_id: int, verified_hash: str) -> dict:
    with session:
        user = session.execute(_RECHECK, {"user_id": user_id}).one_or_none()
        if user is None or user.password_hash != verified_hash:
            raise APIError(401, "INVALID_CREDENTIALS", "Invalid credentials.")
        if not user.is_active:
            raise APIError(403, "ACCOUNT_INACTIVE", "Account is inactive.")
        return user_data(user)


def token_data(user_id: int) -> dict:
    return {"access_token": issue_token(user_id), "token_type": "Bearer",
            "expires_in_seconds": settings().access_token_minutes * 60}


def register_account(session: Session, mobile: str, full_name: str, password_hash: str) -> tuple[dict, dict]:
    with session.begin():
        user, wallet = provision_user_with_hash(session, mobile, full_name, password_hash)
        return user_data(user), wallet_data(wallet)
