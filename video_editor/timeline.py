"""편집 계획을 타임라인으로 바꾼다. FFmpeg를 부르지 않는 순수 계산 모듈.

처리 순서(순서가 중요하다):
  1. 범위 보정      start/end를 [0, 마지막 영상 프레임]으로 자른다
  2. 전체 유지 판정  모든 대본 구간을 원래 순서로 유지하면 영상 전체를 그대로 쓴다
  3. 이어진 구간 병합 재생 순서상 연속이고 대본에서도 바로 다음 구간이면 합친다(사이의 틈은 유지)
  4. 겹침 제거      유지 구간끼리 겹치면 뒤 구간의 시작을 앞 구간의 끝으로 당긴다
  5. 여유 구간(패딩) 바깥쪽 끝만, 이웃 대본 구간과의 틈 절반까지만 넓힌다
  6. 프레임 격자 스냅 시작과 끝을 가장 가까운 프레임 번호로 반올림한다
  7. 결과 위치 계산  결과 영상에서의 프레임·오디오 샘플 위치를 누적한다

시간은 모두 초 단위이고 파일(컨테이너) 시작이 0이다.
프레임레이트는 분수로 계산한다(29.97fps = 30000/1001). 스냅 이후의 비교는 모두 프레임 번호로 한다.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from .errors import PLAN, VideoEditorError

SAMPLE_RATE = 48000
SEG_TOLERANCE = 0.05  # keep의 start가 대본 구간의 start와 이만큼(초) 이상 다르면 다른 대본으로 본다


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _to_frame(seconds: float, fps: Fraction) -> int:
    """가장 가까운 프레임 번호(반은 올림)."""
    return math.floor(Fraction(seconds) * fps + Fraction(1, 2))


def frame_to_sample(frame: int, fps: Fraction) -> int:
    """프레임 경계에 해당하는 오디오 샘플 위치."""
    return math.floor(Fraction(frame * SAMPLE_RATE) / fps + Fraction(1, 2))


@dataclass(frozen=True)
class Chunk:
    """결과 영상을 이루는 구간 하나. FFmpeg를 한 번 실행해서 만든다."""

    index: int
    video: str             # 영상 이름 (영상이 하나면 "")
    start_frame: int       # 원본에서의 시작 프레임 (포함)
    end_frame: int         # 원본에서의 끝 프레임 (제외)
    out_start_frame: int   # 결과 영상에서의 시작 프레임
    samples: int           # 이 구간의 오디오 샘플 수 (48kHz)
    fps: Fraction
    from_seg: int | None = None
    to_seg: int | None = None

    @property
    def frames(self) -> int:
        return self.end_frame - self.start_frame

    @property
    def start(self) -> float:
        return float(Fraction(self.start_frame) / self.fps)

    @property
    def end(self) -> float:
        return float(Fraction(self.end_frame) / self.fps)

    @property
    def out_start(self) -> float:
        return float(Fraction(self.out_start_frame) / self.fps)

    @property
    def out_end(self) -> float:
        return float(Fraction(self.out_start_frame + self.frames) / self.fps)


@dataclass
class Timeline:
    """편집 결과의 시간축."""

    fps: Fraction
    chunks: list[Chunk]
    planned_ranges: list[dict]   # 계획이 요청한 구간(스냅만 적용). IoU 평가에는 이것을 쓴다
    applied_ranges: list[dict]   # 병합과 패딩까지 반영된 실제 구간
    notices: list[str] = field(default_factory=list)
    whole_video: bool = False    # 전체 유지 판정으로 영상 전체를 쓴 경우

    @property
    def total_frames(self) -> int:
        return sum(c.frames for c in self.chunks)

    @property
    def total_samples(self) -> int:
        return sum(c.samples for c in self.chunks)

    @property
    def duration(self) -> float:
        return float(Fraction(self.total_frames) / self.fps)

    def to_output(self, seconds: float, video: str | None = None) -> float | None:
        """원본 시각 → 결과 영상에서의 시각. 잘려 나간 부분이면 None."""
        for c in self.chunks:
            if video is not None and c.video != video:
                continue
            if c.start <= seconds < c.end:
                return c.out_start + (seconds - c.start)
        return None

    def map_span(self, start: float, end: float, video: str | None = None) -> list[tuple[float, float]]:
        """원본의 시간 범위 → 결과 영상에서의 시간 범위들(재생 순서).

        범위가 여러 구간에 걸치면 구간마다 하나씩 나오고, 전부 잘려 나갔으면 빈 리스트.
        """
        spans = []
        for c in self.chunks:
            if video is not None and c.video != video:
                continue
            a, b = max(start, c.start), min(end, c.end)
            if b > a:
                spans.append((c.out_start + (a - c.start), c.out_start + (b - c.start)))
        return spans


@dataclass
class _Range:
    """계산 중인 유지 구간."""

    video: str
    start: float
    end: float
    first_pos: int | None   # 대본에서의 위치 (id가 아님)
    last_pos: int | None
    from_seg: int | None
    to_seg: int | None
    label: str | None = None   # 계획에 적힌 영상 이름
    outside: bool = False      # 영상이 끝난 뒤의 구간 (넣을 수 없음)


def _fail(message: str) -> VideoEditorError:
    return VideoEditorError(PLAN, message)


def _resolve_video(entry: dict, where: str, durations: dict[str, float]) -> str:
    name = entry.get("video")
    if name is None:
        if len(durations) == 1:
            return next(iter(durations))
        raise _fail(f"{where}: 영상이 여러 개인데 어느 영상인지(video) 적혀 있지 않습니다.")
    if not isinstance(name, str):
        raise _fail(f"{where}: video는 문자열이어야 합니다.")
    if name in durations:
        return name
    if len(durations) == 1 and "" in durations:
        return ""  # 영상을 경로 하나로 넘겼으면 이름은 따지지 않는다
    raise _fail(f"{where}: 영상 {name!r}이(가) 입력에 없습니다. 입력된 영상: {', '.join(map(repr, durations))}")


def _read_keep(plan: Any, durations: dict[str, float], positions: dict[int, int],
               transcript: list[dict]) -> list[_Range]:
    if not isinstance(plan, dict):
        raise _fail("편집 계획이 딕셔너리가 아닙니다.")
    keep = plan.get("keep")
    if not isinstance(keep, list) or not keep:
        raise _fail("편집 계획에 남길 구간(keep)이 없습니다.")

    ranges: list[_Range] = []
    for i, entry in enumerate(keep):
        where = f"keep[{i}]"
        if not isinstance(entry, dict) or not _is_num(entry.get("start")) or not _is_num(entry.get("end")):
            raise _fail(f"{where}: start와 end가 숫자여야 합니다.")
        start, end = float(entry["start"]), float(entry["end"])
        if not (start == start and end == end) or abs(start) == float("inf") or abs(end) == float("inf"):
            raise _fail(f"{where}: start와 end가 올바른 숫자가 아닙니다.")
        if start >= end:
            raise _fail(f"{where}: start({start:g}초)가 end({end:g}초)보다 작아야 합니다.")
        video = _resolve_video(entry, where, durations)
        limit = durations[video]
        from_seg, to_seg = entry.get("from_seg"), entry.get("to_seg")
        first = positions.get(from_seg) if isinstance(from_seg, int) else None
        last = positions.get(to_seg) if isinstance(to_seg, int) else None
        if (first is None or last is None or first > last
                or abs(float(transcript[first]["start"]) - start) > SEG_TOLERANCE):
            first = last = None  # 대본과 맞지 않으면(다른 대본을 넘긴 경우 등) 시간만으로 처리한다
        outside = start >= limit or end <= 0
        ranges.append(_Range(
            video, min(max(0.0, start), limit), max(min(limit, end), 0.0), first, last,
            from_seg if first is not None else None, to_seg if last is not None else None,
            entry.get("video"), outside,
        ))
        if outside:
            ranges[-1].start, ranges[-1].end = start, end  # 안내 문구용
    if all(r.outside for r in ranges):
        r = ranges[0]
        raise _fail(
            f"남길 구간이 모두 영상 범위 밖입니다. 예: {r.start:g}~{r.end:g}초 "
            f"(영상 길이 {durations[r.video]:.2f}초)"
        )
    return ranges


def _covers_all_in_order(ranges: list[_Range], transcript: list[dict]) -> bool:
    """모든 대본 구간을 원래 순서 그대로 유지하는 계획인가."""
    expected = 0
    for r in ranges:
        if r.first_pos != expected or r.last_pos is None:
            return False
        expected = r.last_pos + 1
    return expected == len(transcript)


def _merge(ranges: list[_Range], half_frame: float) -> list[_Range]:
    merged: list[_Range] = []
    for r in ranges:
        prev = merged[-1] if merged else None
        if prev is not None and prev.video == r.video and r.start >= prev.start:
            if prev.last_pos is not None and r.first_pos is not None:
                adjacent = r.first_pos == prev.last_pos + 1
            else:
                adjacent = abs(r.start - prev.end) <= half_frame
            if adjacent:
                prev.end = max(prev.end, r.end)
                prev.last_pos, prev.to_seg = r.last_pos, r.to_seg
                continue
        merged.append(_Range(**vars(r)))
    return merged


def _remove_overlaps(ranges: list[_Range]) -> list[_Range]:
    """같은 영상의 구간끼리 겹치면 원본에서 뒤에 있는 구간의 시작을 당긴다."""
    by_video: dict[str, list[_Range]] = {}
    for r in ranges:
        by_video.setdefault(r.video, []).append(r)
    dropped: set[int] = set()
    for group in by_video.values():
        covered_until = None
        for r in sorted(group, key=lambda x: (x.start, x.end)):
            if covered_until is not None and r.start < covered_until:
                r.start = covered_until
            if r.start >= r.end:
                dropped.add(id(r))
                continue
            covered_until = r.end
    return [r for r in ranges if id(r) not in dropped]


def _pad(ranges: list[_Range], transcript: list[dict], durations: dict[str, float],
         single_video: str | None, pad_before: float, pad_after: float) -> None:
    """구간의 바깥쪽 끝을 넓힌다. 이웃과의 틈 절반까지만 넓혀서 어떤 발화도 끼어들지 않게 한다.

    음성 인식이 잡은 구간 경계가 말의 첫소리·끝소리를 자르는 것을 막기 위한 것이므로
    대본 구간에 묶인 구간에만 적용한다."""
    if pad_before <= 0 and pad_after <= 0:
        return

    def same_video(s: dict, r: _Range) -> bool:
        # 대본에 적힌 영상 이름으로 비교한다. 영상을 하나만 넘겨도 대본에는 여러 영상이 있을 수 있다.
        name = s.get("video")
        target = r.label if r.label is not None else (None if single_video is not None else r.video)
        return name is None or target is None or name == target

    for r in ranges:
        if r.first_pos is None:
            continue  # 대본 구간이 아니라 시간을 직접 지정한 구간은 요청한 그대로 둔다
        # 이웃 = 같은 영상의 다른 유지 구간 + 이 구간에 속하지 않는 모든 대본 구간
        before = [o.end for o in ranges if o is not r and o.video == r.video and o.end <= r.start]
        after = [o.start for o in ranges if o is not r and o.video == r.video and o.start >= r.end]
        for pos, s in enumerate(transcript):
            if r.first_pos <= pos <= r.last_pos or not same_video(s, r):
                continue
            start, end = float(s["start"]), float(s["end"])
            if end <= r.start:
                before.append(end)
            elif start >= r.end:
                after.append(start)
            else:  # 이 구간과 시간이 겹치는 발화: 그쪽으로는 넓히지 않는다
                if start < r.start:
                    before.append(r.start)
                if end > r.end:
                    after.append(r.end)

        gap = (r.start - max(before)) / 2 if before else r.start
        r_start = r.start - max(0.0, min(pad_before, gap))
        gap = (min(after) - r.end) / 2 if after else durations[r.video] - r.end
        r_end = r.end + max(0.0, min(pad_after, gap))
        r.start, r.end = max(0.0, r_start), min(durations[r.video], r_end)


def _snap(start: float, end: float, total_frames: int, fps: Fraction) -> tuple[int, int]:
    a = min(max(0, _to_frame(start, fps)), total_frames)
    b = min(max(0, _to_frame(end, fps)), total_frames)
    if b <= a:  # 최소 1프레임
        if a >= total_frames:
            a = total_frames - 1
        b = a + 1
    return a, b


def build_timeline(
    plan: dict,
    durations: dict[str, float] | float,
    fps: Fraction,
    transcript: list[dict] | None = None,
    *,
    pad_before: float = 0.05,
    pad_after: float = 0.15,
    keep_all_renders_whole: bool = True,
) -> Timeline:
    """편집 계획으로 타임라인을 만든다. 계획이 영상과 맞지 않으면 VideoEditorError(plan).

    durations: 영상 길이(초). 영상이 하나면 숫자, 여러 개면 {"영상이름": 초}.
               파일 길이가 아니라 마지막 영상 프레임이 끝나는 시각이다(MediaInfo.duration).
    transcript: generate_plan에 넘긴 것과 같은 대본. 없으면 병합과 패딩을 시간만으로 판단한다.
    """
    if not isinstance(durations, dict):
        durations = {"": float(durations)}
    if not durations or any(not _is_num(d) or d <= 0 for d in durations.values()):
        raise _fail("영상 길이를 알 수 없습니다.")
    fps = Fraction(fps)
    if fps <= 0:
        raise _fail("프레임레이트를 알 수 없습니다.")
    transcript = transcript or []
    positions = {s["id"]: i for i, s in enumerate(transcript) if isinstance(s, dict) and "id" in s}
    single_video = next(iter(durations)) if len(durations) == 1 else None
    totals = {
        name: max(1, math.floor(Fraction(d).limit_denominator(1_000_000) * fps + Fraction(1, 2)))
        for name, d in durations.items()
    }
    limits = {name: float(Fraction(totals[name]) / fps) for name in durations}
    notices: list[str] = []

    # 1. 범위 보정
    ranges = _read_keep(plan, limits, positions, transcript)
    whole = bool(keep_all_renders_whole and transcript and _covers_all_in_order(ranges, transcript))
    outside = [r for r in ranges if r.outside]
    ranges = [r for r in ranges if not r.outside]
    if outside and not whole:
        # 오디오가 영상보다 길면 음성 인식 결과에 영상이 끝난 뒤의 발화가 들어 있을 수 있다
        notices.append(f"영상이 끝난 뒤의 구간 {len(outside)}개는 넣지 않았습니다.")

    planned = []
    for r in ranges:
        a, b = _snap(r.start, r.end, totals[r.video], fps)
        planned.append(_range_dict(r.video, a, b, fps, single_video, r.from_seg, r.to_seg))

    # 2. 전체 유지 판정
    if whole:
        order: list[str] = []
        for r in ranges:
            if r.video not in order:
                order.append(r.video)
        ranges = [_Range(v, 0.0, limits[v], None, None, None, None) for v in order]
        notices.append("잘라낼 구간이 없어 영상 전체를 그대로 사용했습니다.")
    else:
        # 3. 병합  4. 겹침 제거  5. 패딩
        ranges = _merge(ranges, float(1 / (2 * fps)))
        count = len(ranges)
        ranges = _remove_overlaps(ranges)
        if len(ranges) < count:
            notices.append("다른 구간과 완전히 겹치는 구간은 한 번만 넣었습니다.")
        _pad(ranges, transcript, limits, single_video, pad_before, pad_after)

    # 6. 스냅  7. 결과 위치
    squeezed = False
    chunks: list[Chunk] = []
    used: dict[str, list[tuple[int, int]]] = {}
    out_frame = 0
    for r in ranges:
        a, b = _snap(r.start, r.end, totals[r.video], fps)
        # 반올림으로 이웃 구간과 프레임이 겹치지 않게 한다
        for ua, ub in used.get(r.video, []):
            if a < ub and ua < b:
                if a >= ua:
                    a = ub
                else:
                    b = ua
        if b <= a:
            squeezed = True
            continue
        used.setdefault(r.video, []).append((a, b))
        samples = frame_to_sample(out_frame + (b - a), fps) - frame_to_sample(out_frame, fps)
        chunks.append(Chunk(len(chunks), r.video, a, b, out_frame, samples, fps, r.from_seg, r.to_seg))
        out_frame += b - a
    if not chunks:
        raise _fail("편집 계획에서 남길 수 있는 구간이 없습니다.")
    if squeezed:
        notices.append("다른 구간과 겹쳐 한 프레임도 남지 않는 구간은 넣지 않았습니다.")

    applied = [
        {**_range_dict(c.video, c.start_frame, c.end_frame, fps, single_video, c.from_seg, c.to_seg),
         "out_start": c.out_start, "out_end": c.out_end}
        for c in chunks
    ]
    return Timeline(fps, chunks, planned, applied, notices, whole)


def _range_dict(video: str, a: int, b: int, fps: Fraction, single_video: str | None,
                from_seg: int | None, to_seg: int | None) -> dict:
    d: dict[str, Any] = {"start": float(Fraction(a) / fps), "end": float(Fraction(b) / fps)}
    if single_video is None:
        d["video"] = video
    if from_seg is not None:
        d["from_seg"], d["to_seg"] = from_seg, to_seg
    return d
