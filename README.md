# RTSP Streaming Simulator

把本地媒体文件发布成可供外部程序拉取的 RTSP 流。窗口里是一张表：添加多少个文件都可以，每一行对应一路独立的推流。

适合在本机或局域网里联调 VLC、ffplay、OpenCV 以及其他需要 RTSP 地址的程序。它不模拟 ONVIF、云台或设备发现。

## 功能

- 桌面表格管理多路文件，每路有自己的流名称和 RTSP 地址
- 可按原样复制编码，或转码为 H.264 / AAC
- 按文件原速推流，并可循环播放
- 找到 MediaMTX 时，多路共用一个端口，多个客户端可以同时观看
- 没有 MediaMTX 时，每路单独监听一个端口
- 显示实时码率；使用 MediaMTX 时还显示当前观众数
- 关闭窗口后保存表格，下次打开会恢复

## 环境

- Windows 10 或更高版本
- Python 3.9 或更高版本，且包含 tkinter（官方安装包默认包含）
- [FFmpeg](https://github.com/GyanD/codexffmpeg/releases) essentials 构建，需要其中的 `ffmpeg.exe`、`ffprobe.exe`、`ffplay.exe`
- 可选：[MediaMTX](https://github.com/bluenviron/mediamtx/releases) 1.9 或更高版本的 Windows 64 位包

界面和测试只使用 Python 标准库。`examples/opencv_client.py` 额外需要 `opencv-python`。

## 安装

克隆仓库后，把可执行文件放到 `bin` 目录。这个目录里的 `.exe` 不会提交到 Git。

```text
bin\ffmpeg.exe
bin\ffprobe.exe
bin\ffplay.exe
bin\mediamtx.exe
```

也可以把它们加入系统 `PATH`。程序会优先使用 `bin` 目录中的文件。

FFmpeg 请下载文件名中带 `essentials_build` 的 Windows 压缩包，解压后从其中的 `bin` 目录取出上面三个程序。MediaMTX 请下载 `windows_amd64.zip`，取出其中的 `mediamtx.exe`。

检查是否已经找到：

```powershell
python run.py --check
```

## 使用

```powershell
python run.py
```

1. 点击「添加文件」，可以一次选择多个媒体文件。
2. 需要时修改某一行的流名称。没有 MediaMTX 时，也可以修改该行自己的端口。
3. 点击「全部开始」，或双击某一行单独开始、停止。
4. 复制该行的 RTSP 地址，交给外部程序。

正在推流时，顶部的共用参数会锁定，避免改掉已经发出去的地址。

### 地址

安装了 MediaMTX 时，每一行都使用起始端口，靠流名称区分：

```text
rtsp://192.168.1.20:8554/door
rtsp://192.168.1.20:8554/hall
```

没有 MediaMTX 时，第一路使用起始端口，后面每一路加 1。这种模式每路通常同时只接受一个客户端：

```text
rtsp://192.168.1.20:8554/door
rtsp://192.168.1.20:8555/hall
```

同一台电脑也可以把地址里的局域网 IP 换成 `127.0.0.1`。

### 外部播放

```powershell
ffplay -rtsp_transport tcp "rtsp://127.0.0.1:8554/door"
vlc "rtsp://127.0.0.1:8554/hall"
python -m pip install opencv-python
python examples/opencv_client.py --url "rtsp://127.0.0.1:8554/door"
```

窗口中的「预览」会调用 `ffplay`。OpenCV 示例会打开画面窗口，按 `q` 退出。

## 发布选项

| 选项 | 作用 |
| --- | --- |
| 原样复制 | 不重新编码，占用较低。文件已是 H.264/H.265 加 AAC 时优先使用 |
| 转码 H.264 / AAC | 兼容性更好，CPU 占用更高 |
| 循环播放 | 文件结束后从头继续 |
| TCP | 默认传输方式，给 OpenCV 使用时更稳 |
| UDP | 需要同时放行 RTP `8000` 和 RTCP `8001` |
| 自动 | 找到 MediaMTX 就使用它，否则每路单独监听 |

RTSP 默认监听 `0.0.0.0`，并且没有用户名和密码。请只在可信网络中使用。Windows 防火墙第一次被访问时，需要允许对应端口。

## 目录

| 路径 | 作用 |
| --- | --- |
| `run.py` | 启动桌面窗口 |
| `rtsp_sim/gui.py` | 表格界面 |
| `rtsp_sim/engine.py` | 管理多路推流进程 |
| `rtsp_sim/config.py` | 参数与表格数据 |
| `rtsp_sim/ffmpeg_cmd.py` | 组装 FFmpeg 命令 |
| `rtsp_sim/mediamtx_yml.py` | 生成 MediaMTX 配置 |
| `examples/opencv_client.py` | 外部拉流示例 |
| `config.json` | 运行后保存的表格，不纳入版本库 |
| `runtime/mediamtx.yml` | 每次启动 MediaMTX 时重新生成 |

旧版只保存一个文件路径的 `config.json`，打开时会自动变成表格中的一行。

## 测试

```powershell
python -m unittest tests.test_simulator
```
