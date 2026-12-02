"""Preview or explicitly restore orphaned completed history rows."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

CORE_ROOT = Path(__file__).resolve().parents[1]
if str(CORE_ROOT) not in sys.path:
    sys.path.insert(0, str(CORE_ROOT))

from app.db.orphan_recovery import RecoverySchemaError, recover_orphaned_history


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True, help="SQLite database file")
    parser.add_argument("--archive-root", type=Path, required=True, help="Archive root directory")
    parser.add_argument("--apply", action="store_true", help="Write recovered rows; default is read-only preview")
    args = parser.parse_args(argv)
    try:
        results = recover_orphaned_history(
            args.database,
            args.archive_root,
            apply=args.apply,
        )
    except RecoverySchemaError as error:
        parser.error(str(error))
    print(
        json.dumps(
            {
                "mode": "apply" if args.apply else "preview",
                "candidate_count": len(results),
                "recovered_count": sum(
                    item["status"] in {"restored", "restored_db_only"} for item in results
                ),
                "candidates": results,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
