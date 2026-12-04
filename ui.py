#streamlit>=1.66.1
import os
import tempfile
from pathlib import Path

import streamlit as st

from llm_planner import LLMConfig
from pipeline import edit, transcribe_videos
from stt import TranscriptionError, load_model

# ==================================================
# 1. PAGE CONFIG
# ==================================================

st.set_page_config(
    page_title="EditAI Studio",
    page_icon="E",
    layout="wide",
    initial_sidebar_state="expanded"
)


# ==================================================
# 2. SESSION STATE
# ==================================================

if "uploaded_file" not in st.session_state:
    st.session_state.uploaded_file = None

if "messages" not in st.session_state:
    st.session_state.messages = []

if "selected_menu" not in st.session_state:
    st.session_state.selected_menu = "프로젝트 작업실"

# 편집 파이프라인용 상태
for _key, _default in {
    "segments": None,      # STT 대본 (영상당 한 번만 만든다)
    "work_dir": None,      # 업로드 영상과 결과 영상을 두는 임시 폴더
    "video_path": None,
    "video_key": None,     # (파일명, 크기). 영상이 바뀌었는지 확인용
    "pending": None,       # 아직 처리하지 않은 편집 요청
    "llm": {
        "base_url": os.environ.get("AIVID_LLM_BASE_URL", ""),
        "model": os.environ.get("AIVID_LLM_MODEL", ""),
        "api_key": os.environ.get("AIVID_LLM_API_KEY", ""),
    },
}.items():
    st.session_state.setdefault(_key, _default)


# ==================================================
# 2-1. PIPELINE HELPERS
# ==================================================

@st.cache_resource(show_spinner="음성 인식 모델을 불러오는 중... (처음에는 모델을 내려받아 오래 걸릴 수 있어요)")
def get_stt_model():
    return load_model("small")


def get_llm_config():
    c = st.session_state.llm
    try:
        return LLMConfig(base_url=c["base_url"], model=c["model"], api_key=c["api_key"]), None
    except ValueError as e:
        return None, f"LLM 설정이 필요합니다. '설정' 메뉴에서 API 주소와 모델 이름을 입력하세요. ({e})"


def save_upload(uploaded):
    """업로드 파일을 디스크에 저장한다. 같은 파일이면 다시 저장하지 않는다."""
    key = (uploaded.name, uploaded.size)
    if st.session_state.video_key != key:
        work = tempfile.mkdtemp(prefix="aivid-ui-")
        path = os.path.join(work, "source" + Path(uploaded.name).suffix.lower())
        with open(path, "wb") as f:
            f.write(uploaded.getbuffer())
        st.session_state.work_dir = work
        st.session_state.video_path = path
        st.session_state.video_key = key
        st.session_state.segments = None  # 다른 영상이므로 대본을 다시 만든다
    return st.session_state.video_path


def queue_request(text):
    """예시 카드나 입력창의 요청을 대기열에 넣고 화면을 다시 그린다."""
    st.session_state.messages.append({"role": "user", "content": text})
    st.session_state.pending = text
    st.rerun()


def run_request(request):
    """편집 요청 하나를 처리해서 assistant 메시지(dict)를 돌려준다."""
    uploaded = st.session_state.uploaded_file
    if uploaded is None:
        return {"role": "assistant", "content": "먼저 편집할 영상을 첨부해 주세요."}

    cfg, err = get_llm_config()
    if err:
        return {"role": "assistant", "content": err}

    videos = {"video": save_upload(uploaded)}

    if st.session_state.segments is None:
        with st.spinner("음성을 인식하는 중... (영상 길이에 따라 시간이 걸립니다)"):
            try:
                st.session_state.segments = transcribe_videos(videos, get_stt_model())
            except TranscriptionError as e:
                return {"role": "assistant", "content": f"음성 인식에 실패했습니다. {e}"}
            except Exception as e:
                return {"role": "assistant", "content": f"음성 인식 중 오류가 발생했습니다: {e}"}

    n = sum(1 for m in st.session_state.messages if m.get("video")) + 1
    out_path = os.path.join(st.session_state.work_dir, f"result_{n}.mp4")

    bar = st.progress(0.0, text="편집 계획을 만드는 중...")
    result = edit(
        videos, st.session_state.segments, request, cfg, out_path,
        on_progress=lambda p: bar.progress(p.ratio, text=p.message),
    )
    bar.empty()

    if not result.ok:
        return {"role": "assistant", "content": f"편집을 완료하지 못했습니다.\n\n{result.user_message}"}

    r = result.render_outcome
    notes = result.plan_outcome.notices + r.notices
    text = f"편집을 완료했습니다. (결과 {r.duration:.1f}초, 구간 {r.chunk_count}개)"
    if notes:
        text += "\n\n" + "\n".join(f"- {line}" for line in notes)
    return {"role": "assistant", "content": text, "video": r.output_path, "subtitles": r.subtitle_paths}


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

section[data-testid="stSidebar"] [data-testid="stRadio"] label {
    padding: 9px 12px;
    border-radius: 8px;
    color: #D0D0D0;
}

section[data-testid="stSidebar"] [data-testid="stRadio"] label:hover {
    background-color: #292929;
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
.stButton > button {
    border-radius: 9px;
    border: 1px solid #414141;
    background-color: #292929;
    color: #EAEAEA;
    transition: all 0.2s ease;
}

.stButton > button:hover {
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

with st.sidebar:

    st.markdown(
        '<div class="sidebar-brand">EditAI Studio</div>',
        unsafe_allow_html=True
    )

    st.markdown(
        '<div class="sidebar-caption">'
        'AI VIDEO EDITING WORKSPACE'
        '</div>',
        unsafe_allow_html=True
    )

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
        "미디어 라이브러리",
        "편집 히스토리",
        "설정"
    ]

    selected_menu = st.radio(
        "Navigation",
        menu_items,
        index=menu_items.index(
            st.session_state.selected_menu
        ),
        label_visibility="collapsed"
    )

    st.session_state.selected_menu = selected_menu

    st.divider()

    st.markdown(
        """
        <div style="
            font-size:12px;
            color:#777;
            letter-spacing:0.5px;
        ">
            EDITAI STUDIO · BETA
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

    # Video Preview

    if st.session_state.uploaded_file is not None:

        st.markdown("### 첨부된 영상")

        col_video, col_info = st.columns([1.5, 1])

        with col_video:

            st.video(st.session_state.uploaded_file)

        with col_info:

            st.markdown("#### 파일 정보")

            st.metric(
                "파일명",
                st.session_state.uploaded_file.name
            )

            st.metric(
                "파일 크기",
                f"{st.session_state.uploaded_file.size / (1024 * 1024):.2f} MB"
            )

            if st.button(
                "영상 제거",
                use_container_width=True
            ):

                st.session_state.uploaded_file = None
                st.session_state.segments = None
                st.session_state.video_key = None
                st.rerun()

        st.divider()

    # Welcome Screen

    if (
            len(st.session_state.messages) == 0
            and st.session_state.uploaded_file is None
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
                    "원하는 시간 구간을 지정하여 "
                    "불필요한 장면을 제거합니다."
                )

                if st.button(
                    "컷 편집 시작",
                    key="cut_example",
                    use_container_width=True
                ):

                    queue_request(
                        "3초부터 15초까지 구간만 "
                        "잘라서 추출해 줘."
                    )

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

                    queue_request(
                        "영상 전체 오디오를 분석해서 "
                        "자막을 생성해 줘."
                    )

    # Chat History

    for i, message in enumerate(st.session_state.messages):

        with st.chat_message(message["role"]):

            st.markdown(message["content"])

            # 편집 결과 영상과 다운로드 버튼
            result_video = message.get("video")

            if result_video and os.path.isfile(result_video):

                st.video(result_video)

                with open(result_video, "rb") as f:
                    st.download_button(
                        "영상 다운로드",
                        f.read(),
                        file_name="edited.mp4",
                        mime="video/mp4",
                        key=f"dl_mp4_{i}"
                    )

                for kind, sub_path in (message.get("subtitles") or {}).items():

                    if os.path.isfile(sub_path):

                        with open(sub_path, "rb") as f:
                            st.download_button(
                                f"자막 다운로드 (.{kind})",
                                f.read(),
                                file_name=f"edited.{kind}",
                                key=f"dl_{kind}_{i}"
                            )

    # Chat Input + File Attachment

    chat_value = st.chat_input(
        "편집하고 싶은 내용을 입력하세요...",
        accept_file=True,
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

            st.session_state.uploaded_file = attached_files[0]

        # User Prompt

        prompt = chat_value.text.strip()

        if prompt:

            st.session_state.messages.append({
                "role": "user",
                "content": prompt
            })

            st.session_state.pending = prompt

        st.rerun()

    # 대기 중인 편집 요청 처리 (STT -> LLM 계획 -> 렌더링)

    if st.session_state.pending:

        request = st.session_state.pending
        st.session_state.pending = None

        with st.chat_message("assistant"):
            reply = run_request(request)

        st.session_state.messages.append(reply)
        st.rerun()


# ==================================================
# 6. MEDIA LIBRARY
# ==================================================

elif selected_menu == "미디어 라이브러리":

    st.title("미디어 라이브러리")

    st.caption(
        "업로드된 원본 영상과 편집 결과물을 관리합니다."
    )

    if st.session_state.uploaded_file is not None:

        st.markdown("#### 업로드된 미디어")

        st.write(
            st.session_state.uploaded_file.name
        )

        st.video(
            st.session_state.uploaded_file
        )

    else:

        st.info(
            "아직 업로드된 미디어가 없습니다."
        )


# ==================================================
# 7. EDIT HISTORY
# ==================================================

elif selected_menu == "편집 히스토리":

    st.title("편집 히스토리")

    st.caption(
        "지금까지 진행한 영상 편집 요청을 확인합니다."
    )

    if st.session_state.messages:

        for i, message in enumerate(
            st.session_state.messages
        ):

            if message["role"] == "user":

                with st.container(border=True):

                    st.caption(
                        f"EDIT REQUEST {i + 1}"
                    )

                    st.write(
                        message["content"]
                    )

    else:

        st.info(
            "아직 편집 기록이 없습니다."
        )


# ==================================================
# 8. SETTINGS
# ==================================================

elif selected_menu == "설정":

    st.title("설정")

    st.caption(
        "AI 모델 및 편집 환경을 관리합니다."
    )

    st.markdown("#### AI 모델")

    llm = st.session_state.llm

    llm["base_url"] = st.text_input(
        "API 주소 (base_url)",
        llm["base_url"],
        placeholder="https://api.openai.com/v1"
    )

    llm["model"] = st.text_input(
        "모델 이름",
        llm["model"],
        placeholder="사용할 모델 이름을 입력하세요"
    )

    llm["api_key"] = st.text_input(
        "API 키 (로컬 서버면 비워도 됩니다)",
        llm["api_key"],
        type="password",
        placeholder="발급받은 API 키를 붙여넣으세요"
    )

    st.markdown("#### 영상 편집")

    st.selectbox(
        "기본 출력 형식",
        ["MP4"]
    )

    st.selectbox(
        "기본 자막 형식",
        ["ASS", "SRT"]
    )

    st.markdown("#### 시스템")

    st.caption(
        "API 설정은 이 브라우저 세션에만 저장됩니다. "
        "새로고침하면 환경변수(AIVID_LLM_*)의 값으로 돌아갑니다."
    )
