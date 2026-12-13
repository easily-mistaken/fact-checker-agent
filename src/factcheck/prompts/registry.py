"""Versioned prompt files: `<name>@v<N>` maps to `prompts/<name>/v<N>.j2`.

A version is frozen once `lock.json` holds its hash. A locked file whose bytes changed is
always an error; an unlocked file renders only when `allow_unlocked` is set (dev only).
Each file renders to a single user message, with `StrictUndefined` (a missing variable fails).
"""

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import jinja2

from factcheck.llm.client import Message

PROMPTS_DIR = Path(__file__).parent
_ID_RE = re.compile(r"^(?P<name>[a-z][a-z0-9_]*)@(?P<version>v[1-9][0-9]*)$")
_FILE_RE = re.compile(r"^v[1-9][0-9]*\.j2$")


class PromptError(Exception):
    """Base for prompt registry failures."""


class UnknownPrompt(PromptError):
    pass


class PromptNotLocked(PromptError):
    pass


class PromptLockMismatch(PromptError):
    pass


def file_hash(path: Path) -> str:
    """sha256 over the file's bytes with line endings normalized to LF."""
    data = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return hashlib.sha256(data).hexdigest()


class PromptRegistry:
    def __init__(self, root: Path = PROMPTS_DIR, lock_path: Path | None = None) -> None:
        self.root = root
        self.lock_path = lock_path or root / "lock.json"
        self._env = jinja2.Environment(
            loader=jinja2.FileSystemLoader(root),
            undefined=jinja2.StrictUndefined,
            autoescape=False,
            keep_trailing_newline=False,
        )

    def path_for(self, prompt_id: str) -> Path:
        match = _ID_RE.match(prompt_id)
        if not match:
            raise UnknownPrompt(f"bad prompt ID {prompt_id!r}; expected <name>@v<N>, e.g. extract@v1")
        return self.root / match["name"] / f"{match['version']}.j2"

    def discover(self) -> dict[str, Path]:
        """Every prompt version file on disk, by ID."""
        found: dict[str, Path] = {}
        for path in sorted(self.root.glob("*/v*.j2")):
            if _FILE_RE.match(path.name) and _ID_RE.match(f"{path.parent.name}@{path.stem}"):
                found[f"{path.parent.name}@{path.stem}"] = path
        return found

    def load_lock(self) -> dict[str, str]:
        if not self.lock_path.exists():
            return {}
        return json.loads(self.lock_path.read_text(encoding="utf-8"))

    def check_lock(self) -> list[str]:
        """Problems with frozen prompts: a locked file that changed or went missing. Empty means OK."""
        problems: list[str] = []
        for prompt_id, expected in sorted(self.load_lock().items()):
            path = self.path_for(prompt_id)
            if not path.exists():
                problems.append(f"{prompt_id}: locked but {path.relative_to(self.root)} is missing")
            elif file_hash(path) != expected:
                problems.append(f"{prompt_id}: locked file changed; add a new version instead of editing it")
        return problems

    def lock_new(self) -> list[str]:
        """Add lock entries for unlocked prompt files. Never rewrites an existing entry."""
        lock = self.load_lock()
        added = [pid for pid in self.discover() if pid not in lock]
        if added:
            lock.update({pid: file_hash(self.path_for(pid)) for pid in added})
            self.lock_path.write_text(json.dumps(dict(sorted(lock.items())), indent=2) + "\n", encoding="utf-8")
        return added

    def render(self, prompt_id: str, /, *, allow_unlocked: bool = False, **variables: Any) -> list[Message]:
        path = self.path_for(prompt_id)
        if not path.exists():
            raise UnknownPrompt(f"no prompt file for {prompt_id!r} at {path}")
        locked = self.load_lock().get(prompt_id)
        if locked is None and not allow_unlocked:
            raise PromptNotLocked(
                f"{prompt_id} has no lock entry. Run `factcheck prompts lock` and commit it, "
                "or set FACTCHECK_ALLOW_UNLOCKED_PROMPTS=true while drafting."
            )
        if locked is not None and file_hash(path) != locked:
            raise PromptLockMismatch(f"{prompt_id} changed after it was locked; add a new version instead")
        template = self._env.get_template(path.relative_to(self.root).as_posix())
        return [Message(role="user", content=template.render(**variables).strip())]


registry = PromptRegistry()


def render(prompt_id: str, /, *, allow_unlocked: bool = False, **variables: Any) -> list[Message]:
    """Render a prompt from the package's own prompt files."""
    return registry.render(prompt_id, allow_unlocked=allow_unlocked, **variables)
