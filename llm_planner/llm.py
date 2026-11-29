"""LLM 호출 클라이언트: 메시지를 보내고 응답 문자열을 받음

지원하는 프로바이더(LLMConfig.provider):
  - openai: OpenAI 공식 Python SDK(openai 패키지)로 {base_url}/chat/completions를 호출함
    OpenAI API 외에 Ollama, vLLM, llama.cpp의 llama-server 같은 호환 서버도 base_url만 바꿔서 사용 가능

프로바이더 추가 시 클라이언트 생성 함수와 호출 함수를 작성해서 맨 아래 PROVIDERS 표에 한 줄 추가 할 것
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable, Optional

# LLMError.kind
AUTH = "auth"                  # 401/403: 키, 권한 문제
TIMEOUT = "timeout"            # 제한 시간 안에 응답이 없음
NETWORK = "network"            # 연결 실패(서버 꺼짐, 주소 오류 등)
HTTP = "http"                  # 그 밖의 HTTP 오류
SETUP = "setup"                # 실행 환경 문제(openai 패키지 없음)
BAD_RESPONSE = "bad_response"  # 응답을 쓸 수 없음(형식 불일치, 빈 응답, 길이 제한으로 잘림, 거부, 차단)

# LLMConfig.provider
OPENAI = "openai"


class LLMError(Exception):
    def __init__(self, kind: str, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.status = status


class _ProviderDefault:
    def __repr__(self) -> str:
        return "PROVIDER_DEFAULT"


# temperature를 지정하지 않았다는 표시. LLMConfig 생성 시 프로바이더 기본값으로 바뀜
PROVIDER_DEFAULT: Any = _ProviderDefault()


@dataclass
class LLMConfig:
    """연결 설정. 키는 환경변수에서 읽어옴..
    temperature를 지정하지 않으면 프로바이더 기본값을 쓴다(openai 0.0).
    """

    base_url: str = ""
    model: str = ""                       # 모델 이름
    api_key: str = ""                     # API 키
    timeout: float = 60.0                 # 요청 1회 제한 시간(초)
    temperature: Optional[float] = PROVIDER_DEFAULT  # None이면 보내지 않는다
    max_tokens: Optional[int] = None      # None이면 보내지 않는다
    max_retries: int = 1                  # 재시도 횟수
    provider: str = OPENAI                # PROVIDERS의 이름

    ENV_PROVIDER = "AIVID_LLM_PROVIDER"
    ENV_BASE_URL = "AIVID_LLM_BASE_URL"
    ENV_MODEL = "AIVID_LLM_MODEL"
    ENV_API_KEY = "AIVID_LLM_API_KEY"
    ENV_TIMEOUT = "AIVID_LLM_TIMEOUT"

    def __post_init__(self) -> None:
        spec = _provider_spec(self.provider)
        if not self.base_url:
            self.base_url = spec.default_base_url
        if not self.base_url:
            raise ValueError(f"{self.provider} 프로바이더는 base_url이 필요합니다.")
        if spec.model_required and not self.model:
            raise ValueError(f"{self.provider} 프로바이더는 model이 필요합니다.")
        if self.temperature is PROVIDER_DEFAULT:
            self.temperature = spec.default_temperature

    @classmethod
    def from_env(cls, environ: Optional[dict] = None, **overrides) -> LLMConfig:
        """환경변수에서 읽어옴.

        프로바이더에 필요한 base_url/model이 없거나, 프로바이더 이름이 틀리거나, timeout이 숫자가 아니면 ValueError.
        """
        env = os.environ if environ is None else environ
        values: dict = {
            "provider": env.get(cls.ENV_PROVIDER, "") or OPENAI,
            "base_url": env.get(cls.ENV_BASE_URL, ""),
            "model": env.get(cls.ENV_MODEL, ""),
            "api_key": env.get(cls.ENV_API_KEY, ""),
        }
        if env.get(cls.ENV_TIMEOUT):
            try:
                values["timeout"] = float(env[cls.ENV_TIMEOUT])
            except ValueError:
                raise ValueError(f"{cls.ENV_TIMEOUT}은 숫자(초)여야 합니다.") from None
        values.update({k: v for k, v in overrides.items() if v is not None})
        spec = _provider_spec(values["provider"])
        missing = []
        if not values["base_url"] and not spec.default_base_url:
            missing.append(cls.ENV_BASE_URL)
        if not values["model"] and spec.model_required:
            missing.append(cls.ENV_MODEL)
        if missing:
            raise ValueError(f"LLM 설정이 없습니다({values['provider']}): {', '.join(missing)}")
        return cls(**values)


def chat_complete(cfg: LLMConfig, messages: list[dict], *, client: Any = None) -> str:
    """messages를 보내 assistant 응답 문자열을 리턴. 실패하면 LLMError.

    client를 주면 해당 클라이언트로 호출(테스트용)
    """
    spec = _provider_spec(cfg.provider)
    if client is not None:
        return spec.complete(client, cfg, messages)
    client = spec.make_client(cfg)
    try:
        return spec.complete(client, cfg, messages)
    finally:
        client.close()


# ---- 공통 헬퍼

def _nonempty(text: str) -> str:
    if not text.strip():
        raise LLMError(BAD_RESPONSE, "모델이 빈 응답을 반환했습니다.")
    return text


def _truncated() -> LLMError:
    return LLMError(BAD_RESPONSE, "응답이 최대 길이(max token)에서 잘렸습니다.")


# ---- OpenAI 호환 (openai SDK)

# 로컬 서버용 플레이스 홀더
_NO_KEY = "not-needed"


def _openai_make_client(cfg: LLMConfig, http_client: Any = None) -> Any:
    try:
        import openai
    except ImportError:
        raise LLMError(SETUP, "실행 환경에 openai 패키지가 없습니다.") from None
    return openai.OpenAI(
        api_key=cfg.api_key or _NO_KEY, base_url=cfg.base_url,
        timeout=cfg.timeout, max_retries=cfg.max_retries, http_client=http_client,
    )


def _openai_complete(client: Any, cfg: LLMConfig, messages: list[dict]) -> str:
    """client.chat.completions.create로 호출하고 응답을 검사함."""
    kwargs: dict = {"model": cfg.model, "messages": messages}
    if cfg.temperature is not None:
        kwargs["temperature"] = cfg.temperature
    if cfg.max_tokens is not None:
        kwargs["max_tokens"] = cfg.max_tokens
    try:
        resp = client.chat.completions.create(**kwargs)
    except Exception as e:
        raise _openai_error(e, cfg) from None
    try:
        choice = resp.choices[0]
        message = choice.message
        content = message.content or ""
    except (AttributeError, IndexError, KeyError, TypeError):  # 200이지만 JSON이 아니거나 choices가 없음
        raise LLMError(BAD_RESPONSE, "응답 형식이 OpenAI 호환 형식이 아닙니다.") from None
    if not isinstance(content, str):
        raise LLMError(BAD_RESPONSE, "응답 형식이 OpenAI 호환 형식이 아닙니다(content가 문자열이 아님).")
    if getattr(choice, "finish_reason", None) == "length":
        raise _truncated()
    if not content.strip() and (getattr(message, "reasoning_content", None) or getattr(message, "reasoning", None)):
        raise LLMError(BAD_RESPONSE, "모델이 추론(reasoning, thinking)만 하고 답을 내지 않았습니다.")
    return _nonempty(content)

_LOADING_HINT = " 로컬 서버라면 아직 모델을 불러오는 중일 수 있습니다. 서버 로그를 확인하고 다시 시도하세요."


def _openai_error(e: Exception, cfg: LLMConfig) -> Exception:
    """openai SDK 예외 -> LLMError 매핑"""
    try:
        import openai
    except ImportError:
        return e

    if isinstance(e, (openai.AuthenticationError, openai.PermissionDeniedError)):
        return LLMError(AUTH, "API 키가 없거나 올바르지 않습니다(인증 실패).", e.status_code)
    if isinstance(e, openai.APITimeoutError):
        return LLMError(TIMEOUT, f"응답이 {cfg.timeout:g}초 안에 오지 않았습니다.")
    if isinstance(e, openai.APIConnectionError):
        return LLMError(NETWORK, f"서버에 연결할 수 없습니다: {e.__cause__ or e}")
    if isinstance(e, openai.APIStatusError):
        status = e.status_code
        if status == 429 or status >= 500:
            hint = _LOADING_HINT if status == 503 else ""
            return LLMError(HTTP, f"서버가 요청을 처리하지 못했습니다(HTTP {status}).{hint}", status)
        return LLMError(
            HTTP, f"요청이 거절되었습니다(HTTP {status}). 모델 이름과 주소를 확인하세요.{_server_detail(e.body)}", status
        )
    if isinstance(e, openai.OpenAIError):
        return LLMError(BAD_RESPONSE, f"응답을 처리하지 못했습니다: {e}")
    return e


def _server_detail(body: Any) -> str:
    """SDK가 꺼낸 오류 본문(error 딕셔너리)의 message를 덧붙일 문구로. 없으면 빈 문자열."""
    msg = body.get("message") if isinstance(body, dict) else None
    return f" 서버 메시지: {str(msg)[:300]}" if msg else ""


# ---- 프로바이더 표

@dataclass(frozen=True)
class _Provider:
    default_base_url: str                                  # "" = 기본 주소 없음(필수)
    model_required: bool
    default_temperature: Optional[float]
    make_client: Callable[[LLMConfig], Any]                # 클라이언트 생성(close()가 있어야 함)
    complete: Callable[[Any, LLMConfig, list[dict]], str]  # (client, cfg, messages) -> 응답 문자열


# 새 프로바이더 추가시 여기에 작성할 것
# 파라미터 순서: 기본 주소, model 필수 여부, 기본 temperature, 클라이언트 생성 함수, 호출 함수
PROVIDERS = {
    OPENAI: _Provider("", True, 0.0, _openai_make_client, _openai_complete),
}


def _provider_spec(name: str) -> _Provider:
    try:
        return PROVIDERS[name]
    except KeyError:
        raise ValueError(f"알 수 없는 프로바이더: {name!r} (가능: {', '.join(PROVIDERS)})") from None
