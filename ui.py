#streamlit>=1.66.1
import os
import tempfile
from pathlib import Path

import streamlit as st

import base64
import html
import json
import os
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

try:
    import stt
    from llm_planner import LLMConfig, PlanOutcome, generate_plan, merge_transcripts
    from llm_planner.ass_builder import write_ass, write_ass_files
    from video_editor import RenderOptions, probe, render
    IMPORT_ERROR = None
except Exception as exc:  # 설치가 안 된 패키지 등. 화면에서 안내하고 멈춤
    IMPORT_ERROR = exc

# ==================================================
# 1. PAGE CONFIG
# ==================================================

LOGO_DIR = Path(__file__).resolve().parent / "assets" / "logo"
LOGO_WORDMARK = LOGO_DIR / "aivid-logo.png"
LOGO_MARK = LOGO_DIR / "aivid-mark.png"

st.set_page_config(
    page_title="AIVID",
    page_icon=str(LOGO_MARK) if LOGO_MARK.exists() else None,
    layout="wide",
    initial_sidebar_state="expanded"
)


# ==================================================
# 2. SESSION STATE
# ==================================================

if "messages" not in st.session_state:
    st.session_state.messages = []

if "selected_menu" not in st.session_state:
    st.session_state.selected_menu = "프로젝트 작업실"

# 통합용 설정/프로젝트 저장 위치.
DATA_DIR = Path.home() / "AIVID_projects"
CONFIG_PATH = DATA_DIR / "config.json"


def load_config():
    """저장된 설정을 읽음. 파일이 없거나 깨졌으면 빈 딕셔너리"""
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(base_url, model, api_key, timeout):
    """설정을 파일에 저장함. API 키도 암호화 없이 그대로 저장됨. (성공 여부, 안내 문구)"""
    data = {"base_url": base_url.strip(), "model": model.strip(), "api_key": api_key.strip(), "timeout": float(timeout)}
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)  # 사용자 유저만 읽도록(맥, 리눅스)
        except OSError:
            pass
        tmp.replace(CONFIG_PATH)
    except OSError as exc:
        return False, f"설정을 저장하지 못했습니다. 폴더 권한이나 디스크 공간을 확인해 주세요. ({exc})"
    return True, f"저장했습니다: {CONFIG_PATH}"


_saved_config = load_config()


def default_timeout():
    """응답 대기 시간(초) 기본값: 저장된 설정, 환경변수, 300 순서. 로컬 모델은 응답이 오래 걸려서 넉넉하게 둠"""
    for value in (_saved_config.get("timeout"), os.environ.get("AIVID_LLM_TIMEOUT")):
        try:
            if value not in (None, "") and float(value) > 0:
                return float(value)
        except (TypeError, ValueError):
            pass
    return 300.0

# 통합용 상태. LLM 설정 기본값은 저장된 설정 파일, 없으면 환경변수
_INTEGRATION_DEFAULTS = {
    "work_dir": None,        # 영상 복사본과 결과물을 두는 임시 폴더
    "videos": [],            # 첨부한 영상 목록 [{name, path, size}]. 이름은 계획의 video 값으로 쓰임
    "transcripts": {},       # 영상 이름 -> STT 대본 [{id, start, end, text}]
    "plan_out": None,        # generate_plan의 PlanOutcome (성공한 것)
    "plan_request": None,    # 그 계획을 만든 요청 문구
    "render_result": None,   # render의 RenderOutcome
    "llm_history": [],       # LLM과 주고받은 대화(수정 요청용). generate_plan의 history로 넘김
    "save_name": "",         # 프로젝트 저장 이름 입력값
    "current_project": None, # 지금 작업이 이어지는 저장된 프로젝트 폴더 이름(저장 또는 불러온 뒤)
    "overwrite_ok": None,    # 덮어쓰기 확인을 받은 프로젝트 이름
    "load_notice": None,     # 불러온 직후 작업실에 보여 줄 안내
    "nav_to": None,          # 다음 실행에서 이동할 메뉴(불러오기 후 작업실로)
    "cfg_base_url": _saved_config.get("base_url") or os.environ.get("AIVID_LLM_BASE_URL", ""),
    "cfg_model": _saved_config.get("model") or os.environ.get("AIVID_LLM_MODEL", ""),
    "cfg_api_key": _saved_config.get("api_key") or os.environ.get("AIVID_LLM_API_KEY", ""),
    "cfg_timeout": default_timeout(),
}

for _key, _value in _INTEGRATION_DEFAULTS.items():
    if _key not in st.session_state:
        st.session_state[_key] = _value

if IMPORT_ERROR is not None:
    st.error(
        "필요한 모듈을 불러오지 못했습니다. "
        "리포지토리의 루트에서 실행했는지, requirements.txt 설치를 했는지 확인하세요.\n\n"
        f"{IMPORT_ERROR}"
    )
    st.stop()


# ==================================================
# 2-1. 통합용 헬퍼들
# ==================================================

@st.cache_resource(show_spinner=False)
def get_stt_model():
    """Whisper 모델을 한 번만 불러옴"""
    return stt.load_model("small")


def work_folder():
    """영상 복사본과 결과물을 두는 임시 폴더(세션마다 하나)"""
    folder = st.session_state.work_dir
    if folder is None or not Path(folder).is_dir():
        folder = str(Path(tempfile.mkdtemp(prefix="aivid-ui-")).resolve())
        st.session_state.work_dir = folder
    return Path(folder)


def reset_video():
    """영상 관련 상태와 임시 폴더를 지움. 저장된 프로젝트 폴더는 건드리지 않음"""
    folder = st.session_state.work_dir
    if folder:
        shutil.rmtree(folder, ignore_errors=True)
    st.session_state.work_dir = None
    st.session_state.videos = []
    st.session_state.transcripts = {}
    clear_plan()
    st.session_state.current_project = None  # 다른 영상이면 같은 프로젝트로 보지 않음


def clear_plan():
    """계획, 렌더링 결과, LLM 대화를 지움(영상 구성이 바뀌면 이어서 수정할 수 없음)"""
    for key in ("plan_out", "plan_request", "render_result"):
        st.session_state[key] = None
    st.session_state.llm_history = []


def new_conversation():
    """채팅과 계획, LLM 대화를 비움. 영상과 대본은 그대로 둠"""
    st.session_state.messages = []
    st.session_state.current_project = None  # 비운 대화를 저장 프로젝트에 덮어쓰지 않도록
    clear_plan()


def unique_name(name, taken):
    """같은 이름의 영상이 이미 있으면 (2), (3)을 붙임"""
    if name not in taken:
        return name
    stem, suffix = Path(name).stem, Path(name).suffix
    n = 2
    while f"{stem} ({n}){suffix}" in taken:
        n += 1
    return f"{stem} ({n}){suffix}"


def add_videos(files):
    """첨부한 영상들을 임시 폴더에 저장해 목록에 추가함. 이미 있는 영상(이름과 크기가 같음)은 건너뜀.
    추가된 개수를 돌려줌. 하나라도 추가되면 이전 계획과 대화는 지움
    """
    videos = st.session_state.videos
    added = 0
    for uploaded in files:
        if any(v["origin"] == (uploaded.name, uploaded.size) for v in videos):
            continue
        name = unique_name(uploaded.name, {v["name"] for v in videos})
        path = work_folder() / f"input_{len(videos)}{Path(uploaded.name).suffix.lower() or '.mp4'}"
        path.write_bytes(uploaded.getbuffer())
        videos.append({"name": name, "path": str(path), "size": uploaded.size,
                       "origin": (uploaded.name, uploaded.size)})
        added += 1
    if added:
        had_plan = st.session_state.plan_out is not None
        clear_plan()
        if had_plan:
            add_assistant("영상이 추가되어 이전 편집 계획을 지웠습니다. 요청을 다시 입력해 주세요.")
    return added


def remove_video(name):
    """영상 하나를 목록에서 뺌. 계획과 대화도 지움"""
    st.session_state.videos = [v for v in st.session_state.videos if v["name"] != name]
    st.session_state.transcripts.pop(name, None)
    clear_plan()
    st.session_state.current_project = None
    if not st.session_state.videos:
        reset_video()


def video_paths():
    """{영상이름: 경로}. 첨부한 순서대로"""
    return {v["name"]: v["path"] for v in st.session_state.videos}


def current_transcript():
    """계획 생성에 넘길 대본. 영상이 하나면 그대로, 여러 개면 video가 붙은 합친 대본.
    아직 인식하지 않은 영상이 있으면 None
    """
    videos, per = st.session_state.videos, st.session_state.transcripts
    if not videos or any(v["name"] not in per for v in videos):
        return None
    if len(videos) == 1:
        return per[videos[0]["name"]]
    return merge_transcripts({v["name"]: per[v["name"]] for v in videos})


# --------------------------------------------------
# 프로젝트 저장/불러오기
# --------------------------------------------------

def safe_folder_name(name):
    """프로젝트 이름을 폴더 이름으로 바꿈(경로에 못 쓰는 문자는 _로)"""
    clean = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name or "").strip().strip(".")
    return clean[:80]


def list_projects():
    """저장된 프로젝트 목록(최근 저장 순)"""
    items = []
    if not DATA_DIR.is_dir():
        return items
    for folder in DATA_DIR.iterdir():
        meta = folder / "project.json"
        if not meta.is_file():
            continue
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
            items.append({
                "folder": folder.name,
                "name": data.get("name") or folder.name,
                "saved_at": data.get("saved_at", ""),
                "video_name": ", ".join(
                    v.get("name", "") for v in data.get("videos", []) if isinstance(v, dict)
                ) or data.get("video_name"),
                "requests": sum(1 for m in data.get("messages", []) if m.get("role") == "user"),
            })
        except (OSError, ValueError, AttributeError):
            items.append({"folder": folder.name, "name": folder.name,
                          "saved_at": "(읽을 수 없음)", "video_name": None, "requests": 0})
    return sorted(items, key=lambda x: x["saved_at"], reverse=True)


def save_project(name):
    """채팅 내역, 영상, STT 대본, 마지막 계획을 프로젝트 폴더에 저장함.
    (상태, 안내 문구)를 돌려줌. 상태: ok, confirm(덮어쓰기 확인 필요), error
    """
    name = (name or "").strip()
    folder_name = safe_folder_name(name)
    if not folder_name:
        return "error", "프로젝트 이름을 입력해 주세요."
    if not st.session_state.messages and not st.session_state.videos:
        return "error", "저장할 내용이 없습니다. 영상을 첨부하거나 요청을 먼저 진행해 주세요."

    folder = DATA_DIR / folder_name
    is_current = folder_name == st.session_state.current_project  # 불러오거나 저장한 프로젝트는 바로 덮어씀
    if (folder / "project.json").exists() and not is_current and st.session_state.overwrite_ok != folder_name:
        st.session_state.overwrite_ok = folder_name
        return "confirm", "같은 이름의 프로젝트가 이미 있습니다. 덮어쓰려면 저장을 한 번 더 누르세요."

    out = st.session_state.plan_out
    saved_videos = []
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for i, video in enumerate(st.session_state.videos):
            source = video["path"]
            if not Path(source).is_file():
                continue
            video_file = f"video_{i}" + (Path(source).suffix or ".mp4")
            target = folder / video_file
            if not (target.exists() and target.samefile(source)):
                shutil.copy2(source, target)
            saved_videos.append({"file": video_file, "name": video["name"]})
        keep_files = {v["file"] for v in saved_videos}
        for old in folder.glob("video_*"):  # 예전에 저장한 영상 중 빠진 것은 정리
            if old.name not in keep_files:
                try:
                    old.unlink()
                except OSError:
                    pass
        data = {
            "version": 1,
            "name": name,
            "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "messages": st.session_state.messages,
            "videos": saved_videos,
            "transcripts": {v["name"]: st.session_state.transcripts[v["name"]]
                            for v in saved_videos if v["name"] in st.session_state.transcripts},
            "plan_request": st.session_state.plan_request if out else None,
            "plan": out.plan if out else None,
            "plan_summary": out.summary if out else None,
            "plan_notices": out.notices if out else [],
            "llm_history": st.session_state.llm_history if out else [],
        }
        tmp = folder / "project.json.tmp"
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(folder / "project.json")
    except (OSError, TypeError, ValueError) as exc:
        return "error", f"저장하지 못했습니다. 폴더 권한이나 디스크 공간을 확인해 주세요. ({exc})"

    st.session_state.overwrite_ok = None
    st.session_state.current_project = folder_name
    return "ok", "저장했습니다."


def valid_history(history):
    """저장된 LLM 대화가 user, assistant가 번갈아 나오는 형식인지 확인함"""
    return (
        isinstance(history, list)
        and len(history) % 2 == 0
        and all(isinstance(m, dict) and isinstance(m.get("content"), str) for m in history)
        and [m.get("role") for m in history] == ["user", "assistant"] * (len(history) // 2)
    )


def load_project(folder_name):
    """저장한 프로젝트를 불러옴. (성공 여부, 안내 문구)"""
    folder = DATA_DIR / folder_name
    try:
        data = json.loads((folder / "project.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False, "프로젝트 파일(project.json)이 없습니다. 폴더가 지워졌을 수 있습니다."
    except (OSError, ValueError):
        return False, "프로젝트 파일을 읽을 수 없습니다. project.json이 깨졌을 수 있습니다."

    messages = data.get("messages") if isinstance(data, dict) else None
    valid = isinstance(messages, list) and all(
        isinstance(m, dict) and m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)
        for m in messages
    )
    # 예전 형식(영상 하나: video_file, video_name, transcript)도 읽음
    entries = data.get("videos")
    transcripts = data.get("transcripts")
    if not isinstance(entries, list) and data.get("video_file"):
        entries = [{"file": data["video_file"], "name": data.get("video_name")}]
        transcripts = {entries[0]["name"] or Path(data["video_file"]).name: data.get("transcript")} \
            if data.get("transcript") else {}
    entries = entries if isinstance(entries, list) else []
    transcripts = transcripts if isinstance(transcripts, dict) else {}
    ok_entries = all(isinstance(e, dict) and isinstance(e.get("file"), str) for e in entries)
    ok_transcripts = all(
        isinstance(t, list) and all(isinstance(x, dict) for x in t) for t in transcripts.values()
    )
    if not valid or not ok_entries or not ok_transcripts:
        return False, "프로젝트 파일의 형식이 맞지 않습니다. 저장한 버전이 다르거나 파일이 손상되었습니다."

    reset_video()
    st.session_state.messages = messages
    notice = f"프로젝트 '{data.get('name') or folder_name}'을 불러왔습니다."

    missing = 0
    for entry in entries:
        video = folder / Path(entry["file"]).name
        name = entry.get("name") or video.name
        if video.is_file():
            st.session_state.videos.append({
                "name": name, "path": str(video.resolve()), "size": video.stat().st_size,
                "origin": (name, video.stat().st_size),
            })
            if name in transcripts:
                st.session_state.transcripts[name] = transcripts[name]
        else:
            missing += 1
    if missing:
        notice += (" 저장된 영상 파일을 찾을 수 없습니다. 영상을 다시 첨부해 주세요."
                   " (다시 첨부하면 대본도 새로 만듭니다)")
    elif st.session_state.videos:
        plan = data.get("plan")
        transcript = current_transcript()
        if isinstance(plan, dict) and isinstance(plan.get("keep"), list) and transcript:
            st.session_state.plan_out = PlanOutcome(
                ok=True, plan=plan,
                summary=data.get("plan_summary") if isinstance(data.get("plan_summary"), dict) else None,
                notices=[n for n in data.get("plan_notices", []) if isinstance(n, str)],
            )
            st.session_state.plan_request = data.get("plan_request")
            history = data.get("llm_history")
            if valid_history(history):
                st.session_state.llm_history = history
    st.session_state.current_project = folder_name
    st.session_state.save_name = data.get("name") or folder_name
    return True, notice


def add_assistant(text):
    st.session_state.messages.append({"role": "assistant", "content": text})


def make_config():
    """설정 화면의 값으로 LLMConfig를 만듦. (설정, 오류 문구)"""
    try:
        cfg = LLMConfig(
            base_url=st.session_state.cfg_base_url.strip(),
            model=st.session_state.cfg_model.strip(),
            api_key=st.session_state.cfg_api_key.strip(),
            timeout=float(st.session_state.cfg_timeout),
        )
        return cfg, None
    except ValueError as exc:
        return None, str(exc)


def format_time(seconds):
    minutes, secs = divmod(float(seconds), 60)
    return f"{int(minutes):02d}:{secs:04.1f}"


def format_plan(out):
    """계획 요약을 채팅 문구로 만듦"""
    s = out.summary or {}
    lines = [
        "**편집 계획을 만들었습니다.**",
        "",
        f"- 남기는 구간: {s.get('keep_ranges', '?')}개 "
        f"({s.get('kept_seconds', '?')}초 / 원본 {s.get('original_seconds', '?')}초)",
        f"- 자막 줄: {len(out.plan.get('subtitles') or [])}개",
    ]
    for notice in out.notices:
        lines.append(f"- {notice}")
    lines += ["", "아래에서 계획을 확인하고 '이 계획으로 영상 만들기'를 누르세요."]
    return "\n".join(lines)


_OVERLAY_CSS = (
    "<style>"
    "@keyframes aivid-spin{to{transform:rotate(360deg)}}"
    "@keyframes aivid-pulse{0%,100%{transform:scale(1);opacity:.95}50%{transform:scale(1.12);opacity:1}}"
    "@keyframes aivid-fade{from{opacity:0}to{opacity:1}}"
    ".aivid-overlay{position:fixed;inset:0;z-index:1000000;display:flex;flex-direction:column;"
    "align-items:center;justify-content:center;gap:18px;background:rgba(17,17,17,.86);"
    "backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);animation:aivid-fade .25s ease-out}"
    ".aivid-ring{position:relative;width:96px;height:96px;display:flex;align-items:center;justify-content:center}"
    ".aivid-spin{position:absolute;inset:0;border-radius:50%;border:5px solid rgba(255,255,255,.10);"
    "border-top-color:#FF5C6C;animation:aivid-spin .9s linear infinite}"
    ".aivid-mark{width:44px;height:44px;animation:aivid-pulse 1.6s ease-in-out infinite}"
    ".aivid-title{font-size:21px;font-weight:600;color:#F5F5F5;letter-spacing:-.3px}"
    ".aivid-detail{font-size:14px;color:#A8A8A8;max-width:420px;text-align:center;line-height:1.6}"
    ".aivid-bar{width:300px;height:6px;border-radius:3px;background:rgba(255,255,255,.12);overflow:hidden}"
    ".aivid-bar>div{height:100%;background:#FF5C6C;border-radius:3px;transition:width .3s ease}"
    ".aivid-hint{font-size:12px;color:#6F6F6F;margin-top:6px}"
    "</style>"
)


def _mark_data_uri():
    try:
        return "data:image/png;base64," + base64.b64encode(LOGO_MARK.read_bytes()).decode("ascii")
    except OSError:
        return ""


def show_loading(slot, title, detail="", ratio=None):
    """화면 전체를 덮는 로딩 표시를 slot에 그림. 지울 때는 slot.empty()"""
    mark = _mark_data_uri()
    mark_html = f'<img class="aivid-mark" src="{mark}">' if mark else ""
    bar = ""
    if ratio is not None:
        pct = int(min(max(ratio, 0.0), 1.0) * 100)
        bar = f'<div class="aivid-bar"><div style="width:{pct}%"></div></div>'
    detail_html = f'<div class="aivid-detail">{html.escape(detail)}</div>' if detail else ""
    slot.markdown(
        _OVERLAY_CSS
        + '<div class="aivid-overlay"><div class="aivid-ring"><div class="aivid-spin"></div>'
        + mark_html + "</div>"
        + f'<div class="aivid-title">{html.escape(title)}</div>'
        + detail_html + bar
        + '<div class="aivid-hint">창을 닫거나 새로고침하면 작업이 중단됩니다.</div></div>',
        unsafe_allow_html=True,
    )


def process_request(prompt):
    """요청 한 건 처리: STT(처음 한 번) -> 계획 생성. 결과는 채팅에 추가함"""
    st.session_state.messages.append({"role": "user", "content": prompt})

    videos = st.session_state.videos
    if not videos:
        add_assistant("먼저 영상을 첨부해 주세요. 입력창의 첨부 버튼으로 올릴 수 있습니다.")
        return

    cfg, error = make_config()
    if cfg is None:
        add_assistant(f"LLM 설정이 필요합니다. 설정 메뉴에서 API 주소와 모델 이름을 입력해 주세요.\n\n{error}")
        return

    durations = {}
    for video in videos:
        try:
            durations[video["name"]] = probe(video["path"]).duration
        except Exception as exc:
            prefix = f"'{video['name']}': " if len(videos) > 1 else ""
            add_assistant(prefix + getattr(exc, "user_message", str(exc)))
            return

    # 처리하는 동안 화면 전체를 덮는 로딩 표시를 보여 줌
    slot = st.empty()
    try:
        todo = [v for v in videos if v["name"] not in st.session_state.transcripts]
        for n, video in enumerate(todo, 1):
            where = f" ({n}/{len(todo)})" if len(todo) > 1 else ""
            show_loading(
                slot, "요청을 처리하는 중...",
                f"음성을 분석하는 중입니다{where}. 처음 실행 시 모델 다운로드가 필요해 오래 걸릴 수 있습니다.",
            )
            try:
                st.session_state.transcripts[video["name"]] = stt.transcribe_segments(
                    video["path"], get_stt_model())
            except stt.TranscriptionError as exc:
                prefix = f"'{video['name']}': " if len(videos) > 1 else ""
                add_assistant(f"음성을 분석하지 못했습니다. {prefix}{exc}")
                return
            except Exception as exc:
                add_assistant(f"음성 분석 중 오류가 났습니다. {exc}")
                return

        show_loading(slot, "요청을 처리하는 중...", "AI가 요청을 분석해서 편집 계획을 만들고 있습니다.")
        duration = durations if len(videos) > 1 else next(iter(durations.values()))
        out = generate_plan(
            cfg, prompt, current_transcript(), duration,
            history=st.session_state.llm_history or None,  # 있으면 이전 계획을 이어서 수정
        )
    finally:
        slot.empty()

    if not out.ok:
        add_assistant(out.user_message or "편집 계획을 만들지 못했습니다. 요청을 바꿔서 다시 시도해 주세요.")
        return

    # 실패하면 이전 계획과 대화를 그대로 둠(다시 요청할 수 있게)
    st.session_state.plan_out = out
    st.session_state.plan_request = prompt
    st.session_state.render_result = None
    st.session_state.llm_history = out.history
    add_assistant(format_plan(out))


def run_render():
    """확정한 계획으로 ASS 자막을 만들고 영상을 렌더링함"""
    out = st.session_state.plan_out
    transcript = current_transcript()
    videos = st.session_state.videos
    folder = work_folder()
    multi = len(videos) > 1
    try:
        infos = {v["name"]: probe(v["path"]) for v in videos}
        if multi:
            sizes = {name: (i.width, i.height) for name, i in infos.items()}
            ass = write_ass_files(out.plan, transcript, folder / "subtitles", sizes) or None
        else:
            info = next(iter(infos.values()))
            ass = write_ass(out.plan, transcript, folder / "subtitles.ass", info.width, info.height)
    except Exception as exc:
        st.session_state.render_result = None
        add_assistant(f"자막을 만들지 못했습니다. {getattr(exc, 'user_message', exc)}")
        return

    slot = st.empty()
    shown = {"ratio": -1.0, "message": None}
    show_loading(slot, "영상을 만드는 중...", "준비 중", ratio=0.0)

    def on_progress(p):
        # 화면 갱신이 너무 잦지 않게 1% 이상 바뀔 때만 다시 그림
        ratio = min(max(p.ratio, 0.0), 1.0)
        if ratio - shown["ratio"] >= 0.01 or p.message != shown["message"]:
            shown["ratio"], shown["message"] = ratio, p.message
            show_loading(slot, "영상을 만드는 중...", p.message, ratio=ratio)

    try:
        result = render(
            out.plan, video_paths() if multi else videos[0]["path"],
            transcript=transcript,
            subtitles=ass,
            output=folder / "result.mp4",
            options=RenderOptions(),
            on_progress=on_progress,
        )
    finally:
        slot.empty()
    st.session_state.render_result = result


def show_plan_panel():
    """최근 편집 계획과 렌더링 결과를 보여 줌"""
    out = st.session_state.plan_out
    if out is None:
        return
    result = st.session_state.render_result

    with st.container(border=True):
        st.markdown("**편집 계획**")
        st.caption(f"요청: {st.session_state.plan_request}")
        st.caption("이어서 수정하려면 요청을 입력하세요. 처음부터 다시 시작하려면 왼쪽의 '새 대화'를 누르세요.")
        keep = out.plan["keep"]
        multi = len(st.session_state.videos) > 1
        if multi:
            rows = ["| 번호 | 영상 | 시작 | 끝 | 길이 |", "|:-:|:--|:-:|:-:|:-:|"]
        else:
            rows = ["| 번호 | 시작 | 끝 | 길이 |", "|:-:|:-:|:-:|:-:|"]
        for i, k in enumerate(keep, 1):
            length = float(k["end"]) - float(k["start"])
            source = f" {str(k.get('video', '')).replace('|', '/')} |" if multi else ""
            rows.append(
                f"| {i} |{source} {format_time(k['start'])} | {format_time(k['end'])} | {length:.1f}초 |"
            )
        total = sum(float(k["end"]) - float(k["start"]) for k in keep)
        st.markdown("**남기는 구간**")
        st.markdown("\n".join(rows))
        st.caption(f"합계 {total:.1f}초")

        if result is not None and result.ok:
            st.video(result.output_path)
            st.caption(
                f"결과 {result.duration:.1f}초, 처리 {result.elapsed:.0f}초, "
                f"자막 {'포함' if result.subtitles_burned else '없음'}"
            )
            for notice in result.notices:
                st.caption(notice)
            files = {"mp4": result.output_path, **result.subtitle_paths}
            columns = st.columns(len(files))
            for column, (kind, file_path) in zip(columns, files.items()):
                with column:
                    st.download_button(
                        f"{kind} 받기",
                        data=Path(file_path).read_bytes(),
                        file_name=Path(file_path).name,
                        key=f"download_{kind}",
                        use_container_width=True,
                    )
            return

        if result is not None:
            st.error(result.user_message or "영상을 만들지 못했습니다.")

        if st.button("이 계획으로 영상 만들기", key="run_render", use_container_width=True):
            run_render()
            st.rerun()


# ==================================================
# 3. CUSTOM CSS
# ==================================================

st.markdown("""
<style>

/* Global */
.stApp {
    background-color: #212121;
    color: #ECECEC;
}

[data-testid="stHeader"] {
    background: transparent;
}

[data-testid="stMainBlockContainer"] {
    max-width: 1100px;
    padding-top: 2.5rem;
    padding-bottom: 7rem;
}

h1, h2, h3, h4 {
    color: #F5F5F5;
    letter-spacing: -0.7px;
}

/* Sidebar */
section[data-testid="stSidebar"] {
    background-color: #171717;
    border-right: 1px solid #303030;
}

section[data-testid="stSidebar"] > div {
    padding-top: 2rem;
}

.sidebar-brand {
    font-size: 22px;
    font-weight: 700;
    letter-spacing: -0.8px;
    color: #F5F5F5;
    margin-bottom: 4px;
}

.sidebar-caption {
    font-size: 11px;
    color: #858585;
    letter-spacing: 1px;
    margin-bottom: 25px;
}

section[data-testid="stSidebar"] hr {
    margin: 1rem 0;
}

section[data-testid="stSidebar"] [data-testid="stElementContainer"]:has([data-testid="stRadio"]),
section[data-testid="stSidebar"] [data-testid="stRadio"],
section[data-testid="stSidebar"] [data-testid="stRadio"] > div,
section[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] {
    width: 100% !important;
    align-items: stretch;
}

section[data-testid="stSidebar"] [data-testid="stRadio"] label {
    width: 100%;
    box-sizing: border-box;
    padding: 9px 12px;
    border-radius: 8px;
    color: #D0D0D0;
}

section[data-testid="stSidebar"] [data-testid="stRadio"] label:hover {
    background-color: #292929;
}

/* 메뉴: 동그라미 표시를 숨기고 선택한 항목을 강조 */
section[data-testid="stSidebar"] [data-testid="stRadio"] label > div > div:first-child {
    display: none;
}

section[data-testid="stSidebar"] [data-testid="stRadio"] label[data-selected="true"] {
    background-color: #2F2F2F;
    color: #FFFFFF;
    font-weight: 600;
}

/* Welcome Screen */
.welcome-container {
    text-align: center;
    padding: 105px 20px 40px 20px;
}

.welcome-title {
    font-size: 34px;
    font-weight: 600;
    letter-spacing: -1.3px;
    color: #F5F5F5;
    margin-bottom: 14px;
}

.welcome-description {
    font-size: 15px;
    color: #999999;
    line-height: 1.8;
}

/* Cards */
div[data-testid="stVerticalBlockBorderWrapper"] {
    background-color: #292929;
    border: 1px solid #3A3A3A;
    border-radius: 14px;
}

/* Buttons */
.stButton > button,
.stDownloadButton > button {  /* 다운로드 버튼도 같은 모양 */
    border-radius: 9px;
    border: 1px solid #414141;
    background-color: #292929;
    color: #EAEAEA;
    transition: all 0.2s ease;
}

.stButton > button:hover,
.stDownloadButton > button:hover {
    background-color: #383838;
    border-color: #666666;
    color: white;
}

/* Chat */
[data-testid="stChatMessage"] {
    background-color: transparent;
    border: none;
    padding: 12px 0;
}

[data-testid="stChatInput"] {
    background-color: #2B2B2B;
    border: 1px solid #484848;
    border-radius: 18px;
    padding: 5px;
}

[data-testid="stChatInput"] textarea {
    color: #F5F5F5;
}

[data-testid="stChatInput"] textarea::placeholder {
    color: #888888;
}

/* File Uploader */
[data-testid="stFileUploader"] {
    background-color: #292929;
    border-radius: 12px;
}

/* Metrics */
[data-testid="stMetric"] {
    background-color: #292929;
    padding: 15px;
    border-radius: 10px;
    border: 1px solid #3A3A3A;
}

/* Divider */
hr {
    border-color: #353535;
}

/* Text */
.stCaption {
    color: #929292;
}

/* Hide Streamlit Branding */
#MainMenu {
    visibility: hidden;
}

footer {
    visibility: hidden;
}

</style>
""", unsafe_allow_html=True)


# ==================================================
# 4. SIDEBAR
# ==================================================

if LOGO_WORDMARK.exists() and LOGO_MARK.exists():
    st.logo(str(LOGO_WORDMARK), icon_image=str(LOGO_MARK), size="large")

with st.sidebar:

    # 로고 이미지가 없을 때만 글자로 대신 보여 줌
    if not LOGO_WORDMARK.exists():
        st.markdown(
            '<div class="sidebar-brand">AIVID</div>',
            unsafe_allow_html=True
        )

    st.markdown(
        '<div class="sidebar-caption">'
        'AI VIDEO EDIT'
        '</div>',
        unsafe_allow_html=True
    )

    if st.button(
        "새 대화",
        key="new_conversation",
        icon=":material/add:",
        use_container_width=True,
        help="채팅과 편집 계획을 비우고 처음부터 시작합니다. 영상과 대본은 그대로입니다."
    ):

        new_conversation()
        st.session_state.nav_to = "프로젝트 작업실"
        st.rerun()

    st.divider()

    st.markdown(
        """
        <p style="
            font-size:11px;
            color:#777;
            font-weight:600;
            letter-spacing:1px;
        ">
            WORKSPACE
        </p>
        """,
        unsafe_allow_html=True
    )

    menu_items = [
        "프로젝트 작업실",
        "프로젝트 불러오기",
        "설정"
    ]

    # 메뉴 이동 요청 처리: 라디오는 이미 그려진 뒤에는 값을 바꿀 수 없어서 다음 실행에서 반영함
    if "menu_radio" not in st.session_state:
        st.session_state.menu_radio = st.session_state.selected_menu

    if st.session_state.nav_to:
        st.session_state.menu_radio = st.session_state.nav_to
        st.session_state.nav_to = None

    selected_menu = st.radio(
        "Navigation",
        menu_items,
        key="menu_radio",
        label_visibility="collapsed"
    )

    st.session_state.selected_menu = selected_menu

    st.divider()

    st.markdown(
        """
        <p style="
            font-size:11px;
            color:#777;
            font-weight:600;
            letter-spacing:1px;
        ">
            PROJECT
        </p>
        """,
        unsafe_allow_html=True
    )

    project_slot = st.empty()  # 저장 결과를 반영해서 아래에서 채움

    with st.expander("프로젝트 저장"):

        st.session_state.save_name = st.text_input(
            "프로젝트 이름",
            value=st.session_state.save_name,
            placeholder="프로젝트 이름",
            label_visibility="collapsed"
        )

        if st.button(
            "저장",
            key="save_project",
            use_container_width=True
        ):

            status, message = save_project(st.session_state.save_name)

            if status == "ok":
                st.success(message)
            elif status == "confirm":
                st.warning(message)
            else:
                st.error(message)

    if st.session_state.current_project:
        project_slot.caption(f"현재 프로젝트: {st.session_state.current_project}")
    else:
        project_slot.caption("저장되지 않은 작업")

    st.divider()

    st.markdown(
        """
        <div style="
            font-size:12px;
            color:#777;
            letter-spacing:0.5px;
        ">
            AIVID STUDIO · VER 0.1
        </div>
        """,
        unsafe_allow_html=True
    )


# ==================================================
# 5. PROJECT WORKSPACE
# ==================================================

if selected_menu == "프로젝트 작업실":

    st.markdown(
        """
        <div style="
            font-size:13px;
            color:#999;
            margin-bottom:10px;
        ">
            PROJECT WORKSPACE
        </div>
        """,
        unsafe_allow_html=True
    )

    # 불러오기 안내
    if st.session_state.load_notice:
        st.info(st.session_state.load_notice)
        st.session_state.load_notice = None

    # Video Preview

    if st.session_state.videos:

        # 요청 후에는 접어서 대화가 위로 보이게 함
        videos = st.session_state.videos
        total_mb = sum(v["size"] for v in videos) / (1024 * 1024)
        title = (
            f"첨부된 영상 · {videos[0]['name']} ({total_mb:.1f} MB)"
            if len(videos) == 1
            else f"첨부된 영상 · {len(videos)}개 ({total_mb:.1f} MB)"
        )
        with st.expander(title, expanded=len(st.session_state.messages) == 0):
            for index, video in enumerate(videos):
                col_video, col_info = st.columns([1, 1])

                with col_video:
                    st.video(video["path"])

                with col_info:
                    st.caption(video["name"])
                    st.caption(f"{video['size'] / (1024 * 1024):.2f} MB")

                    if st.button(
                        "영상 제거",
                        icon=":material/delete:",
                        key=f"remove_video_{index}",
                        use_container_width=True
                    ):
                        remove_video(video["name"])
                        st.rerun()

            if len(videos) > 1 and st.button(
                "모두 제거",
                key="remove_all_videos",
                use_container_width=True
            ):
                reset_video()
                st.rerun()

        st.divider()

    # Welcome Screen

    if (
            len(st.session_state.messages) == 0
            and not st.session_state.videos
    ):

        st.html("""
            <div style="
                text-align: center;
                padding: 105px 20px 40px 20px;
            ">
                <div style="
                    font-size: 34px;
                    font-weight: 600;
                    letter-spacing: -1.3px;
                    color: #F5F5F5;
                    margin-bottom: 14px;
                ">
                    무엇을 편집해 드릴까요?
                </div>

                <div style="
                    font-size: 15px;
                    color: #999999;
                    line-height: 1.8;
                ">
                    영상과 원하는 편집 내용을 입력하면<br>
                    AI가 요청을 분석하고 편집 작업을 준비합니다.
                </div>
            </div>
        """)

        st.markdown("#### 시작하기")

        col1, col2 = st.columns(2)

        # Cut Editing Card

        with col1:

            with st.container(border=True):

                st.markdown("**컷 편집 및 트리밍**")

                st.caption(
                    "AI가 자동으로 판단하여 "
                    "불필요한 장면을 제거합니다."
                )

                if st.button(
                    "컷 편집 시작",
                    key="cut_example",
                    use_container_width=True
                ):

                    # 예시 문구를 그대로 요청으로 처리함
                    process_request(
                        "핵심 내용만 남기고 군더더기 구간은 빼 줘"
                    )

                    st.rerun()

        # Subtitle Card

        with col2:

            with st.container(border=True):

                st.markdown("**자동 자막 생성**")

                st.caption(
                    "영상의 음성을 분석하여 "
                    "자동으로 자막을 생성합니다."
                )

                if st.button(
                    "자막 생성 시작",
                    key="subtitle_example",
                    use_container_width=True
                ):

                    # 예시 문구를 그대로 요청으로 처리함
                    process_request(
                        "영상의 모든 구간에 기본 자막을 생성해 줘."
                    )

                    st.rerun()

    # Chat History

    for i, message in enumerate(st.session_state.messages):

        with st.chat_message(message["role"]):

            st.markdown(message["content"])

    # 편집 계획과 렌더링 결과
    show_plan_panel()

    # Chat Input + File Attachment

    chat_value = st.chat_input(
        "편집하고 싶은 내용을 입력하세요...",
        accept_file="multiple",
        file_type=["mp4", "mov", "avi"]
    )

    if chat_value:

        # File Attachment

        attached_files = getattr(
            chat_value,
            "files",
            []
        )

        if attached_files:

            add_videos(attached_files)  # 임시 폴더에 저장하고 영상 목록에 추가

        # User Prompt

        prompt = chat_value.text.strip()

        if prompt:

            # 임시 응답 대신 STT -> 계획 생성을 실행
            process_request(prompt)

    if st.session_state.pending:

        request = st.session_state.pending
        st.session_state.pending = None

        with st.chat_message("assistant"):
            reply = run_request(request)

        st.session_state.messages.append(reply)
        st.rerun()


# ==================================================
# 6. PROJECT LOAD
# ==================================================

elif selected_menu == "프로젝트 불러오기":

    st.title("프로젝트 불러오기")

    st.caption(
        "저장한 채팅 내역과 영상으로 작업을 이어서 진행합니다."
    )

    st.caption(f"저장 위치: {DATA_DIR}")

    projects = list_projects()

    if not projects:

        st.info(
            "저장된 프로젝트가 없습니다. "
            "작업실에서 프로젝트 이름을 입력하고 저장해 보세요."
        )

    for project in projects:

        with st.container(border=True):

            st.markdown(f"**{project['name']}**")

            st.caption(
                f"{project['saved_at']} / 요청 {project['requests']}건 / "
                f"영상: {project['video_name'] or '없음'}"
            )

            if st.button(
                "불러오기",
                key=f"load_{project['folder']}",
                use_container_width=True
            ):

                ok, message = load_project(project["folder"])

                if ok:
                    st.session_state.load_notice = message
                    st.session_state.nav_to = "프로젝트 작업실"
                    st.rerun()
                else:
                    st.error(message)


# ==================================================
# 7. SETTINGS
# ==================================================

elif selected_menu == "설정":

    st.title("설정")

    st.caption(
        "AI 모델 연결 설정을 관리합니다."
    )

    st.markdown("#### AI 모델")

    # OpenAI 호환 API 설정. "설정 저장"을 누르면 파일에도 저장됨
    st.caption(
        "OpenAI 호환 API를 사용합니다. "
        "(OpenAI, Gemini 호환 주소, llama-server 등)"
    )

    st.session_state.cfg_base_url = st.text_input(
        "API 주소 (base_url)",
        value=st.session_state.cfg_base_url
    )

    st.session_state.cfg_model = st.text_input(
        "모델 이름",
        value=st.session_state.cfg_model
    )

    st.session_state.cfg_api_key = st.text_input(
        "API 키",
        value=st.session_state.cfg_api_key,
        type="password"
    )

    st.session_state.cfg_timeout = st.number_input(
        "응답 대기 시간(초)",
        min_value=10.0,
        max_value=1800.0,
        step=30.0,
        value=float(st.session_state.cfg_timeout),
        help="LLM 응답을 기다리는 최대 시간입니다. 로컬 모델은 한 번에 1~5분 걸릴 수 있어 넉넉하게 두세요."
    )

    st.warning(
        "설정 저장을 누르면 API 키를 포함한 값이 이 컴퓨터의 "
        f"{CONFIG_PATH} 파일에 암호화 없이 그대로 저장됩니다. "
        "이 파일을 다른 사람에게 보내거나 외부에 유출하지 마세요. "
        "또한, 다른 앱이 적절한 권한을 가진 경우 설정 파일을 확인 할 수 있습니다."
    )

    if st.button(
        "설정 저장",
        key="save_config"
    ):

        ok, message = save_config(
            st.session_state.cfg_base_url,
            st.session_state.cfg_model,
            st.session_state.cfg_api_key,
            st.session_state.cfg_timeout
        )

        if ok:
            st.success(message)
        else:
            st.error(message)
