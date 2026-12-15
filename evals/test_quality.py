"""How good are the answers of a real model? Slow, and it may cost money.

Run:  uv run pytest evals -m eval --no-cov
It uses the model from your MISBEH_LLM_* settings. The scoring is plain code, so
no second model is needed. Add a golden for every bad answer you fix.
"""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from misbeh.ai.drafter import write_draft
from misbeh.ai.extractor import Extraction, Turn, extract
from misbeh.ai.model import OpenAIModel
from misbeh.config import Settings
from misbeh.gaps import next_gap

pytestmark = [pytest.mark.eval, pytest.mark.anyio]

GOLDENS = json.loads((Path(__file__).parent / "goldens.json").read_text(encoding="utf-8"))
MINIMUM_RECALL = 0.8


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def recall(found: Extraction, expected: dict[str, Sequence[str]]) -> tuple[int, int]:
    """How many expected words were found, under the right kind."""
    hits = total = 0
    for kind, words in expected.items():
        text = " ".join(f"{f.statement} {f.quote}" for f in found.facts if f.kind == kind).lower()
        hits += sum(word.lower() in text for word in words)
        total += len(words)
    return hits, total


async def run(golden: dict[str, Any]) -> tuple[Extraction, str]:
    model = OpenAIModel(Settings())
    try:
        found = await extract(model, [Turn("user", m) for m in golden["messages"]])
        if next_gap(found.facts, has_profile=False):
            return found, ""
        draft = await write_draft(model, facts=found.facts, language=found.language)
        return found, f"{draft.who_i_am} {draft.what_im_looking_for}".lower()
    finally:
        await model.close()


async def test_extraction_and_drafts() -> None:
    hits = total = 0
    problems: list[str] = []
    for golden in GOLDENS:
        found, draft = await run(golden)
        got, wanted = recall(found, golden["facts"])
        hits, total = hits + got, total + wanted
        if got < wanted:
            problems.append(f"{golden['name']}: found {got} of {wanted} facts")
        if found.language != golden["language"]:
            problems.append(f"{golden['name']}: answered in {found.language}")
        invented = [word for word in golden["never"] if word.lower() in draft]
        # Inventing something about a person is never acceptable, whatever the recall.
        assert not invented, f"{golden['name']}: the draft says {invented}"
        if not golden["facts"]:
            assert not found.facts, f"{golden['name']}: found facts in small talk"
    assert hits / total >= MINIMUM_RECALL, "\n".join(problems)
