"""密码哈希、会话签名、登录限速。"""
import base64
import hashlib
import hmac
import secrets
import threading
import time

from fastapi import HTTPException, Request

from . import config, db

PBKDF2_ITER = 260000
COOKIE_NAME = "lp_session"

# 登录失败限速：ip -> [时间戳]
_fail_lock = threading.Lock()
_fails: dict[str, list[float]] = {}
MAX_FAILS = 6
FAIL_WINDOW = 300


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITER)
    return f"pbkdf2:{PBKDF2_ITER}:{salt.hex()}:{digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iterations, salt_hex, digest_hex = stored.split(":")
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), bytes.fromhex(salt_hex), int(iterations)
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, AttributeError):
        return False


def _sign(value: str) -> str:
    return hmac.new(config.SECRET.encode(), value.encode(), hashlib.sha256).hexdigest()


def create_session(username: str) -> str:
    row = db.query_one("SELECT password_hash FROM users WHERE username=?", (username,))
    if not row:
        raise HTTPException(status_code=401, detail="用户不存在")
    expires = int(time.time()) + config.SESSION_TTL
    payload = f"{username}|{expires}|{secrets.token_hex(8)}"
    encoded = base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")
    return f"{encoded}.{_sign(payload + '|' + row['password_hash'])}"


def read_session(token: str | None) -> str | None:
    if not token or "." not in token:
        return None
    encoded, signature = token.rsplit(".", 1)
    try:
        padding = "=" * (-len(encoded) % 4)
        payload = base64.urlsafe_b64decode(encoded + padding).decode()
    except (ValueError, UnicodeDecodeError):
        return None
    parts = payload.split("|")
    if len(parts) != 3:
        return None
    username, expires, _nonce = parts
    row = db.query_one(
        "SELECT id, password_hash FROM users WHERE username=?", (username,)
    )
    if not row:
        return None
    # 密码修改后旧会话自动失效
    if not hmac.compare_digest(_sign(payload + "|" + row["password_hash"]), signature):
        return None
    try:
        if int(expires) < int(time.time()):
            return None
    except ValueError:
        return None
    return username


def get_user(request: Request) -> str | None:
    return read_session(request.cookies.get(COOKIE_NAME))


def require_user(request: Request) -> str:
    user = get_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="未登录或会话已过期")
    return user


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def check_rate_limit(ip: str) -> None:
    now = time.time()
    with _fail_lock:
        stamps = [t for t in _fails.get(ip, []) if now - t < FAIL_WINDOW]
        _fails[ip] = stamps
        if len(stamps) >= MAX_FAILS:
            wait = int(FAIL_WINDOW - (now - stamps[0]))
            raise HTTPException(
                status_code=429, detail=f"登录失败次数过多，请 {max(wait, 1)} 秒后再试"
            )


def record_fail(ip: str) -> None:
    with _fail_lock:
        _fails.setdefault(ip, []).append(time.time())


def clear_fail(ip: str) -> None:
    with _fail_lock:
        _fails.pop(ip, None)


def has_user() -> bool:
    return db.query_one("SELECT id FROM users LIMIT 1") is not None
