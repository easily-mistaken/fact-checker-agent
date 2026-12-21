"""Real SIGKILL runs (spec 0012, AC-6, AC-7 kill path, AC-9 to AC-11): worker processes killed mid article.

Each scenario starts a victim `chaos_worker.py` alone, so it takes article 1 first, kills it at a seeded stage,
snapshots the article, expires the lease by raw SQL, then lets 2 survivor processes finish every article.
Marked `chaos` (excluded by default): run it with `uv run pytest -m chaos`. POSIX only (SIGKILL).
"""

import asyncio
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from chaos_support import (
    CLAIMS,
    CallEntry,
    ChaosArticle,
    FaultLog,
    FaultPlan,
    KillParams,
    Snapshot,
    article_states,
    chaos_articles,
    chaos_settings,
    check_run,
    failure_message,
    json_log_problems,
    ok_vote_counts,
    read_call_log,
    snapshot,
    stored_ok_votes,
)
from db_support import K, expire_lease_if_owned
from sqlalchemy import Engine, text

from factcheck.db.store import PostgresStore

pytestmark = [
    pytest.mark.db,
    pytest.mark.chaos,
    pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL is POSIX only"),
]

WORKER_SCRIPT = Path(__file__).with_name("chaos_worker.py")
ARTICLES = 3
FAULT_RATE = 0.10
STAGE_TIMEOUT_S = 30.0
FINISH_TIMEOUT_S = 60.0
EXIT_TIMEOUT_S = 10.0
POLL_S = 0.01
LOG_TAIL = 40


@dataclass
class Worker:
    worker_id: str
    popen: subprocess.Popen[bytes]
    log: Path
    calls: Path

    def log_lines(self) -> list[str]:
        return self.log.read_text(encoding="utf-8", errors="replace").splitlines() if self.log.exists() else []

    def call_entries(self) -> list[CallEntry]:
        return read_call_log(self.calls)


@dataclass
class Workers:
    """Every worker process of one test; the fixture SIGKILLs and reaps them all on teardown, pass or fail."""

    url: str
    seed: int
    directory: Path
    started: list[Worker] = field(default_factory=list[Worker])

    def start(self, worker_id: str, *extra: str) -> Worker:
        log = self.directory / f"{worker_id}.log"
        calls = self.directory / f"{worker_id}.calls.jsonl"
        command = [
            sys.executable,
            str(WORKER_SCRIPT),
            *("--database-url", self.url, "--seed", str(self.seed), "--worker-id", worker_id),
            *("--call-log", str(calls), "--fault-rate", str(FAULT_RATE), *extra),
        ]
        with log.open("wb") as stderr:
            popen = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=stderr)
        worker = Worker(worker_id, popen, log, calls)
        self.started.append(worker)
        return worker

    def reap_all(self) -> None:
        for worker in self.started:
            if worker.popen.poll() is None:
                worker.popen.kill()
            worker.popen.wait()


@pytest.fixture
def workers(migrated: str, tmp_path: Path, chaos_seed: int) -> Iterator[Workers]:
    pool = Workers(url=migrated, seed=chaos_seed, directory=tmp_path)
    try:
        yield pool
    finally:
        pool.reap_all()


def create_articles(url: str, articles: list[ChaosArticle]) -> None:
    async def create() -> None:
        store = await PostgresStore.connect(chaos_settings(url))
        try:
            for article in articles:
                await store.create_article(article.body, k=K)
        finally:
            await store.aclose()

    asyncio.run(create())


def wait_until(condition: Callable[[], bool], timeout_s: float) -> bool:
    """Poll `condition` every 10 ms (the database cannot signal us); `False` if it never held."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(POLL_S)
    return condition()


def failed_votes(raw: Engine, article_id: str) -> int:
    """Failed votes stored for an article: a victim's vote that ran out of retries can block a count based stage."""
    with raw.connect() as conn:
        return int(
            conn.execute(
                text(
                    "SELECT count(*) FROM votes v JOIN claims c ON c.id = v.claim_id"
                    " WHERE c.article_id = :id AND v.status = 'failed'"
                ),
                {"id": article_id},
            ).scalar_one()
        )


def all_finished(raw: Engine, articles: list[ChaosArticle]) -> bool:
    with raw.connect() as conn:
        statuses = conn.execute(
            text("SELECT status FROM articles WHERE id = ANY(:ids)"), {"ids": [a.id for a in articles]}
        ).scalars()
        return all(s in ("done", "failed") for s in statuses)


@dataclass
class KillRun:
    """One scenario's state: what happened, for the oracle and the failure message."""

    raw: Engine
    workers: Workers
    articles: list[ChaosArticle]
    params: KillParams
    faults: FaultLog = field(default_factory=FaultLog)
    snapshots: list[Snapshot] = field(default_factory=list[Snapshot])
    problems: list[str] = field(default_factory=list[str])
    victims: list[Worker] = field(default_factory=list[Worker])

    def victim_calls(self) -> list[CallEntry]:
        return [entry for v in self.victims for entry in v.call_entries()]

    def kill_victim(self, victim: Worker, *, ok_votes: int | None, label: str) -> Snapshot | None:
        """Wait for the victim's stage (its own death, or `ok_votes` stored), SIGKILL it, snapshot, expire its lease."""
        article = self.articles[0]
        if ok_votes is None:
            reached = wait_until(lambda: victim.popen.poll() is not None, STAGE_TIMEOUT_S)
        else:
            reached = wait_until(
                lambda: victim.popen.poll() is not None or stored_ok_votes(self.raw, article.id) >= ok_votes,
                STAGE_TIMEOUT_S,
            )
        if not reached:
            stored = ok_vote_counts(self.raw, article.id)
            self.problems.append(
                f"AC-6: {victim.worker_id} never reached its kill stage ({label}): ok votes per claim {stored},"
                f" failed votes {failed_votes(self.raw, article.id)}"
            )
            return None
        if victim.popen.poll() is None:
            os.kill(victim.popen.pid, signal.SIGKILL)
            self.faults.add(f"kill: SIGKILL sent to {victim.worker_id} at {ok_votes} ok votes ({label})")
        code = victim.popen.wait(timeout=EXIT_TIMEOUT_S)
        if code != -signal.SIGKILL:
            self.problems.append(f"AC-6: {victim.worker_id} exited with {code}, not by SIGKILL (-9)")
        else:
            self.faults.add(f"kill: {victim.worker_id} died by SIGKILL ({label})")
        snap = snapshot(self.raw, article, mark=len(self.victim_calls()), label=f"kill of {victim.worker_id}")
        self.snapshots.append(snap)
        if expire_lease_if_owned(self.raw, article.id, victim.worker_id):
            self.faults.add(f"expiry: {victim.worker_id}'s lease on article 1 expired by raw SQL")
        else:
            self.problems.append(f"AC-6: {victim.worker_id} did not hold article 1's lease when it was killed")
        return snap

    def finish_with_survivors(self) -> list[Worker]:
        survivors = [self.workers.start(f"survivor-{i}") for i in (1, 2)]
        if not wait_until(lambda: all_finished(self.raw, self.articles), FINISH_TIMEOUT_S):
            self.problems.append(f"AC-6: the survivors did not finish every article within {FINISH_TIMEOUT_S:.0f} s")
        for s in survivors:
            if s.popen.poll() is None:
                s.popen.send_signal(signal.SIGTERM)
        for s in survivors:
            try:
                code = s.popen.wait(timeout=EXIT_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                self.problems.append(f"AC-11: {s.worker_id} did not exit within 10 s of SIGTERM")
                continue
            if code != 0:
                self.problems.append(f"AC-11: {s.worker_id} exited with {code} after SIGTERM, not 0")
        return survivors

    def check(self, survivors: list[Worker]) -> None:
        calls = self.victim_calls() + [entry for s in survivors for entry in s.call_entries()]
        self.problems.extend(check_run(self.raw, self.articles, calls, self.snapshots, K))
        for worker in self.workers.started:
            self.problems.extend(json_log_problems(worker.worker_id, worker.log_lines()))

    def fail_if_problems(self, request: pytest.FixtureRequest, seed: int) -> None:
        if not self.problems:
            return
        llm_faults = [
            f"llm fault: {e.describe()}"
            for w in self.workers.started
            for e in w.call_entries()
            if e.outcome not in ("answered", "held", "killed")
        ]
        extra = [
            f"kill parameters: c={self.params.claims} p={self.params.partial} m={self.params.more}",
            f"snapshots ({len(self.snapshots)}):",
            *(f"  {s.describe()}" for s in self.snapshots),
        ]
        for worker in self.workers.started:
            extra.append(f"last {LOG_TAIL} log lines of {worker.worker_id} (exit {worker.popen.poll()}):")
            extra.extend(f"  {line}" for line in worker.log_lines()[-LOG_TAIL:])
        node = request.node
        path = node.path.relative_to(request.config.rootpath)
        pytest.fail(
            failure_message(
                seed=seed,
                replay=f"uv run pytest -m chaos '{path}::{node.originalname}' --chaos-seed {seed}",
                problems=self.problems,
                faults=[*self.faults.events, *llm_faults],
                states=article_states(self.raw, self.articles),
                extra=extra,
            ),
            pytrace=False,
        )


def mid_verify_shape(snap: Snapshot, params: KillParams) -> list[str]:
    """(b): extraction stored, the first c claims with k ok votes, the next with exactly p, the rest none."""
    want = (K,) * params.claims + (params.partial,) + (0,) * (CLAIMS - params.claims - 1)
    if snap.ok_counts != want:
        return [f"AC-6: after {snap.label} the ok votes per claim were {snap.ok_counts}, expected {want}"]
    return []


def start_run(scenario: str, seed: int, raw: Engine, url: str, workers: Workers) -> KillRun:
    articles = chaos_articles(seed, ARTICLES)
    params = FaultPlan(seed, FAULT_RATE).kill_params(scenario, K)
    # (d) keeps articles 2 and 3 back until both victims are dead: a recovered article sorts behind older ones.
    create_articles(url, articles[:1] if scenario == "d" else articles)
    return KillRun(raw=raw, workers=workers, articles=articles, params=params)


def test_kill_on_extract(
    chaos_seed: int, raw: Engine, clean: None, migrated: str, workers: Workers, request: pytest.FixtureRequest
) -> None:
    """(a) The victim SIGKILLs itself on its first answered extract request: nothing is stored, all is redone."""
    run = start_run("a", chaos_seed, raw, migrated, workers)
    run.victims.append(workers.start("victim-1", "--die-on", "extract"))
    snap = run.kill_victim(run.victims[0], ok_votes=None, label="first extract request")
    if snap is not None and snap.extraction_stored:
        run.problems.append(f"AC-6: an extraction was stored before {snap.label}")
    run.check(run.finish_with_survivors())
    run.fail_if_problems(request, chaos_seed)


def test_kill_mid_verify(
    chaos_seed: int, raw: Engine, clean: None, migrated: str, workers: Workers, request: pytest.FixtureRequest
) -> None:
    """(b) The victim answers c claims and p votes of the next, holds the rest, and is killed at c*k + p ok votes."""
    run = start_run("b", chaos_seed, raw, migrated, workers)
    p = run.params
    hold = ("--hold-claims", str(p.claims), "--hold-partial", str(p.partial))
    run.victims.append(workers.start("victim-1", *hold))
    snap = run.kill_victim(run.victims[0], ok_votes=p.claims * K + p.partial, label="mid verify")
    if snap is not None:
        run.problems.extend(mid_verify_shape(snap, p))
    run.check(run.finish_with_survivors())
    run.fail_if_problems(request, chaos_seed)


def test_kill_on_synth(
    chaos_seed: int, raw: Engine, clean: None, migrated: str, workers: Workers, request: pytest.FixtureRequest
) -> None:
    """(c) The victim SIGKILLs itself on its first answered synth request: every claim tallied, no report."""
    run = start_run("c", chaos_seed, raw, migrated, workers)
    run.victims.append(workers.start("victim-1", "--die-on", "synth"))
    snap = run.kill_victim(run.victims[0], ok_votes=None, label="first synth request")
    if snap is not None and (snap.tallied != CLAIMS or snap.report):
        run.problems.append(f"AC-6: expected every claim tallied and no report at {snap.describe()}")
    run.check(run.finish_with_survivors())
    run.fail_if_problems(request, chaos_seed)


def test_double_kill_mid_verify(
    chaos_seed: int, raw: Engine, clean: None, migrated: str, workers: Workers, request: pytest.FixtureRequest
) -> None:
    """(d) Scenario (b), then a second victim answers m more verify requests and is killed too."""
    run = start_run("d", chaos_seed, raw, migrated, workers)
    p = run.params
    hold = ("--hold-claims", str(p.claims), "--hold-partial", str(p.partial))
    run.victims.append(workers.start("victim-1", *hold))
    target = p.claims * K + p.partial
    first = run.kill_victim(run.victims[0], ok_votes=target, label="mid verify")
    if first is not None:
        run.problems.extend(mid_verify_shape(first, p))
        run.victims.append(workers.start("victim-2", "--hold-after", str(p.more)))
        second = run.kill_victim(run.victims[1], ok_votes=target + p.more, label="mid verify again")
        if second is not None:
            counts = second.ok_counts or ()
            grew = len(counts) == CLAIMS and all(
                now >= before for now, before in zip(counts, first.ok_counts or (), strict=True)
            )
            if sum(counts) != target + p.more or not grew:
                run.problems.append(
                    f"AC-6: after {second.label} the ok votes per claim were {second.ok_counts}, expected"
                    f" {target + p.more} in all, none fewer than {first.ok_counts}"
                )
    create_articles(migrated, run.articles[1:])
    run.check(run.finish_with_survivors())
    run.fail_if_problems(request, chaos_seed)


def test_worker_refuses_a_database_without_test_in_its_name(tmp_path: Path) -> None:
    """AC-10: the chaos worker exits 2 before connecting when the database name lacks `test`."""
    command = [
        sys.executable,
        str(WORKER_SCRIPT),
        *("--database-url", "postgresql+psycopg://factcheck:factcheck@localhost:5432/factcheck"),
        *("--seed", "1", "--worker-id", "guard", "--call-log", str(tmp_path / "calls.jsonl")),
    ]
    done = subprocess.run(command, capture_output=True, text=True, timeout=EXIT_TIMEOUT_S, check=False)
    assert done.returncode == 2
    assert "must contain 'test'" in done.stderr
    assert not (tmp_path / "calls.jsonl").exists()
