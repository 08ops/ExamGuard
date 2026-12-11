from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import User
from ..security import COOKIE_NAME, audit, create_token, current_user, hash_password, verify_password
from ..serialize import user_out

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str
    password: str


class PasswordIn(BaseModel):
    current_password: str
    new_password: str


@router.post("/login")
def login(body: LoginIn, response: Response, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.username == body.username.strip()))
    if not user or not user.is_active or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "Wrong username or password")
    token = create_token(user)
    response.set_cookie(
        COOKIE_NAME, token, httponly=True, samesite="strict", secure=settings.cookie_secure,
        max_age=settings.session_hours * 3600,
    )
    audit(db, user.username, "login")
    db.commit()
    return {"user": user_out(user), "token": token}


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE_NAME)
    return {"ok": True}


@router.get("/me")
def me(user: User = Depends(current_user)):
    return user_out(user)


@router.post("/password")
def change_password(body: PasswordIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(400, "Current password is wrong")
    if len(body.new_password) < 10:
        raise HTTPException(400, "Use at least 10 characters")
    user.password_hash = hash_password(body.new_password)
    audit(db, user.username, "change_password")
    db.commit()
    return {"ok": True}
