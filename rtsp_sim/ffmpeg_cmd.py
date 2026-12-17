"""组装 ffmpeg 推流命令。命令以参数列表返回，调用处不经过 shell。"""

from __future__ import annotations

from rtsp_sim.config import AppSettings


def build_ffmpeg_command(
    ffmpeg: str,
    settings: AppSettings,
    *,
    listen: bool,
    has_video: bool = True,
    has_audio: bool = True,
) -> list[str]:
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "info",
        "-fflags",
        "+genpts",
        "-re",
    ]
    if settings.loop:
        cmd.extend(["-stream_loop", "-1"])
    cmd.extend(["-i", settings.input_file])

    if has_video:
        if settings.video_mode == "h264":
            cmd.extend(
                [
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-tune",
                    "zerolatency",
                    "-profile:v",
                    "baseline",
                    "-pix_fmt",
                    "yuv420p",
                    "-g",
                    "30",
                    "-keyint_min",
                    "30",
                    "-bf",
                    "0",
                ]
            )
        else:
            cmd.extend(["-c:v", "copy"])
    else:
        cmd.append("-vn")

    send_audio = has_audio and settings.audio_mode != "none"
    if not send_audio:
        cmd.append("-an")
    elif settings.audio_mode == "aac":
        cmd.extend(["-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2"])
    else:
        cmd.extend(["-c:a", "copy"])

    cmd.extend(["-f", "rtsp", "-rtsp_transport", settings.transport])
    if listen:
        cmd.extend(["-rtsp_flags", "listen"])
        url = f"rtsp://{settings.rtsp_host}:{settings.rtsp_port}/{settings.stream_name}"
    else:
        url = f"rtsp://127.0.0.1:{settings.rtsp_port}/{settings.stream_name}"
    cmd.append(url)
    return cmd
