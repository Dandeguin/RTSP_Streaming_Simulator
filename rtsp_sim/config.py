"""全局发布参数，以及表格里的每一路流。"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

STREAM_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


@dataclass
class AppSettings:
    """一路推流真正交给 ffmpeg / MediaMTX 的参数。"""

    input_file: str = ""
    rtsp_host: str = "0.0.0.0"
    rtsp_port: int = 8554
    stream_name: str = "live"
    loop: bool = True
    transport: str = "tcp"
    video_mode: str = "copy"
    audio_mode: str = "copy"
    backend: str = "auto"
    hls_enabled: bool = False
    hls_port: int = 8888
    api_port: int = 9997
    rtp_port: int = 8000
    rtcp_port: int = 8001

    def errors(self, *, require_file: bool = False) -> list[str]:
        errors: list[str] = []
        if self.backend not in {"auto", "mediamtx", "ffmpeg"}:
            errors.append("后端只能是自动、MediaMTX 或 FFmpeg")
        if self.transport not in {"tcp", "udp"}:
            errors.append("传输方式只能是 TCP 或 UDP")
        if self.video_mode not in {"copy", "h264"}:
            errors.append("视频模式只能是原样复制或转码 H.264")
        if self.audio_mode not in {"copy", "aac", "none"}:
            errors.append("音频模式只能是原样复制、转码 AAC 或不推音频")
        if not STREAM_NAME_RE.fullmatch(self.stream_name or ""):
            errors.append("流名称只能包含字母、数字、下划线和连字符，且不能以符号开头")
        if self.stream_name == "all_others":
            errors.append("流名称 all_others 被 MediaMTX 保留")
        _check_ip(self.rtsp_host, "RTSP 监听地址", errors)
        _check_port(self.rtsp_port, "RTSP", errors)

        ports = {"RTSP": self.rtsp_port}
        if self.backend != "ffmpeg":
            ports["API"] = self.api_port
            if self.hls_enabled:
                ports["HLS"] = self.hls_port
            if self.transport == "udp":
                ports["RTP"] = self.rtp_port
                ports["RTCP"] = self.rtcp_port
        _reject_duplicate_ports(ports, errors)
        if require_file and not _is_file(self.input_file):
            errors.append("请选择一个存在的媒体文件")
        return errors

    def check(self, *, require_file: bool = False) -> None:
        found = self.errors(require_file=require_file)
        if found:
            raise ValueError("；".join(found))


@dataclass
class StreamEntry:
    id: str
    file: str
    name: str
    port: int

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ProjectConfig:
    rtsp_host: str = "0.0.0.0"
    rtsp_port: int = 8554
    transport: str = "tcp"
    video_mode: str = "copy"
    audio_mode: str = "copy"
    backend: str = "auto"
    loop: bool = True
    api_port: int = 9997
    rtp_port: int = 8000
    rtcp_port: int = 8001
    streams: list[StreamEntry] = field(default_factory=list)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["streams"] = [stream.to_dict() for stream in self.streams]
        return data

    def template(self) -> AppSettings:
        return AppSettings(
            rtsp_host=self.rtsp_host,
            rtsp_port=self.rtsp_port,
            transport=self.transport,
            video_mode=self.video_mode,
            audio_mode=self.audio_mode,
            backend=self.backend,
            loop=self.loop,
            api_port=self.api_port,
            rtp_port=self.rtp_port,
            rtcp_port=self.rtcp_port,
            hls_enabled=False,
        )

    def for_stream(self, stream: StreamEntry, *, listen: bool) -> AppSettings:
        settings = self.template()
        settings.input_file = stream.file
        settings.stream_name = stream.name
        settings.rtsp_port = stream.port if listen else self.rtsp_port
        return settings

    def errors(self) -> list[str]:
        errors = self.template().errors()
        names: set[str] = set()
        ports: set[int] = set()
        reserved = {self.api_port}
        if self.transport == "udp":
            reserved.update({self.rtp_port, self.rtcp_port})
        for index, stream in enumerate(self.streams, start=1):
            if not STREAM_NAME_RE.fullmatch(stream.name or "") or stream.name == "all_others":
                errors.append(f"第 {index} 行的流名称不可用")
            elif stream.name in names:
                errors.append(f"流名称 {stream.name} 重复")
            else:
                names.add(stream.name)
            if not isinstance(stream.port, int) or not 1 <= stream.port <= 65535:
                errors.append(f"第 {index} 行的端口不可用")
            elif stream.port in ports:
                errors.append(f"端口 {stream.port} 被多路流同时使用")
            elif stream.port in reserved:
                errors.append(f"第 {index} 行的端口 {stream.port} 与控制端口冲突")
            else:
                ports.add(stream.port)
        return errors

    def check(self) -> None:
        found = self.errors()
        if found:
            raise ValueError("；".join(found))


def allocate_stream_name(file_path: str, used: set[str]) -> str:
    stem = Path(file_path).stem
    ascii_part = re.sub(r"[^A-Za-z0-9_-]", "", stem)
    if ascii_part[:1].isdigit():
        ascii_part = "s" + ascii_part
    base = (ascii_part or "cam")[:48]
    if not STREAM_NAME_RE.fullmatch(base):
        base = "cam"
    candidate = base
    number = 2
    while candidate in used or candidate == "all_others":
        candidate = f"{base[:40]}_{number}"
        number += 1
    return candidate


def next_stream_port(config: ProjectConfig) -> int:
    used = {stream.port for stream in config.streams}
    reserved = {config.api_port}
    if config.transport == "udp":
        reserved.update({config.rtp_port, config.rtcp_port})
    port = config.rtsp_port
    while port in used or port in reserved:
        port += 1
        if port > 65535:
            raise ValueError("没有可用的 RTSP 端口")
    return port


def project_from_dict(data: dict) -> ProjectConfig:
    if not isinstance(data, dict):
        raise ValueError("配置必须是 JSON 对象")
    config = ProjectConfig()
    for key in ("rtsp_host", "transport", "video_mode", "audio_mode", "backend"):
        if data.get(key) is not None:
            setattr(config, key, str(data[key]).strip())
    for key in ("rtsp_port", "api_port", "rtp_port", "rtcp_port"):
        if data.get(key) is not None:
            try:
                setattr(config, key, int(data[key]))
            except (TypeError, ValueError) as exc:
                raise ValueError("端口必须是整数") from exc
    if "loop" in data and data["loop"] is not None:
        value = data["loop"]
        if isinstance(value, str):
            config.loop = value.strip().lower() in {"1", "true", "yes", "on"}
        else:
            config.loop = bool(value)

    raw_streams = data.get("streams")
    if raw_streams is None and data.get("input_file"):
        raw_streams = [
            {
                "id": "legacy",
                "file": data.get("input_file") or "",
                "name": data.get("stream_name") or "live",
                "port": data.get("rtsp_port") or config.rtsp_port,
            }
        ]
    seen_ids: set[str] = set()
    for item in raw_streams or []:
        if not isinstance(item, dict):
            raise ValueError("流列表里的每一项都必须是对象")
        stream_id = str(item.get("id") or uuid.uuid4().hex[:8])
        if stream_id in seen_ids:
            stream_id = uuid.uuid4().hex[:8]
        seen_ids.add(stream_id)
        try:
            port = int(item.get("port") or config.rtsp_port)
        except (TypeError, ValueError) as exc:
            raise ValueError("流端口必须是整数") from exc
        config.streams.append(
            StreamEntry(
                id=stream_id,
                file=str(item.get("file") or ""),
                name=str(item.get("name") or "cam").strip(),
                port=port,
            )
        )
    config.check()
    return config


def load_project(path: Path) -> ProjectConfig:
    if not path.is_file():
        return ProjectConfig()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"无法解析 {path.name}：{exc}") from exc
    return project_from_dict(data)


def save_project(path: Path, config: ProjectConfig) -> None:
    config.check()
    path.write_text(json.dumps(config.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _check_ip(value: str, label: str, errors: list[str]) -> None:
    import ipaddress

    try:
        ipaddress.ip_address(value)
    except ValueError:
        errors.append(f"{label}必须是 IP，填写 0.0.0.0 表示全部网卡")


def _check_port(value: int, label: str, errors: list[str]) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 65535:
        errors.append(f"{label} 端口必须在 1 到 65535 之间")


def _reject_duplicate_ports(ports: dict[str, int], errors: list[str]) -> None:
    seen: dict[int, str] = {}
    for name, port in ports.items():
        _check_port(port, name, errors)
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            continue
        if port in seen:
            errors.append(f"{name} 端口与 {seen[port]} 端口相同")
        else:
            seen[port] = name


def _is_file(value: str) -> bool:
    if not value:
        return False
    return Path(value).expanduser().is_file()
