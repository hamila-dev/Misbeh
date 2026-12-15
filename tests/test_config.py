import pytest
from alembic import command
from alembic.util import CommandError
from httpx2 import ASGITransport, AsyncClient
from pydantic import ValidationError

from misbeh.config import DEV_DATABASE_URL, Settings
from misbeh.main import create_app
from misbeh.observability import setup_tracing

from .conftest import ScriptedModel, alembic_config

GOOD = {
    "environment": "prod",
    "auth_mode": "jwt",
    "jwt_issuer": "https://login.example",
    "jwt_audience": "misbeh",
    "jwks_url": "https://login.example/jwks",
    "database_url": "postgresql+asyncpg://misbeh:db-password@db/misbeh",
    "llm_base_url": "https://llm.example/v1",
    "llm_api_key": "llm-secret",
}


def test_good_production_settings() -> None:
    Settings.model_validate(GOOD)
    Settings.model_validate(GOOD | {"llm_base_url": "http://ollama:11434/v1"})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("auth_mode", "dev"),
        ("jwt_issuer", None),
        ("jwt_audience", None),
        ("jwks_url", None),
        ("jwks_url", "http://login.example/jwks"),
        ("database_url", DEV_DATABASE_URL),
        ("llm_base_url", "http://llm.example/v1"),
        ("llm_base_url", "http://localhost:11434/v1"),
    ],
)
def test_production_refuses_unsafe_settings(name: str, value: str | None) -> None:
    with pytest.raises(ValidationError) as error:
        Settings.model_validate(GOOD | {name: value})
    text = str(error.value)
    assert "MISBEH_" in text
    assert "input_value" not in text
    assert "llm-secret" not in text


def test_environment_variables_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MISBEH_LLM_MODEL", "my-model")
    monkeypatch.setenv("MISBEH_LLM_TEMPERATURE", "none")
    monkeypatch.setenv("MISBEH_JWT_ISSUER", "")
    settings = Settings()
    assert (settings.llm_model, settings.llm_temperature) == ("my-model", "none")
    assert settings.jwt_issuer is None


@pytest.mark.anyio
async def test_production_hides_the_docs_and_reports_a_missing_database() -> None:
    url = "postgresql+asyncpg://u:p@127.0.0.1:1/x"
    origins = ["https://app.example"]
    settings = Settings.model_validate(GOOD | {"database_url": url, "allowed_origins": origins})
    app = create_app(settings, ScriptedModel())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        assert (await http.get("/openapi.json")).status_code == 404
        assert (await http.get("/docs")).status_code == 404
        assert (await http.get("/ready")).status_code == 503
        allowed = await http.get("/health", headers={"origin": origins[0]})
        assert allowed.headers["access-control-allow-origin"] == origins[0]
        other = await http.get("/health", headers={"origin": "https://evil.example"})
        assert "access-control-allow-origin" not in other.headers


def test_migrations_match_the_tables_and_can_be_undone(database: str) -> None:
    config = alembic_config(database)
    try:
        command.check(config)
    except CommandError as exc:
        pytest.fail(f"the tables changed without a migration: {exc}")
    command.downgrade(config, "base")
    command.upgrade(config, "head")


def test_tracing_is_off_by_default_and_on_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app(Settings(), ScriptedModel())
    assert setup_tracing(app, "test") is False
    providers: list[object] = []
    monkeypatch.setattr("opentelemetry.trace.set_tracer_provider", providers.append)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4318")
    assert setup_tracing(app, "test") is True
    assert len(providers) == 1
