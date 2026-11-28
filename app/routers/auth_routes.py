"""登录、初始化、改密。"""
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .. import auth, config, db

router = APIRouter(prefix="/api/auth", tags=["auth"])


class Credentials(BaseModel):
    username: str = Field(min_length=2, max_length=32)
    password: str = Field(min_length=8, max_length=128)


class PasswordChange(BaseModel):
    old_password: str
    new_password: str = Field(min_length=8, max_length=128)


def _set_cookie(response: Response, username: str) -> None:
    response.set_cookie(
        auth.COOKIE_NAME,
        auth.create_session(username),
        max_age=config.SESSION_TTL,
        httponly=True,
        samesite="lax",
        path="/",
    )


@router.get("/state")
def state(request: Request) -> dict:
    return {
        "need_setup": not auth.has_user(),
        "logged_in": auth.get_user(request) is not None,
        "username": auth.get_user(request),
        "version": config.VERSION,
        "app": config.APP_NAME,
    }


@router.post("/setup")
def setup(payload: Credentials, request: Request, response: Response) -> dict:
    if auth.has_user():
        raise HTTPException(status_code=400, detail="面板已初始化，请直接登录")
    db.execute(
        "INSERT INTO users(username, password_hash, created_at) VALUES(?,?,?)",
        (payload.username, auth.hash_password(payload.password), datetime.now().isoformat(timespec="seconds")),
    )
    _set_cookie(response, payload.username)
    return {"ok": True, "username": payload.username}


@router.post("/login")
def login(payload: Credentials, request: Request, response: Response) -> dict:
    ip = auth.client_ip(request)
    auth.check_rate_limit(ip)
    row = db.query_one("SELECT username, password_hash FROM users WHERE username=?", (payload.username,))
    if not row or not auth.verify_password(payload.password, row["password_hash"]):
        auth.record_fail(ip)
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    auth.clear_fail(ip)
    _set_cookie(response, row["username"])
    return {"ok": True, "username": row["username"]}


@router.post("/logout")
def logout(response: Response) -> dict:
    response.delete_cookie(auth.COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/me")
def me(request: Request) -> dict:
    user = auth.require_user(request)
    return {"username": user, "version": config.VERSION}


@router.post("/password")
def change_password(payload: PasswordChange, request: Request, response: Response) -> dict:
    username = auth.require_user(request)
    row = db.query_one("SELECT password_hash FROM users WHERE username=?", (username,))
    if not row or not auth.verify_password(payload.old_password, row["password_hash"]):
        raise HTTPException(status_code=400, detail="原密码不正确")
    if payload.old_password == payload.new_password:
        raise HTTPException(status_code=400, detail="新密码不能与原密码相同")
    db.execute(
        "UPDATE users SET password_hash=? WHERE username=?",
        (auth.hash_password(payload.new_password), username),
    )
    _set_cookie(response, username)
    return {"ok": True}
