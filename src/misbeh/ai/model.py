"""The model adapter: any OpenAI-compatible API, with answers checked by Pydantic."""

import json
import time
from collections.abc import Callable
from typing import Protocol

from openai import AsyncOpenAI, OpenAIError, omit
from pydantic import BaseModel, ValidationError

from ..config import Settings
from ..errors import ModelUnavailable
from ..logging import get_logger

ATTEMPTS = 2
log = get_logger(__name__)

# Returns what is wrong with an answer, or None when it is fine.
type Check[T] = Callable[[T], str | None]


class LanguageModel(Protocol):
    name: str

    async def generate[T: BaseModel](
        self, task: str, shape: type[T], instructions: str, data: str, check: Check[T] | None = None
    ) -> T: ...
    async def close(self) -> None: ...


class OpenAIModel:
    def __init__(self, settings: Settings, client: AsyncOpenAI | None = None) -> None:
        self.name = settings.llm_model
        self._temperature = omit if settings.llm_temperature == "none" else settings.llm_temperature
        self._client = client or AsyncOpenAI(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key.get_secret_value(),
            timeout=settings.llm_timeout_seconds,
            max_retries=1,
        )

    async def close(self) -> None:
        await self._client.close()

    async def generate[T: BaseModel](
        self, task: str, shape: type[T], instructions: str, data: str, check: Check[T] | None = None
    ) -> T:
        """Ask for JSON that fits `shape`. A bad answer gets one chance to be corrected."""
        schema = json.dumps(shape.model_json_schema(), ensure_ascii=False)
        system = f"{instructions}\n\nReply with one JSON object that fits this schema:\n{schema}"
        correction = ""
        for attempt in range(1, ATTEMPTS + 1):
            answer = await self._ask(task, system + correction, data)
            problem = None
            try:
                result = shape.model_validate_json(answer)
                problem = check(result) if check else None
                if problem is None:
                    return result
            except ValidationError as exc:
                problem = "; ".join(
                    f"{'.'.join(map(str, e['loc'])) or 'answer'}: {e['msg']}" for e in exc.errors()
                )
            # Field names and rules only: the answer itself is about a person.
            log.warning("llm_answer_refused", task=task, attempt=attempt)
            correction = f"\n\nYour last answer was refused: {problem}. Fix it."
        raise ModelUnavailable("The assistant could not answer properly. Try again.")

    async def _ask(self, task: str, system: str, data: str) -> str:
        started = time.monotonic()
        try:
            response = await self._client.chat.completions.create(
                model=self.name,
                temperature=self._temperature,
                response_format={"type": "json_object"},
                messages=[{"role": "system", "content": system}, {"role": "user", "content": data}],
            )
        except OpenAIError as exc:
            log.error("llm_failed", task=task, error=type(exc).__name__)
            raise ModelUnavailable("The assistant is not reachable right now. Try again.") from None
        usage = response.usage
        log.info(
            "llm_call",
            task=task,
            model=self.name,
            duration_ms=round((time.monotonic() - started) * 1000),
            input_tokens=usage.prompt_tokens if usage else None,
            output_tokens=usage.completion_tokens if usage else None,
        )
        return (response.choices[0].message.content if response.choices else None) or ""
