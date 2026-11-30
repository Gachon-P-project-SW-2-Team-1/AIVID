"""FFmpeg 기반 영상 편집: 편집 계획대로 컷·이어붙이기·자막 번인을 수행한다.

사용법은 TEAM_README.md 참고.
"""
from .audio import AudioOutcome, extract_audio
from .env import Environment, check_environment
from .errors import ERROR_KINDS, VideoEditorError
from .probe import MediaInfo, probe
from .render import Progress, RenderOptions, RenderOutcome, render
from .timeline import Chunk, Timeline, build_timeline

__all__ = [
    "AudioOutcome",
    "Chunk",
    "ERROR_KINDS",
    "Environment",
    "MediaInfo",
    "Progress",
    "RenderOptions",
    "RenderOutcome",
    "Timeline",
    "VideoEditorError",
    "build_timeline",
    "check_environment",
    "extract_audio",
    "probe",
    "render",
]
