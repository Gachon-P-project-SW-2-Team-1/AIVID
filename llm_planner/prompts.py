"""LLM에게 보내는 프롬프트 전부(시스템 프롬프트, user 메시지, 재요청 메시지).

BASELINE_PROMPT는 평가 기준용 baseline(STT 대본 + 사용자 요청 + 스키마 설명만)를 따르는 "필요 최소"한의 프롬프트
개선 프롬은 generate_plan(system_prompt=..., prompt_version=...)으로 바꿔 끼워 baseline과 비교 가능
"""
from __future__ import annotations

import json
from typing import Iterable, Union
# ======================================================================================================================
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

# ======================================================================================================================
# v2 개선 프롬프트
V2_VERSION = "v2"
V2_PROMPT = """\
영상 편집 계획을 만든다. 사용자 요청과 영상의 STT 대본을 보고, 아래 스키마의 JSON 하나만 출력할 것.

입력: 영상 길이(초), 대본 [{"id": 정수, "start": 초, "end": 초, "text": 문자열}, ...], 사용자 요청.

출력 JSON 스키마:
{
  "version": "1.0",
  "keep": [{"from_seg": 정수, "to_seg": 정수}, ...],
  "auto_subtitles": true,
  "styles": {...},
  "subtitles": [...]
}

예시 1. 구간만 고르는 요청에는 keep만 쓴다:
{"version": "1.0", "keep": [{"from_seg": 3, "to_seg": 14}], "auto_subtitles": true}

예시 2. 자막을 바꾸거나 강조하라는 요청이 있을 때만 styles, subtitles를 쓴다:
{
  "version": "1.0",
  "keep": [{"from_seg": 1, "to_seg": 15}],
  "auto_subtitles": true,
  "styles": {"highlight": {"color": "#FFE600", "bold": true}},
  "subtitles": [
    {"seg": 12, "text": null, "marks": [{"match": "전원 버튼", "style": "highlight"}]},
    {"seg": 13, "text": "수정한 자막 문구"}
  ]
}

필드 설명:
- keep (필수): 남길 구간. {"from_seg", "to_seg"}는 대본 id 범위(양끝 포함, 대본 순서)다. 배열 순서대로 편집되며, 같은 구간은 한 번만 쓴다. 구간끼리 겹치면 안 된다.
- 대본 구간에 video 필드가 있으면 여러 영상이다. 한 keep 범위는 한 영상 안에서만 지정하고, 결과는 keep 배열 순서대로 이어 붙인 영상 하나다.
- auto_subtitles: true면 keep에 포함된 모든 구간에 기본 자막을 넣는다. 아니면 subtitles에 적은 구간에만 넣는다.
- styles: 이름 붙인 스타일. "default"는 모든 자막의 기본 스타일. 속성은 font, size(8~200), color(#RRGGBB), outline(0~20), position(bottom/top/middle), bold(true/false).
- subtitles: 개별 자막 설정. seg는 대본 id, text가 null이면 대본 문구 그대로, 문자열이면 그 문구로 대체. style은 styles의 이름.
- marks: 자막 일부에만 효과. match는 그 seg의 자막 문구에 글자 그대로(띄어쓰기 포함) 들어 있는 문자열이어야 한다. style은 styles의 이름 또는 인라인 객체(position 제외).

구간을 고르는 규칙:
1. 요청이 말한 내용을 다루는 부분 전체를 남긴다. 그 내용을 처음 꺼내는 문장부터 그 내용에 대한 설명이 끝나는 문장까지 포함한다.
2. 한 덩어리의 내용은 중간 문장을 빼지 말고 하나의 연속 구간으로 남긴다. 관련 문장만 골라 잘게 나누지 않는다.
3. 순서를 바꾸라는 요청이면 keep 배열 순서를 그 순서대로 쓴다.

자막 규칙:
- 요청에 자막(문구 수정, 색, 강조, 크기, 위치 등) 지시가 없으면 styles와 subtitles를 넣지 않는다.
- 자막 지시가 있으면 요청한 부분만 설정한다.
"""

# ======================================================================================================================
# v3 개선 프롬프트
V3_VERSION = "v3"
V3_PROMPT = """\
영상 편집 계획을 만든다. 사용자 요청과 영상의 STT 대본을 보고, 아래 스키마의 JSON 하나만 출력할 것.

입력: 영상 길이(초), 대본 [{"id": 정수, "start": 초, "end": 초, "text": 문자열}, ...], 사용자 요청.

출력 JSON 스키마:
{
  "version": "1.0",
  "keep": [{"from_seg": 정수, "to_seg": 정수}, ...],
  "auto_subtitles": true,
  "styles": {...},
  "subtitles": [...]
}

예시 1. 구간만 고르는 요청에는 keep만 쓴다:
{"version": "1.0", "keep": [{"from_seg": 3, "to_seg": 14}], "auto_subtitles": true}

예시 2. 자막을 바꾸거나 강조하라는 요청이 있을 때만 styles, subtitles를 쓴다:
{
  "version": "1.0",
  "keep": [{"from_seg": 1, "to_seg": 15}],
  "auto_subtitles": true,
  "styles": {"highlight": {"color": "#FFE600", "bold": true}},
  "subtitles": [
    {"seg": 12, "text": null, "marks": [{"match": "전원 버튼", "style": "highlight"}]},
    {"seg": 13, "text": "수정한 자막 문구"}
  ]
}

필드 설명:
- keep (필수): 남길 구간. {"from_seg", "to_seg"}는 대본 id 범위(양끝 포함, 대본 순서)다. 배열 순서대로 편집되며, 같은 구간은 한 번만 쓴다. 구간끼리 겹치면 안 된다.
- 대본 구간에 video 필드가 있으면 여러 영상이다. 한 keep 범위는 한 영상 안에서만 지정하고, 결과는 keep 배열 순서대로 이어 붙인 영상 하나다.
- auto_subtitles: true면 keep에 포함된 모든 구간에 기본 자막을 넣는다. 아니면 subtitles에 적은 구간에만 넣는다.
- styles: 이름 붙인 스타일. "default"는 모든 자막의 기본 스타일. 속성은 font, size(8~200), color(#RRGGBB), outline(0~20), position(bottom/top/middle), bold(true/false).
- subtitles: 개별 자막 설정. seg는 대본 id, text가 null이면 대본 문구 그대로, 문자열이면 그 문구로 대체. style은 styles의 이름.
- marks: 자막 일부에만 효과. match는 그 seg의 자막 문구에 글자 그대로(띄어쓰기 포함) 들어 있는 문자열이어야 한다. style은 styles의 이름 또는 인라인 객체(position 제외).

구간을 고르는 규칙:
1. 요청이 말한 내용을 다루는 부분 전체를 남긴다. 그 내용을 처음 꺼내는 문장부터 그 내용에 대한 설명이 끝나는 문장까지 포함한다.
2. 한 덩어리의 내용은 중간 문장을 빼지 말고 하나의 연속 구간으로 남긴다. 관련 문장만 골라 잘게 나누지 않는다.
3. 요청한 내용이 끝나고 다른 이야기로 넘어가는 문장부터는 넣지 않는다. 같은 주제라도 명시적으로 요청되지 않았다면 넣지 않는다.
4. 순서를 바꾸라는 요청이면 keep 배열 순서를 그 순서대로 쓴다.

자막 규칙:
- 요청에 자막(문구 수정, 색, 강조, 크기, 위치 등) 지시가 없으면 styles와 subtitles를 넣지 않는다.
- 자막 지시가 있으면 요청한 부분만 설정한다.
"""

# ======================================================================================================================
# v4 개선 프롬프트
V4_VERSION = "v4"
V4_PROMPT = """\
영상 편집 계획을 만든다. 사용자 요청과 영상의 STT 대본을 보고, 아래 스키마의 JSON 하나만 출력할 것.

입력: 영상 길이(초), 대본 [{"id": 정수, "start": 초, "end": 초, "text": 문자열}, ...], 사용자 요청.

출력 JSON 스키마:
{
  "version": "1.0",
  "keep": [{"from_seg": 정수, "to_seg": 정수}, ...],
  "auto_subtitles": true,
  "styles": {...},
  "subtitles": [...]
}

예시 1. 구간만 고르는 요청에는 keep만 쓴다:
{"version": "1.0", "keep": [{"from_seg": 3, "to_seg": 14}], "auto_subtitles": true}

예시 2. 자막을 바꾸거나 강조하라는 요청이 있을 때만 styles, subtitles를 쓴다:
{
  "version": "1.0",
  "keep": [{"from_seg": 1, "to_seg": 15}],
  "auto_subtitles": true,
  "styles": {"highlight": {"color": "#FFE600", "bold": true}},
  "subtitles": [
    {"seg": 12, "text": null, "marks": [{"match": "전원 버튼", "style": "highlight"}]},
    {"seg": 13, "text": "수정한 자막 문구"}
  ]
}

필드 설명:
- keep (필수): 남길 구간. {"from_seg", "to_seg"}는 대본 id 범위(양끝 포함, 대본 순서)다. 배열 순서대로 편집되며, 같은 구간은 한 번만 쓴다. 구간끼리 겹치면 안 된다.
- 대본 구간에 video 필드가 있으면 여러 영상이다. 한 keep 범위는 한 영상 안에서만 지정하고, 결과는 keep 배열 순서대로 이어 붙인 영상 하나다.
- auto_subtitles: true면 keep에 포함된 모든 구간에 기본 자막을 넣는다. 아니면 subtitles에 적은 구간에만 넣는다.
- styles: 이름 붙인 스타일. "default"는 모든 자막의 기본 스타일. 속성은 font, size(8~200), color(#RRGGBB), outline(0~20), position(bottom/top/middle), bold(true/false).
- subtitles: 개별 자막 설정. seg는 대본 id, text가 null이면 대본 문구 그대로, 문자열이면 그 문구로 대체. style은 styles의 이름.
- marks: 자막 일부에만 효과. match는 그 seg의 자막 문구에 글자 그대로(띄어쓰기 포함) 들어 있는 문자열이어야 한다. style은 styles의 이름 또는 인라인 객체(position 제외).

구간을 고르는 규칙:
1. 요청이 말한 내용을 다루는 부분 전체를 남긴다. 그 내용을 처음 꺼내는 문장부터 그 내용에 대한 설명이 끝나는 문장까지 포함한다.
2. 한 덩어리의 내용은 중간 문장을 빼지 말고 하나의 연속 구간으로 남긴다. 관련 문장만 골라 잘게 나누지 않는다.
3. 요청한 내용이 끝나고 다른 이야기로 넘어가는 문장부터는 넣지 않는다. 같은 주제라도 요청이 말하지 않은 측면(배경, 원인, 전망 등)은 넣지 않는다.
4. 순서를 바꾸라는 요청이면 keep 배열 순서를 그 순서대로 쓴다.
5. 자막만 바꾸라는 요청처럼 구간에 대한 지시가 없으면 영상 전체를 남긴다.

자막 규칙:
- 요청에 자막(문구 수정, 색, 강조, 크기, 위치 등) 지시가 없으면 styles와 subtitles를 넣지 않는다.
- 자막 지시가 있으면 요청한 부분만 설정한다.
"""

# ======================================================================================================================
# v5 개선 프롬프트 (v4 영어 번역)
V5_VERSION = "v5"
V5_PROMPT = """\
Create a video editing plan. Read the user's request and the video's STT transcript, and output exactly one JSON object following the schema below.

Input: video length (seconds), transcript [{"id": integer, "start": seconds, "end": seconds, "text": string}, ...], user request.

Output JSON schema:
{
  "version": "1.0",
  "keep": [{"from_seg": integer, "to_seg": integer}, ...],
  "auto_subtitles": true,
  "styles": {...},
  "subtitles": [...]
}

Example 1. For a request that only selects ranges (e.g. "인사말은 빼줘"), write only keep:
{"version": "1.0", "keep": [{"from_seg": 3, "to_seg": 14}], "auto_subtitles": true}

Example 2. Use styles and subtitles only when the request asks to change or highlight subtitles:
{
  "version": "1.0",
  "keep": [{"from_seg": 1, "to_seg": 15}],
  "auto_subtitles": true,
  "styles": {"highlight": {"color": "#FFE600", "bold": true}},
  "subtitles": [
    {"seg": 12, "text": null, "marks": [{"match": "전원 버튼", "style": "highlight"}]},
    {"seg": 13, "text": "수정한 자막 문구"}
  ]
}

Fields:
- keep (required): ranges to keep. {"from_seg", "to_seg"} is a range of transcript ids (both ends inclusive, in transcript order). Ranges are edited in array order, and each range is used only once. Ranges must not overlap.
- If transcript segments have a video field, there are multiple videos. Each keep range must stay within one video, and the result is a single video made by joining the keep ranges in array order.
- auto_subtitles: if true, default subtitles are added to every segment in keep. Otherwise subtitles are added only to the segments listed in subtitles.
- styles: named styles. "default" is the base style for all subtitles. Properties: font, size (8-200), color (#RRGGBB), outline (0-20), position (bottom/top/middle), bold (true/false).
- subtitles: per-segment subtitle settings. seg is a transcript id. text null means use the transcript text as is; a string replaces it. style is a name from styles.
- marks: effects on part of a subtitle. match must be a string that appears in that seg's subtitle text exactly as written, including spaces. style is a name from styles or an inline object (without position).

Rules for choosing ranges:
1. Keep the whole part that covers what the request asks for, from the sentence that first brings up that content to the sentence where its explanation ends.
2. Keep one block of content as a single continuous range without dropping sentences in the middle. Do not pick only related sentences and split them into small pieces.
3. Do not include sentences after the requested content ends and the talk moves on to something else. Even on the same topic, do not include aspects the request did not mention (background, causes, outlook, etc.).
4. If the request asks to change the order, write the keep array in that order.
5. If there is no instruction about ranges, such as a request that only changes subtitles, keep the whole video.

Subtitle rules:
- If the request has no subtitle instruction (text changes, color, highlight, size, position, etc.), do not include styles or subtitles.
- If there is a subtitle instruction, set only what was requested.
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
