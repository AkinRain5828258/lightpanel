"""集中配置。所有路径、端口、密钥都从环境变量或 .env 读取。"""
import os
import secrets
from pathlib import Path

VERSION = "1.1.0"
APP_NAME = "LightPanel"

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_env() -> None:
    env_file = BASE_DIR / ".env"
    if not env_file.exists():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_env()

DATA_DIR = Path(os.environ.get("PANEL_DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)

WEB_DIR = BASE_DIR / "web"

SECRET = os.environ.get("PANEL_SECRET") or secrets.token_hex(32)
HOST = os.environ.get("PANEL_HOST", "0.0.0.0")
PORT = int(os.environ.get("PANEL_PORT", "8899"))
FILE_ROOT = os.environ.get("PANEL_FILE_ROOT", "/")
SESSION_TTL = int(os.environ.get("PANEL_SESSION_TTL", str(86400 * 7)))
MAX_EDIT_SIZE = 2 * 1024 * 1024
MAX_UPLOAD_SIZE = 2 * 1024 * 1024 * 1024
