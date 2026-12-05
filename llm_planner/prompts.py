"""LLM에게 보내는 프롬프트 전부(시스템 프롬프트, user 메시지, 재요청 메시지).

BASELINE_PROMPT는 평가 기준용 baseline(STT 대본 + 사용자 요청 + 스키마 설명만)를 따르는 "필요 최소"한의 프롬프트
개선 프롬은 generate_plan(system_prompt=..., prompt_version=...)으로 바꿔 끼워 baseline과 비교 가능
"""
from __future__ import annotations

import json
from typing import Iterable, Union

# 비교용 기본 (BASELINE) 프롬프트
BASELINE_VERSION = "baseline-1"
BASELINE_PROMPT = """\
영상 편집 계획을 만든다. 사용자 요청과 영상의 STT 대본을 보고, 아래 스키마의 JSON 하나만 출력할 것.

입력: 영상 길이(초), 대본 [{"id": 정수, "start": 초, "end": 초, "text": 문자열}, ...], 사용자 요청.

출력 JSON 스키마 예시:
{
  "version": "1.0",
  "keep": [{"from_seg": 30, "to_seg": 31}, {"from_seg": 12, "to_seg": 13}],
  "auto_subtitles": true,
  "styles": {
    "default":   {"size": 48, "color": "#FFFFFF", "outline": 3, "position": "bottom"},
    "highlight": {"color": "#FFE600", "bold": true}
  },
  "subtitles": [
    {"seg": 12, "text": null, "marks": [{"match": "전원 버튼", "style": "highlight"}]},
    {"seg": 13, "text": "수정한 자막 문구",
     "marks": [{"match": "수정한", "style": {"color": "#FF4D4D", "bold": true}}]}
  ]
}

- keep (필수): 남길 구간. {"from_seg", "to_seg"}는 대본 id 범위(양끝 포함, 대본 순서)다. 배열 순서대로 편집되며, 같은 구간은 한 번만 쓴다.
- 대본 구간에 video 필드가 있으면 여러 영상이다. 한 keep 범위는 한 영상 안에서만 지정하고, 결과는 keep 배열 순서대로 이어 붙인 영상 하나다.
- auto_subtitles: true면 keep에 포함된 모든 구간에 기본 자막을 넣는다. 아니면 subtitles에 적은 구간에만 넣는다.
- styles: 이름 붙인 스타일. "default"는 모든 자막의 기본 스타일. 속성은 font, size(8~200), color(#RRGGBB), outline(0~20), position(bottom/top/middle), bold(true/false).
- subtitles: 개별 자막 설정. seg는 대본 id, text가 null이면 대본 문구 그대로, 문자열이면 그 문구로 대체. style은 styles의 이름.
- marks: 자막 일부에만 효과. match는 자막 문구 안의 문자열(나오는 곳 모두 적용), style은 styles의 이름 또는 인라인 객체(position 제외).
- styles와 subtitles는 필요 없으면 생략한다.
"""


def build_user_message(request: str, transcript: list[dict], duration: Union[float, dict]) -> str:
    """영상 길이, 대본, 요청을 user 메시지 하나로 합침. 여러 영상이면 duration은 {영상: 초}."""
    if isinstance(duration, dict):
        length = ", ".join(f"{name}: {sec}초" for name, sec in duration.items())
    else:
        length = f"{duration}초"
    return (
        f"영상 길이: {length}\n"
        f"대본:\n{json.dumps(transcript, ensure_ascii=False)}\n\n"
        f"사용자 요청:\n{request}"
    )


def build_followup_message(request: str) -> str:
    """대화가 이어질 때 보내는 user 메시지. 대본과 영상 길이는 첫 메시지에 이미 있으므로 요청만 보냄."""
    return (
        "직전 계획에 아래 요청을 반영해서 수정한 전체 계획을 JSON 하나만 출력할 것. "
        "요청과 상관없는 부분은 직전 계획 그대로 둔다.\n\n"
        f"사용자 요청:\n{request}"
    )


def build_retry_message(errors: Iterable[object]) -> str:
    """검증에 실패한 응답 다음에 보내는 재요청 메시지. errors는 validator.Issue 목록."""
    lines = ["이전 응답의 검증에 실패함. 아래 문제를 고친 JSON을 다시 출력할 것."]
    lines += [f"- {e}" for e in errors]
    return "\n".join(lines)
