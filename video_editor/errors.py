"""오류 종류와 사용자 안내 문구.

render()와 extract_audio()는 예외를 던지지 않고 결과 객체로 돌려준다.
모듈 내부에서는 VideoEditorError를 던지고, 진입점에서 결과 객체로 바꾼다.
"""
from __future__ import annotations

# 실패 원인 종류. RenderOutcome.error_kind에 그대로 들어간다.
ENV = "env"            # FFmpeg 없음, 필요한 기능 없음
INPUT = "input"        # 영상 파일을 읽을 수 없음
PLAN = "plan"          # 편집 계획이 영상과 맞지 않음
SUBTITLE = "subtitle"  # 자막 파일을 읽을 수 없음
FFMPEG = "ffmpeg"      # 인코딩 실패, 시간 초과
DISK = "disk"          # 디스크 공간 부족, 쓰기 권한 없음

ERROR_KINDS = (ENV, INPUT, PLAN, SUBTITLE, FFMPEG, DISK)

INSTALL_HINT = (
    "FFmpeg를 설치한 뒤 다시 시도하세요.\n"
    "  macOS: brew install ffmpeg-full  (자막 번인에는 ffmpeg-full이 필요합니다)\n"
    "  다른 위치의 FFmpeg를 쓰려면 환경변수 AIVID_FFMPEG에 실행 파일 경로를 지정하세요."
)

SUBTITLE_FILTER_HINT = (
    "지금 사용 중인 FFmpeg에는 자막을 영상에 넣는 기능(libass)이 없습니다.\n"
    "  macOS: brew install ffmpeg-full\n"
    "  설치 후에도 같은 안내가 나오면 환경변수 AIVID_FFMPEG에 "
    "ffmpeg-full의 실행 파일 경로를 지정하세요."
)


class VideoEditorError(Exception):
    """video_editor 내부 오류. kind는 위 종류 중 하나, user_message는 사용자에게 보여 줄 문구."""

    def __init__(self, kind: str, user_message: str, detail: str = "") -> None:
        super().__init__(user_message)
        self.kind = kind
        self.user_message = user_message
        self.detail = detail  # 로그용 원문 (FFmpeg stderr 등)
