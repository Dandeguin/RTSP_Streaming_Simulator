"""不启动真实推流，检查多路配置、命令和表格。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rtsp_sim.browse import list_directory
from rtsp_sim.config import (
    AppSettings,
    ProjectConfig,
    StreamEntry,
    allocate_stream_name,
    project_from_dict,
)
from rtsp_sim.engine import describe_urls, prepare_start, resolve_backend
from rtsp_sim.ffmpeg_cmd import build_ffmpeg_command
from rtsp_sim.mediamtx_yml import render_mediamtx
from rtsp_sim.tools import ToolInfo
from rtsp_sim.urls import public_port, stream_url


class ConfigTests(unittest.TestCase):
    def test_rejects_bad_stream_name_and_duplicate_rows(self) -> None:
        with self.assertRaises(ValueError):
            project_from_dict({"streams": [{"id": "a", "file": "a.mp4", "name": "../live", "port": 8554}]})
        with self.assertRaises(ValueError):
            project_from_dict(
                {
                    "streams": [
                        {"id": "a", "file": "a.mp4", "name": "door", "port": 8554},
                        {"id": "b", "file": "b.mp4", "name": "door", "port": 8555},
                    ]
                }
            )

    def test_legacy_single_file_becomes_one_row(self) -> None:
        config = project_from_dict({"input_file": r"D:\a.mp4", "stream_name": "door", "rtsp_port": 8554})
        self.assertEqual(len(config.streams), 1)
        self.assertEqual(config.streams[0].name, "door")
        self.assertEqual(config.streams[0].file, r"D:\a.mp4")

    def test_names_stay_unique_for_any_number_of_files(self) -> None:
        used: set[str] = set()
        first = allocate_stream_name("教室.mp4", used)
        used.add(first)
        second = allocate_stream_name("教室.mp4", used)
        third = allocate_stream_name("Door-1.mp4", used)
        self.assertEqual(first, "cam")
        self.assertEqual(second, "cam_2")
        self.assertEqual(third, "Door-1")

    def test_backend_choice_follows_available_tools(self) -> None:
        missing = ToolInfo(ffmpeg="ffmpeg", ffprobe="ffprobe", mediamtx=None)
        present = ToolInfo(ffmpeg="ffmpeg", ffprobe="ffprobe", mediamtx="mediamtx")
        self.assertEqual(resolve_backend(AppSettings(backend="auto"), missing), "ffmpeg")
        self.assertEqual(resolve_backend(AppSettings(backend="auto"), present), "mediamtx")
        self.assertEqual(resolve_backend(AppSettings(backend="ffmpeg"), present), "ffmpeg")

    def test_duplicate_names_are_rejected_before_launch(self) -> None:
        streams = [
            StreamEntry("a", "a.mp4", "cam", 8554),
            StreamEntry("b", "b.mp4", "cam", 8555),
        ]
        tools = ToolInfo(ffmpeg="ffmpeg", ffprobe="ffprobe", mediamtx=None)
        with self.assertRaises(RuntimeError):
            prepare_start(streams, AppSettings(backend="ffmpeg"), tools)


class CommandTests(unittest.TestCase):
    def test_publish_command_loops_before_input_and_targets_localhost(self) -> None:
        settings = AppSettings(input_file=r"D:\media\demo.mp4", loop=True, transport="tcp")
        cmd = build_ffmpeg_command("ffmpeg", settings, listen=False, has_video=True, has_audio=True)
        self.assertLess(cmd.index("-stream_loop"), cmd.index("-i"))
        self.assertEqual(cmd[cmd.index("-stream_loop") + 1], "-1")
        self.assertEqual(cmd[cmd.index("-i") + 1], r"D:\media\demo.mp4")
        self.assertEqual(cmd[-1], "rtsp://127.0.0.1:8554/live")
        self.assertNotIn("-rtsp_flags", cmd)

    def test_listen_command_binds_requested_host_and_drops_missing_audio(self) -> None:
        settings = AppSettings(rtsp_host="0.0.0.0", audio_mode="aac", video_mode="h264", loop=False)
        cmd = build_ffmpeg_command("ffmpeg", settings, listen=True, has_video=True, has_audio=False)
        self.assertEqual(cmd[cmd.index("-rtsp_flags") + 1], "listen")
        self.assertEqual(cmd[-1], "rtsp://0.0.0.0:8554/live")
        self.assertIn("-an", cmd)
        self.assertIn("libx264", cmd)

    def test_mediamtx_accepts_any_path(self) -> None:
        text = render_mediamtx(AppSettings(stream_name="cam01", transport="tcp", hls_enabled=True))
        self.assertIn("all_others:", text)
        self.assertIn("source: publisher", text)
        self.assertIn("action: read", text)
        self.assertNotIn("cam01:", text)
        self.assertIn("rtspTransports: [tcp]", text)

    def test_each_file_has_its_own_address(self) -> None:
        door = stream_url("127.0.0.1", public_port(8554, 8554, "mediamtx"), "door")
        hall = stream_url("127.0.0.1", public_port(8554, 8555, "mediamtx"), "hall")
        self.assertEqual(door, "rtsp://127.0.0.1:8554/door")
        self.assertEqual(hall, "rtsp://127.0.0.1:8554/hall")
        separate = stream_url("127.0.0.1", public_port(8554, 8555, "ffmpeg"), "hall")
        self.assertEqual(separate, "rtsp://127.0.0.1:8555/hall")

    def test_urls_keep_explicit_host(self) -> None:
        settings = AppSettings(rtsp_host="127.0.0.1", rtsp_port=8554, stream_name="live")
        urls = describe_urls(settings, "ffmpeg")
        self.assertEqual(urls["rtsp"], "rtsp://127.0.0.1:8554/live")
        self.assertIsNone(urls["hls"])


class BrowseTests(unittest.TestCase):
    def test_lists_media_files_and_skips_other_files(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            (root / "clip.mp4").write_bytes(b"not-a-real-video")
            (root / "notes.txt").write_text("x", encoding="utf-8")
            (root / "sub").mkdir()
            listed = list_directory(str(root))
            self.assertEqual([item["name"] for item in listed["files"]], ["clip.mp4"])
            self.assertEqual([item["name"] for item in listed["dirs"]], ["sub"])


class TableTests(unittest.TestCase):
    def test_each_added_file_becomes_one_row(self) -> None:
        import tkinter as tk

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        root.withdraw()
        from rtsp_sim.gui import SimulatorApp

        app = SimulatorApp(root, config=ProjectConfig(rtsp_host="127.0.0.1"), config_path=None)
        with patch("rtsp_sim.gui.find_tools", return_value=ToolInfo(None, None, None)):
            app.add_paths([r"D:\clips\door.mp4", r"D:\clips\hall.mp4"])
            urls = [app.tree.set(item, "url") for item in app.tree.get_children()]
            names = [app.tree.set(item, "name") for item in app.tree.get_children()]
        self.assertEqual(names, ["door", "hall"])
        self.assertEqual(urls, ["rtsp://127.0.0.1:8554/door", "rtsp://127.0.0.1:8555/hall"])
        app.close()

    def test_setting_controls_sit_under_their_labels(self) -> None:
        import tkinter as tk

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        root.withdraw()
        root.geometry("1180x740+0+0")
        try:
            root.attributes("-alpha", 0.0)
        except tk.TclError:
            pass
        root.deiconify()
        from rtsp_sim.gui import SimulatorApp

        app = SimulatorApp(root, config=ProjectConfig(rtsp_host="127.0.0.1"), config_path=None)
        root.update_idletasks()
        root.update()
        labels, controls = [], []
        for child in app.settings.winfo_children():
            info = child.grid_info()
            row = int(info["row"])
            column = int(info["column"])
            box = (
                column,
                child.winfo_rootx(),
                child.winfo_rooty(),
                child.winfo_width(),
                child.winfo_height(),
            )
            (labels if row == 0 else controls).append(box)
        labels.sort()
        controls.sort()
        self.assertEqual(len(labels), 7)
        self.assertEqual(len(controls), 8)
        label_bottom = labels[0][2] + labels[0][4]
        control_top = controls[0][2]
        self.assertGreater(control_top, label_bottom - 1)
        previous_right = -1
        for column, x, y, width, height in controls:
            self.assertGreater(width, 20)
            self.assertGreater(height, 10)
            self.assertGreaterEqual(x, previous_right)
            self.assertLess(abs(y - control_top), 8)
            previous_right = x + width
        app.close()


if __name__ == "__main__":
    unittest.main()
