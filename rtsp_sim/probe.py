"""用 ffprobe 读取媒体文件的轨信息，供界面展示和推流参数判断。"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path


def probe_file(ffprobe: str, file_path: str) -> dict:
    path = Path(file_path).expanduser()
    if not path.is_file():
        raise ValueError("文件不存在")
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 30,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        completed = subprocess.run(cmd, **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("读取媒体信息超时") from exc
    except OSError as exc:
        raise ValueError(f"无法执行 ffprobe：{exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "未知错误").strip()
        raise ValueError(detail.splitlines()[-1] if detail else "ffprobe 执行失败")
    try:
        payload = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError("ffprobe 没有返回可解析的信息") from exc
    return _summarize(path, payload)


def _summarize(path: Path, payload: dict) -> dict:
    fmt = payload.get("format") or {}
    video = None
    audio = None
    for stream in payload.get("streams") or []:
        kind = stream.get("codec_type")
        if kind == "video" and video is None:
            video = {
                "codec": stream.get("codec_name") or "unknown",
                "width": stream.get("width"),
                "height": stream.get("height"),
                "fps": stream.get("avg_frame_rate") or stream.get("r_frame_rate") or "",
            }
        elif kind == "audio" and audio is None:
            audio = {
                "codec": stream.get("codec_name") or "unknown",
                "sample_rate": stream.get("sample_rate") or "",
                "channels": stream.get("channels"),
            }
    duration = _float_or_none(fmt.get("duration"))
    size = _int_or_none(fmt.get("size"))
    return {
        "file": str(path),
        "format": fmt.get("format_name") or "",
        "duration": duration,
        "size": size,
        "video": video,
        "audio": audio,
    }


def _float_or_none(value) -> float | None:
    try:
        return round(float(value), 3)
    except (TypeError, ValueError):
        return None


def _int_or_none(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
