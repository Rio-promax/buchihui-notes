from __future__ import annotations

import os
import shutil
from pathlib import Path


def is_packaged_runtime() -> bool:
    product_root = Path(__file__).resolve().parents[4]
    return (
        os.environ.get("PRODUCT_PACKAGED") == "1"
        or (product_root / "runtime" / "python").is_dir()
    )


def resolve_product_data_dir() -> Path:
    """
    Resolve the persistent product data directory (database, archive, configs, logs, asr, skills).
    - If PRODUCT_DATA_DIR env var is set, use it.
    - If PRODUCT_PACKAGED == "1" or packaged layout detected (runtime/python exists relative to parent),
      use %LOCALAPPDATA%/MultisourceKB on Windows, or ~/.local/share/MultisourceKB elsewhere.
    - Otherwise (source development / test mode), use product/local (parents[4] / "local").
    """
    val = os.environ.get("PRODUCT_DATA_DIR")
    if val:
        return Path(val).expanduser().resolve()
    
    # Check if packaged layout
    # Path(__file__) is product/src/services/core/app/paths.py
    # parents[0] = app, parents[1] = core, parents[2] = services, parents[3] = src, parents[4] = product
    product_root = Path(__file__).resolve().parents[4]

    if is_packaged_runtime():
        if os.name == "nt":
            base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData/Local"))
            return base / "MultisourceKB"
        else:
            return Path.home() / ".local" / "share" / "MultisourceKB"
    
    return product_root / "local"

def resolve_ffmpeg_binary(name: str = "ffmpeg") -> str | None:
    """
    Resolve ffmpeg or ffprobe binary:
    1. PRODUCT_FFMPEG_DIR environment variable
    2. Packaged runtime/bin directory
    3. shutil.which(name)
    """
    exe_name = f"{name}.exe" if os.name == "nt" else name
    
    env_dir = os.environ.get("PRODUCT_FFMPEG_DIR")
    if env_dir:
        p = Path(env_dir) / exe_name
        if p.is_file():
            return str(p.resolve())
            
    product_root = Path(__file__).resolve().parents[4]
    packaged_bin = product_root / "runtime" / "bin" / exe_name
    if packaged_bin.is_file():
        return str(packaged_bin.resolve())
        
    return shutil.which(name)
