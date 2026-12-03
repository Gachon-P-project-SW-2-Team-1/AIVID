# AIVID
Gachon Univ P-Practical Project (60000_103) SW(02) Team 1

## 로컬 한국어 음성 전사

팀 영상 편집 모듈과 같은 FFmpeg 환경을 사용합니다. macOS에서는 `brew install ffmpeg-full`로 설치하고 `python3 -m video_editor check`로 확인합니다. AIVID 폴더에서 가상환경을 만들고 실행합니다.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python stt.py input.mp4 > transcript.json
```

기본 모델은 faster-whisper의 다국어 Whisper `small`이며 CPU에서 INT8로 실행합니다.
모델은 첫 실행 시 다운로드되고, 음성 인식은 로컬에서 수행됩니다.
다른 모델을 비교하려면 CLI에 `--model base`를 지정합니다. 기존 모델 폴더의 경로도 지정할 수 있습니다.

통합 시에는 `load_model()`을 한 번 호출한 다음 영상마다 `transcribe_segments(path, model)`을 호출합니다. 이 함수의 반환값과 명령행 JSON은 [LLM 편집 계획 모듈](llm_planner/TEAM_README.md)의 `transcript` 입력과 같은 목록입니다.

```json
[
  {"id": 1, "start": 1.24, "end": 3.81, "text": "전원 버튼을 눌러 주세요."}
]
```

`id`는 영상별로 1부터 순서대로 부여합니다. `start`와 `end`는 원본 영상 기준 초 단위이며, 구간은 시간순으로 서로 겹치지 않습니다. 영상이 여러 개면 LLM 모듈의 `merge_transcripts`에 영상별 결과를 넘깁니다.

`transcribe_segments()`는 파일을 열 수 없거나 오디오 트랙 또는 인식된 발화가 없으면 `TranscriptionError`를 발생시킵니다. 명령행에서는 오류 메시지를 표준 오류로 출력합니다.
