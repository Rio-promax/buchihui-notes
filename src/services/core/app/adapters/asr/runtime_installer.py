from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any, Callable

import httpx

from app.adapters.http_client import get_shared_http_client


def runtime_root_dir(asr_root: Path) -> Path:
    return asr_root / "runtime" / "faster-whisper"


def runtime_site_packages_dir(asr_root: Path) -> Path:
    return runtime_root_dir(asr_root) / "site-packages"


def runtime_manifest_path(asr_root: Path) -> Path:
    return runtime_root_dir(asr_root) / "runtime.json"


def is_whisper_runtime_ready(asr_root: Path | None = None) -> bool:
    if not asr_root:
        return False
    manifest = runtime_manifest_path(asr_root)
    sp = runtime_site_packages_dir(asr_root)
    return manifest.is_file() and (sp / "faster_whisper").is_dir()


def _sha256_file(path: Path) -> str:
    sha = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            sha.update(chunk)
    return sha.hexdigest()


def download_file_with_resume(
    url: str,
    partial_path: Path,
    final_path: Path,
    *,
    expected_sha256: str | None = None,
    expected_size: int | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
    cancel_event: Any | None = None,
    timeout: float = 30.0,
) -> Path:
    partial_path.parent.mkdir(parents=True, exist_ok=True)
    final_path.parent.mkdir(parents=True, exist_ok=True)

    downloaded = partial_path.stat().st_size if partial_path.is_file() else 0
    if expected_size is not None and downloaded > expected_size:
        partial_path.unlink(missing_ok=True)
        downloaded = 0

    req_headers: dict[str, str] = {"User-Agent": "MultisourceKB/0.3.0"}
    if downloaded > 0:
        req_headers["Range"] = f"bytes={downloaded}-"

    try:
        with get_shared_http_client().stream(
            "GET",
            url,
            headers=req_headers,
            timeout=timeout,
            follow_redirects=True,
        ) as resp:
            if resp.status_code == 416 and downloaded > 0:
                partial_path.unlink(missing_ok=True)
                return download_file_with_resume(
                    url,
                    partial_path,
                    final_path,
                    expected_sha256=expected_sha256,
                    expected_size=expected_size,
                    progress_cb=progress_cb,
                    cancel_event=cancel_event,
                    timeout=timeout,
                )
            resp.raise_for_status()
            code = resp.status_code
            total_size = expected_size
            content_length = resp.headers.get("Content-Length")
            if content_length:
                cl = int(content_length)
                if code == 206:
                    total_size = downloaded + cl
                else:
                    total_size = cl
                    downloaded = 0

            mode = "ab" if code == 206 and downloaded > 0 else "wb"
            if mode == "wb":
                downloaded = 0

            with open(partial_path, mode) as f:
                for chunk in resp.iter_bytes(65536):
                    if cancel_event and getattr(cancel_event, "is_set", lambda: False)():
                        raise InterruptedError("Download cancelled")
                    if not chunk:
                        continue
                    f.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb:
                        try:
                            progress_cb(downloaded, total_size or downloaded)
                        except Exception:
                            pass
    except httpx.HTTPStatusError:
        raise

    actual_sha256 = _sha256_file(partial_path)
    if expected_sha256 and actual_sha256.lower() != expected_sha256.lower():
        partial_path.unlink(missing_ok=True)
        raise ValueError(
            f"SHA256 mismatch for {url}: expected {expected_sha256}, got {actual_sha256}"
        )

    partial_path.replace(final_path)
    return final_path


def install_whisper_runtime_from_catalog(
    asr_root: Path,
    catalog: dict,
    *,
    progress_cb: Callable[[int, int], None] | None = None,
) -> Path:
    import shutil
    from uuid import uuid4

    rt_info = catalog.get("runtime", {}).get("faster-whisper", {})
    wheels = rt_info.get("wheels", [])
    live_root = runtime_site_packages_dir(asr_root).parent
    live_root.parent.mkdir(parents=True, exist_ok=True)
    token = uuid4().hex[:12]
    staging_root = live_root.parent / f".{live_root.name}.staging-{token}"
    backup_root = live_root.parent / f".{live_root.name}.backup-{token}"
    sp = staging_root / "site-packages"
    sp.mkdir(parents=True, exist_ok=True)
    sp_resolved = sp.resolve()

    downloads_dir = asr_root / ".downloads" / "runtime"
    downloads_dir.mkdir(parents=True, exist_ok=True)

    wheel_base = catalog.get("sources", {}).get(
        "wheel_base", "https://pypi.tuna.tsinghua.edu.cn/simple"
    )

    try:
        for i, w in enumerate(wheels):
            w_url = w.get("url") or f"{wheel_base.rstrip('/')}/{w['filename']}"
            w_sha = w.get("sha256")
            w_size = w.get("size")
            part = downloads_dir / f"{w['filename']}.part"
            final = downloads_dir / w["filename"]

            skip_download = False
            if final.is_file() and w_sha:
                digest = hashlib.sha256()
                with final.open("rb") as fh:
                    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                        digest.update(chunk)
                if digest.hexdigest().lower() == str(w_sha).lower():
                    skip_download = True

            if not skip_download:
                download_file_with_resume(
                    w_url,
                    part,
                    final,
                    expected_sha256=w_sha,
                    expected_size=w_size,
                    progress_cb=(
                        (lambda d, t, idx=i: progress_cb(
                            idx * 100 + int(d * 100 / max(t, 1)), max(len(wheels), 1) * 100
                        ))
                        if progress_cb
                        else None
                    ),
                )
            elif progress_cb:
                progress_cb((i + 1) * 100, max(len(wheels), 1) * 100)

            with zipfile.ZipFile(final, "r") as zf:
                for member in zf.namelist():
                    if ".." in member or member.startswith(("/", "\\")):
                        continue
                    target = (sp / member).resolve()
                    if not target.is_relative_to(sp_resolved):
                        continue
                    zf.extract(member, sp)

        if not (sp / "faster_whisper").is_dir():
            raise RuntimeError("运行时解压后缺少 faster_whisper 目录")

        staging_manifest = staging_root / "runtime.json"
        with open(staging_manifest, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "ready": True,
                    "abi": rt_info.get("abi", "cp312-win_amd64"),
                    "packages": rt_info.get("packages", []),
                },
                f,
                indent=2,
                ensure_ascii=False,
            )

        if live_root.exists():
            live_root.rename(backup_root)
        try:
            staging_root.rename(live_root)
        except Exception:
            if backup_root.exists() and not live_root.exists():
                backup_root.rename(live_root)
            raise
        if backup_root.exists():
            shutil.rmtree(backup_root, ignore_errors=True)
    except Exception:
        shutil.rmtree(staging_root, ignore_errors=True)
        raise

    return runtime_site_packages_dir(asr_root)
