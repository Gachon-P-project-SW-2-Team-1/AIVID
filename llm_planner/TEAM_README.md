이 문서는 팀 내부 참고를 위한 README 문서입니다.

## 사용 예시 코드
```python
from llm_planner import LLMConfig, generate_plan

cfg = LLMConfig(base_url="API 모델 url", model="모델 명", api_key="API 키")
out = generate_plan(cfg, "사용자 요청 사항", transcript, duration)

if out.ok:
    plan = out.plan                  # 편집 계획 (FFmpeg, ASS 쪽에서 사용)
    for line in out.notices:         # 사용자에게 보여 줄 안내 문구
        print(line)
else:
    print(out.user_message)          # 원인 안내
```

- `generate_plan`은 LLM 응답을 기다리는 동안 블럭함. UI에서는 로딩 표시와 함께 호출할 것
- `LLMConfig`를 직접 만들어서 호출할 것

## 설정 (LLMConfig)
| 필드 | 설명 |
|---|---|
| `base_url` | 필수. OpenAI 호환 서버 주소 |
| `model` | 필수. 모델 이름 |
| `api_key` | API 키. 로컬 서버면 비워도 됨 |
| `timeout` | 요청 1회 제한 시간(초), 기본 60. 로컬 모델이 느리면 늘릴 것 |
| `max_retries` | SDK 재시도 횟수, 기본 1 |

- OpenAI: `https://api.openai.com/v1`
- Gemini: `https://generativelanguage.googleapis.com/v1beta/openai/`
- 로컬 llama.cpp 서버: `http://127.0.0.1:8080/v1` 등

## 입력
- `request`: 사용자의 편집 요청 문자열 (비어 있으면 ValueError)
- `transcript`: STT 결과. 시간 순서, 초 단위, 원본 영상 시간 기준
  ```python
  [{"id": 1, "start": 0.0, "end": 3.2, "text": "안녕하세요"}, ...]
  ```
  id는 정수이고 고유해야 함. 형식이 틀리면 LLM을 부르기 전에 `TranscriptError`가 발생함
- `duration`: 영상 전체 길이(초). 영상이 여러 개면 `{"영상이름": 초, ...}`
- 영상이 여러 개면 영상별 대본을 합쳐서 넘김
  ```python
  from llm_planner import merge_transcripts
  transcript = merge_transcripts({"a": 대본A, "b": 대본B})
  duration = {"a": 60.0, "b": 45.0}
  ```
  합치면 id가 전체에서 1부터 다시 매겨지고 각 구간에 `"video"`가 붙음. 편집 계획의 자막 id는 이 합친 대본 기준임

## 결과 (PlanOutcome)
| 필드 | 설명 |
|---|---|
| `ok` | 검증을 통과한 계획이 있으면 True |
| `plan` | 성공 시 정규화된 편집 계획 (딕셔너리) |
| `notices` | 성공 시 사용자 안내 문구 목록 |
| `summary` | 성공 시 요약 딕셔너리 (`keep_ranges`, `kept_segments`, `total_segments`, `kept_seconds`, `original_seconds`, `video_count`, `covers_all`, `reordered`) |
| `user_message` | 실패 시 사용자에게 그대로 보여 줄 안내 문구 |
| `error_kind` | 실패 원인: `auth`, `timeout`, `network`, `http`, `setup`, `bad_response`, `invalid_plan` |
| `first_response_valid` | LLM 최초 응답의 검증 통과 여부 (평가용) |
| `attempts` | 시도별 LLM 응답 원문과 검증 결과 (디버깅용) |

- 검증에 실패하면 오류 내용을 LLM에 돌려주고 최대 3번까지 다시 요청함
- 호출 실패(키 오류, 타임아웃, 연결 실패 등)는 예외가 아니라 `ok=False`로 돌아옴

## 편집 계획 형식 예시 (out.plan)
```json
{
  "version": "1.0",
  "keep": [
    {"from_seg": 30, "to_seg": 31, "start": 41.2, "end": 58.0},
    {"from_seg": 12, "to_seg": 13, "start": 12.0, "end": 28.5}
  ],
  "auto_subtitles": true,
  "styles": {
    "default": {"size": 48, "color": "#FFFFFF", "outline": 3, "position": "bottom"},
    "highlight": {"color": "#FFE600", "bold": true}
  },
  "subtitles": [
    {"seg": 30, "text": null, "marks": []},
    {"seg": 31, "text": null, "marks": []},
    {"seg": 12, "text": null, "marks": []},
    {"seg": 13, "text": "수정한 자막", "marks": [{"match": "수정한", "style": "highlight"}]}
  ]
}
```
- `keep`: 남길 구간. 배열 순서가 재생 순서이고 원본 시간 순서와 다를 수 있음. `start`와 `end`는 원본 영상 시간(초)
- 영상이 여러 개면 `keep` 항목에 `"video": "영상이름"`이 들어가고 `start`와 `end`는 그 영상의 시간.

- `subtitles`: `keep` 안에 있는 구간만, 재생 순서대로 나옴. 구간 시간은 `seg`(대본 id)로 대본에서 찾음
  - 자막은 `subtitles`에 있는 구간에만 붙이면 됨
  - `text`가 null이면 대본의 해당 구간 text를 그대로 쓰고, 문자열이면 그 문구로 바꿔서 씀
  - `marks`: `match` 문자열이 자막에서 나오는 모든 위치에 `style`을 적용함. 겹치면 뒤의 mark가 우선함. `style`은 `styles`의 이름이거나 인라인 딕셔너리임
  - 줄 전체에 스타일을 줄 때는 항목에 `"style": "이름"`이 들어갈 수 있음
- `styles`: `default`가 모든 자막의 기본 스타일. 속성은 `font`, `size`(8~200), `color`(`#RRGGBB`), `outline`(0~20), `position`(`bottom`, `top`, `middle`), `bold`(true, false)이고 모두 선택 사항임
- 자막 시간은 원본 영상의 시간 기준임.