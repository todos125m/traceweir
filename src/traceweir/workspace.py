"""Single-writer adapter for small text files in a private checkout."""

import hashlib
import os
import stat
import tempfile
from collections.abc import Callable, Iterable
from pathlib import Path

from .codec import Invalid, integer
from .editing import Batch, Edit, stage
from .store import Store

type Resolve = Callable[[str], Path]


def _content(file: Path) -> bytes | None:
    if file.is_symlink():
        raise Invalid("symbolic link refused")
    try:
        info = file.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise Invalid("expected an unlinked regular file")
    if info.st_size > 524288:
        raise Invalid("file too large for editor")
    return file.read_bytes()


def _digest(raw: bytes | None) -> str:
    return "missing" if raw is None else hashlib.sha256(raw).hexdigest()


def context(
    resolve: Resolve, paths: Iterable[str], limit: int = 16384
) -> tuple[str, dict[str, str]]:
    """Pack complete explicitly selected files. Never cut through a file."""
    integer(limit, 0, 524288)
    parts: list[str] = []
    revisions = {}
    for path in dict.fromkeys(paths):
        raw = _content(resolve(path))
        if raw is None:
            raise Invalid("unknown file")
        section = f"--- {path}\n" + raw.decode("utf-8").replace("\r\n", "\n")
        cost = len(section.encode()) + int(bool(parts))
        if cost <= limit:
            parts.append(section)
            revisions[path] = _digest(raw)
            limit -= cost
    return "\n".join(parts), revisions


def _swap(path: Path, data: bytes) -> None:
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".tw-")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if path.exists():
            temporary.chmod(stat.S_IMODE(path.stat().st_mode))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _publish(
    before: dict[Path, bytes | None], after: dict[Path, bytes]
) -> None:
    """Replace each file atomically, undo our previous swaps on ordinary I/O failure."""
    done: list[Path] = []
    try:
        for path, data in after.items():
            if _content(path) != before[path]:
                raise Invalid("stale snapshot, read again")
            _swap(path, data)
            done.append(path)
    except (OSError, Invalid):
        for path in reversed(done):
            if _content(path) != after[path]:
                raise Invalid(
                    "checkout changed during rollback, inspect it"
                ) from None
            prior = before[path]
            if prior is None:
                path.unlink()
            else:
                _swap(path, prior)
        raise


class Workspace:
    """The host authorizes paths and owns the lock across edit and check."""

    def __init__(
        self,
        resolve: Resolve,
        readonly: Callable[[str], bool],
        journal: Path,
        revisions: dict[str, str] | None = None,
    ):
        self.resolve = resolve
        self.readonly = readonly
        self.journal = journal
        self.seen = dict(revisions or {})

    def read(self, paths: list[str]) -> str:
        body, stamps = context(self.resolve, paths, 524288)
        if len(stamps) != len(set(paths)):
            raise Invalid("request fewer files")
        self.seen.update(stamps)
        return body

    def refresh(self, paths: Iterable[str]) -> None:
        for path in paths:
            self.seen[path] = _digest(_content(self.resolve(path)))

    async def edit(self, edits: list[Edit]) -> Batch:
        integer(len(edits), 1, 32)
        names = dict.fromkeys(e.path for e in edits)
        paths: dict[str, Path] = {}
        before: dict[Path, bytes | None] = {}
        sources: dict[str, str | None] = {}
        for name in names:
            file = self.resolve(name)
            if self.readonly(name):
                raise Invalid("read-only file, choose a new filename")
            if file in before:
                raise Invalid("use one spelling per file")
            paths[name] = file
            raw = _content(file)
            if name in self.seen and self.seen[name] != _digest(raw):
                raise Invalid("stale snapshot, read the changed file")
            before[file] = raw
            sources[name] = raw.decode("utf-8") if raw is not None else None
        with Store(self.journal) as db:
            batch = await stage(db, sources, edits)
        after = {paths[k]: v.encode("utf-8") for k, v in batch.files.items()}
        _publish(before, after)
        self.seen.update({k: _digest(after[v]) for k, v in paths.items()})
        return batch
