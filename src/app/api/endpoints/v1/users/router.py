from typing import Annotated

from anyio import to_thread
from fastapi import APIRouter, Body, Query, Request
from sqlalchemy.exc import IntegrityError

from app.api.dependencies import CurrentUser, SessionDep
from app.api.http import created, supplied_patch_fields
from app.api.http import ContractRoute
from app.api.representations import user_data, wallet_data
from app.core.errors import APIError
from app.core.security import hash_password, signing_key, verify_password
from app.core.argon2_queue import run_argon2
from app.schemas.users.requests import Credentials, ProfilePatch, Registration
from app.services.users.authentication import begin_login, finish_login, register_account, token_data

router = APIRouter(route_class=ContractRoute)


@router.post(
    "/users",
    status_code=201,
    tags=["Users"],
    summary="Register a customer",
    description="Create a customer account using an Iranian mobile number, name, and password (minimum 8 characters). Registration atomically creates a wallet with a 1,000,000 Toman welcome credit and an empty cart. Returns 201 with the user, wallet, and a Bearer access token in data.session. Set sign_in=false to create the account without an access token. A duplicate mobile returns 409. Public registration creates customer accounts only.",
    responses={503: {"description": "Password processing is busy. Retry after the Retry-After interval."}},
)
async def register(
    request: Request,
    body: Registration,
    session: SessionDep,
    sign_in: Annotated[bool, Query(description="Set to false to skip automatic sign-in after registration.")] = True,
):
    if sign_in:
        signing_key()
    password_hash = await run_argon2(request, hash_password, body.password)
    try:
        user, wallet = await to_thread.run_sync(register_account, session, body.mobile, body.full_name, password_hash)
    except IntegrityError as exc:
        raise APIError(409, "MOBILE_ALREADY_REGISTERED", "Mobile number is already registered.") from exc
    payload = {"user": user, "wallet": wallet}
    if sign_in:
        payload["session"] = token_data(int(user["id"]))
    return created(payload, "/api/v1/users/me")

@router.post(
    "/auth/tokens",
    tags=["Authentication"],
    summary="Sign in and receive a JWT",
    description="Exchange a registered mobile number and password for a Bearer access token. Include it in later requests as `Authorization: Bearer <access_token>`. Returns 401 for invalid credentials and 403 for an inactive account. Access tokens expire after the configured lifetime (60 minutes by default).",
    responses={503: {"description": "Password processing is busy. Retry after the Retry-After interval."}},
)
async def token(request: Request, body: Credentials, session: SessionDep):
    user_id, password_hash = await to_thread.run_sync(begin_login, session, body.mobile)
    if not await run_argon2(request, verify_password, password_hash, body.password):
        raise APIError(401, "INVALID_CREDENTIALS", "Invalid credentials.")
    user = await to_thread.run_sync(finish_login, session, user_id, password_hash)
    return {"data": {**token_data(user_id), "user": user}}

@router.get(
    "/users/me",
    tags=["Users"],
    summary="Read my profile",
    description="Return the profile of the user identified by the Bearer token. Requires authentication; an inactive account is rejected. The response never includes the password hash.",
)
def profile(user: CurrentUser):
    return {"data": user_data(user)}


@router.patch(
    "/users/me",
    tags=["Users"],
    summary="Update my name or password",
    description="Send `Content-Type: application/merge-patch+json` and a Bearer token. Supply `full_name`, or both `current_password` and `new_password` to change the password. Omitted fields stay unchanged; mobile, role, and active status cannot be edited here. Returns 401 if the current password is wrong.",
)
def update_profile(body: Annotated[ProfilePatch, Body(media_type="application/merge-patch+json")], user: CurrentUser, session: SessionDep):
    changes = supplied_patch_fields(body)
    if "current_password" in changes:
        if not verify_password(user.password_hash, body.current_password):
            raise APIError(401, "CURRENT_PASSWORD_INVALID", "Current password is incorrect.")
        user.password_hash = hash_password(body.new_password)
    if "full_name" in changes:
        user.full_name = body.full_name
    session.commit()
    session.refresh(user)
    return {"data": user_data(user)}
