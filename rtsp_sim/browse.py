"""给控制台提供本机目录浏览，便于填入媒体文件的绝对路径。"""

from __future__ import annotations

import os
import string
from pathlib import Path

MEDIA_EXTENSIONS = {
    ".mp4",
    ".mkv",
    ".mov",
    ".avi",
    ".flv",
    ".ts",
    ".m4v",
    ".webm",
    ".mpg",
    ".mpeg",
    ".wmv",
    ".h264",
    ".h265",
    ".hevc",
    ".mp3",
    ".wav",
    ".aac",
    ".m4a",
}
SKIP_NAMES = {"desktop.ini", "thumbs.db"}


def list_directory(raw: str) -> dict:
    text = (raw or "").strip()
    if not text and os.name == "nt":
        drives = [f"{letter}:\\" for letter in string.ascii_uppercase if Path(f"{letter}:\\").exists()]
        return {
            "path": "",
            "parent": None,
            "dirs": [{"name": drive, "path": drive} for drive in drives],
            "files": [],
        }
    if not text:
        text = str(Path.home())

    path = Path(text).expanduser()
    if not path.exists() or not path.is_dir():
        raise FileNotFoundError(text)
    try:
        path = path.resolve()
        children = list(path.iterdir())
    except PermissionError as exc:
        raise PermissionError(f"无法读取目录：{path}") from exc

    dirs: list[dict] = []
    files: list[dict] = []
    for child in sorted(children, key=lambda item: item.name.casefold()):
        if child.name.startswith(".") or child.name.lower() in SKIP_NAMES:
            continue
        try:
            is_dir = child.is_dir()
        except OSError:
            continue
        if is_dir and len(dirs) < 400:
            dirs.append({"name": child.name, "path": str(child)})
        elif child.suffix.lower() in MEDIA_EXTENSIONS and len(files) < 400:
            files.append({"name": child.name, "path": str(child)})

    if path.parent == path:
        parent = "" if os.name == "nt" else None
    else:
        parent = str(path.parent)
    return {"path": str(path), "parent": parent, "dirs": dirs, "files": files}
