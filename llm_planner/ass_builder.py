"""ASS 자막 생성: 편집 계획의 자막(문구, 스타일, 단어 강조)을 ASS 파일로 만듦

video_editor.render의 subtitles 입력으로 넘길 ASS를 만드는 모듈
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Optional

BASE_SHORT_SIDE = 720                  # 스타일 크기의 기준(영상 짧은 변, 픽셀), 실제 해상도 아님
DEFAULT_FONT = "Pretendard"            # 기본 글꼴

_STYLE_KEYS = ("font", "size", "color", "outline", "position", "bold")
_DEFAULTS = {"size": 48, "color": "#FFFFFF", "outline": 3, "position": "bottom", "bold": False}
_ALIGNMENT = {"bottom": 2, "middle": 5, "top": 8}
_FULLWIDTH = {"\\": "\uff3c", "{": "\uff5b", "}": "\uff5d"}  # 역슬래시와 중괄호를 바꿀 전각 문자(U+FF3C, U+FF5B, U+FF5D)
_OUTLINE_COLOR = "&H00000000"
_BACK_COLOR = "&H80000000"
_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{styles}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _bgr(color: str) -> str:
    """"#RRGGBB"를 ASS의 BBGGRR로 바꿈"""
    c = color.lstrip("#").upper()
    return c[4:6] + c[2:4] + c[0:2]


def _time(seconds: float) -> str:
    """초를 ASS 시각(H:MM:SS.cc)으로 바꿈"""
    cs = max(0, int(round(seconds * 100)))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _font(name: Any) -> str:
    """글꼴 이름에서 ASS 구문을 깨는 문자를 뺌"""
    clean = re.sub(r"[\\{},]", "", name).strip() if isinstance(name, str) else ""
    return clean or DEFAULT_FONT


def _escape(text: str) -> str:
    """자막 문구를 ASS 문구로 바꿈. 태그로 읽히는 문자(역슬래시, 중괄호)는 전각 문자로, 줄바꿈은 \\N으로 바꿈"""
    for ch, wide in _FULLWIDTH.items():
        text = text.replace(ch, wide)
    return text.replace("\r\n", "\\N").replace("\n", "\\N").replace("\r", "\\N")


def _spans(text: str, needle: str) -> list[tuple[int, int]]:
    """text 안에서 needle이 나오는 모든 위치(겹치지 않게)"""
    out, pos = [], 0
    while needle and (i := text.find(needle, pos)) != -1:
        out.append((i, i + len(needle)))
        pos = i + len(needle)
    return out


def _pick(style: Any, *, position: bool) -> dict:
    """스타일 딕셔너리에서 지원하는 속성만 뽑음. mark에서는 position을 뺌"""
    if not isinstance(style, dict):
        return {}
    return {k: v for k, v in style.items() if k in _STYLE_KEYS and (position or k != "position")}


def _style_line(name: str, st: dict, scale: float, width: int, height: int) -> str:
    """ASS Style 줄 하나. st에는 모든 속성이 있어야 함"""
    color = _bgr(st["color"])
    size = max(1, round(st["size"] * scale))
    outline = round(st["outline"] * scale, 1)
    bold = -1 if st["bold"] else 0
    margin_lr = round(width * 0.05)
    margin_v = round(height * 0.06)
    return (f"Style: {name},{_font(st.get('font'))},{size},&H00{color},&H00{color},{_OUTLINE_COLOR},{_BACK_COLOR},"
            f"{bold},0,0,0,100,100,0,0,1,{outline:g},0,{_ALIGNMENT[st['position']]},{margin_lr},{margin_lr},{margin_v},1")


def _tags(ov: dict, scale: float) -> str:
    """mark 한 구간에 붙일 ASS 덮어쓰기 태그"""
    out = ""
    if "font" in ov:
        out += f"\\fn{_font(ov['font'])}"
    if "size" in ov:
        out += f"\\fs{max(1, round(ov['size'] * scale))}"
    if "bold" in ov:
        out += "\\b1" if ov["bold"] else "\\b0"
    if "color" in ov:
        out += f"\\c&H{_bgr(ov['color'])}&"
    if "outline" in ov:
        out += f"\\bord{round(ov['outline'] * scale, 1):g}"
    return out


def _text(text: str, marks: list, styles: dict, scale: float) -> str:
    """marks를 반영한 ASS 문구. match가 나오는 모든 위치에 적용하고, 겹치면 뒤의 mark가 속성별로 덮어 씀"""
    per_char: list[dict] = [{} for _ in text]
    for m in marks:
        if not isinstance(m, dict) or not isinstance(m.get("match"), str):
            continue
        st = m.get("style")
        ov = _pick(styles.get(st) if isinstance(st, str) else st, position=False)
        if not ov:
            continue
        for a, b in _spans(text, m["match"]):
            for i in range(a, b):
                per_char[i] = {**per_char[i], **ov}

    out, prev, i = [], False, 0
    while i < len(text):
        j = i
        while j < len(text) and per_char[j] == per_char[i]:
            j += 1
        ov = per_char[i]
        if ov:
            out.append("{" + ("\\r" if prev else "") + _tags(ov, scale) + "}")
        elif prev:
            out.append("{\\r}")
        out.append(_escape(text[i:j]))
        prev = bool(ov)
        i = j
    if prev:
        out.append("{\\r}")
    return "".join(out)


def _build(plan: dict, transcript: list[dict], width: int, height: int,
           video: Optional[str], font: str) -> tuple[str, int]:
    """ASS 텍스트와 자막 줄 수"""
    if not (isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0):
        raise ValueError("width, height는 양의 정수여야 합니다. video_editor.probe()의 값을 넘기세요.")
    if not isinstance(plan, dict):
        raise ValueError("편집 계획이 딕셔너리가 아닙니다.")
    segs = {s["id"]: s for s in transcript}
    styles = plan.get("styles") if isinstance(plan.get("styles"), dict) else {}
    scale = min(width, height) / BASE_SHORT_SIDE
    base = {**_DEFAULTS, "font": font, **_pick(styles.get("default"), position=True)}

    used: dict[str, str] = {}   # 계획의 스타일 이름 -> ASS 스타일 이름
    style_lines = [_style_line("Default", base, scale, width, height)]
    lines: list[tuple[float, float, str]] = []

    for sub in plan.get("subtitles") or []:
        seg = segs.get(sub.get("seg"))
        if seg is None:
            raise ValueError(f"대본에 없는 구간 id입니다: {sub.get('seg')!r}. generate_plan에 넘긴 대본을 넘겨주세요.")
        if video is not None and seg.get("video") != video:
            continue
        text = sub.get("text") if sub.get("text") is not None else seg["text"]
        if not str(text).strip():
            continue

        name = "Default"
        line_style = sub.get("style")
        if isinstance(line_style, str) and isinstance(styles.get(line_style), dict):
            if line_style not in used:
                used[line_style] = f"S{len(used) + 1}"
                merged = {**base, **_pick(styles[line_style], position=True)}
                style_lines.append(_style_line(used[line_style], merged, scale, width, height))
            name = used[line_style]

        start, end = float(seg["start"]), float(seg["end"])
        if round(end * 100) <= round(start * 100):
            end = start + 0.01
        body = _text(str(text), sub.get("marks") or [], styles, scale)
        lines.append((start, end, f"Dialogue: 0,{_time(start)},{_time(end)},{name},,0,0,0,,{body}"))

    lines.sort(key=lambda x: (x[0], x[1]))
    head = _HEADER.format(width=width, height=height, styles="\n".join(style_lines))
    return head + "\n".join(x[2] for x in lines) + ("\n" if lines else ""), len(lines)


def build_ass(plan: dict, transcript: list[dict], width: int, height: int, *,
              video: Optional[str] = None, font: str = DEFAULT_FONT) -> str:
    """편집 계획의 자막을 ASS 텍스트로 만듦
      plan: generate_plan의 out.plan(정규화된 계획)
      transcript: generate_plan에 넘긴 대본 (여러 영상이면 merge_transcripts의 결과)
      width, height: 영상 크기
      video: 여러 영상일 때 이 영상의 자막만 만듦. 영상이 하나면 생략
      font: styles에 font가 없을 때 쓸 글꼴 (영상을 만드는 컴퓨터에 있어야 함)
    """
    return _build(plan, transcript, width, height, video, font)[0]


def write_ass(plan: dict, transcript: list[dict], path: str | os.PathLike, width: int, height: int, *,
              video: Optional[str] = None, font: str = DEFAULT_FONT) -> Optional[str]:
    """ASS 파일을 저장하고 경로를 돌려줌. 자막 줄이 하나도 없으면 만들지 않고 None"""
    text, count = _build(plan, transcript, width, height, video, font)
    if not count:
        return None
    Path(path).write_text(text, encoding="utf-8-sig", newline="")
    return str(path)


def write_ass_files(plan: dict, transcript: list[dict], folder: str | os.PathLike,
                    sizes: dict[str, tuple[int, int]], *, font: str = DEFAULT_FONT) -> dict[str, str]:
    """영상이 여러 개일 때 영상 이름별 ASS 파일을 만들고 {"영상이름": 경로}를 돌려줌
      sizes: {"영상이름": (width, height)}
      자막 줄이 없는 영상은 결과에 들어가지 않음(render의 subtitles에 그대로 넘기면 됨)
    """
    Path(folder).mkdir(parents=True, exist_ok=True)
    out: dict[str, str] = {}
    for i, (name, (w, h)) in enumerate(sizes.items()):
        safe = re.sub(r"[^\w.-]", "_", name)
        path = write_ass(plan, transcript, Path(folder) / f"{i}_{safe}.ass", w, h, video=name, font=font)
        if path:
            out[name] = path
    return out
