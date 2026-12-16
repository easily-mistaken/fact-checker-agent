"""Builders for the eval harness tests (spec 0006): temp datasets and responders keyed by message text.

Items and votes run concurrently, so every responder picks its reply from the call's prompt and text, never from
call order.
"""

from collections.abc import Callable, Mapping
from pathlib import Path

from evals_support import adversarial_root, seeded_root, write_item
from verify_support import claim_text_of

from factcheck.evals.datasets import Dataset, DatasetName, load_dataset
from factcheck.llm.client import LLMError
from factcheck.llm.fake import FakeCall, Outcome, Responder, fake_result
from factcheck.models import LLMVerdict, VerifyAnswer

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
