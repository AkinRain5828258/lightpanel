"""后台采样器：每秒采集一次系统指标，接口直接读缓存，避免每次请求阻塞。"""
import os
import platform
import socket
import threading
import time
from typing import Any

import psutil

_lock = threading.Lock()
_state: dict[str, Any] = {
    "cpu": 0.0,
    "cpu_cores": [],
    "mem": {},
    "swap": {},
    "disks": [],
    "net": {"up": 0, "down": 0, "total_up": 0, "total_down": 0},
    "disk_io": {"read": 0, "write": 0},
    "load": [0.0, 0.0, 0.0],
    "uptime": 0,
    "procs": 0,
    "boot_time": 0,
    "core_count": 0,
    "updated": 0,
}
_history: dict[str, list] = {"cpu": [], "mem": [], "net_up": [], "net_down": []}
HISTORY_LEN = 60


def _collect_static() -> dict[str, Any]:
    cpu_model = platform.processor() or "unknown"
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("model name"):
                    cpu_model = line.split(":", 1)[1].strip()
                    break
    except OSError:
        pass
    mem = psutil.virtual_memory()
    return {
        "hostname": socket.gethostname(),
        "os": _os_name(),
        "kernel": platform.release(),
        "arch": platform.machine(),
        "cpu_model": cpu_model,
        "core_count": psutil.cpu_count(logical=True) or 1,
        "mem_total": mem.total,
        "python": platform.python_version(),
    }


def _os_name() -> str:
    try:
        with open("/etc/os-release", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return platform.system()


STATIC_INFO = _collect_static()


def _sample(prev_net, prev_time, prev_disk) -> None:
    now = time.time()
    cpu = psutil.cpu_percent(interval=None)
    cores = psutil.cpu_percent(interval=None, percpu=True)
    mem = psutil.virtual_memory()
    swap = psutil.swap_memory()
    disks = []
    for part in psutil.disk_partitions(all=False):
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except (PermissionError, OSError):
            continue
        disks.append(
            {
                "mount": part.mountpoint,
                "device": part.device,
                "fs": part.fstype,
                "total": usage.total,
                "used": usage.used,
                "percent": usage.percent,
            }
        )
    net = psutil.net_io_counters()
    elapsed = max(now - prev_time, 0.001)
    up_speed = max(net.bytes_sent - prev_net.bytes_sent, 0) / elapsed
    down_speed = max(net.bytes_recv - prev_net.bytes_recv, 0) / elapsed
    try:
        dio = psutil.disk_io_counters()
        read_speed = max(dio.read_bytes - prev_disk.read_bytes, 0) / elapsed if dio and prev_disk else 0
        write_speed = max(dio.write_bytes - prev_disk.write_bytes, 0) / elapsed if dio and prev_disk else 0
    except (RuntimeError, AttributeError):
        read_speed = write_speed = 0
        dio = prev_disk

    try:
        load = list(os.getloadavg())
    except (OSError, AttributeError):
        load = [0.0, 0.0, 0.0]

    boot = psutil.boot_time()
    with _lock:
        _state.update(
            {
                "cpu": cpu,
                "cpu_cores": cores,
                "mem": {
                    "total": mem.total,
                    "used": mem.used,
                    "available": mem.available,
                    "percent": mem.percent,
                },
                "swap": {"total": swap.total, "used": swap.used, "percent": swap.percent},
                "disks": disks,
                "net": {
                    "up": up_speed,
                    "down": down_speed,
                    "total_up": net.bytes_sent,
                    "total_down": net.bytes_recv,
                },
                "disk_io": {"read": read_speed, "write": write_speed},
                "load": load,
                "uptime": int(now - boot),
                "procs": len(psutil.pids()),
                "boot_time": int(boot),
                "updated": int(now),
            }
        )
        for key, value in (
            ("cpu", cpu),
            ("mem", mem.percent),
            ("net_up", up_speed),
            ("net_down", down_speed),
        ):
            _history[key].append(value)
            if len(_history[key]) > HISTORY_LEN:
                del _history[key][0]
    return now


class Sampler(threading.Thread):
    def __init__(self) -> None:
        super().__init__(daemon=True, name="panel-sampler")
        self._stop = threading.Event()

    def run(self) -> None:
        psutil.cpu_percent(interval=None)
        psutil.cpu_percent(interval=None, percpu=True)
        prev_net = psutil.net_io_counters()
        try:
            prev_disk = psutil.disk_io_counters()
        except (RuntimeError, AttributeError):
            prev_disk = None
        prev_time = time.time()
        while not self._stop.is_set():
            try:
                prev_time = _sample(prev_net, prev_time, prev_disk)
                prev_net = psutil.net_io_counters()
                try:
                    prev_disk = psutil.disk_io_counters()
                except (RuntimeError, AttributeError):
                    pass
            except Exception:  # pragma: no cover - 采样失败不应中断线程
                pass
            self._stop.wait(1.0)

    def stop(self) -> None:
        self._stop.set()


def snapshot() -> dict[str, Any]:
    with _lock:
        data = dict(_state)
        history = {k: list(v) for k, v in _history.items()}
    return {"static": STATIC_INFO, "status": data, "history": history}
