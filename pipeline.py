"""STT -> LLM 편집 계획 -> 렌더링을 엮는 통합 모듈. UI는 이 파일의 함수만 부른다.

  transcribe_videos(): 영상에서 대본을 만든다 (느리므로 영상당 한 번만 호출하고 결과를 재사용)
  edit():              대본 + 편집 요청 -> 계획 -> 자막 생성 -> 렌더링
"""
import tempfile
from dataclasses import dataclass
from typing import Optional

from llm_planner import PlanOutcome, generate_plan, merge_transcripts
from stt import transcribe_segments  # 실패하면 TranscriptionError
from subtitle_builder import build_ass_files
from video_editor import RenderOutcome, VideoEditorError, probe, render


@dataclass
class EditResult:
    ok: bool
    stage: str = ""            # "probe" / "plan" / "render"
    user_message: str = ""     # 실패 시 사용자에게 그대로 보여 줄 문구
    plan_outcome: Optional[PlanOutcome] = None
    render_outcome: Optional[RenderOutcome] = None


def transcribe_videos(videos, model, language="ko"):
    """videos: {이름: 경로}. 영상이 하나면 대본 리스트, 여러 개면 video 필드가 붙은 합친 대본."""
    per_video = {name: transcribe_segments(path, model, language) for name, path in videos.items()}
    if len(per_video) == 1:
        return next(iter(per_video.values()))
    return merge_transcripts(per_video)


def edit(videos, segments, request, cfg, out_path, *, options=None, on_progress=None):
    """videos: {이름: 경로}, segments: transcribe_videos()의 결과, cfg: LLMConfig."""
    try:
        infos = {name: probe(path) for name, path in videos.items()}
    except VideoEditorError as e:
        return EditResult(False, "probe", e.user_message)

    multi = len(videos) > 1
    duration = {n: i.duration for n, i in infos.items()} if multi else next(iter(infos.values())).duration

    try:
        plan_out = generate_plan(cfg, request, segments, duration)
    except ValueError as e:  # 빈 요청, 잘못된 대본 형식
        return EditResult(False, "plan", str(e))
    if not plan_out.ok:
        return EditResult(False, "plan", plan_out.user_message, plan_out)

    sizes = {n: (i.width, i.height) for n, i in infos.items()}
    sources = videos if multi else next(iter(videos.values()))
    # render()가 ASS를 작업 폴더로 복사해 가므로, 렌더링이 끝나면 임시 폴더를 지워도 된다
    with tempfile.TemporaryDirectory(prefix="aivid-ass-") as tmp:
        ass = build_ass_files(plan_out.plan, segments, sizes, tmp)
        subtitles = (ass if multi else next(iter(ass.values()))) if ass else None
        out = render(
            plan_out.plan, sources, transcript=segments, subtitles=subtitles,
            output=out_path, options=options, on_progress=on_progress,
        )

    if not out.ok:
        return EditResult(False, "render", out.user_message, plan_out, out)
    return EditResult(True, "render", "", plan_out, out)
