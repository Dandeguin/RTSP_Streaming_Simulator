"""给外部播放器看的 RTSP 地址。"""

from __future__ import annotations


def stream_url(host_setting: str, port: int, name: str, lan_ips: list[str] | None = None) -> str:
    addresses = lan_ips or []
    host = host_setting if host_setting != "0.0.0.0" else (addresses[0] if addresses else "127.0.0.1")
    return f"rtsp://{host}:{port}/{name}"


def public_port(shared_port: int, stream_port: int, backend: str) -> int:
    if backend == "mediamtx":
        return shared_port
    return stream_port
