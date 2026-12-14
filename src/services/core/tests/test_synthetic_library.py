from __future__ import annotations

from pathlib import Path
import sys

TOOLS_DIR = Path(__file__).resolve().parents[4] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from generate_synthetic_library import generate_synthetic_library


def test_generate_synthetic_library_zero_and_hundred(tmp_path: Path) -> None:
    empty = generate_synthetic_library(tmp_path / "lib-0", 0)
    assert empty["count"] == 0
    assert Path(str(empty["db_path"])).is_file()

    medium = generate_synthetic_library(tmp_path / "lib-100", 100, write_files=False)
    assert medium["count"] == 100
    assert int(medium["soft_deleted"]) > 0
    assert int(medium["ai_authored"]) > 0
    assert int(medium["multi_version"]) > 0
