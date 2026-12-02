"""Local ASR catalog, model lifecycle helpers and faster-whisper adapter."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import math
import os
import re
import shutil
from filecmp import cmp
from tempfile import TemporaryDirectory
import subprocess
import sys
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4

from app.domain.models import Transcript, TranscriptSegment
from app.logging_config import redact_log_text
from app.paths import resolve_ffmpeg_binary
from app.adapters.asr.runtime_installer import (
    download_file_with_resume,
    is_whisper_runtime_ready,
    runtime_root_dir,
    runtime_site_packages_dir,
)

_MODEL_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9._-]{0,80}")
_MANIFEST_NAME = "model.manifest.json"
_REQUIRED_FILES = ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt")
logger = logging.getLogger(__name__)


def _log_subprocess_failure(stage: str, error: BaseException) -> None:
    output = getattr(error, "stderr", None) or getattr(error, "stdout", None)
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    tail = "\n".join(str(output or "").splitlines()[-50:])
    logger.error(
        "local subprocess failed stage=%s stderr_tail=%s",
        stage,
        redact_log_text(tail)[-8192:] if tail else "unavailable",
    )


@dataclass(frozen=True, slots=True)
class LocalAsrModelDefinition:
    id: str
    label: str
    repo_id: str
    size: str
    languages: str
    description: str
    estimated_size_bytes: int = 0
    memory_required_mb: int = 0
    speed: str = "未测量"
    quality: str = "未标定"
    device_requirements: str = "CPU 可运行"
    expected_files: tuple[str, ...] = _REQUIRED_FILES
    revision: str | None = None
    license: str | None = None


_CATALOG_PATH = Path(__file__).with_name("catalog.json")


def _load_catalog() -> dict[str, object]:
    return json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))


def _build_models_catalog() -> tuple[LocalAsrModelDefinition, ...]:
    try:
        raw_models = _load_catalog().get("models", [])
    except Exception:
        raw_models = []
    items: list[LocalAsrModelDefinition] = []
    for m in raw_models:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id", ""))
        if not mid:
            continue
        files = tuple(m.get("files") or _REQUIRED_FILES)
        items.append(
            LocalAsrModelDefinition(
                id=mid,
                label=str(m.get("label", mid)),
                repo_id=str(m.get("repo_id", "")),
                size=str(m.get("size", "")),
                languages=str(m.get("languages", "")),
                description=str(m.get("description", "")),
                estimated_size_bytes=int(m.get("estimated_size_bytes", 0)),
                memory_required_mb=int(m.get("memory_required_mb", 0)),
                speed=str(m.get("speed", "未测量")),
                quality=str(m.get("quality", "未标定")),
                device_requirements=str(m.get("device_requirements", "CPU 可运行")),
                expected_files=files,
                revision=str(m.get("revision", "main")),
                license=str(m.get("license", "MIT")),
            )
        )
    if items:
        return tuple(items)
    return (
        LocalAsrModelDefinition(
            id="small",
            label="Whisper Small",
            repo_id="Systran/faster-whisper-small",
            size="约 486 MB",
            languages="99 种语言",
            description="适合普通电脑先试用，中文和多语言可用。",
            estimated_size_bytes=486 * 1024**2,
            memory_required_mb=1200,
            speed="较快",
            quality="中等",
            device_requirements="CPU 可运行；建议 4 GB 可用内存",
            revision="main",
            license="MIT",
        ),
    )


LOCAL_ASR_MODELS: tuple[LocalAsrModelDefinition, ...] = _build_models_catalog()


@dataclass(frozen=True, slots=True)
class LocalAsrValidation:
    status: str
    ready: bool
    message: str
    path: Path
    size_bytes: int = 0
    sha256: str | None = None
    manifest_present: bool = False
    missing_files: tuple[str, ...] = ()
    invalid_files: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LocalAsrModelInfo:
    id: str
    label: str
    repo_id: str
    size: str
    languages: str
    description: str
    estimated_size_bytes: int
    memory_required_mb: int
    speed: str
    quality: str
    device_requirements: str


@dataclass(frozen=True, slots=True)
class LocalAsrModelCandidate:
    id: str
    path: Path
    validation: LocalAsrValidation


class LocalAsrError(RuntimeError):
    """Raised when the local ASR runtime or model is unavailable."""


@dataclass(frozen=True, slots=True)
class AsrBatchBenchmark:
    """Measured result for one fixed-sample ASR batch size.

    Batch selection is deliberately data-driven.  A missing measurement or an
    incomplete/incorrectly ordered output is not treated as evidence that a
    larger batch is safe; callers therefore fall back to batch 1.
    """

    batch_size: int
    total_seconds: float
    peak_memory_mb: float | None = None
    missing_segments: int = 0
    duplicate_segments: int = 0
    out_of_order_segments: int = 0
    status: str = "ok"


def select_safe_asr_batch(
    benchmarks: tuple[AsrBatchBenchmark, ...] | list[AsrBatchBenchmark],
    *,
    min_improvement: float = 0.10,
    memory_limit_mb: float = 4096.0,
) -> int:
    """Choose a measured batch size or keep the safe default of one.

    The comparison is against the same-sample batch-1 result.  A candidate
    must be successful, complete, ordered, within the memory limit, and at
    least ten percent faster.  This helper never guesses from CPU count or
    model metadata, so an unbenchmarked installation remains batch 1.
    """

    def healthy(item: AsrBatchBenchmark) -> bool:
        return (
            item.batch_size >= 1
            and item.total_seconds > 0.0
            and item.status.casefold() in {"ok", "passed", "success"}
            and item.missing_segments == 0
            and item.duplicate_segments == 0
            and item.out_of_order_segments == 0
        )

    baseline = next(
        (item for item in benchmarks if item.batch_size == 1 and healthy(item)),
        None,
    )
    if baseline is None:
        return 1
    threshold = baseline.total_seconds * max(0.0, 1.0 - float(min_improvement))
    safe = [
        item
        for item in benchmarks
        if item.batch_size > 1
        and healthy(item)
        and item.peak_memory_mb is not None
        and 0.0 < float(item.peak_memory_mb) <= float(memory_limit_mb)
        and item.total_seconds <= threshold
    ]
    if not safe:
        return 1
    selected = min(safe, key=lambda item: (item.total_seconds, -item.batch_size))
    return int(selected.batch_size)


def get_local_model_definition(model_id: str) -> LocalAsrModelDefinition | None:
    return next((item for item in LOCAL_ASR_MODELS if item.id == model_id), None)


def _require_model_id(model_id: str) -> str:
    if not isinstance(model_id, str) or not _MODEL_ID_PATTERN.fullmatch(model_id):
        raise LocalAsrError("本地 ASR 模型标识无效")
    return model_id


def local_model_path(model_root: Path, model_id: str) -> Path:
    _require_model_id(model_id)
    return model_root / model_id


def _format_bytes(value: int) -> str:
    if value >= 1024**3:
        return f"{value / 1024**3:.2f} GB"
    if value >= 1024**2:
        return f"{value / 1024**2:.0f} MB"
    if value >= 1024:
        return f"{value / 1024:.0f} KB"
    return f"{value} B"


def _has_required_model_files(
    model_path: Path,
    expected_files: tuple[str, ...] = _REQUIRED_FILES,
) -> bool:
    return model_path.is_dir() and all(
        (model_path / name).is_file() for name in expected_files
    )


def _model_files(model_path: Path) -> list[Path]:
    if not model_path.is_dir():
        return []
    return sorted(
        item
        for item in model_path.rglob("*")
        if item.is_file() and item.name != _MANIFEST_NAME
    )


def _directory_size(model_path: Path) -> int:
    return sum(item.stat().st_size for item in _model_files(model_path))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _manifest_path(model_path: Path) -> Path:
    return model_path / _MANIFEST_NAME


def model_manifest_path(model_path: Path) -> Path:
    return _manifest_path(model_path)


def _read_manifest(model_path: Path) -> dict[str, object] | None:
    path = _manifest_path(model_path)
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise LocalAsrError("本地 ASR 模型清单损坏") from error
    if not isinstance(value, dict) or not isinstance(value.get("files"), dict):
        raise LocalAsrError("本地 ASR 模型清单格式无效")
    return value


def _validation_for_path(model_path: Path, model_id: str) -> LocalAsrValidation:
    definition = get_local_model_definition(model_id)
    required_files = definition.expected_files if definition else _REQUIRED_FILES
    if not model_path.is_dir():
        return LocalAsrValidation(
            status="not_found",
            ready=False,
            message="模型目录不存在",
            path=model_path,
            missing_files=required_files,
        )

    missing = tuple(name for name in required_files if not (model_path / name).is_file())
    if missing:
        return LocalAsrValidation(
            status="incomplete",
            ready=False,
            message=f"缺少模型文件：{', '.join(missing)}",
            path=model_path,
            size_bytes=_directory_size(model_path),
            missing_files=missing,
        )

    invalid: list[str] = []
    config_name = "config.json"
    try:
        config = json.loads((model_path / config_name).read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            invalid.append(config_name)
    except (OSError, UnicodeDecodeError, ValueError):
        invalid.append(config_name)
    for name in required_files:
        try:
            if (model_path / name).stat().st_size <= 0:
                invalid.append(name)
        except OSError:
            invalid.append(name)

    manifest_present = _manifest_path(model_path).is_file()
    manifest: dict[str, object] | None = None
    if manifest_present:
        try:
            manifest = _read_manifest(model_path)
        except LocalAsrError:
            invalid.append(_MANIFEST_NAME)
        if manifest is not None:
            records = manifest.get("files")
            if not isinstance(records, dict):
                invalid.append(_MANIFEST_NAME)
            else:
                for relative, record in records.items():
                    file_path = model_path / str(relative)
                    if not file_path.is_file() or not isinstance(record, dict):
                        invalid.append(str(relative))
                        continue
                    try:
                        stat = file_path.stat()
                        if int(record.get("size", -1)) != stat.st_size:
                            invalid.append(str(relative))
                            continue
                        recorded_mtime = record.get("mtime_ns")
                        if recorded_mtime is not None and int(recorded_mtime) == stat.st_mtime_ns:
                            continue
                        if str(record.get("sha256")) != _sha256(file_path):
                            invalid.append(str(relative))
                    except (OSError, TypeError, ValueError):
                        invalid.append(str(relative))

    size_bytes = _directory_size(model_path)
    if invalid:
        return LocalAsrValidation(
            status="corrupt",
            ready=False,
            message=f"模型校验失败：{', '.join(sorted(set(invalid)))}",
            path=model_path,
            size_bytes=size_bytes,
            manifest_present=manifest_present,
            invalid_files=tuple(sorted(set(invalid))),
        )

    digest = None
    if manifest:
        digest_value = manifest.get("model_sha256")
        digest = str(digest_value) if digest_value else None
    return LocalAsrValidation(
        status="ready",
        ready=True,
        message=(
            "模型文件和清单校验通过"
            if manifest_present
            else "模型基础文件校验通过，尚未生成清单"
        ),
        path=model_path,
        size_bytes=size_bytes,
        sha256=digest,
        manifest_present=manifest_present,
    )


def validate_local_model(model_root: Path, model_id: str) -> LocalAsrValidation:
    _require_model_id(model_id)
    return _validation_for_path(local_model_path(model_root, model_id), model_id)


def resolved_local_model_identity(model_path: Path, model_id: str) -> str:
    """Return the immutable manifest identity used by product ASR runs."""

    validation = _validation_for_path(model_path, model_id)
    if not validation.ready:
        raise LocalAsrError(f"本地 ASR 模型尚未通过校验：{validation.message}")
    identity = str(validation.sha256 or "").strip()
    return identity or f"path:{model_id}"


def is_local_model_ready(model_root: Path, model_id: str) -> bool:
    try:
        return validate_local_model(model_root, model_id).ready
    except LocalAsrError:
        return False


def local_asr_model_info(
    model_root: Path,
    model_id: str,
    *,
    model_path: Path | None = None,
) -> LocalAsrModelInfo:
    definition = get_local_model_definition(model_id)
    if definition is not None:
        return LocalAsrModelInfo(
            id=definition.id,
            label=definition.label,
            repo_id=definition.repo_id,
            size=definition.size,
            languages=definition.languages,
            description=definition.description,
            estimated_size_bytes=definition.estimated_size_bytes,
            memory_required_mb=definition.memory_required_mb,
            speed=definition.speed,
            quality=definition.quality,
            device_requirements=definition.device_requirements,
        )
    path = model_path or local_model_path(model_root, model_id)
    validation = _validation_for_path(path, model_id)
    return LocalAsrModelInfo(
        id=model_id,
        label=path.name,
        repo_id="",
        size=_format_bytes(validation.size_bytes),
        languages="需从模型配置确认",
        description="用户导入的 faster-whisper 模型",
        estimated_size_bytes=validation.size_bytes,
        memory_required_mb=max(0, int(validation.size_bytes / 1024**2 * 1.5)),
        speed="需实测",
        quality="需实测",
        device_requirements="需要 faster-whisper 和可用内存",
    )


def list_local_asr_model_ids(model_root: Path) -> tuple[str, ...]:
    ids = [definition.id for definition in LOCAL_ASR_MODELS]
    if model_root.is_dir():
        for path in sorted(model_root.iterdir()):
            if not path.is_dir() or path.name.startswith("."):
                continue
            if not _MODEL_ID_PATTERN.fullmatch(path.name):
                continue
            if path.name not in ids and (
                _manifest_path(path).is_file() or _has_required_model_files(path)
            ):
                ids.append(path.name)
    return tuple(ids)


def write_model_manifest(
    model_path: Path,
    model_id: str,
    *,
    source_revision: str | None = None,
) -> Path:
    _require_model_id(model_id)
    validation = _validation_for_path(model_path, model_id)
    if not validation.ready:
        raise LocalAsrError(f"模型无法生成清单：{validation.message}")
    records: dict[str, dict[str, int | str]] = {}
    hashes: list[str] = []
    for file_path in _model_files(model_path):
        relative = file_path.relative_to(model_path).as_posix()
        stat = file_path.stat()
        digest = _sha256(file_path)
        records[relative] = {
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "sha256": digest,
        }
        hashes.append(f"{relative}:{digest}")
    manifest = {
        "schema_version": 1,
        "model_id": model_id,
        "created_at": datetime.now(UTC).isoformat(),
        "source_revision": source_revision,
        "model_sha256": hashlib.sha256("\n".join(sorted(hashes)).encode()).hexdigest(),
        "files": records,
    }
    path = _manifest_path(model_path)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _model_id_for_repo_id(repo_id: str) -> str | None:
    definition = next((item for item in LOCAL_ASR_MODELS if item.repo_id == repo_id), None)
    return definition.id if definition else None


def _repo_id_from_cache_path(path: Path) -> str | None:
    if not path.name.startswith("models--"):
        return None
    encoded = path.name.removeprefix("models--")
    if "--" not in encoded:
        return None
    owner, name = encoded.split("--", 1)
    return f"{owner}/{name}"


def _huggingface_cache_roots(source: Path) -> tuple[Path, ...]:
    if source.name == "hub" and source.is_dir():
        return (source,)
    hub = source / "hub"
    if hub.is_dir():
        return (hub,)
    if source.name.startswith("models--") and source.is_dir():
        return (source.parent,)
    return ()


def _snapshot_candidates(repo_cache: Path) -> tuple[Path, ...]:
    snapshots = repo_cache / "snapshots"
    if not snapshots.is_dir():
        return ()
    ordered: list[Path] = []
    refs_main = repo_cache / "refs" / "main"
    if refs_main.is_file():
        revision = refs_main.read_text(encoding="utf-8").strip()
        preferred = snapshots / revision
        if preferred.is_dir():
            ordered.append(preferred)
    ordered.extend(
        sorted(
            (item for item in snapshots.iterdir() if item.is_dir() and item not in ordered),
            key=lambda item: item.stat().st_mtime_ns,
            reverse=True,
        )
    )
    return tuple(ordered)


def _huggingface_snapshot_candidates(
    source: Path,
    *,
    model_id: str | None = None,
) -> tuple[Path, ...]:
    roots = _huggingface_cache_roots(source)
    if not roots:
        return ()
    definition = get_local_model_definition(model_id) if model_id else None
    expected_repo = definition.repo_id if definition else None
    candidates: list[Path] = []
    for root in roots:
        repo_caches = (
            (source,)
            if source.name.startswith("models--")
            else tuple(sorted(root.glob("models--*")))
        )
        for repo_cache in repo_caches:
            repo_id = _repo_id_from_cache_path(repo_cache)
            if expected_repo and repo_id != expected_repo:
                continue
            expected_files = definition.expected_files if definition else _REQUIRED_FILES
            for snapshot in _snapshot_candidates(repo_cache):
                if _has_required_model_files(snapshot, expected_files):
                    candidates.append(snapshot)
                    break
    return tuple(candidates)


def _source_model_path(source_path: Path, *, model_id: str | None = None) -> Path:
    source = source_path.expanduser().resolve()
    definition = get_local_model_definition(model_id) if model_id else None
    expected_files = definition.expected_files if definition else _REQUIRED_FILES
    if source.is_file():
        if source.name not in set(expected_files):
            raise LocalAsrError("请选择包含完整模型文件的目录，或选择 model.bin、config.json、tokenizer.json、vocabulary.txt")
        source = source.parent
    if not source.is_dir():
        raise LocalAsrError("模型文件或目录不存在")
    if _has_required_model_files(source, expected_files):
        return source
    candidates = _huggingface_snapshot_candidates(source, model_id=model_id)
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        raise LocalAsrError(
            "检测到多个 Hugging Face 本地模型，请在导入名称中填写 small、base、medium 等公开模型 ID，"
            "或直接选择 hub\\models--...\\snapshots\\<版本> 目录"
        )
    required = "、".join(_REQUIRED_FILES)
    raise LocalAsrError(
        "目录中未找到完整模型；需要同时包含 "
        f"{required}。已限定检查当前目录、一级子目录以及 Hugging Face "
        "hub\\models--*\\snapshots\\*，不会扫描整块磁盘。"
    )


def _source_model_id(source_path: Path, requested: str | None) -> str:
    if requested:
        return _require_model_id(requested)
    for part in (source_path, *source_path.parents):
        repo_id = _repo_id_from_cache_path(part)
        if repo_id:
            mapped = _model_id_for_repo_id(repo_id)
            if mapped:
                return mapped
    slug = re.sub(r"[^a-z0-9._-]+", "-", source_path.name.lower()).strip("-._")
    if not slug:
        slug = f"imported-{hashlib.sha256(str(source_path).encode()).hexdigest()[:12]}"
    if not _MODEL_ID_PATTERN.fullmatch(slug):
        slug = f"imported-{hashlib.sha256(str(source_path).encode()).hexdigest()[:12]}"
    return slug[:81]


def _model_scan_paths(source: Path) -> tuple[Path, ...]:
    paths: list[Path] = []
    if _has_required_model_files(source):
        paths.append(source)
    paths.extend(_huggingface_snapshot_candidates(source))
    for child in sorted(source.iterdir()):
        if not child.is_dir() or (child.name.startswith(".") and child.name != ".hf"):
            continue
        if _has_required_model_files(child):
            paths.append(child)
        paths.extend(_huggingface_snapshot_candidates(child))
    unique: list[Path] = []
    for path in paths:
        if path not in unique:
            unique.append(path)
    return tuple(unique)


def discover_local_asr_models(
    source_path: Path,
    *,
    model_id: str | None = None,
) -> tuple[LocalAsrModelCandidate, ...]:
    source = source_path.expanduser().resolve()
    if source.is_file():
        if source.name not in {"model.bin", "config.json", "tokenizer.json", "vocabulary.txt"}:
            raise LocalAsrError(
                "请选择完整模型目录，或选择 model.bin、config.json、tokenizer.json、"
                "vocabulary.txt 文件"
            )
        source = source.parent
    if not source.is_dir():
        raise LocalAsrError("模型扫描目录不存在")
    paths = _model_scan_paths(source)
    candidates: list[LocalAsrModelCandidate] = []
    for path in paths:
        resolved_id = model_id if model_id and len(paths) == 1 else _source_model_id(path, None)
        validation = _validation_for_path(path, resolved_id)
        if validation.ready:
            candidates.append(LocalAsrModelCandidate(resolved_id, path, validation))
    return tuple(candidates)


def inspect_local_asr_model(
    source_path: Path,
    *,
    model_id: str | None = None,
) -> tuple[Path, str, LocalAsrValidation]:
    source = _source_model_path(source_path, model_id=model_id)
    resolved_id = _source_model_id(source, model_id)
    return source, resolved_id, _validation_for_path(source, resolved_id)


def _trash_model(model_root: Path, model_path: Path, model_id: str) -> Path:
    trash_root = model_root / ".trash"
    trash_root.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    destination = trash_root / f"{model_id}-{timestamp}-{uuid4().hex[:8]}"
    shutil.move(str(model_path), str(destination))
    return destination


def import_local_asr_model(
    model_root: Path,
    source_path: Path,
    *,
    model_id: str | None = None,
    overwrite: bool = False,
    move_source: bool = False,
) -> Path:
    source, resolved_id, validation = inspect_local_asr_model(source_path, model_id=model_id)
    if not validation.ready:
        raise LocalAsrError(f"模型导入前校验失败：{validation.message}")
    model_root.mkdir(parents=True, exist_ok=True)
    target = local_model_path(model_root, resolved_id)
    if target.exists() and not overwrite:
        existing_validation = _validation_for_path(target, resolved_id)
        if existing_validation.ready:
            return target
        raise LocalAsrError("目标模型已存在但未通过校验；如需替换请明确开启覆盖")
    staging = model_root / f".{resolved_id}.importing-{uuid4().hex[:8]}"
    shutil.copytree(source, staging)
    write_model_manifest(staging, resolved_id, source_revision="imported")
    copied_validation = _validation_for_path(staging, resolved_id)
    if not copied_validation.ready:
        raise LocalAsrError(f"导入副本校验失败：{copied_validation.message}")
    if target.exists():
        _trash_model(model_root, target, resolved_id)
    staging.rename(target)
    if move_source and source != target:
        source_trash = model_root / ".trash" / f"source-{uuid4().hex[:8]}"
        source_trash.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(source_trash))
    return target


def remove_local_asr_model(model_root: Path, model_id: str) -> Path:
    target = local_model_path(model_root, model_id)
    if not target.is_dir():
        raise LocalAsrError("本地 ASR 模型不存在")
    return _trash_model(model_root, target, model_id)


def _same_asr_asset(source: Path, target: Path) -> bool:
    if not target.is_dir():
        return False
    source_files = {item.relative_to(source) for item in source.rglob("*") if item.is_file()}
    target_files = {item.relative_to(target) for item in target.rglob("*") if item.is_file()}
    return source_files == target_files and all(
        cmp(source / name, target / name, shallow=False) for name in source_files
    )


def migrate_local_asr_assets(model_root: Path, old_root: Path, new_root: Path) -> None:
    """Copy completed models and runtime before the caller changes the active root."""
    new_models = new_root / "models"
    old_runtime = runtime_root_dir(old_root)
    new_runtime = runtime_root_dir(new_root)
    model_ids = [
        model_id for model_id in list_local_asr_model_ids(model_root)
        if is_local_model_ready(model_root, model_id)
    ]
    assets = [(model_root / model_id, new_models / model_id) for model_id in model_ids]
    if is_whisper_runtime_ready(old_root):
        assets.append((old_runtime, new_runtime))

    for source, target in assets:
        target_path = target.resolve()
        if not target_path.is_relative_to(new_root) or (
            target_path != source.resolve() and target_path.is_relative_to(source.resolve())
        ):
            raise LocalAsrError("目标路径不能指向原模型或组件目录内部")
        if target.exists() and not _same_asr_asset(source, target):
            raise LocalAsrError(f"目标已存在不同内容：{target.name}")

    with TemporaryDirectory(prefix=".asr-migration-", dir=new_root) as directory:
        staging = Path(directory)
        pending = []
        for source, target in assets:
            if target.exists():
                continue
            copy = staging / target.relative_to(new_root)
            shutil.copytree(source, copy)
            if target == new_runtime:
                ready = is_whisper_runtime_ready(staging) and _same_asr_asset(source, copy)
            else:
                ready = is_local_model_ready(staging / "models", target.name)
            if not ready:
                raise LocalAsrError(f"复制后校验失败：{target.name}")
            pending.append((copy, target))

        if not new_models.resolve().is_relative_to(new_root):
            raise LocalAsrError("目标模型目录必须位于保存位置内")
        new_models.mkdir(parents=True, exist_ok=True)
        published = []
        try:
            for copy, target in pending:
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    raise LocalAsrError(f"目标已有文件：{target.name}")
                copy.rename(target)
                published.append((copy, target))
        except (LocalAsrError, OSError):
            for copy, target in reversed(published):
                target.rename(copy)
            raise


def local_asr_runtime_available(asr_root: Path | None = None) -> bool:
    return is_whisper_runtime_ready(asr_root) or importlib.util.find_spec("faster_whisper") is not None


def local_asr_download_available() -> bool:
    return True


def local_asr_install_hint() -> str:
    return "本地 ASR 组件尚未下载，请前往 设置 → ASR 下载本地模型与组件后重试"


def download_local_asr_model(
    model_root: Path,
    model_id: str,
    *,
    progress: Callable[[dict[str, object]], None] | None = None,
    timeout_seconds: float = 1800.0,
    cancel_event: Event | None = None,
    asr_root: Path | None = None,
) -> Path:
    definition = get_local_model_definition(model_id)
    if definition is None:
        raise LocalAsrError("不支持的本地 ASR 模型")

    catalog = _load_catalog()
    sources = catalog.get("sources", {}) if isinstance(catalog, dict) else {}
    model_base = str(sources.get("model_base") or "https://hf-mirror.com")

    model_root.mkdir(parents=True, exist_ok=True)
    target = local_model_path(model_root, definition.id)
    downloads_dir = (asr_root or model_root.parent) / ".downloads" / definition.id
    downloads_dir.mkdir(parents=True, exist_ok=True)
    partial = model_root / f".{definition.id}.partial"
    partial.mkdir(parents=True, exist_ok=True)

    expected_files = definition.expected_files or _REQUIRED_FILES
    total_files = len(expected_files)

    def emit(update: dict[str, object]) -> None:
        if progress:
            progress(update)

    emit(
        {
            "status": "downloading",
            "progress": 5,
            "downloaded_bytes": 0,
            "total_bytes": definition.estimated_size_bytes,
            "message": "准备下载模型文件",
        }
    )

    try:
        for idx, filename in enumerate(expected_files):
            if cancel_event and cancel_event.is_set():
                raise LocalAsrError("下载已取消")

            url = f"{model_base.rstrip('/')}/{definition.repo_id}/resolve/{definition.revision or 'main'}/{filename}"
            part_file = downloads_dir / f"{filename}.partial"
            dest_file = partial / filename
            dest_file.parent.mkdir(parents=True, exist_ok=True)
            already_complete = dest_file.is_file() and dest_file.stat().st_size > 0 and not part_file.exists()
            if already_complete and dest_file.suffix.lower() == ".json":
                try:
                    json.loads(dest_file.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    already_complete = False
            if already_complete:
                if progress:
                    progress(
                        {
                            "status": "downloading",
                            "progress": min(89, 10 + int(((idx + 1) / total_files) * 80)),
                            "downloaded_bytes": dest_file.stat().st_size,
                            "total_bytes": dest_file.stat().st_size,
                            "message": f"已保留已完成文件 {filename} ({idx+1}/{total_files})",
                        }
                    )
                continue

            def file_progress(dl: int, total: int) -> None:
                if progress:
                    base_prog = 10 + int((idx / total_files) * 80)
                    file_prog = int((dl / max(1, total)) * (80 / total_files))
                    progress(
                        {
                            "status": "downloading",
                            "progress": min(89, base_prog + file_prog),
                            "downloaded_bytes": dl,
                            "total_bytes": total,
                            "message": f"正在下载 {filename} ({idx+1}/{total_files})",
                        }
                    )

            download_file_with_resume(
                url,
                part_file,
                dest_file,
                progress_cb=file_progress,
                cancel_event=cancel_event,
                timeout=timeout_seconds,
            )

        emit({"status": "validating", "progress": 90, "message": "正在校验模型文件"})
        write_model_manifest(partial, definition.id, source_revision=definition.revision)
        validation = _validation_for_path(partial, definition.id)
        if not validation.ready:
            raise LocalAsrError(f"模型下载未完成：{validation.message}")
        if target.exists():
            _trash_model(model_root, target, definition.id)
        partial.rename(target)
    except LocalAsrError:
        raise
    except Exception as error:
        raise LocalAsrError(f"模型下载失败：{error}") from error

    emit(
        {
            "status": "downloaded",
            "progress": 100,
            "downloaded_bytes": validation.size_bytes,
            "total_bytes": definition.estimated_size_bytes,
            "message": "模型下载并校验完成",
        }
    )
    return target


def check_local_model_update(model_root: Path, model_id: str) -> dict[str, object]:
    definition = get_local_model_definition(model_id)
    if definition is None or not definition.repo_id:
        return {"update_status": "not_supported", "update_available": False}
    try:
        manifest = _read_manifest(local_model_path(model_root, model_id))
    except Exception:
        manifest = {}
    local_revision = str((manifest or {}).get("source_revision") or "")
    remote_revision = str(definition.revision or "main")
    available = bool(remote_revision and local_revision and remote_revision != local_revision)
    return {
        "update_status": "checked",
        "update_available": available,
        "remote_revision": remote_revision,
        "local_revision": local_revision or None,
    }


def run_local_asr_self_test(asr_root: Path, model_root: Path, model_id: str) -> dict[str, object]:
    if not is_local_model_ready(model_root, model_id):
        raise LocalAsrError("本地 ASR 模型尚未下载完成")
    if not local_asr_runtime_available(asr_root):
        raise LocalAsrError("本地 ASR 运行时尚未就绪")

    selftest_wav = Path(__file__).with_name("assets") / "selftest.wav"
    if not selftest_wav.is_file():
        raise LocalAsrError("缺少自检音频文件 selftest.wav")

    site_pkgs = runtime_site_packages_dir(asr_root)
    if site_pkgs.is_dir() and str(site_pkgs) not in sys.path:
        sys.path.insert(0, str(site_pkgs))

    try:
        from app.adapters.asr.local import FasterWhisperTranscriber, local_model_path
        transcriber = FasterWhisperTranscriber(local_model_path(model_root, model_id), model_id=model_id)
        transcriber.transcribe(selftest_wav)
        return {"ok": True, "model_id": model_id, "message": "本地模型自检通过"}
    except Exception as error:
        raise LocalAsrError(f"本地模型自检失败：{error}") from error


_MODEL_CACHE: dict[str, object] = {}
_MODEL_CACHE_LOCK = Lock()


class FasterWhisperTranscriber:
    """Run a downloaded CTranslate2 Whisper model without network access."""

    name = "faster-whisper"

    def __init__(
        self,
        model_path: Path,
        *,
        model_id: str,
        device: str = "cpu",
        compute_type: str = "int8",
    ) -> None:
        self.model_path = model_path
        self.model_id = model_id
        self.device = device
        self.compute_type = compute_type

    def _model(self):
        cache_key = f"{self.model_path}|{self.device}|{self.compute_type}"
        with _MODEL_CACHE_LOCK:
            cached = _MODEL_CACHE.get(cache_key)
            if cached is not None:
                return cached
            if not local_asr_runtime_available():
                raise LocalAsrError(local_asr_install_hint())
            from faster_whisper import WhisperModel

            model = WhisperModel(
                str(self.model_path),
                device=self.device,
                compute_type=self.compute_type,
            )
            _MODEL_CACHE[cache_key] = model
            return model

    def transcribe(
        self,
        audio_path: Path,
        *,
        language: str | None = None,
    ) -> Transcript:
        if not is_local_model_ready(self.model_path.parent, self.model_id):
            raise LocalAsrError("本地 ASR 模型尚未下载完成")
        if not audio_path.is_file():
            raise LocalAsrError("缺少可转写的音频文件")
        model = self._model()
        segments, info = model.transcribe(
            str(audio_path),
            language=language,
            beam_size=5,
            vad_filter=True,
        )
        cues: list[TranscriptSegment] = []
        for segment in segments:
            text = str(getattr(segment, "text", "") or "").strip()
            if text:
                cues.append(
                    TranscriptSegment(
                        float(getattr(segment, "start", 0.0)),
                        float(getattr(segment, "end", 0.0)),
                        text,
                    )
                )
        detected_language = language or getattr(info, "language", None)
        return Transcript(
            detected_language,
            "asr",
            f"faster-whisper:{self.model_id}",
            tuple(cues),
        )


def asr_text_quality(label: str, text: str) -> bool:
    """Apply a lightweight language gate when no human reference is bundled."""

    normalized = " ".join(str(text or "").split())
    if not normalized:
        return False
    lowered = str(label or "").casefold()
    has_cjk = any("\u4e00" <= char <= "\u9fff" for char in normalized)
    has_latin = any(char.isascii() and char.isalpha() for char in normalized)
    if lowered in {"zh", "chinese"}:
        return has_cjk
    if lowered in {"en", "english"}:
        return has_latin
    if lowered in {"mixed", "zh-en", "en-zh"}:
        return has_cjk and has_latin
    return True


def _probe_audio_duration(audio_path: Path) -> float:
    ffprobe = resolve_ffmpeg_binary("ffprobe")
    if ffprobe is not None:
        try:
            result = subprocess.run(
                [
                    str(ffprobe),
                    "-v",
                    "error",
                    "-show_entries",
                    "format=duration",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(audio_path),
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=15,
            )
            duration = max(0.0, float(result.stdout.strip()))
            if duration > 0.0:
                return duration
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return 0.0


def build_audio_segment_ranges(
    duration_seconds: float,
    *,
    target_seconds: float = 30.0,
    max_seconds: float = 60.0,
) -> tuple[tuple[float, float], ...]:
    """Split one audio source into deterministic product-level ranges.

    The count is chosen before any model call, which makes the persisted
    `(job, config, segment_index)` keys stable across worker restarts.  Short
    audio remains one segment; longer audio is balanced around 30 seconds and
    never exceeds the 60-second upper bound from the product contract.
    """

    duration = max(0.0, float(duration_seconds))
    target = max(1.0, min(float(target_seconds), float(max_seconds)))
    maximum = max(target, float(max_seconds))
    if duration <= 0.0:
        return ((0.0, target),)
    count = max(1, math.ceil(duration / target))
    count = max(count, math.ceil(duration / maximum))
    width = duration / count
    return tuple(
        (round(index * width, 6), round(duration if index == count - 1 else (index + 1) * width, 6))
        for index in range(count)
    )


def materialize_audio_segment(
    audio_path: Path,
    *,
    start_seconds: float,
    end_seconds: float,
    directory: Path,
) -> Path:
    """Create one short-lived 16 kHz mono WAV for an ASR segment.

    Only the original compressed audio and the persisted time ranges are
    retained.  The caller owns ``directory`` and removes the generated WAVs
    after the current segment is committed.
    """

    if end_seconds <= start_seconds:
        raise LocalAsrError("ASR 片段时间范围无效")
    ffmpeg = resolve_ffmpeg_binary("ffmpeg")
    if ffmpeg is None:
        raise LocalAsrError("本地 ASR 切片需要可用的 ffmpeg")
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / f"segment-{start_seconds:.3f}-{end_seconds:.3f}.wav"
    duration = max(0.01, float(end_seconds) - float(start_seconds))
    try:
        subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-ss",
                f"{max(0.0, float(start_seconds)):.6f}",
                "-i",
                str(audio_path),
                "-t",
                f"{duration:.6f}",
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                str(output),
            ],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(30.0, duration * 4.0),
        )
    except subprocess.TimeoutExpired as error:
        _log_subprocess_failure('ffmpeg-audio-segment-timeout', error)
        raise TimeoutError("ASR 片段音频切片超时") from error
    except (OSError, subprocess.CalledProcessError) as error:
        if isinstance(error, subprocess.CalledProcessError):
            _log_subprocess_failure('ffmpeg-audio-segment', error)
        detail = getattr(error, "stderr", None) or str(error)
        raise LocalAsrError(f"ASR 片段音频切片失败：{str(detail).strip()}") from error
    if not output.is_file() or output.stat().st_size == 0:
        raise LocalAsrError("ASR 片段音频切片为空")
    return output
