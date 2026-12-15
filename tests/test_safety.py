"""Ownership, limits, failures and requests that arrive at the same moment."""

import asyncio
import json

import pytest

from misbeh.config import Settings
from misbeh.errors import ModelUnavailable

from .conftest import AMIRA, KARIM, Api

pytestmark = pytest.mark.anyio


async def test_other_peoples_things_do_not_exist(api: Api) -> None:
    draft = await api.draft(AMIRA)
    conversation = draft["conversation_id"]
    waiting = await api.draft(AMIRA)
    profile = await api.ok("POST", f"/drafts/{draft['id']}/approve", {"version": 1}, AMIRA)
    attempts = [
        ("GET", f"/conversations/{conversation}", None),
        ("POST", f"/conversations/{conversation}/messages", {"content": "hi"}),
        ("GET", f"/conversations/{conversation}/draft", None),
        ("PATCH", f"/drafts/{waiting['id']}", {"version": 1, "who_i_am": "hacked"}),
        ("POST", f"/drafts/{waiting['id']}/approve", {"version": 1}),
        ("POST", f"/drafts/{waiting['id']}/reject", {"version": 1}),
        ("GET", f"/profiles/{profile['id']}", None),
    ]
    for method, path, body in attempts:
        response = await api.call(method, path, body, KARIM)
        assert response.status_code == 404, path
    assert await api.ok("GET", "/me", token=KARIM) == {
        "profile_id": None,
        "open_conversation_id": None,
    }
    assert await api.ok("GET", f"/profiles/{profile['id']}") == profile
    assert (await api.ok("GET", f"/conversations/{waiting['conversation_id']}/draft")) == waiting


async def test_every_route_needs_a_token(api: Api) -> None:
    schema = (await api.call("GET", "/openapi.json", token=None)).json()
    nowhere = "00000000-0000-0000-0000-000000000000"
    checked = 0
    for path, methods in schema["paths"].items():
        if path in {"/health", "/ready"}:
            continue
        url = path
        for name in ("conversation_id", "draft_id", "profile_id"):
            url = url.replace(f"{{{name}}}", nowhere)
        for method in methods:
            for token in (None, "wrong"):
                response = await api.call(method.upper(), url, {"version": 1}, token)
                assert response.status_code == 401, (method, path)
                assert response.headers["www-authenticate"] == "Bearer"
            checked += 1
    assert checked == 10


async def test_delete_me_erases_everything(api: Api) -> None:
    draft = await api.draft()
    await api.ok("POST", f"/drafts/{draft['id']}/approve", {"version": 1})
    await api.draft(KARIM)
    await api.ok("DELETE", "/me")
    tables = ("profiles", "conversations", "messages", "profile_drafts", "decision_events")
    owners = {t: len(await api.rows(f"SELECT id FROM {t}")) for t in tables}  # noqa: S608
    assert owners == {
        "profiles": 0,
        "conversations": 1,
        "messages": 3,
        "profile_drafts": 1,
        "decision_events": 1,
    }
    assert (await api.call("GET", f"/conversations/{draft['conversation_id']}")).status_code == 404


async def test_a_failed_answer_saves_nothing_and_can_be_retried(api: Api) -> None:
    conversation = await api.start()

    async def fail(_: str) -> None:
        raise ModelUnavailable("down")

    api.model.before = fail
    path = f"/conversations/{conversation}/messages"
    response = await api.call("POST", path, {"content": "I study CS"})
    assert (response.status_code, response.json()["code"]) == (503, "model_unavailable")
    assert len((await api.ok("GET", f"/conversations/{conversation}"))["messages"]) == 1
    api.model.before = None
    await api.say(conversation, "I study CS")


async def test_a_crash_tells_nothing_and_frees_the_conversation(api: Api) -> None:
    conversation = await api.start()

    async def crash(_: str) -> None:
        raise RuntimeError("secret: I study CS")

    api.model.before = crash
    path = f"/conversations/{conversation}/messages"
    response = await api.call("POST", path, {"content": "I study CS"})
    assert response.status_code == 500
    assert "secret" not in response.text
    api.model.before = None
    await api.say(conversation, "I study CS")


async def test_two_messages_at_once_one_wins(api: Api) -> None:
    conversation = await api.start()
    both_sent = asyncio.Event()

    async def wait(_: str) -> None:
        await both_sent.wait()

    api.model.before = wait
    path = f"/conversations/{conversation}/messages"
    first = asyncio.create_task(api.call("POST", path, {"content": "one"}))
    await api.model.started.wait()
    second = await api.call("POST", path, {"content": "two"})
    assert second.status_code == 409
    both_sent.set()
    assert (await first).status_code == 200
    contents = [m["content"] for m in (await api.ok("GET", path.rsplit("/", 1)[0]))["messages"]]
    assert "one" in contents
    assert "two" not in contents


async def test_approving_while_a_new_draft_is_written(api: Api) -> None:
    """The approved profile wins, and the late answer is dropped."""
    draft = await api.draft()
    api.model.started.clear()
    approved = asyncio.Event()

    async def wait(_: str) -> None:
        await approved.wait()

    api.model.before = wait
    path = f"/conversations/{draft['conversation_id']}/messages"
    late = asyncio.create_task(api.call("POST", path, {"content": "I study art"}))
    await api.model.started.wait()
    await api.ok("POST", f"/drafts/{draft['id']}/approve", {"version": 1})
    approved.set()
    assert (await late).status_code == 409
    statuses = await api.rows("SELECT status FROM profile_drafts")
    assert [s for (s,) in statuses] == ["approved"]


async def test_ten_approvals_at_once_make_one_decision(api: Api) -> None:
    draft = await api.draft()
    path = f"/drafts/{draft['id']}/approve"
    answers = await asyncio.gather(*[api.call("POST", path, {"version": 1}) for _ in range(10)])
    assert sorted(a.status_code for a in answers) == [200] + [409] * 9
    approved = "SELECT id FROM decision_events WHERE event_type = 'draft_approved'"
    assert len(await api.rows(approved)) == 1


async def test_a_conversation_has_a_maximum_length(api: Api) -> None:
    conversation = await api.start()
    for _ in range(6):
        await api.say(conversation, "Hello")
    path = f"/conversations/{conversation}/messages"
    assert (await api.call("POST", path, {"content": "Hello"})).status_code == 429


class TestDailyLimit:
    @pytest.fixture
    def settings(self, database: str) -> Settings:
        return Settings.model_validate({"database_url": database, "messages_per_day": 3})

    async def test_it_holds_under_a_burst_and_per_user(self, api: Api) -> None:
        answers = await asyncio.gather(*[api.call("POST", "/conversations") for _ in range(10)])
        assert sorted(a.status_code for a in answers) == [201] * 3 + [429] * 7
        assert (await api.call("POST", "/conversations", token=KARIM)).status_code == 201


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/conversations", {"language": "de"}),
        ("POST", "/conversations", {"user_id": "someone"}),
        ("POST", "/conversations/{c}/messages", {"content": "   "}),
        ("POST", "/conversations/{c}/messages", {"content": "x" * 2001}),
        ("POST", "/conversations/not-a-uuid/messages", {"content": "hi"}),
        ("PATCH", "/drafts/{d}", {"version": 1}),
        ("PATCH", "/drafts/{d}", {"who_i_am": "no version"}),
        ("PATCH", "/drafts/{d}", {"version": 1, "who_i_am": ""}),
        ("PATCH", "/drafts/{d}", {"version": 1, "intent_tags": []}),
        ("PATCH", "/drafts/{d}", {"version": 1, "intent_tags": ["Not A Tag"]}),
        ("PATCH", "/drafts/{d}", {"version": 1, "status": "approved"}),
        ("POST", "/drafts/{d}/approve", {}),
    ],
)
async def test_bad_input_is_refused(api: Api, method: str, path: str, body: object) -> None:
    draft = await api.draft()
    url = path.format(c=draft["conversation_id"], d=draft["id"])
    response = await api.call(method, url, body)
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_input"
    assert "xxx" not in response.text
    assert await api.ok("GET", f"/conversations/{draft['conversation_id']}/draft") == draft


async def test_large_bodies_are_refused(api: Api) -> None:
    headers = {"authorization": f"Bearer {AMIRA}", "content-type": "application/json"}
    big = json.dumps({"language": "e" * 40_000}).encode()
    declared = await api.http.post("/conversations", content=big, headers=headers)
    assert declared.status_code == 413

    async def pieces() -> object:
        for _ in range(40):
            yield b" " * 1000

    hidden = await api.http.post("/conversations", content=pieces(), headers=headers)  # ty: ignore
    assert hidden.status_code in {400, 413}
    assert await api.rows("SELECT * FROM conversations") == []


async def test_logs_never_hold_what_the_user_wrote(
    api: Api, capsys: pytest.CaptureFixture[str]
) -> None:
    conversation = await api.start()
    await api.say(conversation, "I study marine-biology")
    draft = await api.draft()
    await api.ok("POST", f"/drafts/{draft['id']}/reject", {"version": 1, "reason": "too-dull"})
    out, err = capsys.readouterr()
    assert "marine-biology" not in out + err
    assert "too-dull" not in out + err


async def test_health_ready_and_request_id(api: Api) -> None:
    r = await api.http.get("/health", headers={"x-request-id": "abc-123"})
    assert (r.status_code, r.headers["x-request-id"]) == (200, "abc-123")
    forged = await api.http.get("/health", headers={"x-request-id": 'a" injected=1'})
    assert len(forged.headers["x-request-id"]) == 32
    assert (await api.http.get("/ready")).status_code == 200
