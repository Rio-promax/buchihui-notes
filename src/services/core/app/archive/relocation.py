"""Move the app's own archive files when the user changes the archive root (11-25 R2).

Only paths the database knows about are moved: each job's ``archive_path``,
``checkpoint_dir`` and ``audio_path`` under the old root, plus the app-owned
``backups`` directory.  The old root may be a folder the user also uses for
other files, so it is never removed as a whole.

The caller runs the steps in this order and owns the database write:

1. ``plan_migration`` — validate both roots and measure what to copy;
2. ``copy_plan`` — copy into the new root, verify, and undo itself on failure;
3. commit the new root and the rewritten job paths in one transaction
   (``relocated_metadata``); on failure call ``discard_copies``;
4. ``remove_sources`` — delete what was copied from the old root.
"""

from __future__ import annotations

import logging
import shutil
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.archive.purge import STAGING_DIRECTORY

logger = logging.getLogger(__name__)

RELOCATED_JOB_KEYS = (
    "archive_path",
    "checkpoint_dir",
    "audio_path",
    "transcript_path",
    "chunks_path",
    "summary_path",
    "summary_image_path",
)
APP_OWNED_DIRECTORIES = ("backups",)
# 应用在根目录下建的工作目录；迁移后若已为空就一并删除，不计入"未删除"。
APP_SCRATCH_DIRECTORIES = (".tmp", ".checkpoints", STAGING_DIRECTORY)


class ArchiveMigrationError(Exception):
    """A migration step failed; the archive root setting was not changed."""


@dataclass(frozen=True, slots=True)
class MigrationPlan:
    old_root: Path
    new_root: Path
    items: tuple[Path, ...]
    file_count: int
    total_bytes: int


def relocate_path(value: object, old_root: Path, new_root: Path) -> str | None:
    """Map a path strictly inside ``old_root`` to the same place under ``new_root``."""

    if not isinstance(value, str) or not value:
        return None
    candidate = Path(value).expanduser().resolve()
    if old_root not in candidate.parents:
        return None
    return str(new_root / candidate.relative_to(old_root))


def relocated_metadata(
    metadata: Mapping[str, Any], old_root: Path, new_root: Path,
) -> dict[str, Any] | None:
    """Return job metadata with its archive paths moved, or ``None`` if unchanged."""

    updated: dict[str, Any] | None = None
    for key in RELOCATED_JOB_KEYS:
        moved = relocate_path(metadata.get(key), old_root, new_root)
        if moved is not None:
            updated = dict(metadata) if updated is None else updated
            updated[key] = moved
    return updated


def plan_migration(
    old_root: Path, new_root: Path, job_metadata: Iterable[Mapping[str, Any]],
) -> MigrationPlan:
    old_root = old_root.resolve()
    new_root = new_root.resolve()
    if old_root in new_root.parents or new_root in old_root.parents:
        raise ArchiveMigrationError("新旧归档目录不能互相包含")
    if any(new_root.iterdir()):
        raise ArchiveMigrationError("新的归档目录必须是空目录")

    candidates: set[Path] = set()
    for metadata in job_metadata:
        for key in RELOCATED_JOB_KEYS:
            value = metadata.get(key)
            if not isinstance(value, str) or not value:
                continue
            path = Path(value).expanduser().resolve()
            if old_root in path.parents and path.exists():
                candidates.add(path)
    for name in APP_OWNED_DIRECTORIES:
        path = old_root / name
        if path.is_dir():
            candidates.add(path.resolve())
    items: list[Path] = []
    for path in sorted(candidates, key=lambda item: len(item.parts)):
        if not any(parent in path.parents for parent in items):
            items.append(path)

    file_count, total_bytes = _measure(items)
    free = shutil.disk_usage(new_root).free
    if total_bytes > free:
        raise ArchiveMigrationError(
            f"新目录所在磁盘空间不足：需要 {_megabytes(total_bytes)}，可用 {_megabytes(free)}"
        )
    return MigrationPlan(old_root, new_root, tuple(items), file_count, total_bytes)


def copy_plan(plan: MigrationPlan) -> None:
    """Copy every planned item; on any failure remove what was copied and re-raise."""

    copied: list[Path] = []
    try:
        for source in plan.items:
            target = _target(plan, source)
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.is_dir():
                shutil.copytree(source, target)
            else:
                shutil.copy2(source, target)
            copied.append(target)
        if _measure(copied) != (plan.file_count, plan.total_bytes):
            raise ArchiveMigrationError("复制后的文件数量或大小与原目录不一致")
    except BaseException as error:
        discard_copies(plan)
        if isinstance(error, OSError):
            raise ArchiveMigrationError(f"复制归档失败：{error}") from error
        raise


def discard_copies(plan: MigrationPlan) -> None:
    """Remove copies from the new root; the old root has not been touched yet."""

    for source in plan.items:
        target = _target(plan, source)
        try:
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
        except OSError:
            logger.warning("could not discard migrated copy path=%s", target, exc_info=True)
        _prune_empty_parents(target.parent, plan.new_root)


def remove_sources(plan: MigrationPlan) -> int:
    """Delete migrated items from the old root; return how many entries remain there."""

    for source in plan.items:
        try:
            if source.is_dir():
                shutil.rmtree(source)
            elif source.exists():
                source.unlink()
        except OSError:
            # The copy and the database are already switched; a leftover only
            # costs disk space and is reported to the user below.
            logger.warning("could not remove migrated source path=%s", source, exc_info=True)
        _prune_empty_parents(source.parent, plan.old_root)
    for name in APP_SCRATCH_DIRECTORIES:
        try:
            (plan.old_root / name).rmdir()
        except OSError:
            pass  # 不存在或仍有文件：保持原样
    if not plan.old_root.is_dir():
        return 0
    return sum(1 for _ in plan.old_root.iterdir())


def _target(plan: MigrationPlan, source: Path) -> Path:
    return plan.new_root / source.relative_to(plan.old_root)


def _measure(paths: Iterable[Path]) -> tuple[int, int]:
    count = 0
    total = 0
    for path in paths:
        files = [path] if path.is_file() else [item for item in path.rglob("*") if item.is_file()]
        count += len(files)
        total += sum(item.stat().st_size for item in files)
    return count, total


def _prune_empty_parents(directory: Path, stop: Path) -> None:
    while directory != stop and stop in directory.parents:
        try:
            directory.rmdir()
        except OSError:
            return
        directory = directory.parent


def _megabytes(value: int) -> str:
    return f"{value / (1024 * 1024):.0f} MB"
