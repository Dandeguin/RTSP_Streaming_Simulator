"""桌面表格：每一行是一个文件和一路 RTSP。"""

from __future__ import annotations

import argparse
import os
import subprocess
import threading
import uuid
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import tkinter as tk

from rtsp_sim.config import (
    ProjectConfig,
    StreamEntry,
    allocate_stream_name,
    load_project,
    next_stream_port,
    save_project,
)
from rtsp_sim.engine import Engine, resolve_backend
from rtsp_sim.probe import probe_file
from rtsp_sim.tools import CONFIG_PATH, find_executable, find_tools, local_ipv4, tool_version
from rtsp_sim.urls import public_port, stream_url

TRANSPORTS = (("TCP", "tcp"), ("UDP", "udp"))
BACKENDS = (
    ("自动", "auto"),
    ("MediaMTX", "mediamtx"),
    ("FFmpeg 监听", "ffmpeg"),
)
VIDEO_MODES = (("原样复制", "copy"), ("转码 H.264", "h264"))
AUDIO_MODES = (("原样复制", "copy"), ("转码 AAC", "aac"), ("不推音频", "none"))
STATE_LABELS = {"stopped": "已停止", "starting": "启动中", "running": "推流中", "error": "失败"}
MEDIA_TYPES = (
    ("媒体文件", "*.mp4 *.mkv *.mov *.avi *.flv *.ts *.m4v *.webm *.mpg *.mpeg *.wmv *.mp3 *.wav *.aac"),
    ("所有文件", "*.*"),
)


class SimulatorApp:
    def __init__(
        self,
        root: tk.Tk,
        config: ProjectConfig | None = None,
        config_path: Path | None = None,
        engine: Engine | None = None,
    ) -> None:
        self.root = root
        self.config = config or ProjectConfig()
        self.config_path = config_path
        self.engine = engine or Engine()
        self.snapshot: dict = {"backend": "", "server": "stopped", "streams": {}}
        self.media: dict[str, str] = {}
        self.probes: dict[str, dict] = {}
        self.previews: list[subprocess.Popen] = []
        self._alive = True
        self._loading = False
        self._after_id = None
        self._log_signature = None
        self._log_last = 0
        self._notice = ""
        self._ips: list[str] = []
        self._build()
        self._load_global_vars()
        self._schedule()
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def close(self) -> None:
        if not self._alive:
            return
        self._alive = False
        if self._after_id is not None:
            self.root.after_cancel(self._after_id)
            self._after_id = None
        for preview in self.previews:
            if preview.poll() is None:
                preview.terminate()
        self.engine.stop_all()
        self._save()
        self.root.destroy()

    def add_paths(self, paths: list[str]) -> None:
        added: list[StreamEntry] = []
        used = {stream.name for stream in self.config.streams}
        try:
            for raw in paths:
                path = str(Path(raw))
                name = allocate_stream_name(path, used)
                used.add(name)
                port = next_stream_port(self.config)
                entry = StreamEntry(id=uuid.uuid4().hex[:8], file=path, name=name, port=port)
                self.config.streams.append(entry)
                added.append(entry)
            self.config.check()
        except ValueError as exc:
            for entry in added:
                self.config.streams.remove(entry)
            messagebox.showerror("无法添加", str(exc), parent=self.root)
            return
        self._save()
        self._fill_tree()
        if added:
            self.tree.selection_set(added[-1].id)
            self.tree.see(added[-1].id)
            self._sync_editor()
        for entry in added:
            self._probe_later(entry.id, entry.file)

    def remove_selected(self) -> None:
        ids = list(self.tree.selection())
        if not ids:
            return
        chosen = set(ids)
        self.engine.forget(ids)
        self.config.streams = [stream for stream in self.config.streams if stream.id not in chosen]
        for stream_id in ids:
            self.media.pop(stream_id, None)
            self.probes.pop(stream_id, None)
        self._save()
        self._fill_tree()
        self._sync_editor()
        self._fill_detail()

    def start_selected(self) -> None:
        ids = list(self.tree.selection())
        if not ids:
            messagebox.showinfo("开始推流", "请先在表格里选中一路或多路。", parent=self.root)
            return
        self._start(ids)

    def start_all(self) -> None:
        if not self.config.streams:
            messagebox.showinfo("开始推流", "请先添加文件。", parent=self.root)
            return
        self._start([stream.id for stream in self.config.streams if self._state_of(stream.id) not in {"running", "starting"}])

    def stop_selected(self) -> None:
        ids = list(self.tree.selection())
        if ids:
            self.engine.stop(ids)
            self._tick()

    def stop_all(self) -> None:
        self.engine.stop_all()
        self._tick()

    def copy_urls(self) -> None:
        ids = list(self.tree.selection()) or [stream.id for stream in self.config.streams]
        streams = [stream for stream in self.config.streams if stream.id in set(ids)]
        if not streams:
            return
        text = "\n".join(self._row_url(stream) for stream in streams)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self._notice = "地址已复制"
        self.detail_var.set(self._notice)

    def preview_selected(self) -> None:
        stream = self._selected_one()
        if stream is None:
            messagebox.showinfo("预览", "请选中一路。", parent=self.root)
            return
        if self._state_of(stream.id) != "running":
            messagebox.showinfo("预览", "请先开始这一路推流。", parent=self.root)
            return
        player = find_executable("ffplay")
        if not player:
            messagebox.showinfo("预览", "未找到 ffplay。它通常和 FFmpeg 放在同一目录。", parent=self.root)
            return
        command = [player, "-rtsp_transport", self.config.transport, self._row_url(stream)]
        kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        self.previews.append(subprocess.Popen(command, **kwargs))

    def _build(self) -> None:
        self.root.title("RTSP Streaming Simulator")
        self.root.geometry("1180x740")
        self.root.minsize(960, 620)
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure(".", font=("Microsoft YaHei UI", 10))
        style.configure("Treeview", rowheight=28, font=("Microsoft YaHei UI", 10))
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("TButton", padding=(10, 6))
        self.root.configure(bg="#f3f5f3")

        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill="both", expand=True)
        ttk.Label(
            outer,
            text="每一行是一个文件和一路 RTSP。外部程序用该行的地址拉取。默认没有密码，请只在可信网络中使用。",
        ).pack(anchor="w")

        settings = ttk.Frame(outer)
        settings.pack(fill="x", pady=(10, 8))
        self.settings = settings
        self.host_var = tk.StringVar()
        self.shared_port_var = tk.StringVar()
        self.api_port_var = tk.StringVar()
        self.transport_var = tk.StringVar()
        self.backend_var = tk.StringVar()
        self.video_var = tk.StringVar()
        self.audio_var = tk.StringVar()
        self.loop_var = tk.BooleanVar()
        self.host_entry = ttk.Entry(settings, textvariable=self.host_var, width=14)
        self.shared_port_entry = ttk.Spinbox(settings, from_=1, to=65535, textvariable=self.shared_port_var, width=8)
        self.api_port_entry = ttk.Spinbox(settings, from_=1, to=65535, textvariable=self.api_port_var, width=8)
        self.transport_box = self._combo(settings, self.transport_var, TRANSPORTS, 8)
        self.backend_box = self._combo(settings, self.backend_var, BACKENDS, 14)
        self.video_box = self._combo(settings, self.video_var, VIDEO_MODES, 12)
        self.audio_box = self._combo(settings, self.audio_var, AUDIO_MODES, 12)
        self.loop_button = ttk.Checkbutton(settings, text="循环播放", variable=self.loop_var, command=self._commit_globals)
        fields = (
            ("监听地址", self.host_entry),
            ("起始端口", self.shared_port_entry),
            ("控制端口", self.api_port_entry),
            ("传输", self.transport_box),
            ("后端", self.backend_box),
            ("视频", self.video_box),
            ("音频", self.audio_box),
        )
        for column, (title, widget) in enumerate(fields):
            ttk.Label(settings, text=title).grid(row=0, column=column, sticky="w", padx=(0, 16))
            widget.grid(row=1, column=column, sticky="ew", padx=(0, 16), pady=(4, 0))
        self.loop_button.grid(row=1, column=len(fields), sticky="sw", pady=(4, 0))
        for widget in (self.host_entry, self.shared_port_entry, self.api_port_entry):
            widget.bind("<FocusOut>", self._commit_globals)
            widget.bind("<Return>", self._commit_globals)
        for widget in (self.transport_box, self.backend_box, self.video_box, self.audio_box):
            widget.bind("<<ComboboxSelected>>", self._commit_globals)
        self._global_widgets = [
            self.host_entry,
            self.shared_port_entry,
            self.api_port_entry,
            self.transport_box,
            self.backend_box,
            self.video_box,
            self.audio_box,
            self.loop_button,
        ]

        buttons = ttk.Frame(outer)
        buttons.pack(fill="x", pady=(0, 6))
        actions = (
            ("添加文件", self._choose_files),
            ("移除选中", self.remove_selected),
            ("开始选中", self.start_selected),
            ("停止选中", self.stop_selected),
            ("全部开始", self.start_all),
            ("全部停止", self.stop_all),
            ("复制地址", self.copy_urls),
            ("预览", self.preview_selected),
        )
        for text, command in actions:
            ttk.Button(buttons, text=text, command=command).pack(side="left", padx=(0, 6))

        self.hint_var = tk.StringVar()
        ttk.Label(outer, textvariable=self.hint_var).pack(anchor="w", pady=(0, 6))

        table = ttk.Frame(outer)
        table.pack(fill="both", expand=True)
        columns = ("name", "file", "media", "url", "state", "bitrate", "viewers")
        self.tree = ttk.Treeview(table, columns=columns, show="headings", selectmode="extended")
        headings = {
            "name": ("流名称", 120, False),
            "file": ("文件", 280, True),
            "media": ("媒体", 140, False),
            "url": ("RTSP 地址", 280, True),
            "state": ("状态", 110, False),
            "bitrate": ("码率", 110, False),
            "viewers": ("观众", 60, False),
        }
        for key, (title, width, stretch) in headings.items():
            self.tree.heading(key, text=title, anchor="w")
            self.tree.column(key, width=width, minwidth=60, stretch=stretch, anchor="w")
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.tag_configure("running", foreground="#1b7f3a")
        self.tree.tag_configure("error", foreground="#a12622")
        self.tree.tag_configure("starting", foreground="#8a5a00")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-Button-1>", self._on_double)
        self.tree.bind("<Delete>", lambda _event: self.remove_selected())
        self.tree.bind("<Control-c>", lambda _event: self.copy_urls())

        editor = ttk.Frame(outer)
        editor.pack(fill="x", pady=(8, 0))
        self.name_var = tk.StringVar()
        self.row_port_var = tk.StringVar()
        ttk.Label(editor, text="流名称").grid(row=0, column=0, sticky="w")
        self.name_entry = ttk.Entry(editor, textvariable=self.name_var, width=24)
        self.name_entry.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        ttk.Label(editor, text="本路端口").grid(row=0, column=1, sticky="w", padx=(16, 0))
        self.port_entry = ttk.Spinbox(editor, from_=1, to=65535, textvariable=self.row_port_var, width=8)
        self.port_entry.grid(row=1, column=1, sticky="w", padx=(16, 0), pady=(4, 0))
        editor.columnconfigure(2, weight=1)
        self.name_entry.bind("<FocusOut>", self._commit_name)
        self.name_entry.bind("<Return>", self._commit_name)
        self.port_entry.bind("<FocusOut>", self._commit_port)
        self.port_entry.bind("<Return>", self._commit_port)
        self.detail_var = tk.StringVar(value="每一行是一个文件，对应一路 RTSP。双击一行可以开始或停止。")
        ttk.Label(editor, textvariable=self.detail_var).grid(row=1, column=2, sticky="w", padx=(16, 0))

        ttk.Label(outer, text="日志").pack(anchor="w", pady=(8, 2))
        self.log = tk.Text(outer, height=8, wrap="none", font=("Consolas", 10), bg="#101512", fg="#d7e7da", insertbackground="#d7e7da")
        self.log.pack(fill="x")
        self.log.configure(state="disabled")

    def _combo(self, parent, variable, pairs, width: int):
        return ttk.Combobox(parent, textvariable=variable, values=[label for label, _value in pairs], width=width, state="readonly")

    def _choose_files(self) -> None:
        selected = filedialog.askopenfilenames(parent=self.root, title="选择要发布的媒体文件", filetypes=MEDIA_TYPES)
        if selected:
            self.add_paths(list(selected))

    def _start(self, ids: list[str]) -> None:
        chosen = [stream for stream in self.config.streams if stream.id in set(ids)]
        if not chosen:
            return
        try:
            self.config.check()
            self.engine.start(chosen, self.config.template(), dict(self.probes))
        except (RuntimeError, ValueError) as exc:
            messagebox.showerror("无法开始", str(exc), parent=self.root)
            return
        self._tick()

    def _schedule(self) -> None:
        if not self._alive:
            return
        self._tick()
        self._after_id = self.root.after(700, self._schedule)

    def _tick(self) -> None:
        if not self._alive:
            return
        self.snapshot = self.engine.snapshot()
        self._ips = local_ipv4()
        self._apply_lock()
        self._fill_tree()
        self._fill_hint()
        self._fill_detail()
        self._fill_log()

    def _load_global_vars(self) -> None:
        self._loading = True
        self.host_var.set(self.config.rtsp_host)
        self.shared_port_var.set(str(self.config.rtsp_port))
        self.api_port_var.set(str(self.config.api_port))
        self.transport_var.set(_label(TRANSPORTS, self.config.transport))
        self.backend_var.set(_label(BACKENDS, self.config.backend))
        self.video_var.set(_label(VIDEO_MODES, self.config.video_mode))
        self.audio_var.set(_label(AUDIO_MODES, self.config.audio_mode))
        self.loop_var.set(self.config.loop)
        self._loading = False

    def _commit_globals(self, _event=None) -> None:
        if self._loading or not self._alive or self._any_active():
            return
        try:
            shared_port = int(self.shared_port_var.get())
            api_port = int(self.api_port_var.get())
        except ValueError:
            self._load_global_vars()
            messagebox.showerror("参数不可用", "端口必须是整数", parent=self.root)
            return
        trial = ProjectConfig(
            rtsp_host=self.host_var.get().strip() or "0.0.0.0",
            rtsp_port=shared_port,
            transport=_raw(TRANSPORTS, self.transport_var.get()),
            video_mode=_raw(VIDEO_MODES, self.video_var.get()),
            audio_mode=_raw(AUDIO_MODES, self.audio_var.get()),
            backend=_raw(BACKENDS, self.backend_var.get()),
            loop=bool(self.loop_var.get()),
            api_port=api_port,
            rtp_port=self.config.rtp_port,
            rtcp_port=self.config.rtcp_port,
            streams=self.config.streams,
        )
        try:
            trial.check()
        except ValueError as exc:
            self._load_global_vars()
            messagebox.showerror("参数不可用", str(exc), parent=self.root)
            return
        self.config = trial
        self._save()
        self._fill_tree()
        self._fill_hint()
        self._sync_editor()

    def _commit_name(self, _event=None) -> None:
        if self._loading or not self._alive:
            return
        stream = self._selected_one()
        if stream is None or self._is_active(stream.id):
            return
        new_name = self.name_var.get().strip()
        if new_name == stream.name:
            return
        previous = stream.name
        stream.name = new_name
        try:
            self.config.check()
        except ValueError as exc:
            stream.name = previous
            self.name_var.set(previous)
            messagebox.showerror("流名称不可用", str(exc), parent=self.root)
            return
        self._save()
        self._fill_tree()

    def _commit_port(self, _event=None) -> None:
        if self._loading or not self._alive:
            return
        stream = self._selected_one()
        if stream is None or self._is_active(stream.id):
            return
        try:
            port = int(self.row_port_var.get())
        except ValueError:
            self.row_port_var.set(str(stream.port))
            return
        if port == stream.port:
            return
        previous = stream.port
        stream.port = port
        try:
            self.config.check()
        except ValueError as exc:
            stream.port = previous
            self.row_port_var.set(str(previous))
            messagebox.showerror("端口不可用", str(exc), parent=self.root)
            return
        self._save()
        self._fill_tree()

    def _on_select(self, _event=None) -> None:
        self._notice = ""
        self._log_signature = None
        self._sync_editor()
        self._fill_detail()
        self._fill_log()

    def _on_double(self, event) -> None:
        row = self.tree.identify_row(event.y)
        if not row:
            return
        self.tree.selection_set(row)
        if self._state_of(row) in {"running", "starting"}:
            self.stop_ids_direct(row)
        else:
            self._start([row])

    def stop_ids_direct(self, stream_id: str) -> None:
        self.engine.stop([stream_id])
        self._tick()

    def _sync_editor(self) -> None:
        stream = self._selected_one()
        focused = self.root.focus_get()
        self._loading = True
        if stream is None:
            if focused is not self.name_entry:
                self.name_var.set("")
            if focused is not self.port_entry:
                self.row_port_var.set("")
        else:
            if focused is not self.name_entry:
                self.name_var.set(stream.name)
            if focused is not self.port_entry:
                self.row_port_var.set(str(stream.port))
        self._loading = False
        active = stream is not None and self._is_active(stream.id)
        self.name_entry.configure(state="disabled" if stream is None or active else "normal")
        port_locked = stream is None or active or self._display_backend() == "mediamtx"
        self.port_entry.configure(state="disabled" if port_locked else "normal")

    def _apply_lock(self) -> None:
        state = "disabled" if self._any_active() else "normal"
        for widget in self._global_widgets:
            if isinstance(widget, ttk.Combobox) and state == "normal":
                widget.configure(state="readonly")
            else:
                widget.configure(state=state)
        self._sync_editor()

    def _fill_tree(self) -> None:
        existing = set(self.tree.get_children())
        ids = []
        for index, stream in enumerate(self.config.streams):
            ids.append(stream.id)
            state = self._state_of(stream.id)
            snap = self.snapshot.get("streams", {}).get(stream.id, {})
            stats = snap.get("stats") or {}
            viewers = snap.get("readers")
            values = (
                stream.name,
                stream.file,
                self.media.get(stream.id, ""),
                self._row_url(stream),
                _state_text(state, snap.get("uptime_sec") or 0),
                stats.get("bitrate") or "-",
                "-" if viewers is None else str(viewers),
            )
            if stream.id in existing:
                self.tree.item(stream.id, values=values, tags=(state,))
                self.tree.move(stream.id, "", index)
            else:
                self.tree.insert("", index, iid=stream.id, values=values, tags=(state,))
        for leftover in existing.difference(ids):
            self.tree.delete(leftover)

    def _fill_hint(self) -> None:
        tools = find_tools()
        backend = self._display_backend()
        ffmpeg = "FFmpeg 已找到" if tools.ffmpeg else "FFmpeg 未找到"
        mediamtx = "MediaMTX 已找到" if tools.mediamtx else "MediaMTX 未找到"
        mode = "多路共用一个端口，靠流名称区分" if backend == "mediamtx" else "每路单独占用一个端口"
        running = sum(1 for stream in self.config.streams if self._state_of(stream.id) in {"running", "starting"})
        self.hint_var.set(f"{ffmpeg} · {mediamtx} · {mode} · {len(self.config.streams)} 路，{running} 路正在推流")

    def _fill_detail(self) -> None:
        stream = self._selected_one()
        if self._notice and (stream is None or not (self.snapshot.get("streams", {}).get(stream.id) or {}).get("error")):
            self.detail_var.set(self._notice)
            return
        self._notice = ""
        if stream is None:
            count = len(self.tree.selection())
            text = f"已选中 {count} 路" if count else "每一行是一个文件，对应一路 RTSP。双击一行可以开始或停止。"
            self.detail_var.set(text)
            return
        snap = self.snapshot.get("streams", {}).get(stream.id) or {}
        self.detail_var.set(snap.get("error") or stream.file)

    def _fill_log(self) -> None:
        selected = self.tree.selection()
        stream_id = selected[0] if len(selected) == 1 else None
        filtered = []
        for line in self.engine.recent_logs():
            owner = line["stream_id"]
            if stream_id is None and owner:
                continue
            if stream_id is not None and owner not in {"", stream_id}:
                continue
            filtered.append(line)
        first = filtered[0]["id"] if filtered else 0
        signature = (stream_id, first)
        if signature != self._log_signature:
            self._replace_log(filtered)
            self._log_signature = signature
            self._log_last = filtered[-1]["id"] if filtered else 0
            return
        extra = [line for line in filtered if line["id"] > self._log_last]
        if extra:
            self._append_log(extra)
            self._log_last = extra[-1]["id"]

    def _replace_log(self, lines: list[dict]) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.insert("end", "".join(_format_log(line) for line in lines))
        self.log.configure(state="disabled")
        self.log.see("end")

    def _append_log(self, lines: list[dict]) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", "".join(_format_log(line) for line in lines))
        self.log.configure(state="disabled")
        self.log.see("end")

    def _probe_later(self, stream_id: str, file_path: str) -> None:
        def work() -> None:
            text = ""
            probe = None
            tools = find_tools()
            if tools.ffprobe and Path(file_path).is_file():
                try:
                    probe = probe_file(tools.ffprobe, file_path)
                    text = _media_text(probe)
                except ValueError:
                    text = "无法读取"

            def apply() -> None:
                if not self._alive:
                    return
                try:
                    if any(stream.id == stream_id for stream in self.config.streams):
                        self.media[stream_id] = text
                        if probe is not None:
                            self.probes[stream_id] = probe
                        self._fill_tree()
                except tk.TclError:
                    return

            try:
                self.root.after(0, apply)
            except tk.TclError:
                return

        threading.Thread(target=work, name="rtsp-probe", daemon=True).start()

    def _row_url(self, stream: StreamEntry) -> str:
        snap = self.snapshot.get("streams", {}).get(stream.id) or {}
        if snap.get("state") in {"starting", "running"} and snap.get("url"):
            return snap["url"]
        port = public_port(self.config.rtsp_port, stream.port, self._display_backend())
        return stream_url(self.config.rtsp_host, port, stream.name, self._ips)

    def _display_backend(self) -> str:
        active = any(item.get("state") in {"starting", "running"} for item in self.snapshot.get("streams", {}).values())
        if active and self.snapshot.get("backend"):
            return self.snapshot["backend"]
        return resolve_backend(self.config.template(), find_tools())

    def _state_of(self, stream_id: str) -> str:
        return self.snapshot.get("streams", {}).get(stream_id, {}).get("state") or "stopped"

    def _is_active(self, stream_id: str) -> bool:
        return self._state_of(stream_id) in {"starting", "running"}

    def _any_active(self) -> bool:
        return any(self._is_active(stream.id) for stream in self.config.streams)

    def _selected_one(self) -> StreamEntry | None:
        selected = self.tree.selection()
        if len(selected) != 1:
            return None
        for stream in self.config.streams:
            if stream.id == selected[0]:
                return stream
        return None

    def _save(self) -> None:
        if self.config_path is None:
            return
        save_project(self.config_path, self.config)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="用桌面表格把多个媒体文件发布成 RTSP 流")
    parser.add_argument("--check", action="store_true", help="只检查 ffmpeg 和 mediamtx 是否可用")
    args = parser.parse_args(argv)
    if args.check:
        _print_check()
        return
    _enable_dpi()
    root = tk.Tk()
    try:
        config = load_project(CONFIG_PATH)
    except ValueError as exc:
        root.withdraw()
        messagebox.showerror("配置无法读取", str(exc))
        root.destroy()
        raise SystemExit(1)
    SimulatorApp(root, config=config, config_path=CONFIG_PATH)
    root.mainloop()


def _print_check() -> None:
    tools = find_tools()
    print(f"ffmpeg   {tools.ffmpeg or '未找到'}", flush=True)
    if tools.ffmpeg:
        print(f"         {tool_version(tools.ffmpeg)}", flush=True)
    print(f"ffprobe  {tools.ffprobe or '未找到'}", flush=True)
    if tools.ffprobe:
        print(f"         {tool_version(tools.ffprobe)}", flush=True)
    print(f"mediamtx {tools.mediamtx or '未找到。可以继续使用，每路会单独占用一个端口'}", flush=True)


def _enable_dpi() -> None:
    if os.name != "nt":
        return
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            return


def _label(pairs, value: str) -> str:
    for label, raw in pairs:
        if raw == value:
            return label
    return pairs[0][0]


def _raw(pairs, label: str) -> str:
    for text, raw in pairs:
        if text == label:
            return raw
    return pairs[0][1]


def _state_text(state: str, uptime: int) -> str:
    label = STATE_LABELS.get(state, state)
    if state == "running":
        return f"{label} {uptime // 60}:{uptime % 60:02d}"
    return label


def _format_log(line: dict) -> str:
    return f"{line['time']}  {line['source']:<10}  {line['text']}\n"


def _media_text(probe: dict) -> str:
    video = probe.get("video") or {}
    if video:
        size = ""
        if video.get("width") and video.get("height"):
            size = f" {video['width']}×{video['height']}"
        return f"{video.get('codec') or '视频'}{size}"
    audio = probe.get("audio") or {}
    if audio:
        return str(audio.get("codec") or "音频")
    return "无轨"
