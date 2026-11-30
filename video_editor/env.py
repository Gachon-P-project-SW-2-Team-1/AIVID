"""FFmpeg/ffprobe 실행 파일을 찾고 필요한 기능이 있는지 점검한다.

찾는 순서: 환경변수 AIVID_FFMPEG → 앱에 동봉된 실행 파일 → ffmpeg-full 설치 경로 → PATH
Homebrew 기본 ffmpeg에는 자막 필터(libass)가 없어서, ffmpeg-full을 PATH보다 먼저 본다.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .errors import ENV, INSTALL_HINT, VideoEditorError

ENV_VAR = "AIVID_FFMPEG"
_EXE = ".exe" if sys.platform == "win32" else ""
_PACKAGE_DIR = Path(__file__).resolve().parent

# 앱에 동봉할 때 실행 파일을 두는 위치
_BUNDLED_DIRS = (_PACKAGE_DIR / "bin", _PACKAGE_DIR.parent / "bin")
# Homebrew ffmpeg-full은 PATH에 올라가지 않는다(keg-only)
_FULL_DIRS = (
    Path("/opt/homebrew/opt/ffmpeg-full/bin"),
    Path("/usr/local/opt/ffmpeg-full/bin"),
    Path("/home/linuxbrew/.linuxbrew/opt/ffmpeg-full/bin"),
)


@dataclass(frozen=True)
class Environment:
    """FFmpeg 점검 결과."""

    ok: bool                       # 컷 편집을 할 수 있는가 (ffmpeg, ffprobe, libx264)
    ffmpeg: str = ""               # 실행 파일 경로
    ffprobe: str = ""
    version: str = ""
    has_libx264: bool = False
    has_subtitles: bool = False    # 자막 번인 가능 여부 (subtitles 필터)
    source: str = ""               # 어디서 찾았는가: env / bundled / ffmpeg-full / path
    user_message: str = ""         # ok가 False일 때 사용자에게 보여 줄 안내
    problems: list[str] = field(default_factory=list)


def _candidates() -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    explicit = os.environ.get(ENV_VAR, "").strip()
    if explicit:
        p = Path(explicit).expanduser()
        if p.is_dir():
            p = p / f"ffmpeg{_EXE}"
        found.append(("env", p))
    for d in _BUNDLED_DIRS:
        found.append(("bundled", d / f"ffmpeg{_EXE}"))
    for d in _FULL_DIRS:
        found.append(("ffmpeg-full", d / f"ffmpeg{_EXE}"))
    on_path = shutil.which("ffmpeg")
    if on_path:
        found.append(("path", Path(on_path)))
    return found


def _run(args: list[str]) -> tuple[int, str]:
    try:
        r = subprocess.run(args, capture_output=True, timeout=20, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return -1, str(e)
    return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def _inspect(source: str, ffmpeg: Path) -> Environment | None:
    """실행 파일 하나를 점검한다. 실행조차 안 되면 None."""
    if not ffmpeg.is_file():
        return None
    code, out = _run([str(ffmpeg), "-hide_banner", "-version"])
    if code != 0 or "ffmpeg version" not in out:
        return None
    version = out.split("ffmpeg version", 1)[1].split()[0]

    probe = ffmpeg.with_name(f"ffprobe{_EXE}")
    if not probe.is_file():
        which = shutil.which("ffprobe")
        probe = Path(which) if which else probe
    probe_ok = probe.is_file() and _run([str(probe), "-hide_banner", "-version"])[0] == 0

    _, encoders = _run([str(ffmpeg), "-hide_banner", "-encoders"])
    _, filters = _run([str(ffmpeg), "-hide_banner", "-filters"])
    has_x264 = " libx264 " in encoders
    has_subs = any(line.split()[1:2] == ["subtitles"] for line in filters.splitlines() if line.strip())

    problems = []
    if not probe_ok:
        problems.append("ffprobe를 찾을 수 없습니다.")
    if not has_x264:
        problems.append("이 FFmpeg에는 H.264 인코더(libx264)가 없습니다.")
    ok = not problems
    return Environment(
        ok=ok, ffmpeg=str(ffmpeg), ffprobe=str(probe) if probe_ok else "", version=version,
        has_libx264=has_x264, has_subtitles=has_subs, source=source,
        user_message="" if ok else " ".join(problems) + "\n" + INSTALL_HINT, problems=problems,
    )


_cached: Environment | None = None


def check_environment(*, refresh: bool = False) -> Environment:
    """FFmpeg를 찾아 점검한다. 결과는 기억해 두고, refresh=True면 다시 찾는다.

    후보 중 실행되는 첫 번째를 쓴다. 단, 그 FFmpeg에 필수 기능이 없고
    뒤 순서 후보에 있으면 뒤 후보를 쓴다.
    """
    global _cached
    if _cached is not None and not refresh:
        return _cached

    first: Environment | None = None
    chosen: Environment | None = None
    seen: set[str] = set()
    for source, path in _candidates():
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        env = _inspect(source, path)
        if env is None:
            continue
        first = first or env
        if env.ok:
            chosen = env
            break
    result = chosen or first or Environment(
        ok=False, user_message="FFmpeg를 찾을 수 없습니다.\n" + INSTALL_HINT,
        problems=["FFmpeg를 찾을 수 없습니다."],
    )
    _cached = result
    return result


def require_environment() -> Environment:
    """점검을 통과한 환경을 돌려준다. 통과하지 못하면 VideoEditorError(env)."""
    env = check_environment()
    if not env.ok:
        raise VideoEditorError(ENV, env.user_message)
    return env
