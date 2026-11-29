"""STT 대본 처리: 형식 검사, 파일 읽기, 여러 영상 합치기.

대본 형식: [{"id": int, "start": float, "end": float, "text": str, "video": str}, ...]
  - id: 대본 내부의 고유한 id
  - 시작, 끝: start < end, 같은 영상 안에서는 시간순
  - video(선택 사항): 여러 영상을 합칠 때만 사용, 이때는 모든 구간에 있어야 함
  - 한 영상의 구간은 연속해서 나와야 함
"""
from __future__ import annotations

import json
from typing import Any


class TranscriptError(ValueError):
    """대본이 형식에 맞지 않을 떄 사용하는 오류"""


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def check_transcript(segments: Any, *, source: str = "대본") -> None:
    """대본 형식을 검사함. 문제가 있으면 TranscriptError를 반환"""
    if not isinstance(segments, list) or not segments:
        raise TranscriptError(f"{source}은(는) 비어 있지 않은 list이어야 합니다.")
    
    with_video = isinstance(segments[0], dict) and "video" in segments[0]
    seen: set[int] = set()
    finished: set[str] = set()  # 세그먼트가 이미 끝난 영상(처리 완료된 영상)
    prev_video: Any = None
    prev_start = 0.0

    # 각 세그먼트 검사 루프
    for i, s in enumerate(segments):
        where = f"{source}[{i}]"
        if not (
            isinstance(s, dict)
            and isinstance(s.get("id"), int) and not isinstance(s.get("id"), bool)
            and _is_num(s.get("start")) and _is_num(s.get("end"))
            and isinstance(s.get("text"), str)
        ):
            raise TranscriptError(f"{where}: id(정수), start/end(숫자), text(문자열) 형식이 아닙니다.")
        if s["start"] >= s["end"]:
            raise TranscriptError(f"{where}: start가 end보다 작아야 합니다.")
        if s["id"] in seen:
            raise TranscriptError(f"{where}: id가 중복되었습니다: {s['id']}")
        seen.add(s["id"])

        if ("video" in s) != with_video:
            raise TranscriptError(f"{where}: video 필드는 모든 구간에 있거나 모두 없어야 합니다.")
        video = s.get("video")
        if with_video and not (isinstance(video, str) and video):
            raise TranscriptError(f"{where}: video는 비어 있지 않은 문자열이어야 합니다.")

        if i and video == prev_video:
            if s["start"] < prev_start:
                raise TranscriptError(f"{where}: 같은 영상 안에서 세그먼트는 시간순이어야 합니다.")
        elif i:
            finished.add(prev_video)
            if video in finished:
                raise TranscriptError(f"{where}: 영상 {video!r}의 세그먼트는 연속해서 나와야 합니다.")
        prev_video, prev_start = video, s["start"]


def load_transcript(path: str) -> list[dict]:
    """대본 JSON 파일을 읽고 형식을 검사함"""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except OSError as e:
        raise TranscriptError(f"대본 파일을 읽을 수 없습니다: {path} ({e.strerror})") from None
    except ValueError as e:
        raise TranscriptError(f"대본 파일이 JSON이 아닙니다: {path} ({e})") from None

    # 대본 형식 검사 함수 호출
    check_transcript(data, source=path)
    return data


def merge_transcripts(per_video: dict[str, list[dict]]) -> list[dict]:
    """영상별 대본을 하나로 합침. 다중 영상 입력에 대응하기 위함.

    입력: {"영상이름": 대본, ...}. 영상 순서는 dict 순서를 따름.
    출력: id를 전체에서 1부터 다시 매기고 각 구간에 "video"를 붙인 대본. 원래 id는 "src_id"로 남김.
    """
    merged: list[dict] = []
    for video, segments in per_video.items():
        for s in segments:
            merged.append({
                "id": len(merged) + 1, "video": video,
                "start": s["start"], "end": s["end"], "text": s["text"], "src_id": s["id"],
            })
    return merged

class TranscriptIndex:
    """검사를 통과한 대본과 구간 id -> 위치 인덱스 반환. """

    def __init__(self, segments: list[dict]) -> None:
        check_transcript(segments)
        self.segments = segments
        self.position: dict[int, int] = {s["id"]: i for i, s in enumerate(segments)}
        self.multi_video = "video" in segments[0]

    def text(self, seg_id: int) -> str:
        return self.segments[self.position[seg_id]]["text"]

    def video_count(self) -> int:
        return len({s["video"] for s in self.segments}) if self.multi_video else 1
