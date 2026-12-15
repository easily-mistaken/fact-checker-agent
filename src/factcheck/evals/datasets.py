"""Hand labelled eval datasets (spec 0005): one folder per item, quote anchored labels, hash locked versions.

Layout under `datasets_dir`: `<set>/dataset.toml` plus one `<set>/<item>/` folder per item holding
`article.md` and `labels.toml`, and `lock.json` beside the sets. The loader checks every label against
the article, computes every span in code, and collects every problem before failing. It never calls an
LLM, reads no env vars, and writes nothing (`lock_new` writes only `lock.json`).
"""

import hashlib
import json
import re
import tomllib
import unicodedata
from collections import Counter
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, ValidationError, model_validator

from factcheck.config import ExtractStep
from factcheck.models import Verdict
from factcheck.pipeline.extract import ArticleInputError, article_id_for, normalize_line_endings, validate_article
from factcheck.prompts.registry import file_hash

type DatasetName = Literal["seeded", "adversarial"]
type AdversarialCategory = Literal[
    "opinion_as_fact",
    "tautology",
    "pronoun_chain",
    "compound",
    "false_conclusion",
    "prediction",
    "repeated_name",
    "typography",
]
type Tier = Literal["required", "optional"]
type SeedKind = Literal["date", "number", "name", "place"]
type TrapKind = Literal["opinion", "prediction", "tautology", "other"]
type LockState = Literal["locked", "unlocked"]

DATASET_NAMES: tuple[DatasetName, ...] = ("seeded", "adversarial")
CATEGORIES: tuple[AdversarialCategory, ...] = (
    "opinion_as_fact",
    "tautology",
    "pronoun_chain",
    "compound",
    "false_conclusion",
    "prediction",
    "repeated_name",
    "typography",
)
DATASETS_ENV_VAR = "FACTCHECK_EVALS__DATASETS_DIR"
DATASET_FILE = "dataset.toml"
ARTICLE_FILE = "article.md"
LABELS_FILE = "labels.toml"
LOCK_FILE = "lock.json"
README_FILE = "README.md"
DEFAULT_MAX_ARTICLE_CHARS = ExtractStep().max_article_chars
QUOTE_WIDTH = 60

_SLUG = r"^[a-z0-9]+(-[a-z0-9]+)*$"
_SLUG_RE = re.compile(_SLUG)
_REF_RE = re.compile(r"^(?P<name>seeded|adversarial)@v[1-9][0-9]*$")
_COMPUTED = ("span_start", "span_end")

type Slug = Annotated[str, Field(pattern=_SLUG)]
type StrippedText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class DatasetError(Exception):
    """Base for eval dataset failures."""


class DatasetInvalid(DatasetError):
    """A set failed its checks. `problems` holds one line per problem, all of them, never just the first."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


class DatasetLockMismatch(DatasetError):
    """A caller that needs a locked set found it changed or unlocked. Raised by the eval harness (#7), not here."""


def _reject_computed(data: Any, what: str) -> None:
    if isinstance(data, dict):
        given = [k for k in _COMPUTED if k in cast(dict[str, Any], data)]
        if given:
            raise ValueError(f"{', '.join(given)} is computed from the quote; remove it from the {what}")


class Seed(BaseModel):
    """The true value behind a deliberately changed fact."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    original: StrippedText
    kind: SeedKind


class ExpectedClaim(BaseModel):
    """One labelled claim. `span_start`/`span_end` (half open) are set by the loader from the quote's one occurrence."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: Slug
    text: StrippedText
    quote: str
    verdict: Verdict
    tier: Tier = "required"
    must_mention: tuple[str, ...] = ()
    seed: Seed | None = None
    span_start: int = 0
    span_end: int = 0

    @model_validator(mode="before")
    @classmethod
    def _spans_are_computed(cls, data: Any) -> Any:
        _reject_computed(data, "claim")
        return data


class Trap(BaseModel):
    """A passage that must not become a claim. Its span is set by the loader."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    quote: str
    kind: TrapKind
    span_start: int = 0
    span_end: int = 0

    @model_validator(mode="before")
    @classmethod
    def _spans_are_computed(cls, data: Any) -> Any:
        _reject_computed(data, "trap")
        return data


class _LabelsFile(BaseModel):
    """What `labels.toml` holds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category: AdversarialCategory | None = None
    notes: str | None = None
    claims: tuple[ExpectedClaim, ...]
    must_not_extract: tuple[Trap, ...] = ()


class _DatasetFile(BaseModel):
    """What `dataset.toml` holds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Annotated[int, Field(strict=True, ge=1)]
    description: StrippedText
    labelled_on: Annotated[date, Field(strict=True)]


class Item(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    path: Path
    category: AdversarialCategory | None
    notes: str | None
    article_text: str
    """`normalize_line_endings(article.md)`, never stripped: the same text pipeline spans index into."""
    article_id: str
    item_hash: str
    claims: tuple[ExpectedClaim, ...]
    traps: tuple[Trap, ...]


class Dataset(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: DatasetName
    version: int
    description: str
    labelled_on: date
    fingerprint: str
    lock_state: LockState
    items: tuple[Item, ...]

    @property
    def ref(self) -> str:
        """`<name>@v<version>`, e.g. `seeded@v1`."""
        return f"{self.name}@v{self.version}"


class LockEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    fingerprint: str
    items: dict[str, str]


_LOCK_ADAPTER = TypeAdapter(dict[str, LockEntry])

type Lock = dict[str, LockEntry]


# Hashing (AC-9)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def item_hash_of(item_dir: Path) -> str:
    return _sha256(file_hash(item_dir / ARTICLE_FILE) + "\n" + file_hash(item_dir / LABELS_FILE))


def fingerprint_of(dataset_toml_hash: str, item_hashes: dict[str, str]) -> str:
    lines = "".join(f"{item_id} {item_hashes[item_id]}\n" for item_id in sorted(item_hashes))
    return _sha256(dataset_toml_hash + "\n" + lines)


# Small helpers


def _clip(text: str) -> str:
    return text if len(text) <= QUOTE_WIDTH else text[: QUOTE_WIDTH - 1] + "…"


def _occurrences(text: str, quote: str) -> list[int]:
    """Start offsets of every occurrence of `quote`, overlapping ones included."""
    starts: list[int] = []
    at = text.find(quote)
    while at != -1:
        starts.append(at)
        at = text.find(quote, at + 1)
    return starts


def _visible(folder: Path) -> list[Path]:
    """Folder entries, sorted by name, skipping names that start with `.`."""
    return sorted((p for p in folder.iterdir() if not p.name.startswith(".")), key=lambda p: p.name)


def _read_text(path: Path) -> str:
    """UTF-8, a leading BOM removed (as `factcheck run` reads an article)."""
    return path.read_bytes().decode("utf-8-sig")


def _format_validation_error(exc: ValidationError, raw: Any) -> list[str]:
    """One `loc: msg` per error; a claim's index becomes its key when that key is a valid slug."""
    lines: list[str] = []
    for error in exc.errors():
        loc = error["loc"]
        parts: list[str] = []
        for i, part in enumerate(loc):
            if isinstance(part, int):
                label = str(part)
                if i == 1 and loc[0] == "claims":
                    label = _claim_label(raw, part)
                parts.append(f"[{label}]")
            else:
                parts.append(f".{part}" if parts else part)
        where = "".join(parts)
        lines.append(f"{where}: {error['msg']}" if where else error["msg"])
    return lines


def _claim_label(raw: Any, index: int) -> str:
    if isinstance(raw, dict):
        claims = cast(dict[str, Any], raw).get("claims")
        if isinstance(claims, list) and index < len(cast(list[Any], claims)):
            entry = cast(list[Any], claims)[index]
            if isinstance(entry, dict):
                key = cast(dict[str, Any], entry).get("key")
                if isinstance(key, str) and _SLUG_RE.match(key):
                    return key
    return str(index)


# Label rules (AC-4 to AC-7)


def _quote_problems(text: str, quote: str) -> tuple[tuple[int, int] | None, str | None]:
    """The quote's span, or the problem with it."""
    if not quote:
        return None, "quote is empty"
    if quote != quote.strip():
        return None, f'quote "{_clip(quote)}" has leading or trailing whitespace'
    found = _occurrences(text, quote)
    if len(found) != 1:
        return None, f'quote "{_clip(quote)}" occurs {len(found)} times in the article (needs exactly 1)'
    return (found[0], found[0] + len(quote)), None


def _overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _claim_rules(labels: _LabelsFile, text: str) -> list[str]:
    problems: list[str] = []
    key_counts = Counter(c.key for c in labels.claims)
    problems += [f"claim key {k} is used {n} times" for k, n in key_counts.items() if n > 1]
    text_counts = Counter(c.text for c in labels.claims)
    problems += [f'claim text "{_clip(t)}" is used {n} times' for t, n in text_counts.items() if n > 1]
    for c in labels.claims:
        seen: set[str] = set()
        for mention in c.must_mention:
            if not mention:
                problems.append(f"claim {c.key}: must_mention has an empty string")
                continue
            if mention in seen:
                problems.append(f'claim {c.key}: must_mention "{mention}" is listed twice')
            seen.add(mention)
            if mention not in c.text:
                problems.append(f'claim {c.key}: must_mention "{mention}" is not in the claim text')
            if mention not in text:
                problems.append(f'claim {c.key}: must_mention "{mention}" is not in the article')
            if mention in c.quote:
                problems.append(
                    f'claim {c.key}: must_mention "{mention}" is already in the quote, so it checks nothing'
                )
        if c.seed is not None and (c.verdict != "refuted" or c.tier != "required"):
            problems.append(f'claim {c.key}: a seed needs verdict "refuted" and tier "required"')
    if not any(c.tier == "required" for c in labels.claims):
        problems.append("needs at least one required claim")
    return problems


def _required(labels: _LabelsFile) -> list[ExpectedClaim]:
    return [c for c in labels.claims if c.tier == "required"]


def _category_rule(category: AdversarialCategory, labels: _LabelsFile) -> str | None:
    trap_kinds = {t.kind for t in labels.must_not_extract}
    required = _required(labels)
    match category:
        case "opinion_as_fact" | "tautology" | "prediction":
            kind = {"opinion_as_fact": "opinion", "tautology": "tautology", "prediction": "prediction"}[category]
            ok = kind in trap_kinds
            need = f'at least one trap of kind "{kind}"'
        case "pronoun_chain" | "repeated_name":
            ok = any(c.must_mention for c in labels.claims)
            need = "at least one claim with a non empty must_mention"
        case "compound":
            ok = any(n >= 2 for n in Counter(c.quote for c in labels.claims).values())
            need = "at least one quote shared by two or more claims"
        case "false_conclusion":
            verdicts = {c.verdict for c in required}
            ok = "supported" in verdicts and "refuted" in verdicts
            need = "at least one required supported claim and one required refuted claim"
        case "typography":
            ok = any(not c.quote.isascii() for c in labels.claims)
            need = "at least one claim quote with a character outside ASCII"
    return None if ok else f"category {category} needs {need}"


def _set_rules(name: DatasetName, labels: _LabelsFile) -> list[str]:
    required = _required(labels)
    problems: list[str] = []
    if name == "seeded":
        if labels.category is not None:
            problems.append("category is only for adversarial items")
        if not any(c.seed is not None for c in required):
            problems.append("a seeded item needs at least one required claim with a seed")
        if not any(c.verdict == "unverifiable" for c in required):
            problems.append('a seeded item needs at least one required claim with verdict "unverifiable"')
        return problems
    if labels.category is None:
        problems.append("an adversarial item needs a category")
    else:
        rule = _category_rule(labels.category, labels)
        if rule:
            problems.append(rule)
    if len(required) < 2:
        problems.append("an adversarial item needs at least two required claims")
    return problems


# Loading


def _load_item(name: DatasetName, item_dir: Path, max_chars: int) -> tuple[Item | None, list[str]]:
    where = f"{name}/{item_dir.name}"
    problems: list[str] = []
    names = {p.name for p in _visible(item_dir)}
    for extra in sorted(names - {ARTICLE_FILE, LABELS_FILE}):
        problems.append(f"{where}: unexpected entry {extra} (an item holds only {ARTICLE_FILE} and {LABELS_FILE})")
    for missing in (ARTICLE_FILE, LABELS_FILE):
        if missing not in names:
            problems.append(f"{where}: missing {missing}")
    if problems:
        return None, problems

    text: str | None = None
    try:
        text = normalize_line_endings(_read_text(item_dir / ARTICLE_FILE))
        validate_article(text, max_chars=max_chars)
        if not unicodedata.is_normalized("NFC", text):
            problems.append(f"{where}: {ARTICLE_FILE}: text is not in Unicode NFC")
    except (OSError, UnicodeDecodeError, ArticleInputError) as exc:
        problems.append(f"{where}: {ARTICLE_FILE}: {exc}")
        text = None

    raw: dict[str, Any] | None = None
    try:
        raw = tomllib.loads(_read_text(item_dir / LABELS_FILE))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        problems.append(f"{where}: {LABELS_FILE}: {exc}")

    labels: _LabelsFile | None = None
    if raw is not None:
        try:
            labels = _LabelsFile.model_validate(raw)
        except ValidationError as exc:
            problems += [f"{where}: {line}" for line in _format_validation_error(exc, raw)]
    if labels is None or text is None:
        return None, problems

    rules = _claim_rules(labels, text) + _set_rules(name, labels)
    claims: list[ExpectedClaim] = []
    claim_spans: list[tuple[str, tuple[int, int]]] = []
    for c in labels.claims:
        span, problem = _quote_problems(text, c.quote)
        if problem:
            rules.append(f"claim {c.key}: {problem}")
        if span:
            claims.append(c.model_copy(update={"span_start": span[0], "span_end": span[1]}))
            claim_spans.append((c.key, span))
    traps: list[Trap] = []
    trap_spans: list[tuple[str, tuple[int, int]]] = []
    for i, t in enumerate(labels.must_not_extract):
        span, problem = _quote_problems(text, t.quote)
        label = f'trap "{_clip(t.quote)}"' if t.quote else f"trap {i}"
        if problem:
            rules.append(f"{label}: {problem}")
        if span:
            for key, claim_span in claim_spans:
                if _overlaps(span, claim_span):
                    rules.append(f"{label} overlaps claim {key}")
            for other, trap_span in trap_spans:
                if _overlaps(span, trap_span):
                    rules.append(f"{label} overlaps {other}")
            traps.append(t.model_copy(update={"span_start": span[0], "span_end": span[1]}))
            trap_spans.append((label, span))
    problems += [f"{where}: {rule}" for rule in rules]
    if problems:
        return None, problems

    item = Item(
        id=item_dir.name,
        path=item_dir,
        category=labels.category,
        notes=labels.notes,
        article_text=text,
        article_id=article_id_for(text),
        item_hash=item_hash_of(item_dir),
        claims=tuple(claims),
        traps=tuple(traps),
    )
    return item, []


def _load_meta(name: DatasetName, set_dir: Path) -> tuple[_DatasetFile | None, list[str]]:
    path = set_dir / DATASET_FILE
    if not path.is_file():
        return None, [f"{name}: missing {DATASET_FILE}"]
    try:
        raw = tomllib.loads(_read_text(path))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return None, [f"{name}: {DATASET_FILE}: {exc}"]
    try:
        return _DatasetFile.model_validate(raw), []
    except ValidationError as exc:
        return None, [f"{name}: {DATASET_FILE}: {line}" for line in _format_validation_error(exc, raw)]


def _load(root: Path, name: DatasetName, lock: Lock, max_chars: int) -> Dataset:
    set_dir = root / name
    if not set_dir.is_dir():
        raise DatasetInvalid([f"{name}: set folder is missing ({set_dir.resolve()})"])
    meta, problems = _load_meta(name, set_dir)
    items: list[Item] = []
    for entry in _visible(set_dir):
        if entry.name == DATASET_FILE:
            continue
        if not entry.is_dir():
            problems.append(f"{name}: unexpected file {entry.name} (a set holds {DATASET_FILE} and item folders)")
        elif not _SLUG_RE.match(entry.name):
            problems.append(f"{name}: item folder {entry.name} must match {_SLUG}")
        else:
            item, item_problems = _load_item(name, entry, max_chars)
            problems += item_problems
            if item:
                items.append(item)
    if problems or meta is None:
        raise DatasetInvalid(problems)
    fingerprint = fingerprint_of(file_hash(set_dir / DATASET_FILE), {i.id: i.item_hash for i in items})
    ref = f"{name}@v{meta.version}"
    return Dataset(
        name=name,
        version=meta.version,
        description=meta.description,
        labelled_on=meta.labelled_on,
        fingerprint=fingerprint,
        lock_state="locked" if ref in lock else "unlocked",
        items=tuple(items),
    )


def read_lock(root: Path) -> tuple[Lock, str | None]:
    """The lock entries and the problem with `lock.json`, if any. A bad lock counts as empty: nothing is locked."""
    path = root / LOCK_FILE
    if not path.exists():
        return {}, None
    try:
        lock = _LOCK_ADAPTER.validate_json(path.read_bytes())
    except OSError as exc:
        return {}, f"{LOCK_FILE}: {exc}"
    except ValidationError as exc:
        return {}, f"{LOCK_FILE}: {'; '.join(_format_validation_error(exc, None))}"
    bad = [ref for ref in lock if not _REF_RE.match(ref)]
    if bad:
        return {}, f"{LOCK_FILE}: bad set reference {', '.join(bad)}; expected seeded@v<N> or adversarial@v<N>"
    return lock, None


def load_dataset(root: Path, name: DatasetName, *, max_article_chars: int = DEFAULT_MAX_ARTICLE_CHARS) -> Dataset:
    """Load and check one set. Raises `DatasetInvalid` with every problem. Lock changes are `lock_problems`' job."""
    lock, _ = read_lock(root)
    return _load(root, name, lock, max_article_chars)


def lock_problems(dataset: Dataset, lock: Lock, root: Path) -> list[str]:
    """Why a locked set no longer matches its lock entry. Empty for an unlocked set or a matching one."""
    entry = lock.get(dataset.ref)
    if entry is None or entry.fingerprint == dataset.fingerprint:
        return []
    now = {i.id: i.item_hash for i in dataset.items}
    changed = sorted(k for k in now.keys() & entry.items.keys() if now[k] != entry.items[k])
    added = sorted(now.keys() - entry.items.keys())
    removed = sorted(entry.items.keys() - now.keys())
    parts = [
        f"{label}: {', '.join(ids)}"
        for label, ids in (("items changed", changed), ("added", added), ("removed", removed))
        if ids
    ]
    dataset_hash = file_hash(root / dataset.name / DATASET_FILE)
    if fingerprint_of(dataset_hash, entry.items) != entry.fingerprint:
        parts.append(f"{DATASET_FILE} changed")
    return [
        f"{dataset.ref} changed after it was locked ({'; '.join(parts)}). "
        f"Bump version in {DATASET_FILE} instead of editing a locked version."
    ]


def _root_problems(root: Path) -> list[str]:
    allowed = {*DATASET_NAMES, LOCK_FILE, README_FILE}
    problems: list[str] = []
    for entry in _visible(root):
        if entry.name not in allowed:
            problems.append(f"{entry.name}: unexpected entry in the datasets folder")
        elif entry.name in DATASET_NAMES and not entry.is_dir():
            problems.append(f"{entry.name}: expected a set folder, found a file")
    return problems


def check_datasets(
    root: Path,
    names: Sequence[DatasetName] | None = None,
    *,
    max_article_chars: int = DEFAULT_MAX_ARTICLE_CHARS,
) -> tuple[list[Dataset], list[str]]:
    """Load the chosen sets (`None` = every set present) and check their locks. Returns clean sets and all problems.

    A missing set folder is a problem only when `names` asks for it or `lock.json` has an entry for it.
    """
    if not root.is_dir():
        return [], [f"datasets folder not found: {root.resolve()} (set {DATASETS_ENV_VAR} to point elsewhere)"]
    problems = _root_problems(root)
    lock, lock_problem = read_lock(root)
    if lock_problem:
        problems.append(lock_problem)
    locked_names = {ref.split("@")[0] for ref in lock}
    datasets: list[Dataset] = []
    for name in DATASET_NAMES:
        if names is not None and name not in names:
            continue
        set_dir = root / name
        if not set_dir.exists() and names is None and name not in locked_names:
            continue  # not there yet, and nothing says it should be
        if set_dir.exists() and not set_dir.is_dir():
            continue  # reported by `_root_problems`
        try:
            dataset = _load(root, name, lock, max_article_chars)
        except DatasetInvalid as exc:
            problems += exc.problems
            continue
        problems += lock_problems(dataset, lock, root)
        datasets.append(dataset)
    return datasets, problems


def lock_new(
    root: Path,
    names: Sequence[DatasetName] | None = None,
    *,
    max_article_chars: int = DEFAULT_MAX_ARTICLE_CHARS,
) -> list[tuple[str, str]]:
    """Add a lock entry for each checked set that has none. Never rewrites an entry.

    Returns `(ref, fingerprint)` per added entry. Raises `DatasetInvalid` (nothing written) on any problem.
    """
    datasets, problems = check_datasets(root, names, max_article_chars=max_article_chars)
    if problems:
        raise DatasetInvalid(problems)
    lock, _ = read_lock(root)
    added = [d for d in datasets if d.ref not in lock]
    if not added:
        return []
    for d in added:
        lock[d.ref] = LockEntry(fingerprint=d.fingerprint, items={i.id: i.item_hash for i in d.items})
    payload = {ref: entry.model_dump() for ref, entry in lock.items()}
    (root / LOCK_FILE).write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return [(d.ref, d.fingerprint) for d in added]
