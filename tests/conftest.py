"""Shared fixtures. The tests use a real PostgreSQL and a scripted model, never a real one.

Start a database with `docker compose up -d db`, or set MISBEH_TEST_DATABASE_URL.
"""

import asyncio
import json
import os
import uuid
from collections.abc import AsyncGenerator, Callable, Iterator
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from asgi_lifespan import LifespanManager
from httpx2 import ASGITransport, AsyncClient, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from misbeh.ai.model import Check
from misbeh.config import DEV_DATABASE_URL, Settings
from misbeh.main import create_app
from misbeh.profile import FactKind

AMIRA = "dev-token-amira"
KARIM = "dev-token-karim"
SERVER = os.environ.get("MISBEH_TEST_DATABASE_URL", DEV_DATABASE_URL)
PROFILE = {
    "who_i_am": "I study computer science and I am good at Python.",
    "what_im_looking_for": "I am looking for an AI internship.",
    "intent_tags": ["artificial-intelligence", "internship"],
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never read the developer's own .env file."""
    monkeypatch.setattr(Settings, "model_config", Settings.model_config | {"env_file": None})
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)


def alembic_config(url: str) -> Config:
    config = Config("alembic.ini")
    config.attributes.update(url=url, quiet=True)
    return config


def _admin(statement: str) -> None:
    async def run() -> None:
        engine = create_async_engine(SERVER, isolation_level="AUTOCOMMIT")
        async with engine.connect() as connection:
            await connection.execute(text(statement))
        await engine.dispose()

    asyncio.run(run())


@pytest.fixture(scope="session")
def database() -> Iterator[str]:
    """A database of our own, built by the real migrations and dropped at the end."""
    name = f"misbeh_test_{uuid.uuid4().hex[:8]}"
    _admin(f"CREATE DATABASE {name}")
    url = make_url(SERVER).set(database=name).render_as_string(hide_password=False)
    command.upgrade(alembic_config(url), "head")
    yield url
    _admin(f"DROP DATABASE {name} WITH (FORCE)")


class ScriptedModel:
    """Finds facts by keyword in the user's messages, and records what it was sent."""

    name = "scripted"

    def __init__(self) -> None:
        self.keywords = {
            "study": FactKind.BACKGROUND,
            "python": FactKind.STRENGTH,
            "looking for": FactKind.GOAL,
        }
        self.language = "en"
        self.draft: dict[str, Any] = dict(PROFILE)
        self.sent: list[tuple[str, str, Any]] = []
        self.before: Callable[[str], Any] | None = None  # runs before each answer
        self.started = asyncio.Event()  # set when the model starts thinking
        self.closed = False

    async def generate[T: BaseModel](
        self, task: str, shape: type[T], instructions: str, data: str, check: Check[T] | None = None
    ) -> T:
        self.sent.append((task, instructions, json.loads(data)))
        self.started.set()
        if self.before:
            await self.before(task)
        answers = {
            "extract": lambda: {"language": self.language, "facts": self._facts(json.loads(data))},
            "ask": lambda: {"text": f"A question? {instructions.split('about: ')[1][:30]}"},
            "draft": lambda: self.draft,
        }
        result = shape.model_validate(answers[task]())
        assert not check or check(result) is None
        return result

    def _facts(self, turns: list[dict[str, str]]) -> list[dict[str, str]]:
        return [
            {"kind": kind, "statement": t["content"][:200], "quote": word}
            for t in turns
            if t["role"] == "user"
            for word, kind in self.keywords.items()
            if word in t["content"].lower()
        ]

    async def close(self) -> None:
        self.closed = True


class Api:
    """The running app, and shortcuts for the steps most tests share."""

    def __init__(self, http: AsyncClient, model: ScriptedModel, database: str) -> None:
        self.http = http
        self.model = model
        self.database = database

    async def call(
        self, method: str, path: str, body: Any = None, token: str | None = AMIRA
    ) -> Response:
        headers = {"authorization": f"Bearer {token}"} if token else {}
        return await self.http.request(method, path, json=body, headers=headers)

    async def ok(self, method: str, path: str, body: Any = None, token: str = AMIRA) -> Any:
        response = await self.call(method, path, body, token)
        assert response.is_success, response.text
        return response.json() if response.content else None

    async def start(self, token: str = AMIRA, **body: Any) -> str:
        return (await self.ok("POST", "/conversations", body or None, token))["id"]

    async def say(self, conversation: str, content: str, token: str = AMIRA) -> Any:
        path = f"/conversations/{conversation}/messages"
        return await self.ok("POST", path, {"content": content}, token)

    async def draft(self, token: str = AMIRA) -> Any:
        """Go straight to a pending draft."""
        conversation = await self.start(token)
        said = "I study CS, I love Python, and I am looking for an internship."
        return (await self.say(conversation, said, token))["draft"]

    async def rows(self, query: str) -> list[Any]:
        engine = create_async_engine(self.database)
        async with engine.connect() as connection:
            rows = list((await connection.execute(text(query))).all())
        await engine.dispose()
        return rows


@pytest.fixture
def model() -> ScriptedModel:
    return ScriptedModel()


@pytest.fixture
def settings(database: str) -> Settings:
    return Settings.model_validate(
        {"database_url": database, "messages_per_day": 50, "messages_per_conversation": 6}
    )


@pytest.fixture
async def api(settings: Settings, model: ScriptedModel) -> AsyncGenerator[Api]:
    url = settings.database_url.get_secret_value()
    app = create_app(settings, model)
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with (
        LifespanManager(app),
        AsyncClient(transport=transport, base_url="http://test") as http,
    ):
        yield Api(http, model, url)
    engine = create_async_engine(url)
    async with engine.begin() as connection:
        await connection.execute(text("TRUNCATE users CASCADE"))
    await engine.dispose()
