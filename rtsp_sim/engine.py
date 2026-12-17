"""同时管理多路 ffmpeg 推流，以及一个共享的 MediaMTX。"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from rtsp_sim.config import AppSettings, StreamEntry
from rtsp_sim.ffmpeg_cmd import build_ffmpeg_command
from rtsp_sim.mediamtx_yml import render_mediamtx
from rtsp_sim.tools import RUNTIME_DIR, ToolInfo, find_tools, local_ipv4, popen_hidden, stop_process
from rtsp_sim.urls import public_port, stream_url

_STAT_RE = re.compile(r"frame=\s*(\d+).*fps=\s*([\d.]+).*bitrate=\s*(\S+)")


@dataclass
class _Run:
    id: str
    generation: int
    state: str
    error: str = ""
    file: str = ""
    name: str = ""
    port: int = 0
    url: str = ""
    started: float | None = None
    proc: object | None = None
    stats: dict | None = None
    readers: int | None = None
    ready: bool = False


class Engine:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._runs: dict[str, _Run] = {}
        self._logs: list[dict] = []
        self._seq = 0
        self._mtx = None
        self._server_generation = 0
        self._backend = ""
        self._api_port = 9997
        self._path_cache: dict[str, tuple[bool, int | None]] = {}
        self._server_lock = threading.Lock()

    def start(self, streams: list[StreamEntry], settings: AppSettings, probes: dict[str, dict] | None = None) -> None:
        if not streams:
            return
        tools = find_tools()
        backend = prepare_start(streams, settings, tools)
        probes = probes or {}
        generations: dict[str, int] = {}
        with self._lock:
            for stream in streams:
                previous = self._runs.get(stream.id)
                if previous and previous.state in {"starting", "running"}:
                    raise RuntimeError(f"{stream.name} 已在推流")
            self._backend = backend
            for stream in streams:
                previous = self._runs.get(stream.id)
                generation = (previous.generation if previous else 0) + 1
                port = public_port(settings.rtsp_port, stream.port, backend)
                self._runs[stream.id] = _Run(
                    id=stream.id,
                    generation=generation,
                    state="starting",
                    file=stream.file,
                    name=stream.name,
                    port=port,
                    url=stream_url(settings.rtsp_host, port, stream.name, local_ipv4()),
                )
                generations[stream.id] = generation
        threading.Thread(
            target=self._start_worker,
            args=(list(streams), settings, tools, backend, probes, generations),
            name="rtsp-start",
            daemon=True,
        ).start()

    def stop(self, stream_ids: list[str]) -> None:
        procs = [self._stop_runtime(stream_id) for stream_id in stream_ids]
        for proc in procs:
            stop_process(proc)
        self._stop_server_if_idle()

    def stop_all(self) -> None:
        with self._lock:
            stream_ids = list(self._runs)
        self.stop(stream_ids)

    def forget(self, stream_ids: list[str]) -> None:
        self.stop(stream_ids)
        with self._lock:
            for stream_id in stream_ids:
                self._runs.pop(stream_id, None)
            gone = set(stream_ids)
            self._logs = [line for line in self._logs if line["stream_id"] not in gone]

    def snapshot(self) -> dict:
        with self._lock:
            server = "running" if self._mtx is not None and self._mtx.poll() is None else "stopped"
            cache = dict(self._path_cache)
            streams = {}
            for run in self._runs.values():
                readers = run.readers
                ready = run.ready
                if run.name in cache and run.state == "running":
                    ready, readers = cache[run.name]
                uptime = int(time.time() - run.started) if run.started and run.state == "running" else 0
                streams[run.id] = {
                    "state": run.state,
                    "error": run.error,
                    "name": run.name,
                    "port": run.port,
                    "url": run.url,
                    "uptime_sec": uptime,
                    "stats": dict(run.stats) if run.stats else None,
                    "readers": readers,
                    "ready": ready,
                }
            return {"backend": self._backend, "server": server, "streams": streams}

    def recent_logs(self) -> list[dict]:
        with self._lock:
            return list(self._logs)

    def _start_worker(self, streams, settings, tools, backend, probes, generations) -> None:
        try:
            if backend == "mediamtx":
                self._ensure_server(settings, tools)
            for stream in streams:
                generation = generations[stream.id]
                if not self._same(stream.id, generation):
                    continue
                try:
                    self._start_ffmpeg(stream, settings, tools, backend, probes.get(stream.id), generation)
                except Exception as exc:
                    self._fail(stream.id, generation, str(exc))
        except Exception as exc:
            for stream in streams:
                self._fail(stream.id, generations[stream.id], str(exc))
        self._stop_server_if_idle()

    def _ensure_server(self, settings: AppSettings, tools: ToolInfo) -> None:
        with self._server_lock:
            with self._lock:
                if self._mtx is not None and self._mtx.poll() is None:
                    return
                self._server_generation += 1
                generation = self._server_generation
                self._api_port = settings.api_port
                self._path_cache = {}
            RUNTIME_DIR.mkdir(exist_ok=True)
            config_path = RUNTIME_DIR / "mediamtx.yml"
            config_path.write_text(render_mediamtx(settings), encoding="utf-8")
            assert tools.mediamtx is not None
            self._append("", "simulator", f"启动 MediaMTX：{tools.mediamtx}")
            proc = popen_hidden([tools.mediamtx, str(config_path)], cwd=RUNTIME_DIR)
            with self._lock:
                if generation != self._server_generation:
                    orphan = proc
                else:
                    self._mtx = proc
                    orphan = None
            if orphan is not None:
                stop_process(orphan)
                raise RuntimeError("MediaMTX 启动已取消")
            threading.Thread(target=self._pump, args=(proc, "", "mediamtx", generation, True), daemon=True).start()
            outcome = _wait_until(proc, settings.rtsp_port, lambda: self._server_same(generation))
            if not self._server_same(generation):
                raise RuntimeError("MediaMTX 启动已取消")
            if outcome != "ready":
                code = proc.poll()
                detail = f"（退出码 {code}）" if code is not None else ""
                raise RuntimeError(f"MediaMTX 没有在端口 {settings.rtsp_port} 上就绪{detail}")
            threading.Thread(target=self._watch_server, args=(generation,), daemon=True).start()
            threading.Thread(target=self._poll_readers, args=(generation,), daemon=True).start()

    def _start_ffmpeg(self, stream: StreamEntry, settings: AppSettings, tools: ToolInfo, backend: str, probe, generation: int) -> None:
        listen = backend == "ffmpeg"
        adjusted = AppSettings(**{**settings.__dict__})
        adjusted.input_file = stream.file
        adjusted.stream_name = stream.name
        adjusted.rtsp_port = stream.port if listen else settings.rtsp_port
        has_video = True if probe is None or probe.get("video") else False
        has_audio = True if probe is None or probe.get("audio") else False
        if probe is not None and not has_video and not has_audio:
            raise RuntimeError("这个文件里没有可发布的视频轨或音频轨")
        if not has_audio and adjusted.audio_mode != "none":
            self._append(stream.id, "simulator", "文件没有音频轨，本次不推音频", generation)
        assert tools.ffmpeg is not None
        cmd = build_ffmpeg_command(
            tools.ffmpeg,
            adjusted,
            listen=listen,
            has_video=has_video,
            has_audio=has_audio and adjusted.audio_mode != "none",
        )
        shown_port = adjusted.rtsp_port if listen else settings.rtsp_port
        url = stream_url(adjusted.rtsp_host, shown_port, stream.name, local_ipv4())
        self._append(stream.id, "simulator", f"开始推流 {url}", generation)
        proc = popen_hidden(cmd, cwd=RUNTIME_DIR)
        with self._lock:
            run = self._runs.get(stream.id)
            if run is None or run.generation != generation:
                orphan = proc
            else:
                run.proc = proc
                orphan = None
        if orphan is not None:
            stop_process(orphan)
            return
        threading.Thread(
            target=self._pump,
            args=(proc, stream.id, "ffmpeg", generation, False),
            daemon=True,
        ).start()
        if listen:
            outcome = _wait_until(proc, adjusted.rtsp_port, lambda: self._same(stream.id, generation))
            if not self._same(stream.id, generation):
                return
            if outcome != "ready":
                code = proc.poll()
                detail = f"（退出码 {code}）" if code is not None else ""
                raise RuntimeError(f"FFmpeg 没有进入监听{detail}")
        else:
            time.sleep(0.4)
            if not self._same(stream.id, generation):
                return
            if proc.poll() is not None:
                raise RuntimeError(f"FFmpeg 已退出（退出码 {proc.returncode}）")
        with self._lock:
            run = self._runs.get(stream.id)
            if run is None or run.generation != generation:
                return
            run.state = "running"
            run.started = time.time()
            run.error = ""
        threading.Thread(target=self._watch_proc, args=(stream.id, generation), daemon=True).start()

    def _watch_proc(self, stream_id: str, generation: int) -> None:
        while self._same(stream_id, generation):
            time.sleep(0.6)
            with self._lock:
                run = self._runs.get(stream_id)
                proc = None if run is None or run.generation != generation else run.proc
            if proc is not None and proc.poll() is not None:
                self._fail(stream_id, generation, f"FFmpeg 已退出（退出码 {proc.returncode}）。请查看下方日志。")
                return

    def _watch_server(self, generation: int) -> None:
        while self._server_same(generation):
            time.sleep(0.6)
            with self._lock:
                proc = self._mtx if generation == self._server_generation else None
            if proc is not None and proc.poll() is not None:
                self._fail_active(f"MediaMTX 已退出（退出码 {proc.returncode}）")
                self._stop_server()
                return

    def _poll_readers(self, generation: int) -> None:
        while self._server_same(generation):
            cache = _fetch_paths(self._api_port)
            with self._lock:
                if generation != self._server_generation:
                    return
                self._path_cache = cache
            time.sleep(1.0)

    def _fail_active(self, message: str) -> None:
        with self._lock:
            pairs = [(run.id, run.generation) for run in self._runs.values() if run.state in {"starting", "running"}]
        for stream_id, generation in pairs:
            self._fail(stream_id, generation, message)

    def _fail(self, stream_id: str, generation: int, message: str) -> None:
        self._append(stream_id, "simulator", message, generation)
        with self._lock:
            run = self._runs.get(stream_id)
            if run is None or run.generation != generation:
                return
            run.generation += 1
            run.state = "error"
            run.error = message
            run.started = None
            proc = run.proc
            run.proc = None
        stop_process(proc)
        self._stop_server_if_idle()

    def _stop_runtime(self, stream_id: str):
        with self._lock:
            run = self._runs.get(stream_id)
            if run is None:
                return None
            run.generation += 1
            run.state = "stopped"
            run.error = ""
            run.started = None
            run.stats = None
            run.readers = None
            run.ready = False
            proc = run.proc
            run.proc = None
        return proc

    def _stop_server_if_idle(self) -> None:
        with self._lock:
            busy = any(run.state in {"starting", "running"} for run in self._runs.values())
        if not busy:
            self._stop_server()

    def _stop_server(self) -> None:
        with self._lock:
            self._server_generation += 1
            proc = self._mtx
            self._mtx = None
            self._path_cache = {}
        stop_process(proc)

    def _pump(self, proc, stream_id: str, source: str, generation: int, server: bool) -> None:
        stream = proc.stdout
        if stream is None:
            return
        try:
            for line in stream:
                if server and not self._server_same(generation):
                    break
                if not server and not self._same(stream_id, generation):
                    break
                text = line.rstrip("\r\n")
                if text:
                    self._append(stream_id, source, text, generation, server=server)
        except Exception as exc:
            self._append(stream_id, source, f"读取日志失败：{exc}", generation, server=server)

    def _append(self, stream_id: str, source: str, text: str, generation: int | None = None, server: bool = False) -> None:
        with self._lock:
            if generation is not None and server and generation != self._server_generation:
                return
            if generation is not None and not server:
                run = self._runs.get(stream_id)
                if run is None or run.generation != generation:
                    return
            self._seq += 1
            self._logs.append(
                {
                    "id": self._seq,
                    "time": time.strftime("%H:%M:%S"),
                    "stream_id": stream_id,
                    "source": source,
                    "text": text,
                }
            )
            if len(self._logs) > 600:
                self._logs = self._logs[-600:]
            if source == "ffmpeg":
                matched = _STAT_RE.search(text)
                run = self._runs.get(stream_id)
                if matched and run is not None:
                    run.stats = {
                        "frame": int(matched.group(1)),
                        "fps": matched.group(2),
                        "bitrate": matched.group(3),
                    }

    def _same(self, stream_id: str, generation: int) -> bool:
        with self._lock:
            run = self._runs.get(stream_id)
            return run is not None and run.generation == generation

    def _server_same(self, generation: int) -> bool:
        with self._lock:
            return generation == self._server_generation


def prepare_start(streams: list[StreamEntry], settings: AppSettings, tools: ToolInfo) -> str:
    if not tools.ffmpeg:
        raise RuntimeError("未找到 ffmpeg。请安装后加入 PATH，或把 ffmpeg.exe 放到 bin 目录。")
    backend = resolve_backend(settings, tools)
    if settings.backend == "mediamtx" and not tools.mediamtx:
        raise RuntimeError("未找到 mediamtx。请把 mediamtx.exe 放到 bin 目录，或把后端改成 FFmpeg。")
    names: set[str] = set()
    ports: set[int] = set()
    for stream in streams:
        if not stream.name or stream.name in names:
            raise RuntimeError("流名称不能重复，也不能为空")
        names.add(stream.name)
        if backend == "ffmpeg":
            if stream.port in ports:
                raise RuntimeError(f"端口 {stream.port} 被多路流同时使用")
            ports.add(stream.port)
    for stream in streams:
        if not Path(stream.file).expanduser().is_file():
            raise RuntimeError(f"文件不存在：{stream.file}")
    return backend


def resolve_backend(settings: AppSettings, tools: ToolInfo | None = None) -> str:
    if settings.backend == "auto":
        info = tools or find_tools()
        return "mediamtx" if info.mediamtx else "ffmpeg"
    return settings.backend


def describe_urls(settings: AppSettings, backend: str) -> dict:
    ips = local_ipv4()
    lan = stream_url(settings.rtsp_host, settings.rtsp_port, settings.stream_name, ips)
    local = f"rtsp://127.0.0.1:{settings.rtsp_port}/{settings.stream_name}"
    hls = None
    if backend == "mediamtx" and settings.hls_enabled:
        hls = f"http://127.0.0.1:{settings.hls_port}/{settings.stream_name}/index.m3u8"
    transport = settings.transport
    return {
        "rtsp": lan,
        "rtsp_local": local,
        "hls": hls,
        "ffplay": f'ffplay -rtsp_transport {transport} "{lan}"',
        "vlc": f'vlc "{lan}"',
        "opencv": f'python examples/opencv_client.py --url "{lan}" --transport {transport}',
    }


def _wait_until(proc, port: int, still_active) -> str:
    deadline = time.time() + 12
    while time.time() < deadline:
        if not still_active():
            return "cancelled"
        if proc.poll() is not None:
            return "exited"
        if _port_open(port):
            return "ready"
        time.sleep(0.2)
    if not still_active():
        return "cancelled"
    return "ready" if _port_open(port) else "timeout"


def _port_open(port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        try:
            sock.connect(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _fetch_paths(api_port: int) -> dict[str, tuple[bool, int | None]]:
    url = f"http://127.0.0.1:{api_port}/v3/paths/list"
    try:
        with urllib.request.urlopen(url, timeout=0.8) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return {}
    if not isinstance(data, dict):
        return {}
    items = data.get("items")
    if not isinstance(items, list):
        return {}
    found: dict[str, tuple[bool, int | None]] = {}
    for item in items:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        readers = item.get("readers")
        count = len(readers) if isinstance(readers, list) else None
        found[str(item["name"])] = (bool(item.get("ready")), count)
    return found
