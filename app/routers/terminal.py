"""Web 终端：WebSocket + PTY。"""
import asyncio
import json
import os
import signal
import struct
import subprocess

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from .. import auth

try:  # Linux 才有 PTY；其他平台下终端模块自动降级
    import fcntl
    import pty
    import termios

    HAS_PTY = True
except ImportError:  # pragma: no cover
    HAS_PTY = False

router = APIRouter()


async def _spawn(websocket: WebSocket) -> None:
    if not HAS_PTY:
        await websocket.send_text(
            json.dumps(
                {"type": "error", "data": "当前平台不支持 PTY 终端（面板需部署在 Linux）"},
                ensure_ascii=False,
            )
        )
        await websocket.close(code=1011)
        return
    master, slave = pty.openpty()
    env = dict(os.environ, TERM="xterm-256color", LANG=os.environ.get("LANG", "C.UTF-8"))
    try:
        proc = subprocess.Popen(
            ["/bin/bash", "-l"],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            preexec_fn=os.setsid,
            env=env,
            cwd=os.path.expanduser("~"),
        )
    except OSError as exc:
        os.close(master)
        os.close(slave)
        await websocket.send_text(json.dumps({"type": "error", "data": f"启动 shell 失败：{exc}"}, ensure_ascii=False))
        await websocket.close()
        return
    os.close(slave)
    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 110, 0, 0))

    queue: asyncio.Queue = asyncio.Queue(maxsize=512)
    loop = asyncio.get_running_loop()

    def on_readable() -> None:
        try:
            data = os.read(master, 4096)
        except OSError:
            data = b""
        if not data:
            try:
                loop.remove_reader(master)
            except (ValueError, OSError):
                pass
            queue.put_nowait(None)
            return
        try:
            queue.put_nowait(data)
        except asyncio.QueueFull:
            pass

    loop.add_reader(master, on_readable)

    async def pump() -> None:
        while True:
            item = await queue.get()
            if item is None:
                break
            try:
                await websocket.send_bytes(item)
            except RuntimeError:
                break

    pump_task = asyncio.create_task(pump())
    try:
        while True:
            message = await websocket.receive_text()
            try:
                payload = json.loads(message)
            except json.JSONDecodeError:
                continue
            kind = payload.get("type")
            if kind == "input":
                data = payload.get("data") or ""
                if data:
                    try:
                        os.write(master, data.encode("utf-8", "ignore"))
                    except OSError:
                        break
            elif kind == "resize":
                cols = max(20, min(int(payload.get("cols", 110)), 400))
                rows = max(5, min(int(payload.get("rows", 30)), 200))
                try:
                    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
                    os.killpg(os.getpgid(proc.pid), signal.SIGWINCH)
                except OSError:
                    pass
    except WebSocketDisconnect:
        pass
    finally:
        try:
            loop.remove_reader(master)
        except (ValueError, OSError):
            pass
        pump_task.cancel()
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGHUP)
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except OSError:
                pass
        try:
            os.close(master)
        except OSError:
            pass


@router.websocket("/api/terminal/ws")
async def terminal(websocket: WebSocket) -> None:
    user = auth.read_session(websocket.cookies.get(auth.COOKIE_NAME))
    if not user:
        await websocket.close(code=4401)
        return
    await websocket.accept()
    await _spawn(websocket)

