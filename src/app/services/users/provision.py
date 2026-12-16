from sqlalchemy import bindparam, insert, literal, select
from sqlalchemy.orm import Session, aliased

from app.core.security import hash_password
from app.schemas.users.models import Cart, User, Wallet, WalletTransaction


def _provision_statement():
    """Build one PostgreSQL statement. Each insert consumes its parent's RETURNING rows."""
    users = User.__table__
    wallets = Wallet.__table__
    ledger = WalletTransaction.__table__
    account = (
        insert(users)
        .values(mobile=bindparam("mobile"), full_name=bindparam("full_name"),
                password_hash=bindparam("password_hash"), role=bindparam("role"))
        .returning(*users.c)
        .cte("new_user")
    )
    wallet = (
        insert(wallets)
        .from_select(["user_id", "balance"], select(account.c.id, literal(1_000_000)))
        .returning(*wallets.c)
        .cte("new_wallet")
    )
    credit = (
        insert(ledger)
        .from_select(
            ["wallet_id", "reason", "amount", "balance_after"],
            select(wallet.c.id, literal("initial_credit", type_=ledger.c.reason.type),
                   wallet.c.balance, wallet.c.balance),
        )
        .cte("welcome_credit")
    )
    cart = insert(Cart.__table__).from_select(["user_id"], select(account.c.id)).cte("new_cart")
    return (
        select(aliased(User, account), aliased(Wallet, wallet))
        .select_from(account.join(wallet, wallet.c.user_id == account.c.id))
        .add_cte(credit, cart)
    )


_PROVISION = _provision_statement()


def provision_user(session: Session, mobile: str, full_name: str, password: str, role: str = "customer") -> tuple[User, Wallet]:
    """Create an account and its shopping state in the caller's transaction."""
    return provision_user_with_hash(session, mobile, full_name, hash_password(password), role)


def provision_user_with_hash(session: Session, mobile: str, full_name: str, password_hash: str, role: str = "customer") -> tuple[User, Wallet]:
    user, wallet = session.execute(_PROVISION, {
        "mobile": mobile, "full_name": full_name, "password_hash": password_hash, "role": role,
    }).one()
    return user, wallet
