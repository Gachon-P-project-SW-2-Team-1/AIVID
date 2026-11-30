이 문서는 팀 내부 참고를 위한 README 문서입니다.

`video_editor`는 편집 계획(`llm_planner`의 `out.plan`)대로 영상을 자르고 이어붙이고, 자막을 영상에 넣습니다.
파이썬 표준 라이브러리만 사용하고, FFmpeg 실행 파일이 필요합니다.

## 준비: FFmpeg
```
brew install ffmpeg-full
python -m video_editor check
```
- **Homebrew의 기본 `ffmpeg`에는 자막 필터(libass)가 없습니다.** 컷 편집은 되지만 자막을 영상에 넣으려면 `ffmpeg-full`이 필요합니다.
- FFmpeg를 찾는 순서: 환경변수 `AIVID_FFMPEG` → `video_editor/bin/` 또는 `bin/`에 동봉된 실행 파일 → `ffmpeg-full` 설치 경로 → PATH
- `check_environment().has_subtitles`가 False면 자막 번인이 안 되는 환경입니다.

## 사용 예시 코드
```python
from video_editor import check_environment, probe, extract_audio, render

env = check_environment()                  # 앱 시작 시 1회. env.ok, env.has_subtitles, env.user_message
info = probe("input.mp4")                  # info.duration → generate_plan의 duration으로 사용
extract_audio("input.mp4", "audio.wav")    # STT에 넘길 16kHz 모노 WAV

out = render(
    plan,                                  # llm_planner의 out.plan 그대로
    sources="input.mp4",
    transcript=transcript,                 # generate_plan에 넘긴 것과 같은 대본
    subtitles="subs.ass",                  # ASS 자막(원본 영상 시간 기준). 없으면 생략
    output="result.mp4",
    on_progress=lambda p: bar.progress(p.ratio, text=p.message),
)
if out.ok:
    st.video(out.output_path)
    for line in out.notices:               # 사용자에게 보여 줄 안내 문구
        st.info(line)
else:
    st.error(out.user_message)             # 원인과 해결 방법
```
- `render`는 끝날 때까지 블럭함. 예외를 던지지 않고 항상 `RenderOutcome`을 돌려줌 (`PlanOutcome`과 같은 방식)
- `on_progress`는 `render`를 호출한 스레드에서만 불리므로 Streamlit 위젯을 바로 갱신해도 됨
- `probe`만 실패 시 `VideoEditorError`를 던짐 (`e.user_message`를 그대로 보여 주면 됨)
- Streamlit의 업로드 파일은 메모리에 있으므로 임시 파일로 저장한 뒤 그 경로를 넘길 것

## 입력
- `plan`: `generate_plan`의 `out.plan`. `keep`만 사용함 (`start`, `end`, `from_seg`, `to_seg`, `video`)
  - 직접 만든 `{"keep": [{"start": 3, "end": 15}]}`도 됨. "3초부터 15초까지" 같은 요청은 이렇게 넘기면 그 시간 그대로 자름
- `sources`: 영상 경로. 영상이 여러 개면 `{"영상이름": 경로}` (이름은 `merge_transcripts`에 쓴 것과 같게)
- `transcript`: 대본. 넘기면 이어진 구간 병합과 여유 구간이 정확해짐. 없어도 동작함
- `subtitles`: ASS 파일 경로. 영상이 여러 개면 `{"영상이름": 경로}`
- `output`: 결과 파일(`.mp4`). 자막이 있으면 같은 이름의 `.ass`, `.srt`도 함께 저장함
  - 그 이름이 넘겨받은 자막 파일과 같으면 덮어쓰지 않고 `.edited.ass`, `.edited.srt`로 저장함
- `options`: `RenderOptions(...)`. 기본값으로 충분함

| 옵션 | 기본값 | 설명 |
|---|---|---|
| `crf` | 20 | 화질. 낮을수록 좋고 파일이 커짐 |
| `preset` | `veryfast` | libx264 속도 설정 |
| `pad_before`, `pad_after` | 0.05, 0.15 | 구간 앞뒤에 붙이는 여유(초). 말의 첫소리·끝소리가 잘리는 것을 막음. 0이면 끔 |
| `keep_all_renders_whole` | True | 모든 대본 구간을 원래 순서로 유지하는 계획이면 영상 전체를 그대로 사용 |
| `burn_subtitles` | True | False면 자막을 영상에 넣지 않고 파일로만 저장 |
| `fonts_dir` | None | 자막 글꼴 폴더. 없으면 환경변수 `AIVID_FONTS_DIR`, `assets/fonts/` 순으로 찾고, 그것도 없으면 시스템 글꼴 |
| `workers` | 2 | 동시에 인코딩할 구간 수 |

## 자막 파일 약속 (STT·자막 담당과 맞출 것)
- **ASS의 시간은 원본 영상 기준으로 씀.** 컷 편집 때문에 바뀌는 시간은 `video_editor`가 계산함. 대본의 `start`, `end`를 그대로 쓰면 됨
- 자막 줄은 편집 계획의 `subtitles`에 있는 구간만 넣음. 잘려 나간 시간대의 줄이 있어도 결과에는 나오지 않음
- `PlayResX`, `PlayResY`는 `probe()`의 `width`, `height`로 맞춤 (세로 영상은 회전이 반영된 값)
- 스타일과 단어 강조(`{\c&H00E6FF&\b1}전원 버튼{\r}`)는 쓴 그대로 그려짐. ASS의 색상은 BGR 순서임 (`#FFE600` → `&H00E6FF&`)
- 글꼴은 영상을 만드는 컴퓨터에 있어야 함. 없으면 다른 글꼴로 바뀌어 나옴. 글꼴 파일을 `assets/fonts/`에 넣으면 그 폴더를 먼저 찾음
- 시각은 표준 형식 `H:MM:SS.cc`(소수 둘째 자리까지)로 씀. `0:00:02.5`나 `0:00:02.500`은 자막 엔진(libass)이 각각 2.05초, 7초로 읽음
- 인코딩은 UTF-8 (CP949와 BOM이 있는 UTF-16도 읽음)

## STT에 넘기는 오디오
`extract_audio(영상, "audio.wav")`로 뽑은 WAV를 쓸 것. 영상 파일을 STT에 직접 넣으면, 오디오가 영상보다 늦게 시작하는 파일에서 모든 시간이 그만큼 어긋남. 이 함수는 파일 시작을 0초로 맞춰서 뽑고, 컷 편집도 같은 기준을 씀.

## 결과 (RenderOutcome)
| 필드 | 설명 |
|---|---|
| `ok` | 결과 영상이 만들어졌으면 True |
| `output_path` | 결과 영상 경로 |
| `subtitle_paths` | `{"ass": 경로, "srt": 경로}`. 결과 영상의 시간에 맞춘 자막 파일. 자막이 없으면 빈 딕셔너리 |
| `planned_ranges` | 계획이 요청한 구간 (프레임 단위로만 맞춤). **컷 IoU 평가에는 이것을 사용** |
| `applied_ranges` | 실제로 들어간 구간 (병합, 여유 구간 반영). `out_start`, `out_end`는 결과 영상에서의 위치 |
| `notices` | 사용자 안내 문구 목록 |
| `duration`, `frames`, `fps`, `width`, `height` | 결과 영상 정보 |
| `elapsed` | 처리 시간(초) |
| `user_message` | 실패 시 사용자에게 그대로 보여 줄 안내 문구 |
| `error_kind` | 실패 원인: `env`, `input`, `plan`, `subtitle`, `ffmpeg`, `disk` |
| `log_path` | `ffmpeg` 실패 시 FFmpeg 로그 파일 (`결과이름.render.log`) |

## 동작 방식에서 알아 둘 것
- 결과는 H.264 + AAC(48kHz 스테레오) MP4. 해상도와 프레임레이트는 원본을 따름
- 컷 지점은 가장 가까운 프레임에 맞춤. 대본에서 바로 이어지는 구간은 하나로 합쳐서 사이의 틈을 자르지 않음
- 대본 구간으로 지정한 구간에만 앞뒤 여유를 붙임. 이웃한 발화와의 틈 절반까지만 넓히므로 버린 발화가 끼어들지 않음
- "자막만 달아줘"처럼 모든 대본 구간을 유지하는 계획은 영상 전체를 그대로 사용함 (앞뒤 무음과 발화 사이를 자르지 않음)
- 세로 영상(회전), 가변 프레임레이트, 오디오 없는 영상, 오디오가 늦게 시작하는 영상은 자동으로 처리하고 `notices`에 남김
- 오디오가 영상보다 길어서 영상이 끝난 뒤에 있는 구간은 넣지 않고 `notices`에 남김
- MP4, MOV, AVI, MKV 외의 형식(MPEG-TS 등)은 먼저 MOV로 옮겨 담은 뒤 자름 (재인코딩 없음)
- 영상이 여러 개면 처음 재생되는 영상의 해상도·프레임레이트에 맞추고, 화면 비율이 다르면 여백을 넣음
- 실패하면 중간 파일을 모두 지우고, 같은 이름의 기존 결과 파일은 건드리지 않음

## 명령행 도구
UI, STT, LLM 없이 영상 편집 부분만 실행할 때 사용.
```
python -m video_editor check
python -m video_editor probe in.mp4
python -m video_editor audio in.mp4 -o audio.wav
python -m video_editor render --video in.mp4 --plan plan.json --transcript t.json --subtitles subs.ass -o out.mp4
python -m video_editor render --video in.mp4 --keep 3-15 -o out.mp4
python -m video_editor render --video a=a.mp4 --video b=b.mp4 --plan plan.json -o out.mp4 --json
```
`--json`을 붙이면 `RenderOutcome`을 JSON으로 출력함 (평가용 일괄 실행에 사용).

## 테스트
```
python -m unittest discover -s tests -t .
```
테스트 영상은 FFmpeg로 즉석에서 만들므로 영상 파일이 필요 없음. FFmpeg가 없으면 렌더링 테스트는 건너뜀.

## 지원하지 않는 것
- 트랜지션, 속도 조절, 배경음악, 화면 비율 변환
- HDR 영상의 색 변환 (일반 색 영역으로 바뀌어 색이 바래 보일 수 있고, `notices`에 남김)
- 렌더링 도중 취소
