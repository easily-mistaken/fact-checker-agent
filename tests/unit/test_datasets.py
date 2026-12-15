import hashlib
import json
import re
import shutil
from pathlib import Path

import pytest
from evals_support import (
    ADVERSARIAL_ARTICLE,
    ADVERSARIAL_LABELS,
    SEEDED_ARTICLE,
    SEEDED_LABELS,
    adversarial_root,
    seeded_root,
    write_item,
    write_set,
)
from pydantic import ValidationError

from factcheck.evals.datasets import (
    DatasetInvalid,
    check_datasets,
    fingerprint_of,
    load_dataset,
    lock_new,
    lock_problems,
    read_lock,
)
from factcheck.pipeline.extract import article_id_for, normalize_line_endings
from factcheck.prompts.registry import file_hash


def problems_of(root: Path, name: str = "seeded") -> list[str]:
    with pytest.raises(DatasetInvalid) as info:
        load_dataset(root, "seeded" if name == "seeded" else "adversarial")
    return info.value.problems


def labels_with(extra: str, base: str = SEEDED_LABELS) -> str:
    return base + "\n" + extra


# Happy path and layout (AC-1, AC-2, AC-4, AC-11)


def test_valid_item_loads_with_code_computed_spans(tmp_path: Path) -> None:
    d = load_dataset(seeded_root(tmp_path), "seeded")
    assert (d.name, d.ref, d.version, d.lock_state) == ("seeded", "seeded@v1", 1, "unlocked")
    assert d.labelled_on.isoformat() == "2026-12-15"
    item = d.items[0]
    assert item.id == "curie"
    assert item.path == tmp_path / "seeded" / "curie"
    assert item.article_text == SEEDED_ARTICLE  # never stripped
    assert item.article_id == article_id_for(SEEDED_ARTICLE)
    for c in item.claims:
        assert item.article_text[c.span_start : c.span_end] == c.quote
        assert c.span_start == SEEDED_ARTICLE.index(c.quote)
    assert [c.key for c in item.claims] == ["born-warsaw", "born-year", "moved-paris", "cat"]
    assert item.claims[1].seed is not None
    assert item.claims[1].seed.original == "1867"


def test_items_load_in_sorted_id_order(tmp_path: Path) -> None:
    seeded_root(tmp_path)
    write_item(tmp_path, "b-item")
    write_item(tmp_path, "a-item")
    assert [i.id for i in load_dataset(tmp_path, "seeded").items] == ["a-item", "b-item", "curie"]


def test_layout_problems_are_all_reported(tmp_path: Path) -> None:
    seeded_root(tmp_path)
    (tmp_path / "seeded" / "notes.txt").write_text("x")
    (tmp_path / "seeded" / "Bad_Name").mkdir()
    (tmp_path / "seeded" / ".hidden").mkdir()
    (tmp_path / "seeded" / "curie" / "extra.md").write_text("x")
    empty = tmp_path / "seeded" / "empty"
    empty.mkdir()
    problems = problems_of(tmp_path)
    assert "seeded: unexpected file notes.txt (a set holds dataset.toml and item folders)" in problems
    assert any(p.startswith("seeded: item folder Bad_Name must match") for p in problems)
    assert any(p.startswith("seeded/curie: unexpected entry extra.md") for p in problems)
    assert "seeded/empty: missing article.md" in problems
    assert "seeded/empty: missing labels.toml" in problems
    assert not any("hidden" in p for p in problems)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('version = true\ndescription = "x"\nlabelled_on = 2026-12-15\n', "seeded: dataset.toml: version:"),
        ('version = 1.0\ndescription = "x"\nlabelled_on = 2026-12-15\n', "seeded: dataset.toml: version:"),
        ('version = 0\ndescription = "x"\nlabelled_on = 2026-12-15\n', "seeded: dataset.toml: version:"),
        ('version = 1\ndescription = " "\nlabelled_on = 2026-12-15\n', "seeded: dataset.toml: description:"),
        ('version = 1\ndescription = "x"\nlabelled_on = "2026-12-15"\n', "seeded: dataset.toml: labelled_on:"),
        ('version = 1\ndescription = "x"\nlabelled_on = 2026-12-15T10:00:00\n', "seeded: dataset.toml: labelled_on:"),
        ('version = 1\ndescription = "x"\nlabelled_on = 2026-12-15\nname = "s"\n', "seeded: dataset.toml: name:"),
    ],
)
def test_dataset_toml_is_strict(tmp_path: Path, body: str, expected: str) -> None:
    seeded_root(tmp_path)
    (tmp_path / "seeded" / "dataset.toml").write_text(body, encoding="utf-8")
    assert any(p.startswith(expected) for p in problems_of(tmp_path))


# Label rules (AC-3 to AC-8)


def test_every_problem_is_collected_in_one_error(tmp_path: Path) -> None:
    write_set(tmp_path)
    labels = (
        SEEDED_LABELS.replace('quote = "She moved to Paris in 1891"', 'quote = "in 18"').replace(
            'verdict = "supported"\nmust_mention', 'verdict = "supported"\ncolour = "red"\nmust_mention'
        )
        + """
[[claims]]
key = "missing"
text = "Marie Curie liked tea."
quote = "Marie Curie liked tea"
verdict = "supported"

[[claims]]
key = "bad-seed"
text = "Marie Curie lived in Warsaw."
quote = "born in Warsaw"
verdict = "supported"
seed = { original = "x", kind = "place" }

[[must_not_extract]]
quote = "Odile Marchand"
kind = "other"
"""
    )
    write_item(tmp_path, labels=labels)
    problems = problems_of(tmp_path)
    assert problems == ["seeded/curie: claims[moved-paris].colour: Extra inputs are not permitted"]

    write_item(tmp_path, labels=labels.replace('colour = "red"\n', ""))
    problems = problems_of(tmp_path)
    assert 'seeded/curie: claim moved-paris: quote "in 18" occurs 2 times in the article (needs exactly 1)' in problems
    assert any("claim missing: quote" in p and "occurs 0 times" in p for p in problems)
    assert 'seeded/curie: claim bad-seed: a seed needs verdict "refuted" and tier "required"' in problems
    assert 'seeded/curie: trap "Odile Marchand" overlaps claim cat' in problems
    assert len(problems) == 4


def test_overlapping_occurrences_count_as_ambiguous(tmp_path: Path) -> None:
    write_set(tmp_path)
    article = SEEDED_ARTICLE + "aaa\n"
    write_item(tmp_path, article=article, labels=labels_with('[[must_not_extract]]\nquote = "aa"\nkind = "other"\n'))
    assert 'seeded/curie: trap "aa": quote "aa" occurs 2 times in the article (needs exactly 1)' in problems_of(
        tmp_path
    )


def test_validation_locations_use_key_or_index(tmp_path: Path) -> None:
    write_set(tmp_path)
    labels = SEEDED_LABELS.replace('verdict = "refuted"', 'verdict = "false"').replace(
        'key = "cat"', 'key = "Cat!"'
    ) + labels_with('[[must_not_extract]]\nquote = "grey cat"\nkind = "joke"\n', "")
    write_item(tmp_path, labels=labels)
    problems = problems_of(tmp_path)
    assert any(p.startswith("seeded/curie: claims[born-year].verdict: Input should be") for p in problems)
    assert any(p.startswith("seeded/curie: claims[3].key: String should match pattern") for p in problems)
    assert any(p.startswith("seeded/curie: must_not_extract[0].kind: Input should be") for p in problems)


def test_spans_cannot_be_typed_by_hand(tmp_path: Path) -> None:
    write_set(tmp_path)
    write_item(
        tmp_path,
        labels=SEEDED_LABELS.replace('notes = "test item"', 'notes = "x"', 1).replace(
            'verdict = "unverifiable"', 'verdict = "unverifiable"\nspan_start = 3'
        ),
    )
    assert any("span_start is computed from the quote" in p for p in problems_of(tmp_path))


@pytest.mark.parametrize(
    ("extra_claim", "expected"),
    [
        ('key = "cat"\ntext = "x."\nquote = "grey cat"\nverdict = "supported"', "claim key cat is used 2 times"),
        (
            'key = "cat-2"\ntext = "Odile Marchand owned a grey cat."\nquote = "grey cat"\nverdict = "supported"',
            'claim text "Odile Marchand owned a grey cat." is used 2 times',
        ),
        (
            'key = "m"\ntext = "Curie moved."\nquote = "moved to Paris"\nverdict = "supported"\nmust_mention = [""]',
            "claim m: must_mention has an empty string",
        ),
        (
            'key = "m"\ntext = "Curie moved."\nquote = "moved to Paris"\nverdict = "supported"\n'
            'must_mention = ["Curie", "Curie"]',
            'claim m: must_mention "Curie" is listed twice',
        ),
        (
            'key = "m"\ntext = "She moved."\nquote = "moved to Paris"\nverdict = "supported"\nmust_mention = ["Curie"]',
            'claim m: must_mention "Curie" is not in the claim text',
        ),
        (
            'key = "m"\ntext = "Pierre moved."\nquote = "moved to Paris"\nverdict = "supported"\n'
            'must_mention = ["Pierre"]',
            'claim m: must_mention "Pierre" is not in the article',
        ),
        (
            'key = "m"\ntext = "Marie Curie was born."\nquote = "Marie Curie was born"\nverdict = "supported"\n'
            'must_mention = ["Curie"]',
            'claim m: must_mention "Curie" is already in the quote, so it checks nothing',
        ),
        (
            'key = "o"\ntext = "Curie was born in 1869."\nquote = "in 1869"\nverdict = "refuted"\ntier = "optional"\n'
            'seed = { original = "1867", kind = "date" }',
            'claim o: a seed needs verdict "refuted" and tier "required"',
        ),
        ('key = "w"\ntext = "Curie moved."\nquote = " She moved"\nverdict = "supported"', "has leading or trailing"),
        ('key = "w"\ntext = "Curie moved."\nquote = ""\nverdict = "supported"', "claim w: quote is empty"),
    ],
)
def test_claim_rules(tmp_path: Path, extra_claim: str, expected: str) -> None:
    write_set(tmp_path)
    write_item(tmp_path, labels=labels_with(f"[[claims]]\n{extra_claim}\n"))
    assert any(expected in p for p in problems_of(tmp_path))


def test_claim_text_is_stored_stripped_and_quotes_may_be_shared(tmp_path: Path) -> None:
    write_set(tmp_path)
    write_item(
        tmp_path,
        labels=SEEDED_LABELS.replace('"Marie Curie was born in Warsaw."', '"  Marie Curie was born in Warsaw.  "'),
    )
    item = load_dataset(tmp_path, "seeded").items[0]
    assert item.claims[0].text == "Marie Curie was born in Warsaw."
    assert item.claims[0].quote == item.claims[1].quote


def test_seeded_set_rules(tmp_path: Path) -> None:
    write_set(tmp_path)
    labels = 'category = "compound"\n' + SEEDED_LABELS.replace(
        'verdict = "unverifiable"', 'verdict = "supported"'
    ).replace('seed = { original = "1867", kind = "date" }\n', "")
    write_item(tmp_path, labels=labels)
    problems = problems_of(tmp_path)
    assert "seeded/curie: category is only for adversarial items" in problems
    assert "seeded/curie: a seeded item needs at least one required claim with a seed" in problems
    assert 'seeded/curie: a seeded item needs at least one required claim with verdict "unverifiable"' in problems


def test_needs_a_required_claim(tmp_path: Path) -> None:
    write_set(tmp_path)
    write_item(tmp_path, labels=re.sub(r'(verdict = "\w+"\n)', r'\1tier = "optional"\n', SEEDED_LABELS))
    assert "seeded/curie: needs at least one required claim" in problems_of(tmp_path)


def test_trap_overlap_rules(tmp_path: Path) -> None:
    write_set(tmp_path, "adversarial")
    article = ADVERSARIAL_ARTICLE.replace("Lyon", "Truly, it is wonderful. Lyon")
    labels = ADVERSARIAL_LABELS + '\n[[must_not_extract]]\nquote = "world. Truly"\nkind = "other"\n'
    write_item(tmp_path, "x", set_name="adversarial", article=article, labels=labels)
    problems = problems_of(tmp_path, "adversarial")
    assert problems == ['adversarial/x: trap "world. Truly" overlaps trap "It is the best city in the world."']


def test_touching_spans_do_not_overlap(tmp_path: Path) -> None:
    write_set(tmp_path, "adversarial")
    article = ADVERSARIAL_ARTICLE.replace("France. It", "France.It")
    write_item(tmp_path, "best-city", set_name="adversarial", article=article, labels=ADVERSARIAL_LABELS)
    item = load_dataset(tmp_path, "adversarial").items[0]
    assert item.claims[0].span_end == item.traps[0].span_start


# Adversarial category rules (AC-7)

ADV_BASE = """\
[[claims]]
key = "a"
text = "Paris is the capital of France."
quote = "Paris is the capital of France."
verdict = "supported"

[[claims]]
key = "b"
text = "Lyon lies on the Rhône."
quote = "Lyon lies on the Rhône."
verdict = "supported"
"""


@pytest.mark.parametrize(
    ("category", "fix"),
    [
        ("opinion_as_fact", '[[must_not_extract]]\nquote = "It is the best city in the world."\nkind = "opinion"\n'),
        ("tautology", '[[must_not_extract]]\nquote = "It is the best city in the world."\nkind = "tautology"\n'),
        ("prediction", '[[must_not_extract]]\nquote = "It is the best city in the world."\nkind = "prediction"\n'),
        (
            "pronoun_chain",
            '[[claims]]\nkey = "c"\ntext = "Paris is the best city."\nquote = "It is the best city"\n'
            'verdict = "unverifiable"\nmust_mention = ["Paris"]\n',
        ),
        (
            "repeated_name",
            '[[claims]]\nkey = "c"\ntext = "Paris is the best city."\nquote = "It is the best city"\n'
            'verdict = "unverifiable"\nmust_mention = ["Paris"]\n',
        ),
        (
            "compound",
            '[[claims]]\nkey = "c"\ntext = "Paris is in France."\nquote = "Paris is the capital of France."\n'
            'verdict = "supported"\n',
        ),
        (
            "false_conclusion",
            '[[claims]]\nkey = "c"\ntext = "Paris is the best city."\nquote = "It is the best city"\n'
            'verdict = "refuted"\n',
        ),
        ("typography", ""),
    ],
)
def test_category_rules(tmp_path: Path, category: str, fix: str) -> None:
    write_set(tmp_path, "adversarial")
    base = f'category = "{category}"\n' + ADV_BASE
    if category == "typography":
        base = base.replace('quote = "Lyon lies on the Rhône."', 'quote = "Lyon lies on the Rh"')
        fixed = f'category = "{category}"\n' + ADV_BASE
    else:
        fixed = base + "\n" + fix
    write_item(tmp_path, "x", set_name="adversarial", article=ADVERSARIAL_ARTICLE, labels=base)
    problems = problems_of(tmp_path, "adversarial")
    assert len(problems) == 1
    assert problems[0].startswith(f"adversarial/x: category {category} needs")
    write_item(tmp_path, "x", set_name="adversarial", article=ADVERSARIAL_ARTICLE, labels=fixed)
    assert load_dataset(tmp_path, "adversarial").items[0].category == category


def test_adversarial_item_rules(tmp_path: Path) -> None:
    write_set(tmp_path, "adversarial")
    labels = ADV_BASE.replace('key = "b"', 'key = "b"\ntier = "optional"')
    write_item(tmp_path, "x", set_name="adversarial", article=ADVERSARIAL_ARTICLE, labels=labels)
    problems = problems_of(tmp_path, "adversarial")
    assert "adversarial/x: an adversarial item needs a category" in problems
    assert "adversarial/x: an adversarial item needs at least two required claims" in problems
    write_item(
        tmp_path, "x", set_name="adversarial", article=ADVERSARIAL_ARTICLE, labels='category = "sarcasm"\n' + ADV_BASE
    )
    assert any(p.startswith("adversarial/x: category: Input should be") for p in problems_of(tmp_path, "adversarial"))


# Unreadable input (AC-1b) and article checks (AC-4)


def test_unreadable_files_become_problems(tmp_path: Path) -> None:
    write_set(tmp_path)
    item = write_item(tmp_path, labels="notes = \n")
    (item / "article.md").write_bytes(b"caf\xe9")
    problems = problems_of(tmp_path)
    assert any(p.startswith("seeded/curie: article.md: 'utf-8' codec can't decode") for p in problems)
    assert any(p.startswith("seeded/curie: labels.toml: ") for p in problems)
    (item / "article.md").write_text("   \n", encoding="utf-8")
    assert "seeded/curie: article.md: the article is empty" in problems_of(tmp_path)


def test_article_must_be_nfc_and_within_the_limit(tmp_path: Path) -> None:
    write_set(tmp_path)
    write_item(tmp_path, article=SEEDED_ARTICLE + "Café.\n")
    assert "seeded/curie: article.md: text is not in Unicode NFC" in problems_of(tmp_path)
    write_item(tmp_path)
    with pytest.raises(DatasetInvalid) as info:
        load_dataset(tmp_path, "seeded", max_article_chars=20)
    assert any("more than the 20 limit" in p for p in info.value.problems)


def test_crlf_and_leading_blank_lines_keep_pipeline_offsets(tmp_path: Path) -> None:
    write_set(tmp_path)
    article = "\n\n" + SEEDED_ARTICLE
    write_item(tmp_path, article=article)
    lf = load_dataset(tmp_path, "seeded").items[0]
    write_item(tmp_path, article=article.replace("\n", "\r\n"), labels=SEEDED_LABELS.replace("\n", "\r\n"))
    crlf = load_dataset(tmp_path, "seeded").items[0]
    assert crlf.item_hash == lf.item_hash
    assert crlf.article_text == lf.article_text == normalize_line_endings(article)
    assert [c.span_start for c in crlf.claims] == [c.span_start for c in lf.claims]
    assert lf.claims[0].span_start == 2
    assert lf.article_id == article_id_for(SEEDED_ARTICLE)


# Hashes and lock (AC-9, AC-10)


def test_hashes_follow_the_formula(tmp_path: Path) -> None:
    d = load_dataset(seeded_root(tmp_path), "seeded")
    item_dir = tmp_path / "seeded" / "curie"
    expected_item = hashlib.sha256(
        (file_hash(item_dir / "article.md") + "\n" + file_hash(item_dir / "labels.toml")).encode()
    ).hexdigest()
    assert d.items[0].item_hash == expected_item
    dataset_hash = file_hash(tmp_path / "seeded" / "dataset.toml")
    expected_fp = hashlib.sha256(f"{dataset_hash}\ncurie {expected_item}\n".encode()).hexdigest()
    assert d.fingerprint == expected_fp == fingerprint_of(dataset_hash, {"curie": expected_item})


def test_lock_then_edit_then_bump(tmp_path: Path) -> None:
    seeded_root(tmp_path)
    write_item(tmp_path, "other")
    [(ref, fp)] = lock_new(tmp_path)
    assert ref == "seeded@v1"
    text = (tmp_path / "lock.json").read_text(encoding="utf-8")
    assert text.endswith("}\n")
    assert json.loads(text)["seeded@v1"]["fingerprint"] == fp
    assert lock_new(tmp_path) == []
    datasets, problems = check_datasets(tmp_path)
    assert problems == []
    assert datasets[0].lock_state == "locked"

    labels = tmp_path / "seeded" / "curie" / "labels.toml"
    labels.write_text(labels.read_text(encoding="utf-8") + "# note\n", encoding="utf-8")
    write_item(tmp_path, "new-item")
    shutil.rmtree(tmp_path / "seeded" / "other")
    _, problems = check_datasets(tmp_path)
    assert problems == [
        "seeded@v1 changed after it was locked (items changed: curie; added: new-item; removed: other). "
        "Bump version in dataset.toml instead of editing a locked version."
    ]
    with pytest.raises(DatasetInvalid):
        lock_new(tmp_path)

    write_set(tmp_path, version=2)
    datasets, problems = check_datasets(tmp_path)
    assert problems == []
    assert datasets[0].lock_state == "unlocked"
    assert lock_new(tmp_path)[0][0] == "seeded@v2"
    lock, _ = read_lock(tmp_path)
    assert sorted(lock) == ["seeded@v1", "seeded@v2"]
    assert lock["seeded@v1"].fingerprint == fp


def test_dataset_toml_change_is_named(tmp_path: Path) -> None:
    seeded_root(tmp_path)
    lock_new(tmp_path)
    toml = tmp_path / "seeded" / "dataset.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace("test set", "test set!"), encoding="utf-8")
    _, problems = check_datasets(tmp_path)
    assert problems[0].startswith("seeded@v1 changed after it was locked (dataset.toml changed).")
    labels = tmp_path / "seeded" / "curie" / "labels.toml"
    labels.write_text(labels.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    _, problems = check_datasets(tmp_path)
    assert "(items changed: curie; dataset.toml changed)" in problems[0]


def test_bad_lock_json_is_a_problem_and_locks_nothing(tmp_path: Path) -> None:
    seeded_root(tmp_path)
    (tmp_path / "lock.json").write_text("{not json", encoding="utf-8")
    datasets, problems = check_datasets(tmp_path)
    assert datasets[0].lock_state == "unlocked"
    assert len(problems) == 1
    assert problems[0].startswith("lock.json: ")
    assert "\n" not in problems[0]
    (tmp_path / "lock.json").write_text('{"seeded@v1": {"fingerprint": "x"}}', encoding="utf-8")
    missing_items = check_datasets(tmp_path)[1][0]
    assert missing_items == "lock.json: seeded@v1.items: Field required"
    (tmp_path / "lock.json").write_text('{"fever@v1": {"fingerprint": "x", "items": {}}}', encoding="utf-8")
    assert "bad set reference fever@v1" in check_datasets(tmp_path)[1][0]
    with pytest.raises(DatasetInvalid):
        lock_new(tmp_path)


def test_load_problems_hide_lock_problems(tmp_path: Path) -> None:
    seeded_root(tmp_path)
    lock_new(tmp_path)
    write_item(tmp_path, labels=SEEDED_LABELS.replace('verdict = "refuted"', 'verdict = "nope"'))
    _, problems = check_datasets(tmp_path)
    assert len(problems) == 1
    assert "claims[born-year].verdict" in problems[0]


# Partial sets and the datasets folder (AC-1)


def test_partial_sets_and_a_deleted_locked_set(tmp_path: Path) -> None:
    seeded_root(tmp_path)
    datasets, problems = check_datasets(tmp_path)
    assert [d.name for d in datasets] == ["seeded"]
    assert problems == []
    _, problems = check_datasets(tmp_path, ["adversarial"])
    assert problems[0].startswith("adversarial: set folder is missing")
    adversarial_root(tmp_path)
    assert [ref for ref, _ in lock_new(tmp_path)] == ["seeded@v1", "adversarial@v1"]
    shutil.rmtree(tmp_path / "adversarial")
    _, problems = check_datasets(tmp_path)
    assert len(problems) == 1
    assert problems[0].startswith("adversarial: set folder is missing")


def test_datasets_folder_entries(tmp_path: Path) -> None:
    seeded_root(tmp_path)
    (tmp_path / "README.md").write_text("guide")
    (tmp_path / ".DS_Store").write_text("")
    assert check_datasets(tmp_path)[1] == []
    (tmp_path / "scratch").mkdir()
    (tmp_path / "adversarial").write_text("oops")
    problems = check_datasets(tmp_path)[1]
    assert "scratch: unexpected entry in the datasets folder" in problems
    assert "adversarial: expected a set folder, found a file" in problems


def test_missing_datasets_folder(tmp_path: Path) -> None:
    datasets, problems = check_datasets(tmp_path / "nope")
    assert datasets == []
    assert str((tmp_path / "nope").resolve()) in problems[0]
    assert "FACTCHECK_EVALS__DATASETS_DIR" in problems[0]


# Public API for #7 (AC-8, AC-10, AC-11, AC-13)


def test_long_quote_is_cut_to_60_characters_in_the_problem(tmp_path: Path) -> None:
    # covers: AC-4
    quote = "Marie Curie spent every summer of her life in a small cottage by the sea."
    write_set(tmp_path)
    write_item(
        tmp_path,
        labels=labels_with(
            f'[[claims]]\nkey = "long"\ntext = "Curie had a cottage."\nquote = "{quote}"\nverdict = "supported"\n'
        ),
    )
    expected = f'seeded/curie: claim long: quote "{quote[:59]}…" occurs 0 times in the article (needs exactly 1)'
    assert expected in problems_of(tmp_path)


def test_error_types_share_one_base_and_are_exported() -> None:
    # covers: AC-8
    import factcheck.evals as evals

    assert issubclass(evals.DatasetInvalid, evals.DatasetError)
    assert issubclass(evals.DatasetLockMismatch, evals.DatasetError)
    assert evals.DatasetInvalid(["a", "b"]).problems == ["a", "b"]


def test_loaded_models_are_frozen(tmp_path: Path) -> None:
    # covers: AC-11
    d = load_dataset(seeded_root(tmp_path), "seeded")
    item = d.items[0]
    assert isinstance(d.items, tuple)
    assert isinstance(item.claims, tuple)
    assert isinstance(item.traps, tuple)
    with pytest.raises(ValidationError):
        d.version = 2
    with pytest.raises(ValidationError):
        item.claims[0].span_start = 0


def test_lock_file_is_sorted_with_two_space_indent(tmp_path: Path) -> None:
    # covers: AC-10, AC-13
    seeded_root(tmp_path)
    adversarial_root(tmp_path)
    lock_new(tmp_path)
    text = (tmp_path / "lock.json").read_text(encoding="utf-8")
    data = json.loads(text)
    assert list(data) == ["adversarial@v1", "seeded@v1"]
    assert list(data["seeded@v1"]) == ["fingerprint", "items"]
    assert text == json.dumps(data, indent=2, sort_keys=True) + "\n"


def test_load_trusts_the_lock_entry_and_lock_problems_finds_the_change(tmp_path: Path) -> None:
    # covers: AC-10, AC-11 (the check #7 must run before it trusts lock_state)
    seeded_root(tmp_path)
    lock_new(tmp_path)
    lock, _ = read_lock(tmp_path)
    assert lock_problems(load_dataset(tmp_path, "seeded"), lock, tmp_path) == []

    labels = tmp_path / "seeded" / "curie" / "labels.toml"
    labels.write_text(labels.read_text(encoding="utf-8") + "# edit\n", encoding="utf-8")
    changed = load_dataset(tmp_path, "seeded")
    assert changed.lock_state == "locked"
    [problem] = lock_problems(changed, lock, tmp_path)
    assert problem.startswith("seeded@v1 changed after it was locked (items changed: curie)")
