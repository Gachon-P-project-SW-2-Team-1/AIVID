"""정규화된 편집 계획 + 대본 -> 영상별 ASS 자막 파일 (시간은 원본 영상 기준).

video_editor.render()는 완성된 ASS 파일만 받는다. 계획의 styles/subtitles/marks를
ASS로 바꾸는 일은 이 모듈이 맡는다. 컷 이후의 시간 변환은 render()가 알아서 한다.
"""
import platform
import re
from pathlib import Path

from video_editor import subtitles as subs

# 자막 글꼴 이름. assets/fonts/ 에 글꼴 파일을 넣었다면 그 글꼴의 "패밀리 이름"으로 바꿀 것.
FONT = {"Windows": "Malgun Gothic", "Darwin": "Apple SD Gothic Neo"}.get(platform.system(), "NanumGothic")

BASE = {"font": FONT, "size": 48, "color": "#FFFFFF", "outline": 3, "position": "bottom", "bold": False}
ALIGN = {"bottom": 2, "middle": 5, "top": 8}
REF_H = 1080  # 계획의 size 값이 기준으로 삼는 화면 높이

HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{styles}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _bgr(color):
    """"#FFE600" -> "00E6FF" (ASS 색상은 BGR 순서)"""
    return f"{color[5:7]}{color[3:5]}{color[1:3]}".upper()


def _safe(name):
    return "Default" if name == "default" else "S_" + re.sub(r"[^0-9A-Za-z가-힣_]", "_", name)


def _style_line(name, st):
    return (
        f"Style: {name},{st['font']},{st['size']},&H00{_bgr(st['color'])},&H000000FF,&H00000000,&H00000000,"
        f"{-1 if st['bold'] else 0},0,0,0,100,100,0,0,1,{st['outline']},0,{ALIGN[st['position']]},20,20,40,1"
    )


def _tags(st):
    """mark에 쓰는 덮어쓰기 태그. position은 줄 전체 속성이라 쓰지 않는다."""
    t = ""
    if "color" in st:
        t += f"\\c&H{_bgr(st['color'])}&"
    if "bold" in st:
        t += "\\b1" if st["bold"] else "\\b0"
    if "size" in st:
        t += f"\\fs{st['size']}"
    if "outline" in st:
        t += f"\\bord{st['outline']}"
    if "font" in st:
        t += f"\\fn{st['font']}"
    return t


def _esc(s):
    return s.replace("{", "").replace("}", "").replace("\n", "\\N")


def _text(text, marks, styles):
    per = [None] * len(text)
    for m in marks:  # 뒤의 mark가 우선 (validator 규칙과 같음)
        st = styles.get(m["style"], {}) if isinstance(m["style"], str) else m["style"]
        tags, i = _tags(st), 0
        while (i := text.find(m["match"], i)) != -1:
            for j in range(i, i + len(m["match"])):
                per[j] = tags
            i += len(m["match"])
    out, k = [], 0
    while k < len(text):
        e = k
        while e < len(text) and per[e] == per[k]:
            e += 1
        run = _esc(text[k:e])
        out.append(f"{{{per[k]}}}{run}{{\\r}}" if per[k] else run)
        k = e
    return "".join(out)


def build_ass_files(plan, segments, sizes, out_dir):
    """plan: 정규화된 계획, segments: 대본, sizes: {영상이름: (너비, 높이)}.

    반환: {영상이름: ASS 경로}. 영상이 하나면 키는 None. 자막이 없으면 빈 dict.
    """
    by_id = {s["id"]: s for s in segments}
    plan_styles = plan.get("styles", {})
    default = {**BASE, **plan_styles.get("default", {})}
    named = {n: {**default, **st} for n, st in plan_styles.items() if n != "default"}
    style_lines = "\n".join([_style_line("Default", default)] + [_style_line(_safe(n), s) for n, s in named.items()])

    events = {}
    for sub in plan.get("subtitles", []):
        s = by_id[sub["seg"]]
        text = sub["text"] if sub.get("text") is not None else s["text"]
        style = _safe(sub["style"]) if sub.get("style") else "Default"
        events.setdefault(s.get("video"), []).append(
            f"Dialogue: 0,{subs.format_ass_time(s['start'])},{subs.format_ass_time(s['end'])},{style},,0,0,0,,"
            + _text(text, sub.get("marks", []), plan_styles)
        )

    paths = {}
    for n, (video, lines) in enumerate(events.items()):
        w, h = sizes.get(video) or next(iter(sizes.values()))
        path = Path(out_dir) / f"subs_{n}.ass"
        head = HEADER.format(w=round(REF_H * w / h), h=REF_H, styles=style_lines)
        path.write_text(head + "\n".join(lines) + "\n", encoding="utf-8")
        paths[video] = str(path)
    return paths
