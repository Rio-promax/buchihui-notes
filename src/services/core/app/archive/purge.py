"""Two-phase permanent deletion of archive directories (11-25 R7).

Deleting several archive directories one by one could lose the first while
the second fails (a file open in Explorer or scanned by antivirus).  Instead:

1. ``stage`` writes a manifest to disk, then renames every directory into
   ``<archive_root>/.purge-staging/<operation>/``.  A rename stays on the same
   volume, so it is atomic and fails up front on a locked file; any failure
   moves the already-staged directories back.
2. The caller deletes the database rows.  On failure it calls ``restore``.
3. ``finish`` removes the staged files.

``recover`` runs at startup for operations interrupted by a crash: if the
content row still exists the database was not committed, so directories go
back; if it is gone, the staged files are deleted.  Anything that cannot be
proven safe — a broken manifest, a failed lookup, an occupied original path —
is kept and logged.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import tempfile
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from uuid import uuid4

logger = logging.getLogger(__name__)

STAGING_DIRECTORY = ".purge-staging"
MANIFEST_NAME = "manifest.json"

_cleanup_queue: queue.Queue[Path] = queue.Queue()
_cleanup_lock = threading.Lock()
_cleanup_thread: threading.Thread | None = None


class PurgeStagingError(Exception):
    """A directory could not be staged; nothing was deleted."""


def _move(source: Path, target: Path) -> None:
    os.rename(source, target)


def stage(root: Path, content_id: str, directories: Iterable[Path]) -> Path | None:
    existing = [directory for directory in directories if directory.is_dir()]
    if not existing:
        return None
    operation = root / STAGING_DIRECTORY / uuid4().hex
    operation.mkdir(parents=True)
    items = [
        {"original": str(directory), "staged": str(operation / f"{index:03d}")}
        for index, directory in enumerate(existing)
    ]
    _write_manifest(operation / MANIFEST_NAME, {"content_id": content_id, "items": items})
    moved: list[dict[str, str]] = []
    for item in items:
        try:
            _move(Path(item["original"]), Path(item["staged"]))
        except OSError as error:
            if _move_back(moved):
                shutil.rmtree(operation, ignore_errors=True)
            raise PurgeStagingError(item["original"]) from error
        moved.append(item)
    return operation


def restore(operation: Path) -> None:
    """Undo a staged deletion after the database step failed."""

    items = _read_manifest(operation)["items"]
    staged = [item for item in items if Path(item["staged"]).exists()]
    if _move_back(staged):
        shutil.rmtree(operation, ignore_errors=True)


def finish(operation: Path) -> None:
    try:
        shutil.rmtree(operation)
    except OSError:
        # The database rows are already gone; startup recovery deletes the rest.
        logger.warning("staged archive files remain path=%s", operation, exc_info=True)


def _cleanup_worker() -> None:
    while True:
        operation = _cleanup_queue.get()
        try:
            finish(operation)
        finally:
            _cleanup_queue.task_done()


def finish_async(operation: Path) -> None:
    """Queue a staged directory for background removal so purge APIs return immediately."""
    global _cleanup_thread
    with _cleanup_lock:
        if _cleanup_thread is None or not _cleanup_thread.is_alive():
            _cleanup_thread = threading.Thread(
                target=_cleanup_worker,
                name="archive-purge-cleanup",
                daemon=True,
            )
            _cleanup_thread.start()
    _cleanup_queue.put(operation)


def drain() -> None:
    """Wait until all queued background archive removals have finished."""
    _cleanup_queue.join()


def recover(root: Path, content_exists: Callable[[str], bool]) -> None:
    staging = root / STAGING_DIRECTORY
    if not staging.is_dir():
        return
    for operation in staging.iterdir():
        if operation.is_dir():
            _recover_operation(operation, content_exists)


def _recover_operation(operation: Path, content_exists: Callable[[str], bool]) -> None:
    try:
        manifest = _read_manifest(operation)
        content_id = str(manifest["content_id"])
        items = [(Path(item["original"]), Path(item["staged"])) for item in manifest["items"]]
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("keeping purge staging with an unreadable manifest path=%s", operation)
        return
    try:
        exists = content_exists(content_id)
    except Exception:
        logger.exception("keeping purge staging; content lookup failed path=%s", operation)
        return
    if not exists:
        finish(operation)
        return
    kept = False
    for original, staged in items:
        if staged.exists() and not original.exists():
            try:
                original.parent.mkdir(parents=True, exist_ok=True)
                _move(staged, original)
            except OSError:
                logger.warning("could not restore staged archive path=%s", staged, exc_info=True)
                kept = True
        elif staged.exists():
            logger.warning("keeping staged archive; original path is occupied path=%s", original)
            kept = True
        elif not original.exists():
            logger.warning("staged archive and original are both missing path=%s", original)
    if not kept:
        shutil.rmtree(operation, ignore_errors=True)


def _move_back(items: list[dict[str, str]]) -> bool:
    restored = True
    for item in reversed(items):
        try:
            _move(Path(item["staged"]), Path(item["original"]))
        except OSError:
            logger.warning(
                "could not move staged archive back path=%s", item["staged"], exc_info=True,
            )
            restored = False
    return restored


def _read_manifest(operation: Path) -> dict:
    return json.loads((operation / MANIFEST_NAME).read_text(encoding="utf-8"))


def _write_manifest(path: Path, manifest: dict) -> None:
    descriptor, temp_name = tempfile.mkstemp(prefix=".manifest.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
