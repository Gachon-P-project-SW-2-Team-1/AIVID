"""테스트 영상을 FFmpeg로 즉석에서 만들고, 결과를 기계적으로 검사하는 도구.

영상: 프레임 번호를 흰/검 막대 12개(2진수)로 그린다. 막대 밝기만 읽으면 어느 원본 프레임인지
      정확히 알 수 있다. 막대는 화면 위쪽 절반에만 있고 아래쪽 절반은 검은색이다(자막 검사용).
소리: 0.5초마다 0.1초 길이의 비프음. 비프가 시작하는 위치로 영상과 소리의 싱크를 잰다.
"""
from __future__ import annotations

import atexit
import shutil
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

from video_editor import check_environment

BITS = 12
WIDTH, HEIGHT = 384, 216
BEEP_PERIOD, BEEP_LENGTH = 0.5, 0.1
RATE = 48000

ENV = check_environment()
_dir: str | None = None
_cache: dict[tuple, str] = {}


def workdir() -> Path:
    """테스트가 끝나면 지워지는 임시 폴더."""
    global _dir
    if _dir is None:
        _dir = tempfile.mkdtemp(prefix="aivid_tests_")
        atexit.register(shutil.rmtree, _dir, ignore_errors=True)
    return Path(_dir)


def run(args: list[str], **kw) -> subprocess.CompletedProcess:
    r = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, **kw)
    if r.returncode != 0:
        raise RuntimeError(f"명령 실패: {' '.join(args)}\n{r.stderr.decode('utf-8', 'replace')[-2000:]}")
    return r


def _video_filter(fps: str, seconds: float, size: tuple[int, int]) -> str:
    w, h = size
    bar = w // BITS
    boxes = ",".join(
        f"drawbox=x={i * bar}:y=0:w={bar}:h={h // 2}:color=white:t=fill:"
        f"enable='eq(mod(floor(n/{2 ** i})\\,2)\\,1)'"
        for i in range(BITS)
    )
    return f"color=c=black:s={w}x{h}:r={fps}:d={seconds},{boxes},format=yuv420p"


def _audio_filter(seconds: float) -> str:
    return (f"aevalsrc='0.5*sin(2*PI*880*t)*lt(mod(t\\,{BEEP_PERIOD})\\,{BEEP_LENGTH})'"
            f":s={RATE}:d={seconds}")


def make_video(name: str = "base.mp4", *, fps: str = "30", seconds: float = 12.0,
               size: tuple[int, int] = (WIDTH, HEIGHT), audio: bool = True,
               audio_offset: float = 0.0, audio_extra: float = 0.0,
               container_args: tuple[str, ...] = ()) -> str:
    """테스트 영상을 만든다. 같은 조건이면 한 번만 만든다."""
    key = (name, fps, seconds, size, audio, audio_offset, audio_extra, container_args)
    if key in _cache:
        return _cache[key]
    out = str(workdir() / name)
    cmd = [ENV.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", _video_filter(fps, seconds, size)]
    if audio:
        if audio_offset:
            cmd += ["-itsoffset", str(audio_offset)]
        cmd += ["-f", "lavfi", "-i", _audio_filter(seconds + audio_extra)]
    if container_args:
        cmd += list(container_args)
    else:
        cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "18"]
        if audio:
            cmd += ["-c:a", "aac", "-b:a", "128k"]
    cmd.append(out)
    run(cmd)
    _cache[key] = out
    return out


def derive(source: str, name: str, args: list[str], input_args: list[str] | None = None) -> str:
    """기존 테스트 영상을 가공해 새 파일을 만든다."""
    key = ("derive", source, name, tuple(args), tuple(input_args or ()))
    if key in _cache:
        return _cache[key]
    out = str(workdir() / name)
    run([ENV.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *(input_args or []), "-i", source, *args, out])
    _cache[key] = out
    return out


# ---------------------------------------------------------------------------------------
# 검사 도구
# ---------------------------------------------------------------------------------------

def frame_numbers(path: str) -> list[int]:
    """영상의 각 프레임이 원본의 몇 번째 프레임인지 읽는다."""
    raw = run([
        ENV.ffmpeg, "-hide_banner", "-loglevel", "error", "-i", path, "-map", "0:v:0",
        "-vf", f"crop=iw:ih/4:0:ih/8,scale={BITS}:1:flags=area,format=gray",
        "-f", "rawvideo", "-",
    ]).stdout
    return [
        sum((1 << i) for i in range(BITS) if raw[k + i] > 127)
        for k in range(0, len(raw) - BITS + 1, BITS)
    ]


def audio_samples(path: str) -> list[int]:
    """오디오를 48kHz 모노 16bit로 디코딩한 샘플."""
    raw = run([
        ENV.ffmpeg, "-hide_banner", "-loglevel", "error", "-i", path, "-map", "0:a:0",
        "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-",
    ]).stdout
    return list(memoryview(raw[: len(raw) // 2 * 2]).cast("h"))


def beep_onsets(samples: list[int], threshold: int = 2500, quiet: float = 0.05) -> list[float]:
    """비프음이 시작하는 시각(초) 목록. 직전 quiet초 동안 조용했던 지점만 센다."""
    onsets = []
    last_loud = -10 ** 9
    need = int(quiet * RATE)
    for i, v in enumerate(samples):
        if v > threshold or v < -threshold:
            if i - last_loud > need:
                onsets.append(i / RATE)
            last_loud = i
    return onsets


def expected_onsets(chunks, audio_offset: float = 0.0, margin: float = 0.03) -> list[float]:
    """타임라인대로라면 결과 영상에서 비프가 시작해야 하는 시각.

    구간 경계에 걸친 비프는 페이드와 잘림 때문에 판정이 애매해서 뺀다.
    """
    out = []
    for c in chunks:
        k = 0
        while True:
            t = audio_offset + k * BEEP_PERIOD
            if t >= c.end:
                break
            if t >= c.start + margin and t + BEEP_LENGTH <= c.end - margin:
                out.append(c.out_start + (t - c.start))
            k += 1
    return out


def stream_info(path: str) -> dict:
    import json
    out = run([ENV.ffprobe, "-v", "error", "-count_frames", "-show_streams", "-show_format",
               "-of", "json", path]).stdout
    data = json.loads(out)
    info = {"format": data["format"]}
    for s in data["streams"]:
        info.setdefault(s["codec_type"], s)
    return info


def decodes_cleanly(path: str) -> bool:
    r = subprocess.run([ENV.ffmpeg, "-hide_banner", "-v", "error", "-xerror", "-i", path, "-f", "null", "-"],
                       capture_output=True, stdin=subprocess.DEVNULL)
    return r.returncode == 0 and not r.stderr.strip()


def moov_before_mdat(path: str) -> bool:
    """faststart 여부: moov 상자가 mdat보다 앞에 있는가."""
    data = Path(path).read_bytes()
    return 0 <= data.find(b"moov") < data.find(b"mdat")


def text_pixels(path: str) -> list[tuple[int, int]]:
    """프레임마다 화면 아래쪽 절반의 (노란 픽셀 수, 흰 픽셀 수). 자막 번인 검사용."""
    info = stream_info(path)["video"]
    w, h = int(info["width"]), int(info["height"]) // 2
    raw = run([
        ENV.ffmpeg, "-hide_banner", "-loglevel", "error", "-i", path, "-map", "0:v:0",
        "-vf", f"crop={w}:{h}:0:ih-{h},format=rgb24", "-f", "rawvideo", "-",
    ]).stdout
    size = w * h * 3
    counts = []
    for k in range(0, len(raw) - size + 1, size):
        frame = raw[k:k + size]
        if max(frame) < 150:  # 글자가 없는 프레임은 빨리 넘긴다
            counts.append((0, 0))
            continue
        yellow = white = 0
        for r, g, b in zip(frame[0::3], frame[1::3], frame[2::3]):
            if r > 150 and g > 150:
                if b < 110:
                    yellow += 1
                elif b > 150:
                    white += 1
        counts.append((yellow, white))
    return counts


ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font},{size},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,0,2,10,10,12,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

HIGHLIGHT = "{\\c&H00E6FF&\\b1}전원 버튼{\\r}"  # ASS 색상은 BGR 순서: #FFE600 → &H00E6FF&


def make_ass(name: str, lines: list[tuple[float, float, str]], *, size: tuple[int, int] = (WIDTH, HEIGHT),
             font: str = "Apple SD Gothic Neo", font_size: int = 30) -> str:
    """원본 시간 기준 ASS 파일을 만든다. lines: (시작 초, 끝 초, 문구)"""
    def ts(t: float) -> str:
        cs = round(t * 100)
        return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"

    body = ASS_HEADER.format(w=size[0], h=size[1], font=font, size=font_size)
    for start, end, text in lines:
        body += f"Dialogue: 0,{ts(start)},{ts(end)},Default,,0,0,0,,{text}\n"
    path = workdir() / name
    path.write_text(body, encoding="utf-8")
    return str(path)
