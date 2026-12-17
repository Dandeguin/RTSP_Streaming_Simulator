"""用 OpenCV 拉取模拟器发布的 RTSP，并在窗口里显示。

这是外部调用示例，不负责推流。先在控制台里开始推流，再运行：

    python examples/opencv_client.py --url rtsp://127.0.0.1:8554/live
"""

from __future__ import annotations

import argparse
import os
import sys


def main() -> None:
    parser = argparse.ArgumentParser(description="从 RTSP 模拟器拉流并显示画面")
    parser.add_argument("--url", default="rtsp://127.0.0.1:8554/live", help="模拟器给出的 RTSP 地址")
    parser.add_argument("--transport", choices=["tcp", "udp"], default="tcp")
    args = parser.parse_args()

    os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = f"rtsp_transport;{args.transport}"
    try:
        import cv2
    except ImportError:
        raise SystemExit("缺少 opencv-python。可执行：python -m pip install opencv-python")

    capture = cv2.VideoCapture(args.url, cv2.CAP_FFMPEG)
    if not capture.isOpened():
        raise SystemExit("无法打开 RTSP。请确认模拟器正在推流；网络较差时优先使用 TCP。")

    print(f"已连接 {args.url}")
    print("按 q 关闭窗口。")
    shown = False
    while True:
        ok, frame = capture.read()
        if not ok:
            print("读取中断。若发布端仍在运行，多半是传输方式不匹配。", file=sys.stderr)
            break
        if not shown:
            height, width = frame.shape[:2]
            print(f"画面 {width}×{height}")
            shown = True
        cv2.imshow("RTSP Streaming Simulator", frame)
        if cv2.waitKey(1) & 0xFF == ord("q"):
            break
    capture.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
