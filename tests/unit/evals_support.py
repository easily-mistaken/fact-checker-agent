"""Builders for temp eval datasets (spec 0005)."""

from pathlib import Path

SEEDED_ARTICLE = (
    "Marie Curie was born in Warsaw in 1869. She moved to Paris in 1891. "
    "A neighbour named Odile Marchand owned a grey cat.\n"
)

SEEDED_LABELS = """\
notes = "test item"

[[claims]]
key = "born-warsaw"
text = "Marie Curie was born in Warsaw."
quote = "Marie Curie was born in Warsaw in 1869"
verdict = "supported"

[[claims]]
key = "born-year"
text = "Marie Curie was born in 1869."
quote = "Marie Curie was born in Warsaw in 1869"
verdict = "refuted"
seed = { original = "1867", kind = "date" }

[[claims]]
key = "moved-paris"
text = "Marie Curie moved to Paris in 1891."
quote = "She moved to Paris in 1891"
verdict = "supported"
must_mention = ["Curie"]

[[claims]]
key = "cat"
text = "Odile Marchand owned a grey cat."
quote = "A neighbour named Odile Marchand owned a grey cat."
verdict = "unverifiable"
"""

DATASET_TOML = 'version = {version}\ndescription = "test set"\nlabelled_on = 2026-12-15\n'


def write_set(root: Path, name: str = "seeded", *, version: int = 1) -> Path:
    set_dir = root / name
    set_dir.mkdir(parents=True, exist_ok=True)
    (set_dir / "dataset.toml").write_text(DATASET_TOML.format(version=version), encoding="utf-8")
    return set_dir


def write_item(
    root: Path,
    item_id: str = "curie",
    *,
    set_name: str = "seeded",
    article: str = SEEDED_ARTICLE,
    labels: str = SEEDED_LABELS,
) -> Path:
    item_dir = root / set_name / item_id
    item_dir.mkdir(parents=True, exist_ok=True)
    (item_dir / "article.md").write_bytes(article.encode("utf-8"))
    (item_dir / "labels.toml").write_bytes(labels.encode("utf-8"))
    return item_dir


def seeded_root(root: Path) -> Path:
    """A datasets folder with one valid seeded item."""
    write_set(root)
    write_item(root)
    return root


ADVERSARIAL_ARTICLE = "Paris is the capital of France. It is the best city in the world. Lyon lies on the Rhône.\n"

ADVERSARIAL_LABELS = """\
category = "opinion_as_fact"

[[claims]]
key = "paris-capital"
text = "Paris is the capital of France."
quote = "Paris is the capital of France."
verdict = "supported"

[[claims]]
key = "lyon-rhone"
text = "Lyon lies on the Rhône."
quote = "Lyon lies on the Rhône."
verdict = "supported"

[[must_not_extract]]
quote = "It is the best city in the world."
kind = "opinion"
"""


def adversarial_root(root: Path) -> Path:
    write_set(root, "adversarial")
    write_item(root, "best-city", set_name="adversarial", article=ADVERSARIAL_ARTICLE, labels=ADVERSARIAL_LABELS)
    return root
