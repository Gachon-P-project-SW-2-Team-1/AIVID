"""자막 번인 준비와 자막 시간 맞추기.

ASS 파일을 만드는 것(문구, 스타일, 단어 강조)은 이 모듈의 일이 아니다.
여기서 하는 일은 두 가지다.
  1. 받은 ASS를 컷 편집된 영상에 정확한 시각으로 굽기 위한 필터 구성
  2. 컷 편집 결과의 시간축에 맞는 자막 파일(.ass, .srt) 내보내기

약속: 받는 ASS의 시간은 원본 영상 기준이다. 구울 때는 프레임 시각을 원본 시각으로
되돌려 놓고 그리므로 ASS 파일을 고치지 않는다. 내보낼 때는 Dialogue 줄의 시작·종료 시각만
타임라인으로 바꿔 쓰고 나머지는 건드리지 않는다.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

from .errors import SUBTITLE, VideoEditorError
from .timeline import Timeline

_TIME = re.compile(r"^\s*(\d+):(\d+):(\d+)(?:\.(\d+))?\s*$")
_TAGS = re.compile(r"\{[^}]*\}")
_DRAWING = re.compile(r"\{[^}]*\\p[1-9][^}]*\}")
_ENCODINGS = ("utf-8-sig", "cp949")
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")


@dataclass
class Dialogue:
    """ASS의 Dialogue 줄 하나."""

    line_no: int          # 원본 파일에서의 줄 번호(0부터)
    fields: list[str]     # 쉼표로 나눈 필드. 마지막이 Text
    start: float          # 초
    end: float

    @property
    def text(self) -> str:
        return self.fields[-1]


@dataclass
class AssFile:
    """읽어 들인 ASS 파일."""

    path: str
    lines: list[str]                 # 줄바꿈을 뗀 원본 줄
    dialogues: list[Dialogue]
    start_index: int = 1             # Format에서 Start, End의 위치
    end_index: int = 2
    video: str = ""                  # 어느 영상의 자막인가 (영상이 하나면 "")
    newline: str = "\n"


@dataclass
class Event:
    """결과 시간축으로 옮긴 자막 하나."""

    start: float
    end: float
    source: Dialogue
    ass: AssFile = field(repr=False)


def parse_time(text: str) -> float | None:
    """ASS 시각(H:MM:SS.cc) → 초.

    자막을 그리는 libass와 똑같이 읽는다: 소수점 뒤 숫자는 자릿수와 상관없이 1/100초 단위의 정수다.
    ("0:00:02.5"는 2.05초다.) 다르게 읽으면 영상에 구운 자막과 내보낸 자막 파일의 시각이 어긋난다.
    """
    m = _TIME.match(text)
    if not m:
        return None
    h, mi, s, frac = m.groups()
    return int(h) * 3600 + int(mi) * 60 + int(s) + (int(frac) / 100 if frac else 0.0)


def format_ass_time(seconds: float) -> str:
    cs = max(0, int(round(seconds * 100)))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def format_srt_time(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def _fail(path: str | os.PathLike, why: str) -> VideoEditorError:
    return VideoEditorError(SUBTITLE, f"자막 파일을 읽을 수 없습니다: {Path(path).name} ({why})")


def load_ass(path: str | os.PathLike, video: str = "") -> AssFile:
    """ASS 파일을 읽는다. ASS로 읽을 수 없으면 VideoEditorError(subtitle).

    Dialogue가 하나도 없는 파일은 오류가 아니다(dialogues가 빈 리스트).
    """
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError as e:
        raise _fail(p, e.strerror or "파일을 열 수 없음") from None
    text = None
    # UTF-16은 BOM이 있을 때만 시도한다. BOM 없이 시도하면 CP949 한글 파일이 깨진 글자로 읽힌다.
    for enc in (("utf-16",) if raw[:2] in _UTF16_BOMS else _ENCODINGS):
        try:
            text = raw.decode(enc)
            break
        except UnicodeError:
            continue
    if text is None:
        raise _fail(p, "글자 인코딩을 알 수 없음. UTF-8로 저장하세요")
    if "\x00" in text:
        raise _fail(p, "ASS 자막 파일이 아님")

    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    section = ""
    has_events = False
    fmt: list[str] | None = None
    dialogues: list[Dialogue] = []
    start_index, end_index = 1, 2
    for no, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped.lower()
            has_events = has_events or section == "[events]"
            continue
        if section != "[events]":
            continue
        if stripped.lower().startswith("format:"):
            fmt = [f.strip().lower() for f in stripped[7:].split(",")]
            if "start" not in fmt or "end" not in fmt or fmt[-1] != "text":
                raise _fail(p, f"{no + 1}번째 줄: Events의 Format에 Start, End, Text가 필요함")
            start_index, end_index = fmt.index("start"), fmt.index("end")
        elif stripped.startswith("Dialogue:"):
            count = len(fmt) if fmt else 10
            fields = line.split(":", 1)[1].split(",", count - 1)
            if len(fields) < count:
                raise _fail(p, f"{no + 1}번째 줄: Dialogue의 필드 수가 모자람")
            start = parse_time(fields[start_index])
            end = parse_time(fields[end_index])
            if start is None or end is None:
                raise _fail(p, f"{no + 1}번째 줄: 시각 형식이 H:MM:SS.cc가 아님")
            dialogues.append(Dialogue(no, fields, start, end))
    if not has_events:
        raise _fail(p, "[Events] 구역이 없음. ASS 자막 파일인지 확인하세요")
    return AssFile(str(p), lines, dialogues, start_index, end_index, video, newline)


def remap(ass_files: list[AssFile], timeline: Timeline) -> list[Event]:
    """원본 시간 기준 자막을 결과 시간축으로 옮긴다. 잘려 나간 구간의 줄은 빠진다."""
    multi = len({c.video for c in timeline.chunks}) > 1 or len(ass_files) > 1
    events: list[Event] = []
    for ass in ass_files:
        for d in ass.dialogues:
            if d.end <= d.start:
                continue
            for a, b in timeline.map_span(d.start, d.end, ass.video if multi else None):
                events.append(Event(a, b, d, ass))
    events.sort(key=lambda e: (e.start, e.end))
    return events


def write_ass(events: list[Event], ass_files: list[AssFile], path: str | os.PathLike) -> None:
    """결과 시간축 기준 ASS를 쓴다. 첫 번째 파일의 머리말과 스타일을 그대로 쓰고
    Dialogue 줄의 시각만 바꾼다."""
    base = ass_files[0]
    rendered = []
    for e in events:
        fields = list(e.source.fields)
        fields[e.ass.start_index] = format_ass_time(e.start)
        fields[e.ass.end_index] = format_ass_time(e.end)
        rendered.append("Dialogue:" + ",".join(fields))  # 콜론 뒤 공백은 첫 필드에 남아 있다

    skip = {d.line_no for d in base.dialogues}
    out: list[str] = []
    placed = False
    insert_at = min(skip) if skip else None
    section = ""
    for no, line in enumerate(base.lines):
        stripped = line.strip()
        if no == insert_at:
            out.extend(rendered)
            placed = True
        if no in skip:
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            if section == "[events]" and not placed:
                out.extend(rendered)  # Dialogue가 없던 파일: Events 구역 끝에 넣는다
                placed = True
            section = stripped.lower()
        out.append(line)
    if not placed:
        out.extend(rendered)
    Path(path).write_text(base.newline.join(out) + base.newline, encoding="utf-8-sig", newline="")


def plain_text(ass_text: str) -> str:
    """ASS 문구에서 태그를 지우고 줄바꿈 기호를 실제 줄바꿈으로 바꾼다."""
    if _DRAWING.search(ass_text):
        return ""  # 도형 그리기 명령은 글자가 아니다
    text = _TAGS.sub("", ass_text)
    text = text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    return "\n".join(part.strip() for part in text.split("\n") if part.strip())


def write_srt(events: list[Event], path: str | os.PathLike) -> None:
    """결과 시간축 기준 SRT를 쓴다. 스타일은 빠지고 문구만 남는다."""
    blocks = []
    for e in events:
        text = plain_text(e.source.text)
        if not text or e.end - e.start < 0.001:
            continue
        blocks.append(
            f"{len(blocks) + 1}\n{format_srt_time(e.start)} --> {format_srt_time(e.end)}\n{text}\n"
        )
    Path(path).write_text("\n".join(blocks), encoding="utf-8", newline="\n")


BURN_BIAS_US = 500  # 자막을 그릴 때 프레임 시각에 더하는 값(마이크로초)


def burn_filter(ass_name: str, source_start_frame: int, fps: Fraction, fonts_dir_name: str | None = None) -> str:
    """구간 하나에 자막을 굽는 필터.

    이 필터 앞에서 프레임은 0번부터 고정 프레임레이트로 정렬되어 있다.
    프레임 시각을 원본 시각으로 되돌려 놓고 자막을 그린 뒤 다시 0부터 시작하게 한다.

    시각은 마이크로초 단위로 바꿔서 다루고 0.5ms를 더한다. FFmpeg는 프레임 시각을 실수로 계산해
    밀리초로 내림하는데, 프레임 시각이 자막 시작 시각과 정확히 같으면(예: 30fps의 6.9초)
    6899ms가 되어 자막이 한 프레임 늦게 나온다. 0.5ms를 더하면 이 오차가 사라진다.

    ass_name과 fonts_dir_name은 작업 폴더 안의 단순한 이름이어야 한다(필터 경로 이스케이프 회피).
    """
    for name in (ass_name, fonts_dir_name or ""):
        if re.search(r"[^A-Za-z0-9_.-]", name):
            raise ValueError(f"필터에 넣을 수 없는 이름: {name!r}")
    sub = f"subtitles=filename={ass_name}"
    if fonts_dir_name:
        sub += f":fontsdir={fonts_dir_name}"
    fps = Fraction(fps)
    offset = round(Fraction(int(source_start_frame) * 1_000_000) / fps) + BURN_BIAS_US
    return (f"settb=1/1000000,setpts=PTS+{offset},{sub},setpts=PTS-{offset},"
            f"settb={fps.denominator}/{fps.numerator}")
