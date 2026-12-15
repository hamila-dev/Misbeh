"""Gap Detector: what is still missing before a draft makes sense. Plain code, no AI."""

from collections.abc import Sequence
from enum import StrEnum

from .profile import Fact, FactKind, Language


class Gap(StrEnum):
    BACKGROUND = "background"
    STRENGTH = "strength"
    GOAL = "goal"
    UPDATE = "update"  # the profile exists and nothing new was said


def next_gap(facts: Sequence[Fact], has_profile: bool) -> Gap | None:
    """The first missing piece, or None when there is enough for a draft."""
    if has_profile:
        return None if facts else Gap.UPDATE
    known = {fact.kind for fact in facts}
    for kind in (FactKind.BACKGROUND, FactKind.STRENGTH, FactKind.GOAL):
        if kind not in known:
            return Gap(kind.value)
    return None


# Used to open a conversation, and whenever the model cannot write a question.
QUESTIONS: dict[Language, dict[Gap, str]] = {
    Language.EN: {
        Gap.BACKGROUND: "What are you working on or studying these days?",
        Gap.STRENGTH: "What are you good at, or most curious about?",
        Gap.GOAL: "What would you like to find next: a job, a project, people to meet?",
        Gap.UPDATE: "What has changed since we last talked?",
    },
    Language.FR: {
        Gap.BACKGROUND: "Sur quoi travailles-tu, ou qu'étudies-tu en ce moment ?",
        Gap.STRENGTH: "Dans quoi es-tu à l'aise, ou qu'est-ce qui t'intéresse le plus ?",
        Gap.GOAL: "Que cherches-tu pour la suite : un emploi, un projet, des rencontres ?",
        Gap.UPDATE: "Qu'est-ce qui a changé depuis notre dernière conversation ?",
    },
    Language.AR: {
        Gap.BACKGROUND: "على ماذا تعمل، أو ماذا تدرس هذه الأيام؟",
        Gap.STRENGTH: "ما الذي تجيده، أو ما أكثر ما يثير فضولك؟",
        Gap.GOAL: "ما الذي تبحث عنه الآن: عمل، أم مشروع، أم أشخاص تتعرّف عليهم؟",
        Gap.UPDATE: "ما الذي تغيّر منذ آخر محادثة بيننا؟",
    },
}

DRAFT_READY: dict[Language, str] = {
    Language.EN: "I've written a draft of your profile. Nothing is saved until you approve it.",
    Language.FR: "J'ai rédigé un brouillon de ton profil. Rien n'est enregistré sans ton accord.",
    Language.AR: "كتبتُ مسودة لملفك المهني. لن يُحفظ شيء قبل موافقتك.",
}

ASK_WHAT_TO_CHANGE: dict[Language, str] = {
    Language.EN: "No problem, I didn't save it. What should I change?",
    Language.FR: "Pas de souci, je ne l'ai pas enregistré. Que dois-je changer ?",
    Language.AR: "لا بأس، لم أحفظها. ما الذي تريد تغييره؟",
}
