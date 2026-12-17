"""定位本机 ffmpeg、ffprobe 和 mediamtx。"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = ROOT / "bin"
RUNTIME_DIR = ROOT / "runtime"
CONFIG_PATH = ROOT / "config.json"


@dataclass
class ToolInfo:
    ffmpeg: str | None
    ffprobe: str | None
    mediamtx: str | None

    def to_dict(self) -> dict:
        return {
            "ffmpeg": self.ffmpeg,
            "ffprobe": self.ffprobe,
            "mediamtx": self.mediamtx,
        }


def project_root() -> Path:
    return ROOT


def find_executable(name: str) -> str | None:
    suffixes = [".exe", ""] if os.name == "nt" else [""]
    for suffix in suffixes:
        candidate = BIN_DIR / f"{name}{suffix}"
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt":
        return shutil.which(f"{name}.exe")
    return None


def find_tools() -> ToolInfo:
    return ToolInfo(
        ffmpeg=find_executable("ffmpeg"),
        ffprobe=find_executable("ffprobe"),
        mediamtx=find_executable("mediamtx"),
    )


def tool_version(path: str) -> str:
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 8,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        completed = subprocess.run([path, "-version"], **kwargs)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"无法执行：{exc}"
    line = (completed.stdout or completed.stderr or "").splitlines()
    return line[0].strip() if line else "未返回版本信息"


def guess_lan_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        return None


def local_ipv4() -> list[str]:
    found: list[str] = []
    primary = guess_lan_ip()
    if primary and not primary.startswith("127."):
        found.append(primary)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip.startswith("127.") or ip in found:
                continue
            found.append(ip)
    except OSError:
        pass
    return found


def popen_hidden(cmd: list[str], cwd: Path | None = None) -> subprocess.Popen:
    kwargs: dict = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "stdin": subprocess.DEVNULL,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
        "cwd": str(cwd) if cwd else None,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.Popen(cmd, **kwargs)


def stop_process(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
