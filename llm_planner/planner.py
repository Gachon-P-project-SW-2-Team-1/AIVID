"""편집 계획 생성: 요청과 대본을 LLM에 보내 검증된 편집 계획을 받음 (UI 호출용 진입점)

generate_plan(cfg, request, transcript, duration) -> PlanOutcome
  - 성공(ok=True): plan(정규화된 계획), summary, notices 사용
  - 실패(ok=False): error_kind로 원인을 구분하고 user_message를 사용자에게 그대로 보여 주면 됨

동작:
  - history를 넘기면 이전 대화에 이어서 요청함(수정 요청). 성공하면 out.history를 다음 요청에 그대로 넘기면 됨
  - 검증에 실패하면 오류 목록을 LLM에 돌려주고 다시 요청함(최대 max_attempts번)
  - 호출 실패(타임아웃, 연결 실패 등)는 예외가 아니라 PlanOutcome으로 돌려줌
    (잘못된 인자는 ValueError)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional, Union


from .llm import (
    NETWORK,
    TIMEOUT,
    LLMConfig,
    LLMError,
    chat_complete,
)
from .prompts import (
    BASELINE_PROMPT,
    BASELINE_VERSION,
    V2_PROMPT,
    V2_VERSION,
    V3_PROMPT,
    V3_VERSION,
    V4_PROMPT,
    V4_VERSION,
    V5_PROMPT,
    V5_VERSION,
    build_followup_message,
    build_retry_message,
    build_user_message,
)

# 여기서 프롬프트 선택
PROMPT_VERSION = V5_VERSION
SYSTEM_PROMPT = V5_PROMPT

from .transcript import TranscriptIndex
from .validator import ValidationResult, validate_plan

INVALID_PLAN = "invalid_plan"
DEFAULT_MAX_ATTEMPTS = 3

@dataclass
class Attempt:
    raw: str  # LLM 응답 원문
    result: ValidationResult


@dataclass
class PlanOutcome:
    ok: bool
    plan: Optional[dict] = None                   # 정규화된 계획(성공 시)
    attempts: list[Attempt] = field(default_factory=list)
    first_response_valid: Optional[bool] = None   # 최초 응답의 검증 통과 여부. 응답을 못 받으면 None
    error_kind: Optional[str] = None              # 실패 원인 종류
    user_message: str = ""                        # 실패 시 사용자에게 보여 줄 안내
    summary: Optional[dict] = None                # 성공 시 요약
    notices: list[str] = field(default_factory=list)  # 성공 시 사용자 안내
    prompt_version: str = PROMPT_VERSION
    history: list[dict] = field(default_factory=list)  # 성공 시 다음 요청에 넘길 대화(시스템 프롬프트 제외)


def summarize_plan(plan: dict, transcript: Union[list[dict], TranscriptIndex], duration: Union[float, dict]) -> dict:
    """정규화된 계획의 결과 요약."""
    idx = transcript if isinstance(transcript, TranscriptIndex) else TranscriptIndex(transcript)
    firsts = [idx.position[k["from_seg"]] for k in plan["keep"]]
    kept_segments = sum(idx.position[k["to_seg"]] - idx.position[k["from_seg"]] + 1 for k in plan["keep"])

    return {
        "keep_ranges": len(plan["keep"]),
        "kept_segments": kept_segments,
        "total_segments": len(idx.segments),
        "kept_seconds": round(sum(k["end"] - k["start"] for k in plan["keep"]), 2),
        "original_seconds": round(float(sum(duration.values()) if isinstance(duration, dict) else duration), 2),
        "video_count": idx.video_count(),
        "covers_all": kept_segments == len(idx.segments),
        "reordered": any(a > b for a, b in zip(firsts, firsts[1:])),
    }


def generate_plan(
    cfg: LLMConfig,
    request: str,
    transcript: list[dict],
    duration: Union[float, dict],
    *,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    system_prompt: str = SYSTEM_PROMPT,
    prompt_version: str = PROMPT_VERSION,
    client: Any = None,
    history: Optional[list[dict]] = None,
) -> PlanOutcome:
    """검증을 통과한 계획만 ok=True로 리턴
      history: 이전 성공 결과의 out.history. 있으면 대본은 다시 보내지 않고 요청만 이어서 보냄(수정 요청)
        영상이나 대본이 바뀌면 넘기지 말 것
    """
    if max_attempts < 1:
        raise ValueError("max_attempts는 1 이상이어야 합니다.")
    if not isinstance(request, str) or not request.strip():
        raise ValueError("편집 요청(request)이 비어 있습니다.")
    prior = _check_history(history)
    idx = TranscriptIndex(transcript)
    message = build_followup_message(request) if prior else build_user_message(request, transcript, duration)
    turn = prior + [{"role": "user", "content": message}]
    messages = [{"role": "system", "content": system_prompt}, *turn]
    out = PlanOutcome(ok=False, prompt_version=prompt_version)

    for _ in range(max_attempts):
        try:
            raw = chat_complete(cfg, messages, client=client)
        except LLMError as e:
            out.error_kind, out.user_message = e.kind, _llm_error_message(e)
            return out

        result = validate_plan(raw, idx)
        out.attempts.append(Attempt(raw, result))

        if out.first_response_valid is None:
            out.first_response_valid = result.ok
        if result.ok and result.plan is not None:
            out.ok, out.plan = True, result.plan
            out.history = turn + [{"role": "assistant", "content": raw}]
            out.summary = summarize_plan(result.plan, idx, duration)
            out.notices = _notices(result, out.summary)
            return out

        messages.append({"role": "assistant", "content": raw})
        messages.append({"role": "user", "content": build_retry_message(result.errors)})

    out.error_kind = INVALID_PLAN
    out.user_message = (
        f"LLM이 {max_attempts}번 시도했지만 유효한 편집 계획을 만들지 못했습니다. "
        f"(마지막 오류: {out.attempts[-1].result.errors[0]})"
    )
    return out


def _check_history(history: Optional[list[dict]]) -> list[dict]:
    """history 형식을 검사하고 복사본을 돌려줌. None이나 빈 목록이면 빈 리스트"""
    if not history:
        return []
    ok = (
        isinstance(history, list)
        and len(history) % 2 == 0
        and all(isinstance(m, dict) and isinstance(m.get("content"), str) for m in history)
        and [m.get("role") for m in history] == ["user", "assistant"] * (len(history) // 2)
    )
    if not ok:
        raise ValueError("history는 user, assistant가 번갈아 나오는 대화 목록이어야 합니다. (out.history를 그대로 넘기세요)")
    return [dict(m) for m in history]


def _notices(result: ValidationResult, summary: dict) -> list[str]:
    notes = [
        f"{summary['keep_ranges']}개 구간 유지: 원본 {summary['original_seconds']:g}초 -> {summary['kept_seconds']:g}초"
        + (" (순서 변경 포함)" if summary["reordered"] else "")
    ]
    if summary["covers_all"] and not summary["reordered"]:
        notes.append("영상 전체가 유지되었습니다.")
    notes += [w.message for w in result.warnings]
    return notes


def _llm_error_message(e: LLMError) -> str:
    hint = {
        TIMEOUT: " 타임아웃: 잠시 후 다시 시도하거나 설정의 제한 시간을 늘려 보세요.",
        NETWORK: " 연결 실패: 인터넷 연결 또는 LLM 서버 실행 여부를 확인하세요.",
    }.get(e.kind, "")
    return f"편집을 실행하지 못했습니다. {e.message}{hint}"
