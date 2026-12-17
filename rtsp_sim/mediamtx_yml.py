"""生成一份只服务于本次发布的 MediaMTX 配置。"""

from __future__ import annotations

from rtsp_sim.config import AppSettings


def render_mediamtx(settings: AppSettings) -> str:
    transports = "[tcp]" if settings.transport == "tcp" else "[udp, tcp]"
    lines = [
        "# 由 RTSP Streaming Simulator 在启动时生成，下次启动会覆盖此文件。",
        "logLevel: info",
        "logDestinations: [stdout]",
        "authMethod: internal",
        "authInternalUsers:",
        "  - user: any",
        "    pass:",
        "    ips: []",
        "    permissions:",
        "      - action: publish",
        "        path:",
        "      - action: read",
        "        path:",
        "      - action: playback",
        "        path:",
        "  - user: any",
        "    pass:",
        '    ips: ["127.0.0.1", "::1"]',
        "    permissions:",
        "      - action: api",
        "      - action: metrics",
        "      - action: pprof",
        "api: true",
        f'apiAddress: "127.0.0.1:{settings.api_port}"',
        "rtsp: true",
        f"rtspTransports: {transports}",
        'rtspEncryption: "no"',
        f'rtspAddress: ":{settings.rtsp_port}"',
    ]
    if settings.transport == "udp":
        lines.append(f'rtpAddress: ":{settings.rtp_port}"')
        lines.append(f'rtcpAddress: ":{settings.rtcp_port}"')
    lines.extend(
        [
            "rtmp: false",
            "webrtc: false",
            "srt: false",
            f"hls: {'true' if settings.hls_enabled else 'false'}",
            f'hlsAddress: ":{settings.hls_port}"',
            'hlsAllowOrigins: ["*"]',
            "hlsAlwaysRemux: true",
            "hlsVariant: mpegts",
            "hlsSegmentDuration: 1s",
            "hlsSegmentCount: 5",
            "paths:",
            "  all_others:",
            "    source: publisher",
            "",
        ]
    )
    return "\n".join(lines)
