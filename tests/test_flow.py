"""From the first question to an approved profile."""

import pytest

from .conftest import PROFILE, Api

pytestmark = pytest.mark.anyio


async def test_the_whole_path(api: Api) -> None:
    started = await api.ok("POST", "/conversations")
    conversation = started["id"]
    assert started["status"] == "collecting"
    assert [m["role"] for m in started["messages"]] == ["assistant"]

    # The gap detector asks for what is missing, in order.
    reply = await api.say(conversation, "Hello there")
    assert "what they do or study" in reply["reply"]
    reply = await api.say(conversation, "I study computer science")
    assert "their skills" in reply["reply"]
    reply = await api.say(conversation, "Mostly Python")
    assert "what they are looking for" in reply["reply"]
    assert reply["draft"] is None
    assert (await api.call("GET", f"/conversations/{conversation}/draft")).status_code == 404

    reply = await api.say(conversation, "I'm looking for an internship")
    draft = reply["draft"]
    assert draft["status"] == "pending_approval"
    assert draft["content"] == PROFILE
    assert "until you approve" in reply["reply"]
    assert await api.ok("GET", f"/conversations/{conversation}/draft") == draft

    # Nothing reaches the profile before approval.
    me = await api.ok("GET", "/me")
    assert me == {"profile_id": None, "open_conversation_id": conversation}
    assert await api.rows("SELECT * FROM profiles") == []

    profile = await api.ok("POST", f"/drafts/{draft['id']}/approve", {"version": 1})
    assert {k: profile[k] for k in PROFILE} == PROFILE
    assert await api.ok("GET", f"/profiles/{profile['id']}") == profile
    assert await api.ok("GET", "/me") == {
        "profile_id": profile["id"],
        "open_conversation_id": None,
    }
    found = await api.ok("GET", f"/conversations/{conversation}")
    assert found["status"] == "completed"
    assert [d["event_type"] for d in found["decisions"]] == ["draft_created", "draft_approved"]
    assert found["decisions"][0]["details"]["model"] == "scripted"
    assert len(found["messages"]) == 9


async def test_edit_then_approve_saves_the_edit(api: Api) -> None:
    draft = await api.draft()
    path = f"/drafts/{draft['id']}"
    body = {"version": 1, "who_i_am": "I build things.", "intent_tags": ["design", "design"]}
    edited = await api.ok("PATCH", path, body)
    assert edited["version"] == 2
    assert edited["content"]["intent_tags"] == ["design"]
    assert edited["content"]["what_im_looking_for"] == PROFILE["what_im_looking_for"]

    # Approving the version the user saw before the edit is refused.
    stale = await api.call("POST", f"{path}/approve", {"version": 1})
    assert stale.status_code == 409
    assert await api.rows("SELECT * FROM profiles") == []

    profile = await api.ok("POST", f"{path}/approve", {"version": 2})
    assert profile["who_i_am"] == "I build things."
    ((details,),) = await api.rows(
        "SELECT details FROM decision_events WHERE event_type = 'draft_edited'"
    )
    assert details["fields"] == ["intent_tags", "who_i_am"]
    assert "I build things" not in str(details)


async def test_an_edit_that_changes_nothing_keeps_the_version(api: Api) -> None:
    draft = await api.draft()
    body = {"version": 1, "who_i_am": PROFILE["who_i_am"]}
    assert (await api.ok("PATCH", f"/drafts/{draft['id']}", body))["version"] == 1


async def test_reject_then_try_again(api: Api) -> None:
    draft = await api.draft()
    body = {"version": 1, "reason": "Too short"}
    rejected = await api.ok("POST", f"/drafts/{draft['id']}/reject", body)
    assert rejected["status"] == "rejected"
    assert await api.rows("SELECT * FROM profiles") == []

    conversation = draft["conversation_id"]
    found = await api.ok("GET", f"/conversations/{conversation}")
    assert found["status"] == "collecting"
    assert [m["content"] for m in found["messages"][-2:]] == [
        "Too short",
        "No problem, I didn't save it. What should I change?",
    ]

    api.model.draft = PROFILE | {"who_i_am": "A longer text."}
    again = (await api.say(conversation, "Mention that I like teaching"))["draft"]
    assert again["id"] != draft["id"]
    task, _, sent = api.model.sent[-1]
    assert task == "draft"
    assert sent["last_draft"] == PROFILE
    assert sent["feedback"][-2:] == ["Too short", "Mention that I like teaching"]


async def test_a_new_message_replaces_the_pending_draft(api: Api) -> None:
    first = await api.draft()
    second = (await api.say(first["conversation_id"], "I also study design"))["draft"]
    old = await api.call("POST", f"/drafts/{first['id']}/approve", {"version": 1})
    assert old.status_code == 409
    assert "superseded" in old.json()["detail"]
    await api.ok("POST", f"/drafts/{second['id']}/approve", {"version": 1})
    events = await api.ok("GET", f"/conversations/{first['conversation_id']}")
    assert [d["event_type"] for d in events["decisions"]] == [
        "draft_created",
        "draft_superseded",
        "draft_created",
        "draft_approved",
    ]


@pytest.mark.parametrize("action", ["approve", "reject"])
async def test_a_decision_is_final(api: Api, action: str) -> None:
    path = f"/drafts/{(await api.draft())['id']}"
    await api.ok("POST", f"{path}/{action}", {"version": 1})
    for again in ("approve", "reject"):
        assert (await api.call("POST", f"{path}/{again}", {"version": 1})).status_code == 409
    edit = await api.call("PATCH", path, {"version": 1, "who_i_am": "x"})
    assert edit.status_code == 409


async def test_a_returning_user_updates_the_same_profile(api: Api) -> None:
    draft = await api.draft()
    first = await api.ok("POST", f"/drafts/{draft['id']}/approve", {"version": 1})
    late = await api.call(
        "POST", f"/conversations/{draft['conversation_id']}/messages", {"content": "hi"}
    )
    assert late.status_code == 409

    started = await api.ok("POST", "/conversations", {"language": "fr"})
    assert started["messages"][0]["content"].startswith("Qu'est-ce qui a changé")
    reply = await api.say(started["id"], "Hello again")
    assert "what changed" in reply["reply"]
    api.model.draft = PROFILE | {"who_i_am": "I now teach Python."}
    new = (await api.say(started["id"], "I teach Python now"))["draft"]
    assert api.model.sent[-1][2]["current_profile"] == PROFILE
    second = await api.ok("POST", f"/drafts/{new['id']}/approve", {"version": 1})
    assert second["id"] == first["id"]
    assert second["who_i_am"] == "I now teach Python."
    assert len(await api.rows("SELECT * FROM profiles")) == 1


async def test_replies_follow_the_language_the_user_writes_in(api: Api) -> None:
    conversation = await api.start(language="en")
    api.model.language = "ar"
    await api.say(conversation, "نحب نخدم في الذكاء الاصطناعي")
    assert "Modern Standard Arabic" in api.model.sent[-1][1]
    assert (await api.ok("GET", f"/conversations/{conversation}"))["language"] == "ar"
