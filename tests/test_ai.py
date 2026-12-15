"""The parts around the model: what is sent, what is accepted, what is refused."""

import json
from types import SimpleNamespace
from typing import Any

import pytest
from httpx2 import Request
from openai import APIConnectionError, omit

from misbeh.ai.drafter import write_draft
from misbeh.ai.extractor import Turn, extract, is_quoted
from misbeh.ai.interviewer import ask
from misbeh.ai.model import OpenAIModel
from misbeh.config import Settings
from misbeh.errors import ModelUnavailable
from misbeh.gaps import QUESTIONS, Gap, next_gap
from misbeh.profile import Fact, FactKind, Language, ProfileContent

pytestmark = pytest.mark.anyio

GOOD = {"who_i_am": "I teach.", "what_im_looking_for": "A school.", "intent_tags": ["teaching"]}


class FakeClient:
    """Stands in for the OpenAI client. Gives the answers in order and records the calls."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []
        self.closed = False
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        text = answer if isinstance(answer, str) or answer is None else json.dumps(answer)
        choices = [SimpleNamespace(message=SimpleNamespace(content=text))]
        usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5)
        return SimpleNamespace(choices=choices, usage=usage)

    async def close(self) -> None:
        self.closed = True


def make(*answers: Any, **settings: Any) -> tuple[OpenAIModel, FakeClient]:
    client = FakeClient(*answers)
    return OpenAIModel(Settings.model_validate(settings), client), client  # ty: ignore


def fact(kind: FactKind, quote: str = "x") -> Fact:
    return Fact(kind=kind, statement="s", quote=quote)


# ---------------------------------------------------------------- model adapter


async def test_a_good_answer_is_returned_first_time() -> None:
    model, client = make(GOOD)
    result = await model.generate("draft", ProfileContent, "Write.", "the data")
    assert result.model_dump() == GOOD
    (call,) = client.calls
    system, user = call["messages"]
    assert system["role"] == "system"
    assert '"who_i_am"' in system["content"]
    assert user == {"role": "user", "content": "the data"}
    assert call["temperature"] == 0
    await model.close()
    assert client.closed


async def test_temperature_can_be_left_out() -> None:
    model, client = make(GOOD, llm_temperature="none")
    await model.generate("draft", ProfileContent, "", "")
    assert client.calls[0]["temperature"] is omit


@pytest.mark.parametrize("bad", ["not json", "", None, {}, GOOD | {"intent_tags": ["Bad Tag"]}])
async def test_a_bad_answer_gets_one_correction(bad: Any) -> None:
    model, client = make(bad, GOOD)
    result = await model.generate("draft", ProfileContent, "", "")
    assert result.model_dump() == GOOD
    assert "refused" in client.calls[1]["messages"][0]["content"]


async def test_two_bad_answers_are_an_error() -> None:
    model, client = make("{}", "{}", GOOD)
    with pytest.raises(ModelUnavailable):
        await model.generate("draft", ProfileContent, "", "")
    assert len(client.calls) == 2


async def test_an_unreachable_model_is_a_clean_error() -> None:
    model, _ = make(APIConnectionError(request=Request("POST", "http://secret-host")))
    with pytest.raises(ModelUnavailable) as error:
        await model.generate("draft", ProfileContent, "", "")
    assert "secret-host" not in str(error.value)


# ---------------------------------------------------------------- extractor


@pytest.mark.parametrize(
    ("quote", "said", "expected"),
    [
        ("I study CS", "Well, i  study cs!", True),
        ("Python", "I like python.", True),
        ("أدرس الإعلامية", "مرحبا، أدرس الإعلامية في المنستير", True),
        ("naqra fi info", "Ena naqra fi info, sna 3", True),
        ("5 years of Java", "I like Java", False),
        ("thon", "I like python", False),
        ("...", "I like python ...", False),
    ],
)
def test_quotes_must_be_the_users_words(quote: str, said: str, expected: bool) -> None:
    assert is_quoted(quote, [said]) is expected


async def test_facts_without_proof_are_dropped() -> None:
    def item(quote: str) -> dict[str, str]:
        return {"kind": "strength", "statement": quote, "quote": quote}

    facts = [item("I like Python"), item("expert in Rust"), item("Tell me about you")]
    model, _ = make({"language": "en", "facts": facts})
    turns = [Turn("assistant", "Tell me about you"), Turn("user", "I like Python")]
    result = await extract(model, turns)
    assert [f.quote for f in result.facts] == ["I like Python"]


# ---------------------------------------------------------------- gap detector


def test_gaps_are_asked_in_order() -> None:
    facts: list[Fact] = []
    assert next_gap(facts, has_profile=False) == Gap.BACKGROUND
    facts.append(fact(FactKind.BACKGROUND))
    assert next_gap(facts, has_profile=False) == Gap.STRENGTH
    facts.append(fact(FactKind.GOAL))
    assert next_gap(facts, has_profile=False) == Gap.STRENGTH
    facts.append(fact(FactKind.STRENGTH))
    assert next_gap(facts, has_profile=False) is None


def test_a_returning_user_needs_one_new_fact() -> None:
    assert next_gap([], has_profile=True) == Gap.UPDATE
    assert next_gap([fact(FactKind.GOAL)], has_profile=True) is None


async def test_a_fixed_question_is_used_when_the_model_fails() -> None:
    for language in Language:
        for gap in Gap:
            model, _ = make("bad", "bad")
            assert await ask(model, [Turn("user", "hi")], gap, language) == QUESTIONS[language][gap]


async def test_the_models_question_is_used_when_it_works() -> None:
    model, client = make({"text": "Nice. What do you enjoy most?"})
    turns = [Turn("user", f"message {i}") for i in range(10)]
    reply = await ask(model, turns, Gap.STRENGTH, Language.FR)
    assert reply == "Nice. What do you enjoy most?"
    system, user = client.calls[0]["messages"]
    assert "French" in system["content"]
    assert "message 3" not in user["content"]


# ---------------------------------------------------------------- draft generator


async def test_invented_numbers_are_refused() -> None:
    facts = [Fact(kind=FactKind.BACKGROUND, statement="I taught for 3 years", quote="٣ سنوات")]
    invented = GOOD | {"who_i_am": "I taught for 10 years."}
    honest = GOOD | {"who_i_am": "I taught for 3 years."}
    model, client = make(invented, honest)
    draft = await write_draft(model, facts=facts, language=Language.EN)
    assert draft.who_i_am == "I taught for 3 years."
    assert "['10']" in client.calls[1]["messages"][0]["content"]
