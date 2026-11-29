"""편집 계획 검증 및 정규화

LLM 응답 문자열을 받아 "통과 + 정규화된 계획" 또는 "실패 + 오류 목록"으로 변환함.
  - 검증하는 범위: 파싱, 구조, 대본 구간 참조, 순서, 중복, 스타일 값

설계:
  - keep: 시간이 아니라 대본 구간 id 범위 {"from_seg", "to_seg"}로 받음 (LLM이 시간을 지어낼 수 없도록)
  - keep 배열 순서가 재생 순서, 같은 대본 구간은 한 번만 사용 가능
  - 통과한 계획은 정규화됨: keep에 start/end(여러 영상이면 video)가 채워지고,
    자막은 keep 안의 구간만 재생 순서로 나열됨.
  - 스키마에 없는 키: 오류가 아니라 경고(W_UNKNOWN_KEY)이고, 정규화 결과에서는 제거됨
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from .transcript import TranscriptIndex

SCHEMA_VERSION = "1.0"
SUPPORTED_VERSIONS = {SCHEMA_VERSION}
STYLE_KEYS = {"font", "size", "color", "outline", "position", "bold"}
POSITIONS = {"bottom", "top", "middle"}
TOP_KEYS = ("version", "keep", "auto_subtitles", "styles", "subtitles")   # 정규화된 계획의 키와 순서
SUBTITLE_KEYS = ("seg", "text", "style", "marks")
MARK_KEYS = ("match", "style")
KEEP_KEYS = ("from_seg", "to_seg")

_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


@dataclass
class Issue:
    """오류 또는 경고 하나. code는 E_(오류) / W_(경고), path는 계획 안의 위치."""

    code: str
    path: str
    message: str

    def __str__(self) -> str:
        return f"[{self.code}] {self.path}: {self.message}"


@dataclass
class ValidationResult:
    ok: bool
    plan: dict | None = None  # 통과 시 정규화된 계획, 실패 시 None
    errors: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)


def extract_json(raw: str) -> Any:
    """LLM 응답에서 첫 번째 JSON 값을 추출. <think> 블록, 코드펜스, 앞뒤 설명문을 제거함"""
    text = _THINK_RE.sub("", raw).strip()
    fence = _FENCE_RE.search(text)

    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    
    start = text.find("{")
    if start == -1:
        raise ValueError("JSON을 찾을 수 없습니다.")
    obj, _ = json.JSONDecoder().raw_decode(text[start:])
    return obj

# ---------------------------------------------------------------- 내부 도구

def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


class _Report:
    """검증 중 발견한 오류 및 경고를 모아두는 클래스."""

    def __init__(self) -> None:
        self.errors: list[Issue] = []
        self.warnings: list[Issue] = []

    def err(self, code: str, path: str, msg: str) -> None:
        self.errors.append(Issue(code, path, msg))

    def warn(self, code: str, path: str, msg: str) -> None:
        self.warnings.append(Issue(code, path, msg))


@dataclass
class _Top:
    """최상위 필드 4개 묶음"""

    keep: list
    auto: bool
    styles: dict
    subtitles: list


def _spans(text: str, needle: str) -> list[tuple[int, int]]:
    """text 안에서 needle이 나오는 모든 위치 반환 (안겹치게)."""
    out, pos = [], 0
    while (i := text.find(needle, pos)) != -1:
        out.append((i, i + len(needle)))
        pos = i + len(needle)
    return out


# ---------------------------------------------------------------- 단계별 검사

def _check_style(st: Any, path: str, err: Callable[[str, str, str], None], *, allow_position: bool = True) -> None:
    """스타일 객체 1개. mark 안의 인라인 스타일은 줄 전체 속성인 position을 쓸 수 없음."""
    if not isinstance(st, dict):
        err("E_TYPE", path, "스타일은 딕셔너리여야 합니다.")
        return
    allowed = STYLE_KEYS if allow_position else STYLE_KEYS - {"position"}

    for key in st:
        if key not in allowed:
            hint = "mark 안에서는 position을 쓸 수 없습니다(줄 전체 속성). " if key == "position" else ""
            err("E_STYLE_KEY", f"{path}.{key}", f"{hint}지원하지 않는 속성입니다. 지원목록: {sorted(allowed)}")

    if "color" in st and not (isinstance(st["color"], str) and _COLOR_RE.match(st["color"])):
        err("E_STYLE_VALUE", f"{path}.color", "색상은 #RRGGBB 형식이어야 합니다.")
    if "size" in st and not (_is_int(st["size"]) and 8 <= st["size"] <= 200):
        err("E_STYLE_VALUE", f"{path}.size", "크기는 8~200 사이 정수여야 합니다.")
    if "outline" in st and not (_is_num(st["outline"]) and 0 <= st["outline"] <= 20):
        err("E_STYLE_VALUE", f"{path}.outline", "외곽선은 0~20 사이 숫자여야 합니다.")
    if "position" in st and allow_position and st["position"] not in POSITIONS:
        err("E_STYLE_VALUE", f"{path}.position", f"위치는 다음 항목 중 하나여야 합니다: {sorted(POSITIONS)}")
    if "bold" in st and not isinstance(st["bold"], bool):
        err("E_STYLE_VALUE", f"{path}.bold", "볼드는 true/false여야 합니다.")
    if "font" in st and not (isinstance(st["font"], str) and st["font"].strip()):
        err("E_STYLE_VALUE", f"{path}.font", "비어 있지 않은 문자열이어야 합니다.")


def _warn_unknown(obj: dict, allowed: tuple, path: str, rep: _Report) -> None:
    extra = [k for k in obj if k not in allowed]
    if extra:
        rep.warn("W_UNKNOWN_KEY", path, f"알려지지 않은 키 {extra}를 무시합니다.")


def _read_top_level(plan: dict, rep: _Report) -> _Top:
    _warn_unknown(plan, TOP_KEYS, "$", rep)
    if plan.get("version") not in SUPPORTED_VERSIONS:
        rep.err("E_VERSION", "version", f"지원 버전: {sorted(SUPPORTED_VERSIONS)}")

    keep = plan.get("keep")
    if not isinstance(keep, list) or not keep:
        rep.err("E_KEEP_MISSING", "keep", "keep은 비어 있지 않은 리스트이어야 합니다.")
        keep = []

    auto = plan.get("auto_subtitles", False)
    if not isinstance(auto, bool):
        rep.err("E_TYPE", "auto_subtitles", "자동 자막은 true/false여야 합니다.")
        auto = False

    styles = plan.get("styles", {})
    if not isinstance(styles, dict):
        rep.err("E_TYPE", "styles", "styles는 딕셔너리여야 합니다.")
        styles = {}

    subtitles = plan.get("subtitles", [])
    if not isinstance(subtitles, list):
        rep.err("E_TYPE", "subtitles", "subtitles는 리스트이어야 합니다.")
        subtitles = []
    return _Top(keep, auto, styles, subtitles)


def _resolve_keep(keep: list, idx: TranscriptIndex, rep: _Report) -> tuple[list[dict], dict[int, int], bool]:
    """keep(구간 id 범위)을 검사하고 원본 영상의 시간으로 바꿈"""

    used: dict[int, int] = {}
    resolved: list[dict] = []
    ok = bool(keep)

    for i, k in enumerate(keep):
        p = f"keep[{i}]"
        if not isinstance(k, dict) or not _is_int(k.get("from_seg")) or not _is_int(k.get("to_seg")):
            rep.err("E_TYPE", p, "from_seg/to_seg는 정수여야 합니다.")
            ok = False
            continue
        
        _warn_unknown(k, KEEP_KEYS, p, rep)
        f, t = k["from_seg"], k["to_seg"]
        missing = [x for x in (f, t) if x not in idx.position]
        if missing:
            rep.err("E_SEG_REF", p, f"존재하지 않는 대본 구간 id: {missing}")
            ok = False
            continue
        
        a, b = idx.position[f], idx.position[t]
        if a > b:
            rep.err("E_ORDER", p, f"from_seg({f})는 to_seg({t})보다 앞에 있어야 합니다.")
            ok = False
            continue
        
        if idx.multi_video:
            videos = {idx.segments[j]["video"] for j in range(a, b + 1)}
            if len(videos) > 1:
                rep.err("E_VIDEO_MIX", p, f"한 keep 범위는 한 영상 안에서만 지정할 수 있습니다({sorted(videos)}에 걸침).")
                ok = False
                continue
            
        clash = [j for j in range(a, b + 1) if j in used]
        if clash:
            ids = [idx.segments[j]["id"] for j in clash][:5]
            rep.err("E_OVERLAP", p, f"구간 id {ids}이(가) keep[{used[clash[0]]}]과 겹칩니다.")
            ok = False
            continue
        
        for j in range(a, b + 1):
            used[j] = i
        entry = {"from_seg": f, "to_seg": t, "start": idx.segments[a]["start"], "end": idx.segments[b]["end"]}
        if idx.multi_video:
            entry["video"] = idx.segments[a]["video"]
        resolved.append(entry)

    return resolved, used, ok


def _check_marks(marks: list, effective: str, styles: dict, path: str, rep: _Report) -> None:
    """한 자막의 marks. match는 최종 자막 문구 안에 있어야 하며, 나오는 곳 전부에 적용."""
    mark_spans: list[list[tuple[int, int]]] = []

    for j, m in enumerate(marks):
        mp = f"{path}.marks[{j}]"
        if not isinstance(m, dict) or not isinstance(m.get("match"), str) or not m["match"]:
            rep.err("E_MARK", mp, "match는 비어 있지 않은 문자열이어야 합니다.")
            continue
        
        _warn_unknown(m, MARK_KEYS, mp, rep)
        spans = _spans(effective, m["match"])
        if not spans:
            rep.err("E_MARK_MATCH", mp, f"자막 텍스트에 '{m['match']}'가 없습니다.")
        mark_spans.append(spans)

        st = m.get("style")
        if isinstance(st, str):  # styles의 이름
            if st not in styles:
                rep.err("E_STYLE_REF", f"{mp}.style", f"styles에 정의되지 않은 스타일입니다: {st!r}")
            elif isinstance(styles[st], dict) and "position" in styles[st]:
                rep.warn("W_MARK_POSITION", f"{mp}.style", f"스타일 {st!r}의 position은 mark에서 무시됩니다.")
        elif isinstance(st, dict):  # 인라인 스타일
            _check_style(st, f"{mp}.style", rep.err, allow_position=False)
        else:
            rep.err("E_STYLE_REF", f"{mp}.style", "styles의 이름 또는 인라인 스타일 딕셔너리여야 합니다.")
    # 같은 자막 안에서 mark 위치가 겹치면 뒤의 mark가 우선하고 경고
    for x in range(len(mark_spans)):
        for y in range(x + 1, len(mark_spans)):
            if any(s1 < e2 and s2 < e1 for s1, e1 in mark_spans[x] for s2, e2 in mark_spans[y]):
                rep.warn("W_MARK_OVERLAP", f"{path}.marks", "mark 범위가 겹칩니다.")
                return


def _check_subtitles(
    subtitles: list, styles: dict, idx: TranscriptIndex, used: dict[int, int], keep_ok: bool, rep: _Report
) -> None:
    seen: set[int] = set()
    for i, sub in enumerate(subtitles):
        p = f"subtitles[{i}]"
        if not isinstance(sub, dict):
            rep.err("E_TYPE", p, "자막은 딕셔너리여야 합니다.")
            continue
        
        seg = sub.get("seg")
        if not _is_int(seg) or seg not in idx.position:
            rep.err("E_SEG_REF", f"{p}.seg", f"존재하지 않는 대본 구간 id: {seg!r}")
            continue
        
        if seg in seen:
            rep.err("E_SEG_DUP", f"{p}.seg", f"같은 구간 id 중복됨: {seg}")
            continue
        seen.add(seg)

        _warn_unknown(sub, SUBTITLE_KEYS, p, rep)
        text = sub.get("text")
        if text is not None and not (isinstance(text, str) and text.strip()):
            rep.err("E_TEXT", f"{p}.text", "null이거나 비어 있지 않은 문자열이어야 합니다.")
            continue
        
        effective = text if text is not None else idx.text(seg)  # null이면 대본 문구 그대로
        marks = sub.get("marks", [])
        if not isinstance(marks, list):
            rep.err("E_TYPE", f"{p}.marks", "marks는 리스트이어야 합니다.")
            marks = []
        _check_marks(marks, effective, styles, p, rep)

        if "style" in sub and not (isinstance(sub["style"], str) and sub["style"] in styles):
            rep.err("E_STYLE_REF", f"{p}.style", f"styles에 정의되지 않은 스타일: {sub['style']!r}")

        if keep_ok and idx.position[seg] not in used:
            rep.warn("W_SUB_OUTSIDE_KEEP", p, f"구간 {seg}은 keep에 포함되어 있지 않음.")


def _normalize(plan: dict, top: _Top, resolved_keep: list[dict], idx: TranscriptIndex) -> dict:
    """keep에 시간, 자막은 keep 안의 구간만 재생 순서로, 스키마의 키만."""
    explicit: dict[int, dict] = {}
    for sub in copy.deepcopy(top.subtitles):
        clean = {k: sub[k] for k in SUBTITLE_KEYS if k in sub}
        clean.setdefault("text", None)
        clean["marks"] = [{k: m[k] for k in MARK_KEYS if k in m} for m in sub.get("marks", [])]
        explicit[sub["seg"]] = clean

    # 명시한 항목은 그대로, auto_subtitles면 나머지 구간에 기본 자막. keep에 없으면 버림.
    subtitles = []
    for k in resolved_keep:
        for j in range(idx.position[k["from_seg"]], idx.position[k["to_seg"]] + 1):
            sid = idx.segments[j]["id"]
            if sid in explicit:
                subtitles.append(explicit[sid])
            elif top.auto:
                subtitles.append({"seg": sid, "text": None, "marks": []})

    return {
        "version": plan["version"],
        "keep": resolved_keep,
        "auto_subtitles": top.auto,
        "styles": copy.deepcopy(top.styles),
        "subtitles": subtitles,
    }


# ---------------------------------------------------------------- 공개 함수

def validate_plan(raw: str, transcript: list[dict] | TranscriptIndex) -> ValidationResult:
    """LLM 응답을 검증한다."""
    idx = transcript if isinstance(transcript, TranscriptIndex) else TranscriptIndex(transcript)
    rep = _Report()

    try:
        plan = extract_json(raw)
    except (ValueError, json.JSONDecodeError) as e:
        rep.err("E_PARSE", "$", f"JSON 파싱 실패: {e}")
        return ValidationResult(False, None, rep.errors, rep.warnings)
    if not isinstance(plan, dict):
        rep.err("E_TYPE", "$", "JSON 최상위는 object여야 함.")
        return ValidationResult(False, None, rep.errors, rep.warnings)

    top = _read_top_level(plan, rep)
    resolved_keep, used, keep_ok = _resolve_keep(top.keep, idx, rep)
    for name, st in top.styles.items():
        _check_style(st, f"styles.{name}", rep.err)
    _check_subtitles(top.subtitles, top.styles, idx, used, keep_ok, rep)

    if rep.errors:
        return ValidationResult(False, None, rep.errors, rep.warnings)
    
    return ValidationResult(True, _normalize(plan, top, resolved_keep, idx), rep.errors, rep.warnings)
