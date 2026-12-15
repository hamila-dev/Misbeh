"""Settings, read from environment variables (and .env in development)."""

from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_DATABASE_URL = "postgresql+asyncpg://app:app@localhost:5432/app"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MISBEH_",
        env_file=".env",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,  # the input holds secrets, and startup errors are logged
    )

    environment: Literal["dev", "prod"] = "dev"
    log_level: str = "INFO"
    log_json: bool = True
    allowed_origins: list[str] = []

    database_url: SecretStr = SecretStr(DEV_DATABASE_URL)

    auth_mode: Literal["dev", "jwt"] = "dev"
    jwt_issuer: str | None = None
    jwt_audience: str | None = None
    jwks_url: str | None = None

    # Any OpenAI-compatible API. The default is a local Ollama.
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: SecretStr = SecretStr("ollama")
    llm_model: str = "llama3.2"
    llm_timeout_seconds: float = Field(default=30, gt=0, le=120)
    # Some models refuse this parameter. Set it to "none" to leave it out.
    llm_temperature: float | Literal["none"] = 0

    messages_per_day: int = Field(default=100, ge=1)
    messages_per_conversation: int = Field(default=20, ge=1, le=50)

    @model_validator(mode="after")
    def _is_complete(self) -> Self:
        problems: list[str] = []
        if self.auth_mode == "jwt" and not (
            self.jwt_issuer and self.jwt_audience and self.jwks_url
        ):
            problems.append(
                "MISBEH_JWT_ISSUER, MISBEH_JWT_AUDIENCE and MISBEH_JWKS_URL are required"
            )
        if self.environment == "prod":
            checks = {
                "MISBEH_AUTH_MODE must be jwt": self.auth_mode == "jwt",
                "MISBEH_JWKS_URL must be https": _is_https(self.jwks_url),
                "MISBEH_DATABASE_URL must be your own": (
                    self.database_url.get_secret_value() != DEV_DATABASE_URL
                ),
                "MISBEH_LLM_BASE_URL must be https (or a private one-word host)": (
                    _is_https(self.llm_base_url) or _is_private_host(self.llm_base_url)
                ),
            }
            problems += [message for message, ok in checks.items() if not ok]
        if problems:
            raise ValueError("; ".join(problems))
        return self


def _is_https(url: str | None) -> bool:
    return bool(url) and urlsplit(url).scheme == "https"


def _is_private_host(url: str) -> bool:
    """A one-word host such as `http://ollama:11434` only resolves inside a private network."""
    host = urlsplit(url).hostname
    return bool(host) and "." not in host and ":" not in host and host != "localhost"
