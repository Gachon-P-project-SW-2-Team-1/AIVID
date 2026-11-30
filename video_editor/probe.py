"""ffprobe로 영상 정보를 읽는다.

시간의 기준점은 파일(컨테이너)의 시작 시각이다. FFmpeg의 탐색(-ss)이 이 기준을 쓴다.
"""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from .env import require_environment
from .errors import INPUT, VideoEditorError

# 가변 프레임레이트 영상을 고정으로 바꿀 때 고르는 표준값
STANDARD_FPS = (
    Fraction(24000, 1001), Fraction(24), Fraction(25), Fraction(30000, 1001), Fraction(30),
    Fraction(48), Fraction(50), Fraction(60000, 1001), Fraction(60),
    Fraction(120000, 1001), Fraction(120),
)
MAX_FPS = Fraction(120)
_UNREADABLE = "영상을 읽을 수 없습니다. MP4/MOV/AVI 영상 파일인지 확인하세요"


@dataclass(frozen=True)
class MediaInfo:
    """영상 파일 정보. 시간은 초 단위이고 파일 시작이 0이다."""

    path: str
    duration: float            # 편집에 쓸 수 있는 길이 = 마지막 영상 프레임이 끝나는 시각
    container_duration: float  # 파일 전체 길이 (오디오가 더 길 수 있음)
    width: int                 # 화면에 보이는 크기 (회전·화소 비율 반영, 짝수로 보정)
    height: int
    fps: Fraction              # 출력에 쓸 고정 프레임레이트
    is_vfr: bool               # 가변 프레임레이트 여부
    rotation: int              # 회전 메타데이터 (0, 90, 180, 270)
    has_audio: bool
    video_start: float         # 영상 스트림이 시작하는 시각
    audio_start: float         # 오디오 스트림이 시작하는 시각 (없으면 0)
    video_codec: str
    audio_codec: str
    pix_fmt: str
    is_hdr: bool               # 10bit 이상이거나 HDR 전송 특성
    sar: Fraction              # 원본 화소 비율 (1이 아니면 가로를 늘려서 출력)
    bit_rate: int              # 전체 비트레이트(bps). 모르면 0
    size_bytes: int
    format_name: str = ""      # ffprobe가 알려 주는 컨테이너 형식 (예: "mov,mp4,m4a,3gp,3g2,mj2")

    @property
    def fps_float(self) -> float:
        return float(self.fps)

    @property
    def total_frames(self) -> int:
        """출력 프레임 격자에서 이 영상이 차지하는 프레임 수."""
        return max(1, int(Fraction(self.duration).limit_denominator(1_000_000) * self.fps + Fraction(1, 2)))


def _fraction(text: object) -> Fraction | None:
    try:
        f = Fraction(str(text))
    except (ValueError, ZeroDivisionError):
        return None
    return f if f > 0 else None


def _number(text: object, default: float = 0.0) -> float:
    try:
        return float(text)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _clock(text: object) -> float:
    """"HH:MM:SS.fffffffff" → 초. 읽을 수 없으면 0."""
    try:
        h, m, s = str(text).split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)
    except (TypeError, ValueError):
        return 0.0


def choose_fps(r_rate: Fraction | None, avg_rate: Fraction | None) -> tuple[Fraction, bool]:
    """출력 프레임레이트와 가변 여부를 정한다.

    r_frame_rate와 avg_frame_rate가 거의 같으면 고정으로 본다.
    다르면 가변으로 보고 평균에 가장 가까운 표준값을 고른다.
    """
    if r_rate and avg_rate and avg_rate > r_rate * Fraction(101, 100):
        avg_rate = None  # 평균이 기본 프레임레이트보다 클 수는 없다. 일부 AVI가 엉뚱한 값을 적는다
    base = avg_rate or r_rate
    if base is None:
        return Fraction(30), True
    is_vfr = bool(r_rate and avg_rate and abs(r_rate - avg_rate) / avg_rate > Fraction(5, 1000))
    target = base if is_vfr else (r_rate or base)
    nearest = min(STANDARD_FPS, key=lambda s: abs(s - target))
    if abs(nearest - target) / target <= (Fraction(2, 100) if is_vfr else Fraction(1, 1000)):
        fps = nearest
    else:
        fps = target.limit_denominator(1001)
    return min(fps, MAX_FPS), is_vfr


def _rotation(stream: dict) -> int:
    for side in stream.get("side_data_list") or []:
        if "rotation" in side:
            return int(round(-_number(side["rotation"]))) % 360
    return int(round(_number((stream.get("tags") or {}).get("rotate")))) % 360


def _even(n: float) -> int:
    v = int(round(n))
    return max(2, v - (v % 2))


def probe(path: str | os.PathLike) -> MediaInfo:
    """영상 정보를 읽는다. 읽을 수 없으면 VideoEditorError(input)를 던진다."""
    env = require_environment()
    p = Path(path)
    if not p.is_file():
        raise VideoEditorError(INPUT, f"영상 파일을 찾을 수 없습니다: {p}")
    if p.stat().st_size == 0:
        raise VideoEditorError(INPUT, f"영상 파일이 비어 있습니다: {p.name}")

    cmd = [env.ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(p)]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise VideoEditorError(INPUT, f"{_UNREADABLE}: {p.name} (분석 시간 초과)") from None
    except OSError as e:
        raise VideoEditorError(INPUT, f"{_UNREADABLE}: {p.name}", str(e)) from None
    detail = r.stderr.decode("utf-8", "replace")
    try:
        data = json.loads(r.stdout.decode("utf-8", "replace") or "{}")
    except ValueError:
        data = {}
    if r.returncode != 0 or not data.get("streams"):
        raise VideoEditorError(INPUT, f"{_UNREADABLE}: {p.name}", detail)

    fmt = data.get("format") or {}
    streams = data["streams"]
    # 표지 이미지(attached_pic)는 영상으로 치지 않는다. FFmpeg의 0:v:0 선택과 맞추기 위해
    # 표지 이미지가 첫 영상 스트림이면 지원하지 않는 파일로 본다.
    videos = [s for s in streams if s.get("codec_type") == "video"]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    if not videos or (videos[0].get("disposition") or {}).get("attached_pic"):
        raise VideoEditorError(INPUT, f"영상 스트림이 없는 파일입니다: {p.name}", detail)
    v = videos[0]
    a = audios[0] if audios else None

    width, height = int(_number(v.get("width"))), int(_number(v.get("height")))
    if width <= 0 or height <= 0:
        raise VideoEditorError(INPUT, f"{_UNREADABLE}: {p.name} (해상도를 알 수 없음)", detail)

    origin = _number(fmt.get("start_time"))
    container_duration = _number(fmt.get("duration"))
    video_start = max(0.0, _number(v.get("start_time"), origin) - origin)
    stream_duration = _number(v.get("duration"))
    if stream_duration <= 0:  # MKV는 스트림 길이를 태그에 적는다
        stream_duration = _clock((v.get("tags") or {}).get("DURATION"))
    if stream_duration > 0:
        duration = video_start + stream_duration
        if container_duration > 0:
            duration = min(duration, container_duration)
    else:
        duration = container_duration  # MKV, AVI 일부는 스트림 길이를 적지 않는다
    if duration <= 0:
        raise VideoEditorError(INPUT, f"길이가 0인 영상입니다: {p.name}", detail)

    fps, is_vfr = choose_fps(_fraction(v.get("r_frame_rate")), _fraction(v.get("avg_frame_rate")))

    sar = _fraction(str(v.get("sample_aspect_ratio", "1:1")).replace(":", "/")) or Fraction(1)
    rotation = _rotation(v)
    shown_w, shown_h = float(width * sar), float(height)
    if rotation in (90, 270):
        shown_w, shown_h = shown_h, shown_w

    pix_fmt = str(v.get("pix_fmt") or "")
    bits = _number(v.get("bits_per_raw_sample"))
    is_hdr = (
        bits > 8 or "p10" in pix_fmt or "p12" in pix_fmt
        or v.get("color_transfer") in ("smpte2084", "arib-std-b67")
    )

    return MediaInfo(
        path=str(p), duration=duration, container_duration=container_duration or duration,
        width=_even(shown_w), height=_even(shown_h), fps=fps, is_vfr=is_vfr, rotation=rotation,
        has_audio=a is not None, video_start=video_start,
        audio_start=max(0.0, _number(a.get("start_time"), origin) - origin) if a else 0.0,
        video_codec=str(v.get("codec_name") or ""), audio_codec=str(a.get("codec_name") or "") if a else "",
        pix_fmt=pix_fmt, is_hdr=bool(is_hdr), sar=sar,
        bit_rate=int(_number(fmt.get("bit_rate"))), size_bytes=p.stat().st_size,
        format_name=str(fmt.get("format_name") or ""),
    )
