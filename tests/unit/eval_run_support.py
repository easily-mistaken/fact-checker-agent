"""Builders for the eval harness tests (spec 0006): temp datasets and responders keyed by message text.

Items and votes run concurrently, so every responder picks its reply from the call's prompt and text, never from
call order.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from evals_support import adversarial_root, seeded_root, write_item
from verify_support import claim_text_of

from factcheck.evals.datasets import Dataset, DatasetName, load_dataset
from factcheck.evals.judge import JudgeAnswer, JudgeMatch
from factcheck.llm.client import LLMError
from factcheck.llm.fake import FakeCall, Outcome, Responder, fake_result
from factcheck.models import ClaimList, ExtractedClaim, LLMVerdict, VerifyAnswer

NEWTON_ARTICLE = (
    "Isaac Newton was born in Woolsthorpe. He published the Principia in 1690. His gardener Tobias Wren kept bees.\n"
)

NEWTON_LABELS = """\
[[claims]]
key = "newton-born"
text = "Isaac Newton was born in Woolsthorpe."
quote = "Isaac Newton was born in Woolsthorpe."
verdict = "supported"

[[claims]]
key = "principia"
text = "Isaac Newton published the Principia in 1690."
quote = "He published the Principia in 1690."
verdict = "refuted"
must_mention = ["Newton"]
seed = { original = "1687", kind = "date" }

[[claims]]
key = "bees"
text = "Tobias Wren kept bees."
quote = "His gardener Tobias Wren kept bees."
verdict = "unverifiable"
"""

# Labels of the two seeded items, by claim text: the verdict a perfect verifier returns.
GOLD: dict[str, LLMVerdict] = {
    "Marie Curie was born in Warsaw.": "SUPPORTED",
    "Marie Curie was born in 1869.": "REFUTED",
    "Marie Curie moved to Paris in 1891.": "SUPPORTED",
    "Odile Marchand owned a grey cat.": "UNVERIFIABLE",
    "Isaac Newton was born in Woolsthorpe.": "SUPPORTED",
    "Isaac Newton published the Principia in 1690.": "REFUTED",
    "Tobias Wren kept bees.": "UNVERIFIABLE",
    "Paris is the capital of France.": "SUPPORTED",
    "Lyon lies on the Rhône.": "SUPPORTED",
}


def two_item_root(root: Path, *, adversarial: bool = False) -> Path:
    """Seeded items `curie` (4 claims) and `newton` (3 claims), plus the one item adversarial set if asked."""
    seeded_root(root)
    write_item(root, "newton", article=NEWTON_ARTICLE, labels=NEWTON_LABELS)
    if adversarial:
        adversarial_root(root)
    return root


def load(root: Path, name: DatasetName = "seeded") -> Dataset:
    return load_dataset(root, name)


def verdict_result(verdict: LLMVerdict, *, tokens_in: int = 30, tokens_out: int = 7) -> Outcome:
    answer = VerifyAnswer(verdict=verdict, confidence=0.9, reasoning="Because.")
    return fake_result(answer, prompt_id="verify@v1", model="verify-snap", tokens_in=tokens_in, tokens_out=tokens_out)


type VerifyRule = LLMVerdict | LLMError | Callable[[FakeCall], Outcome]


def verify_responder(overrides: Mapping[str, VerifyRule] | None = None) -> Responder:
    """Answer each vote by its claim text: the override if there is one, else the gold verdict."""
    rules: dict[str, VerifyRule] = dict(overrides or {})

    def respond(call: FakeCall) -> Outcome:
        text = claim_text_of(call)
        rule = rules.get(text, GOLD[text])
        if isinstance(rule, LLMError):
            return rule
        if callable(rule):
            return rule(call)
        return verdict_result(rule)

    return respond


# Extract and judge: replies are chosen by a marker string in the article, which every prompt includes.

MARKERS = ("Marie Curie", "Isaac Newton", "Paris is the capital")

type ExtractRule = Sequence[tuple[str, str]] | LLMError


def marker_of(call: FakeCall) -> str:
    content = call.messages[0].content
    found = [m for m in MARKERS if m in content]
    assert len(found) == 1, f"no single item marker in the prompt: {found}"
    return found[0]


def extract_result(claims: Sequence[tuple[str, str]], *, tokens_in: int = 100, tokens_out: int = 40) -> Outcome:
    parsed = ClaimList(claims=[ExtractedClaim(text=t, quote=q) for t, q in claims])
    return fake_result(parsed, prompt_id="extract@v1", model="extract-snap", tokens_in=tokens_in, tokens_out=tokens_out)


def extract_responder(rules: Mapping[str, ExtractRule]) -> Responder:
    """Answer each extract call from the rule for its item marker: `(text, quote)` pairs, or an error."""

    def respond(call: FakeCall) -> Outcome:
        rule = rules[marker_of(call)]
        return rule if isinstance(rule, LLMError) else extract_result(rule)

    return respond


_EXTRACTED = re.compile(r"<extracted_claims>\n(.*?)</extracted_claims>", re.DOTALL)
_E_LINE = re.compile(r"^E(\d+): (.*)$", re.MULTILINE)

type JudgeTarget = list[str] | int | None
"""Keys the claim states, a trap index, or None for an extra."""


def extracted_of(call: FakeCall) -> list[tuple[int, str]]:
    block = _EXTRACTED.search(call.messages[0].content)
    assert block is not None, "the judge prompt must list the extracted claims"
    return [(int(i), text) for i, text in _E_LINE.findall(block.group(1))]


def judge_result(matches: Sequence[JudgeMatch], *, tokens_in: int = 50, tokens_out: int = 20) -> Outcome:
    return fake_result(
        JudgeAnswer(matches=list(matches)),
        prompt_id="judge@v1",
        model="judge-snap",
        tokens_in=tokens_in,
        tokens_out=tokens_out,
    )


def judge_answer_for(call: FakeCall, targets: Mapping[str, JudgeTarget]) -> Outcome:
    """A correct judge: map each listed claim by its text (unknown texts are extras)."""
    matches: list[JudgeMatch] = []
    for idx, text in extracted_of(call):
        target = targets.get(text)
        keys = target if isinstance(target, list) else []
        trap = target if isinstance(target, int) else None
        matches.append(JudgeMatch(extracted_index=idx, expected_keys=keys, trap_index=trap))
    return judge_result(matches)


def judge_responder(
    targets: Mapping[str, JudgeTarget], overrides: Mapping[str, Callable[[FakeCall], Outcome]] | None = None
) -> Responder:
    """Judge by claim text; an override for an item marker replaces the answer for that item."""
    special = dict(overrides or {})

    def respond(call: FakeCall) -> Outcome:
        override = special.get(marker_of(call))
        return override(call) if override else judge_answer_for(call, targets)

    return respond


# One extraction per seeded item, with a compound claim, a failed must_mention, a duplicate, an extra with an
# unlocated span, and a missed required claim (bees).
CURIE_CLAIMS = [
    ("Marie Curie was born in Warsaw in 1869.", "Marie Curie was born in Warsaw in 1869"),
    ("She moved to Paris in 1891.", "She moved to Paris in 1891"),
    ("Odile Marchand owned a grey cat.", "A neighbour named Odile Marchand owned a grey cat."),
]
NEWTON_CLAIMS = [
    ("Isaac Newton was born in Woolsthorpe.", "Isaac Newton was born in Woolsthorpe."),
    ("Newton was born in Woolsthorpe.", "Newton was born in Woolsthorpe"),
    ("Isaac Newton published the Principia in 1690.", "He published the Principia in 1690."),
    ("Tobias Wren was a gardener.", "a passage the article never had"),
]
EXTRACTIONS: dict[str, ExtractRule] = {"Marie Curie": CURIE_CLAIMS, "Isaac Newton": NEWTON_CLAIMS}
JUDGE_TARGETS: dict[str, JudgeTarget] = {
    "Marie Curie was born in Warsaw in 1869.": ["born-warsaw", "born-year"],
    "She moved to Paris in 1891.": ["moved-paris"],
    "Odile Marchand owned a grey cat.": ["cat"],
    "Isaac Newton was born in Woolsthorpe.": ["newton-born"],
    "Newton was born in Woolsthorpe.": ["newton-born"],
    "Isaac Newton published the Principia in 1690.": ["principia"],
    "Paris is the capital of France.": ["paris-capital"],
    "Lyon lies on the Rhône.": ["lyon-rhone"],
    "Paris is the best city in the world.": 0,
}
ADVERSARIAL_CLAIMS = [
    ("Paris is the capital of France.", "Paris is the capital of France."),
    ("Paris is the best city in the world.", "It is the best city in the world."),
    ("Lyon lies on the Rhône.", "Lyon lies on the Rhône."),
]


def full_script(
    *,
    extract: Mapping[str, ExtractRule] | None = None,
    judge: Mapping[str, Callable[[FakeCall], Outcome]] | None = None,
    verify: Mapping[str, VerifyRule] | None = None,
) -> dict[str, Responder]:
    """A fake script for every step: the default extractions, a correct judge, and gold votes, with overrides."""
    rules: dict[str, ExtractRule] = {**EXTRACTIONS, "Paris is the capital": ADVERSARIAL_CLAIMS, **(extract or {})}
    return {
        "extract@v1": extract_responder(rules),
        "judge@v1": judge_responder(JUDGE_TARGETS, judge),
        "verify@v1": verify_responder(verify),
    }
