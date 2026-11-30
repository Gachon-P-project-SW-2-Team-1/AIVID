"""STT용 오디오 추출.

영상 파일을 STT에 직접 넣으면 오디오가 영상보다 늦게 시작하는 파일에서 그 지연이 사라져
모든 시간이 어긋난다. 이 함수는 파일 시작을 0초로 맞춰서 뽑는다(앞의 빈 부분은 무음).
컷 편집이 쓰는 시간 기준과 같다.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .env import require_environment
from .errors import DISK, FFMPEG, INPUT, VideoEditorError
from .ffmpeg import run_ffmpeg
from .probe import probe


@dataclass
class AudioOutcome:
    """extract_audio()의 결과."""

    ok: bool
    output_path: str = ""
    duration: float = 0.0     # 뽑은 오디오 길이(초)
    sample_rate: int = 0
    user_message: str = ""
    error_kind: str = ""      # env / input / ffmpeg / disk


def extract_audio(video: str | os.PathLike, output: str | os.PathLike, *,
                  sample_rate: int = 16000) -> AudioOutcome:
    """영상에서 모노 WAV를 뽑는다. 예외를 던지지 않고 AudioOutcome을 돌려준다."""
    part = ""
    try:
        if not isinstance(sample_rate, int) or isinstance(sample_rate, bool) or sample_rate <= 0:
            raise VideoEditorError(INPUT, "sample_rate는 0보다 큰 정수여야 합니다.")
        env = require_environment()
        info = probe(video)
        if not info.has_audio:
            raise VideoEditorError(INPUT, f"오디오가 없는 영상입니다: {Path(info.path).name}")
        out = Path(output).expanduser().resolve()
        if out == Path(info.path).resolve():
            raise VideoEditorError(INPUT, "결과 파일이 원본 영상과 같은 파일입니다.")
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise VideoEditorError(DISK, f"폴더에 쓸 수 없습니다: {out.parent} ({e.strerror})") from None
        part = str(out) + ".part"
        result = run_ffmpeg(env.ffmpeg, [
            "-i", info.path, "-map", "0:a:0", "-vn", "-sn", "-dn",
            "-af", f"aresample={int(sample_rate)}:async=1:first_pts=0",
            "-ac", "1", "-c:a", "pcm_s16le", "-f", "wav", part,
        ])
        if not result.ok:
            kind = DISK if "No space left on device" in result.stderr else FFMPEG
            last = next((line.strip() for line in reversed(result.stderr.splitlines()) if line.strip()), "")
            raise VideoEditorError(kind, "오디오를 추출하지 못했습니다." + (f" ({last[:200]})" if last else ""))
        size = os.path.getsize(part)
        os.replace(part, out)
        part = ""
        return AudioOutcome(True, str(out), max(0.0, (size - 44) / (2 * int(sample_rate))), int(sample_rate))
    except VideoEditorError as e:
        return AudioOutcome(False, user_message=e.user_message, error_kind=e.kind)
    except Exception as e:
        return AudioOutcome(False, user_message=f"오디오 추출 중 오류가 발생했습니다: {e}", error_kind=FFMPEG)
    finally:
        if part:
            try:
                os.remove(part)
            except OSError:
                pass
