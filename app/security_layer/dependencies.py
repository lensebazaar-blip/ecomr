import secrets
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.data_layer.database import get_session
from app.data_layer.repositories import UserRepo
from app.model_layer.orm import User
from app.security_layer.auth import create_session_token, verify_session_token
from app.security_layer.hashing import hash_password, verify_password

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def set_session_cookie(response: Response, user_id: int) -> None:
    settings = get_settings()
    response.set_cookie(
        key=settings.session_cookie,
        value=create_session_token(user_id),
        max_age=settings.session_max_age,
        httponly=True,
        samesite="lax",
        secure=False,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    settings = get_settings()
    response.delete_cookie(settings.session_cookie, path="/")


def redirect_as(user: User, url: str) -> RedirectResponse:
    response = RedirectResponse(url, status_code=303)
    set_session_cookie(response, user.id)
    return response


async def get_current_user(request: Request, session: SessionDep) -> User | None:
    settings = get_settings()
    token = request.cookies.get(settings.session_cookie)
    if not token:
        return None
    user_id = verify_session_token(token)
    if user_id is None:
        return None
    return await UserRepo(session).by_id(user_id)


CurrentUser = Annotated[User | None, Depends(get_current_user)]


async def require_user(user: CurrentUser) -> User:
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in required")
    return user


RequiredUser = Annotated[User, Depends(require_user)]


async def ensure_shopper(request: Request, response: Response, session: SessionDep) -> User:
    """Registered user or auto-created guest so cart/chat work without signup."""
    user = await get_current_user(request, session)
    if user:
        set_session_cookie(response, user.id)
        return user
    token = secrets.token_hex(16)
    user = User(
        email=f"guest-{token}@ecomr.local",
        hashed_password="!",
        display_name="Guest",
        guest_token=token,
    )
    await UserRepo(session).create(user)
    await session.commit()
    set_session_cookie(response, user.id)
    return user


Shopper = Annotated[User, Depends(ensure_shopper)]


async def authenticate(session: AsyncSession, email: str, password: str) -> User | None:
    user = await UserRepo(session).by_email(email)
    if not user or user.guest_token:
        return None
    if not verify_password(password, user.hashed_password):
        return None
    return user
