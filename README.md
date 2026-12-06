# AIVID
Gachon Univ P-Practical Project (60000_103) SW(02) Team 1 

자연어로 영상 편집을 요청하면 AI가 편집 계획을 만들고, 계획을 확인한 뒤 컷 편집과 자막이 들어간 영상을 만들어 주는 영상 편집 어시스턴트입니다.

## 주요 기능

- **자연어 편집 요청**: 구간 삭제와 남기기, 순서 바꾸기, 특정 주제나 키워드가 나오는 부분만 추출
- **자막**: 음성 인식 결과로 자막 생성, 문구 수정, 강조(색, 굵기, 크기), 위치와 스타일 지정
- **편집 계획 확인**: 영상을 만들기 전에 남길 구간을 표로 확인하고, 요청을 이어서 입력해 계획을 수정
- **여러 영상 합치기**: 영상 여러 개를 첨부해 한 번에 편집
- **결과 내보내기**: 편집된 mp4와 자막 파일(ass, srt) 다운로드
- **프로젝트 저장과 불러오기**: 채팅, 영상, 대본, 마지막 계획을 저장하고 이어서 작업
- **로컬 우선**: 음성 인식은 내 컴퓨터에서 실행하고, LLM은 OpenAI 호환 API라면 클라우드와 로컬 서버(llama.cpp 등)를 모두 사용 가능

## 동작 방식

```mermaid
flowchart LR
    A[영상 + 편집 요청] --> B[로컬 음성 인식<br/>faster-whisper]
    B --> C[LLM 편집 계획 생성<br/>llm_planner]
    C --> D[계획 검증]
    D --> E[계획 확인<br/>UI]
    E --> F[ASS 자막 생성]
    F --> G[FFmpeg 렌더링<br/>video_editor]
    G --> H[mp4 / ass / srt]
```

LLM에는 영상 파일이 아니라 **음성 인식 결과(텍스트)와 요청 문장**만 전달합니다. LLM의 응답은 형식과 시간 범위를 검증한 뒤에만 사용하며, 검증에 실패하면 원인을 알려 주고 다시 요청합니다.

이러한 구조를 통해 API 모델 사용시에도 최대한의 프라이버시와 최소 비용을 목표로 합니다.   
로컬 LLM 사용시에도 성능과 처리 속도, 프라이버시의 균형을 잡습니다.
## 요구 사항

- Python 3.11 ~ 3.14 (3.15 이상은 음성 인식 라이브러리가 아직 지원하지 않습니다. 간편 실행은 맞는 버전이 없으면 설치를 시도합니다.)
- FFmpeg (자막을 영상에 넣으려면 자막 필터(libass)와 libx264가 포함된 빌드)
- 인터넷 연결: 첫 실행 때 Whisper 모델을 내려받고, 클라우드 LLM을 쓰는 경우 API 호출에 필요
- LLM 서버 또는 API 키 (OpenAI 호환 API)

## 설치와 실행

### 간편 실행 (권장)

저장소를 받은 뒤 실행 파일을 더블클릭합니다.

- macOS: `AIVID.command` (처음에는 우클릭 > 열기가 필요할 수 있습니다)
- Windows: `AIVID.bat`

실행기가 다음을 자동으로 처리합니다: `.venv` 생성과 패키지 설치(맞는 Python이 없으면 macOS는 `brew`, Windows는 `winget`으로 설치 시도), FFmpeg 확인(없으면 macOS는 `brew`, Windows는 `winget`으로 설치 시도, 설치 도구가 없으면 안내 표시), 빈 포트 찾기, 서버 실행과 앱 창 열기. 창을 닫거나 `Ctrl+C`를 누르면 서버가 종료됩니다. 터미널에서는 `python3 launcher.py`로도 실행할 수 있습니다.

### 수동 실행

```sh
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
python -m pip install -r requirements.txt
streamlit run ui.py
```

### FFmpeg

| OS | 설치 |
|---|---|
| macOS | `brew install ffmpeg-full` (기본 `ffmpeg`에는 자막 필터가 없습니다) |
| Windows | `winget install --id Gyan.FFmpeg -e` |

설치 확인: `python -m video_editor check`. 찾는 순서는 환경변수 `AIVID_FFMPEG`, `video_editor/bin/` 또는 `bin/`, ffmpeg-full 설치 경로, `PATH`입니다. 자막 글꼴은 저장소에 포함된 Pretendard(`assets/fonts/`)를 사용합니다.

## LLM 설정

앱의 **설정** 메뉴에서 입력합니다. 값은 `~/AIVID_projects/config.json`에 저장되며 **API 키가 평문으로 저장**됩니다.  공용 컴퓨터나, 공유 드라이브에서 실행시 주의하세요.
| 항목 | 설명 |
|---|---|
| API 주소 | OpenAI 호환 서버 주소(보통 `/v1`로 끝남) |
| 모델 이름 | 사용할 모델 (로컬이면 임의 값) |
| API 키 | 로컬 서버면 비워도 됨 |
| 응답 대기 시간 | 기본 300초 |


## 사용 방법

1. **작업실**의 입력창에서 영상(mp4, mov, avi)을 첨부합니다. 여러 개를 함께 첨부할 수 있습니다.
2. 편집 요청을 입력합니다. 처음에는 음성 인식 때문에 영상 길이에 비례하여 시간이 걸리며, 이후 요청은 결과를 재사용합니다.
3. 만들어진 **편집 계획**(남기는 구간 표)을 확인합니다. 마음에 들지 않으면 "마지막 구간은 빼줘"처럼 이어서 요청하면 계획이 수정됩니다. 처음부터 다시 하려면 사이드바의 **새 대화**를 누릅니다.
4. **이 계획으로 영상 만들기**를 누르면 결과 영상이 만들어지고, mp4와 자막 파일을 받을 수 있습니다.
5. 사이드바의 **프로젝트 저장**으로 작업을 저장하고, **프로젝트 불러오기**에서 이어서 작업합니다. 저장 위치는 `~/AIVID_projects/`입니다.

## 프로젝트 구조

```
ui.py                  Streamlit UI (작업실, 프로젝트 불러오기, 설정)
launcher.py            간편 실행기 (AIVID.command, AIVID.bat이 호출)
stt.py                 로컬 음성 인식 (faster-whisper)
llm_planner/           LLM 연동, 편집 계획 검증, ASS 자막 생성
video_editor/          FFmpeg 기반 컷 편집, 자막 번인
assets/fonts/          자막 글꼴(Pretendard)과 라이선스
assets/logo/           로고
tests/                 video_editor 테스트 파일
```

## 알려진 한계

- 영상 길이만큼 음성 인식 시간이 걸립니다. 긴 영상은 오래 걸릴 수 있습니다.
- 한국어 음성을 기준으로 만들었고, 소음이 큰 환경에서는 음성 인식 정확도가 떨어질 수 있습니다.
- 편집은 음성 인식으로 얻은 문장 경계에서만 자를 수 있습니다.
- 응답은 AI 모델에 의존적이며, 실수가 발생할 수 있습니다. 결과물은 항상 확인해 주세요.

## 서드파티 라이선스


| 구성 요소 | 라이선스 |
|---|---|
| Pretendard 글꼴 (`assets/fonts/`) | SIL Open Font License 1.1 (`assets/fonts/OFL.txt`) |
| FFmpeg | LGPL/GPL (빌드에 따라 다릅니다. 리포지토리에 포함되어 있지 않습니다.) |
| faster-whisper, Whisper 모델 | MIT |
| Streamlit, openai Python SDK | Apache-2.0 |
| NumPy | BSD-3-Clause |
