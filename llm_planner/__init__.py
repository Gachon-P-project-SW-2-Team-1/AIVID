"""AIVID 편집 계획 생성: STT 대본과 자연어 요청으로 검증된 편집 계획(JSON)을 만듦

모듈 구성:
  - transcrript: 대본 형식 검사, 파일 읽기, 여러 영상 합치기
  - validator: 편집 계획 검증 및 정규화
  - llm: LLM 호출 클라이언트
  - prompts: LLM에 보내는 문구 (baseline 프롬프트, 재요청 메시지)
  - planner: 요청, LLM, 검증, 재요청 루프와 결과 요약 (UI가 호출하는 진입점)
"""
__version__ = "1.0.0"

from .llm import LLMConfig, LLMError, chat_complete
from .planner import Attempt, PlanOutcome, generate_plan, summarize_plan
from .prompts import BASELINE_PROMPT, BASELINE_VERSION
from .transcript import (
    TranscriptError,
    check_transcript,
    load_transcript,
    merge_transcripts,
)
from .validator import SCHEMA_VERSION, Issue, ValidationResult, validate_plan

__all__ = [
    "__version__",
    "LLMConfig", "LLMError", "chat_complete",
    "Attempt", "PlanOutcome", "generate_plan", "summarize_plan",
    "BASELINE_PROMPT", "BASELINE_VERSION",
    "TranscriptError", "check_transcript", "load_transcript", "merge_transcripts",
    "SCHEMA_VERSION", "Issue", "ValidationResult", "validate_plan",
]
