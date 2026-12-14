"""Recoverable data retention and portable backup helpers."""

from __future__ import annotations

import json
import os
import shutil
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from app.archive.purge import STAGING_DIRECTORY
from app.archive.relocation import RELOCATED_JOB_KEYS, relocate_path

RESTORE_STAGING_DIRECTORY = ".restore-staging"


RETENTION_DIRS: dict[str, tuple[str, ...]] = {
    "source": ("source", "sources", "video", "videos", "audio", "audios"),
    "subtitle": ("subtitle", "subtitles"),
    "cache": ("cache",),
}


def retention_report(
    archive_root: Path,
    *,
    source_days: int = 30,
    cache_days: int = 7,
    now: datetime | None = None,
) -> dict[str, Any]:
    current = now or datetime.now(UTC)
    candidates: list[dict[str, Any]] = []
    by_kind: dict[str, int] = {kind: 0 for kind in RETENTION_DIRS}
    total_bytes = 0
    root = archive_root.resolve()
    for kind, directory_names in RETENTION_DIRS.items():
        cutoff = current - timedelta(days=cache_days if kind == "cache" else source_days)
        for directory_name in directory_names:
            directory = root / directory_name
            if not directory.is_dir():
                continue
            for path in directory.rglob("*"):
                try:
                    file_stat = path.lstat()
                except OSError:
                    continue
                if stat.S_ISLNK(file_stat.st_mode) or not stat.S_ISREG(file_stat.st_mode):
                    continue
                modified = datetime.fromtimestamp(file_stat.st_mtime, UTC)
                if modified >= cutoff:
                    continue
                relative = path.relative_to(root)
                size = file_stat.st_size
                candidates.append(
                    {
                        "kind": kind,
                        "relative_path": relative.as_posix(),
                        "bytes": size,
                        "modified_at": modified.isoformat(),
                    }
                )
                by_kind[kind] += 1
                total_bytes += size
    return {
        "archive_root": str(root),
        "source_retention_days": source_days,
        "cache_retention_days": cache_days,
        "candidate_count": len(candidates),
        "candidate_bytes": total_bytes,
        "by_kind": by_kind,
        "candidates": candidates,
        "trash_root": str(root / ".trash" / "data-cleanup"),
    }


def cleanup_retention(
    archive_root: Path,
    *,
    source_days: int = 30,
    cache_days: int = 7,
    execute: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    report = retention_report(
        archive_root,
        source_days=source_days,
        cache_days=cache_days,
        now=now,
    )
    moved: list[str] = []
    if execute:
        stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
        trash_root = Path(report["trash_root"]) / stamp
        root = Path(report["archive_root"])
        for candidate in report["candidates"]:
            source = root / Path(candidate["relative_path"])
            if not source.is_file():
                continue
            target = trash_root / Path(candidate["relative_path"])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
            moved.append(candidate["relative_path"])
        report["trash_root"] = str(trash_root)
    report["moved"] = moved
    return report


def create_backup(store, archive_root: Path, destination: Path | None = None) -> dict[str, Any]:
    root = archive_root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    backup_path = destination or (
        root / "backups" / f"knowledge-backup-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.zip"
    )
    backup_path = backup_path.expanduser().resolve()
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot = store.export_snapshot()
    snapshot["archive_root"] = str(root)
    file_count = 0
    with ZipFile(backup_path, "w", ZIP_DEFLATED) as archive:
        archive.writestr(
            "snapshot.json",
            json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True),
        )
        for path in root.rglob("*"):
            if not path.is_file() or path.is_symlink():
                continue
            relative = path.relative_to(root)
            if relative.parts[0] in {
                ".trash", ".checkpoints", "backups", STAGING_DIRECTORY, RESTORE_STAGING_DIRECTORY,
            }:
                continue
            archive.write(path, f"archive/{relative.as_posix()}")
            file_count += 1
    return {
        "path": str(backup_path),
        "file_count": file_count,
        "redacted_settings": snapshot["redacted_settings"],
    }


def _rewrite_portable_job_paths(snapshot: dict[str, Any], archive_root: Path) -> None:
    previous_root_value = snapshot.get("archive_root")
    if not isinstance(previous_root_value, str):
        return
    previous_root = Path(previous_root_value).expanduser().resolve()
    jobs = snapshot.get("tables", {}).get("jobs", [])
    if not isinstance(jobs, list):
        return
    for row in jobs:
        if not isinstance(row, dict):
            continue
        metadata = row.get("metadata_json")
        if not isinstance(metadata, dict):
            continue
        for key in RELOCATED_JOB_KEYS:
            moved = relocate_path(metadata.get(key), previous_root, archive_root)
            if moved is not None:
                metadata[key] = moved


def cleanup_stale_restore_staging(archive_root: Path) -> int:
    """Remove abandoned restore staging directories left behind by an interrupted process."""
    staging_root = archive_root.resolve() / RESTORE_STAGING_DIRECTORY
    if not staging_root.is_dir():
        return 0
    removed = 0
    for child in list(staging_root.iterdir()):
        try:
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
            removed += 1
        except OSError:
            continue
    try:
        if staging_root.is_dir() and not any(staging_root.iterdir()):
            staging_root.rmdir()
    except OSError:
        pass
    return removed


def restore_backup(store, archive_root: Path, backup_path: Path) -> dict[str, Any]:
    root = archive_root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    backup = backup_path.expanduser().resolve()
    if not backup.is_file():
        raise FileNotFoundError(str(backup))

    try:
        archive = ZipFile(backup)
    except BadZipFile as error:
        raise ValueError("backup_archive_invalid") from error

    with archive:
        infos = archive.infolist()
        archive_entries: list[tuple[Any, Path, Path]] = []
        total_uncompressed_bytes = 0
        for info in infos:
            name = info.filename
            path = Path(name)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("backup_path_invalid")
            if not name.startswith("archive/") or name.endswith("/"):
                continue
            relative = Path(name.removeprefix("archive/"))
            target = (root / relative).resolve()
            if root not in target.parents:
                raise ValueError("backup_path_invalid")
            archive_entries.append((info, relative, target))
            total_uncompressed_bytes += max(0, int(info.file_size))
        try:
            snapshot = json.loads(archive.read("snapshot.json"))
        except (KeyError, json.JSONDecodeError, BadZipFile) as error:
            raise ValueError("backup_snapshot_invalid") from error
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("tables"), dict):
            raise ValueError("backup_snapshot_invalid")

        if total_uncompressed_bytes > 0:
            free_bytes = shutil.disk_usage(root).free
            if free_bytes < total_uncompressed_bytes:
                raise OSError("backup_insufficient_disk_space")

        staging_dir = root / RESTORE_STAGING_DIRECTORY / uuid4().hex[:8]
        staging_dir.mkdir(parents=True, exist_ok=True)

        staged_pairs: list[tuple[Path, Path, Path]] = []
        replaced_targets: list[tuple[Path, Path]] = []
        created_targets: list[Path] = []
        try:
            for idx, (info, _relative, target) in enumerate(archive_entries):
                staged_file = staging_dir / f"s{idx}"
                with archive.open(info) as source, staged_file.open("wb") as destination:
                    shutil.copyfileobj(source, destination)
                if staged_file.stat().st_size != info.file_size:
                    raise ValueError("backup_archive_corrupted")
                staged_pairs.append((staged_file, staging_dir / f"o{idx}", target))

            for staged_file, original_copy, target in staged_pairs:
                if target.exists():
                    shutil.copy2(target, original_copy)
                    replaced_targets.append((target, original_copy))
                else:
                    created_targets.append(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(staged_file, target)

            _rewrite_portable_job_paths(snapshot, root)
            restored = store.restore_snapshot(snapshot)
        except Exception:
            for target, original_copy in reversed(replaced_targets):
                if original_copy.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(original_copy, target)
            for target in reversed(created_targets):
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
            raise
        finally:
            shutil.rmtree(staging_dir, ignore_errors=True)

    return {
        "restored_content_count": int(restored.get("content_items", 0)),
        "restored_archive_files": len(staged_pairs),
        "skipped_secrets": list(snapshot.get("redacted_settings", [])),
    }
