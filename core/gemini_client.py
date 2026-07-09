"""Thread-safe Gemini structured-output client with bounded retries."""

from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import random
import re
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any, TypeVar

from pydantic import BaseModel
from dotenv import load_dotenv

from core.response_validator import ResponseValidator

load_dotenv()

ModelT = TypeVar("ModelT", bound=BaseModel)
logger = logging.getLogger(__name__)


class GeminiNotConfigured(RuntimeError):
    pass


class GeminiRequestError(RuntimeError):
    pass


def _event(name: str, **fields: object) -> None:
    logger.info(json.dumps({"event": name, **fields}, sort_keys=True, default=str))


def _status_code(error: BaseException) -> int | None:
    for value in (
        getattr(error, "status_code", None),
        getattr(error, "code", None),
        getattr(getattr(error, "response", None), "status_code", None),
    ):
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    message = str(error).upper()
    if "RESOURCE_EXHAUSTED" in message or "429" in message:
        return 429
    status_match = re.search(r"\b([45]\d{2})\b", message)
    if status_match:
        return int(status_match.group(1))
    return None


class GeminiClient:
    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        fallback_model: str | None = None,
        max_retries: int = 2,
        base_delay_seconds: float = 1.0,
        max_delay_seconds: float = 8.0,
        timeout_ms: int | None = None,
        max_workers: int = 4,
        client_factory: Callable[[], Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.api_key = (
            api_key
            or os.getenv("GEMINI_API_KEY")
            or os.getenv("GOOGLE_GEMINI_API_KEY")
            or os.getenv("GOOGLE_API_KEY")
        )
        self.model = model or os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
        self.fallback_model = fallback_model or os.getenv(
            "GEMINI_FALLBACK_MODEL", "gemini-3.5-flash"
        )
        self.max_retries = max(0, max_retries)
        self.base_delay_seconds = max(0.0, base_delay_seconds)
        self.max_delay_seconds = max(self.base_delay_seconds, max_delay_seconds)
        self.timeout_ms = max(1000, timeout_ms or int(os.getenv("GEMINI_TIMEOUT_MS", "60000")))
        self.max_workers = max(1, max_workers)
        self._client_factory = client_factory
        self._sleep = sleep
        self._local = threading.local()
        self._semaphore = threading.BoundedSemaphore(self.max_workers)

    @property
    def configured(self) -> bool:
        return bool(self.api_key or self._client_factory)

    def _new_client(self) -> Any:
        if self._client_factory:
            return self._client_factory()
        if not self.api_key:
            raise GeminiNotConfigured(
                "Set GEMINI_API_KEY, GOOGLE_GEMINI_API_KEY, or GOOGLE_API_KEY "
                "to enable semantic fallback"
            )
        try:
            from google import genai
            from google.genai import types
        except ImportError as error:
            raise GeminiNotConfigured("Install google-genai to enable Gemini") from error
        return genai.Client(
            api_key=self.api_key,
            http_options=types.HttpOptions(timeout=self.timeout_ms),
        )

    def _client(self) -> Any:
        if not hasattr(self._local, "client"):
            self._local.client = self._new_client()
        return self._local.client

    def generate_structured(
        self,
        prompt: str,
        response_model: type[ModelT],
        *,
        document_bytes: bytes | None = None,
        document_mime_type: str = "application/pdf",
        max_output_tokens: int | None = None,
        max_attempts: int | None = None,
        model_attempts: Sequence[int] | None = None,
        allow_model_fallback: bool = True,
        fallback_on_failure: bool = False,
        retry_on_failure: bool = False,
    ) -> ModelT:
        if not self.configured:
            raise GeminiNotConfigured(
                "Set GEMINI_API_KEY, GOOGLE_GEMINI_API_KEY, or GOOGLE_API_KEY "
                "to enable semantic fallback"
            )
        last_error: BaseException | None = None
        models = [self.model]
        if (
            allow_model_fallback
            and self.fallback_model
            and self.fallback_model != self.model
        ):
            models.append(self.fallback_model)
        retry_count = (
            self.max_retries
            if max_attempts is None
            else max(0, int(max_attempts) - 1)
        )
        attempt_limits = [retry_count + 1] * len(models)
        if model_attempts is not None:
            attempt_limits = [max(1, int(value)) for value in model_attempts]
            if len(attempt_limits) != len(models):
                raise ValueError(
                    "model_attempts must provide one attempt limit per active Gemini model"
                )
        request_attempts = 0
        output_token_limit = max(
            1024,
            int(max_output_tokens or os.getenv("GEMINI_MAX_OUTPUT_TOKENS", "8192")),
        )

        contents: Any = prompt
        if document_bytes:
            from google.genai import types

            contents = [
                prompt,
                types.Part.from_bytes(
                    data=document_bytes,
                    mime_type=document_mime_type,
                ),
            ]

        for model_index, active_model in enumerate(models):
            status: int | None = None
            active_attempt_limit = attempt_limits[model_index]
            for attempt in range(active_attempt_limit):
                try:
                    request_attempts += 1
                    config: dict[str, Any] = {
                        "max_output_tokens": output_token_limit,
                        "response_mime_type": "application/json",
                        "response_json_schema": response_model.model_json_schema(by_alias=True),
                    }
                    if active_model.startswith("gemini-3"):
                        config["thinking_config"] = {"thinking_level": "minimal"}
                    else:
                        config["temperature"] = 0
                        config["thinking_config"] = {"thinking_budget": 0}

                    with self._semaphore:
                        response = self._client().models.generate_content(
                            model=active_model,
                            contents=contents,
                            config=config,
                        )
                    payload = getattr(response, "parsed", None) or getattr(response, "text", None)
                    result = ResponseValidator.validate(payload, response_model)
                    _event(
                        "gemini_success",
                        model=active_model,
                        response_model=response_model.__name__,
                        attempt=attempt,
                    )
                    return result
                except Exception as error:  # SDK exception classes differ by version.
                    last_error = error
                    status = _status_code(error)
                    # Retrying a permanent client error (for example an invalid
                    # model ID) only repeats the same request and hides a bad
                    # configuration behind a long attempt budget.
                    permanent_client_error = (
                        status is not None and 400 <= status < 500 and status != 429
                    )
                    retryable = not permanent_client_error and (
                        status == 429
                        or (status is not None and 500 <= status < 600)
                        or retry_on_failure
                    )
                    if not retryable or attempt + 1 >= active_attempt_limit:
                        break
                    delay = min(self.max_delay_seconds, self.base_delay_seconds * (2**attempt))
                    delay += random.uniform(0, max(0.05, delay * 0.2))
                    _event(
                        "gemini_retry",
                        model=active_model,
                        status=status,
                        attempt=attempt + 1,
                        delay=round(delay, 3),
                    )
                    self._sleep(delay)

            service_unavailable = status == 429 or (
                status is not None and 500 <= status < 600
            )
            if (
                model_index + 1 < len(models)
                and (service_unavailable or fallback_on_failure)
            ):
                _event(
                    "gemini_fallback",
                    from_model=active_model,
                    to_model=models[model_index + 1],
                    reason=(
                        f"status_{status}"
                        if service_unavailable else "request_or_validation_failure"
                    ),
                )
                continue
            break
        detail = re.sub(
            r"(?i)(?:key|api[_-]?key)=([^\s&,]+)",
            r"\1=<redacted>",
            str(last_error or "unknown error"),
        )
        if len(detail) > 500:
            detail = detail[:497] + "..."
        raise GeminiRequestError(
            f"Gemini structured request failed after {request_attempts} attempt(s): "
            f"{type(last_error).__name__}: {detail}"
        ) from last_error

    def generate_structured_batch(
        self,
        prompts: Sequence[str],
        response_model: type[ModelT],
    ) -> list[ModelT]:
        if not prompts:
            return []
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = [executor.submit(self.generate_structured, prompt, response_model) for prompt in prompts]
            return [future.result() for future in futures]
