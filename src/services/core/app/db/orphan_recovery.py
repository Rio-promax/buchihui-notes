"""Preview or restore completed history rows whose task rows were removed."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.archive.schema import ArchiveSchemaError, validate_record
from app.domain.models import new_id


class RecoverySchemaError(RuntimeError):
    """The database must be migrated before an explicit recovery apply."""


_CANDIDATES_SQL = """
SELECT content.id AS content_id, content.title,
       EXISTS (
           SELECT 1 FROM content_summaries summary
           WHERE summary.content_id = content.id
       ) AS has_summary
FROM content_items content
WHERE content.deleted_at IS NULL
  AND (
      EXISTS (
          SELECT 1 FROM content_summaries summary
          WHERE summary.content_id = content.id
      )
      OR EXISTS (
          SELECT 1 FROM analysis_runs run
          WHERE run.content_id = content.id AND run.status = 'completed'
      )
  )
  AND NOT EXISTS (
      SELECT 1 FROM analysis_runs run
      JOIN jobs job ON job.analysis_run_id = run.id
      WHERE run.content_id = content.id AND job.state = 'completed'
  )
ORDER BY content.created_at, content.id
"""


def recover_orphaned_history(
    database: str | Path,
    archive_root: str | Path,
    *,
    apply: bool = False,
) -> list[dict[str, Any]]:
    """Preview by default; only ``apply=True`` opens a writable transaction."""

    database_path = Path(database).expanduser().resolve()
    if not database_path.is_file():
        raise FileNotFoundError(database_path)
    root = Path(archive_root).expanduser().resolve()
    if not apply:
        uri = f"{database_path.as_uri()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        try:
            connection.row_factory = sqlite3.Row
            return _preview(connection, root)
        finally:
            connection.close()

    connection = sqlite3.connect(database_path)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        job_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(jobs)").fetchall()
        }
        if "hidden_at" not in job_columns:
            raise RecoverySchemaError(
                "jobs.hidden_at 缺失；请先升级 Alembic 至 0017_hidden_jobs，再执行恢复"
            )
        connection.execute("BEGIN IMMEDIATE")
        candidates = connection.execute(_CANDIDATES_SQL).fetchall()
        archive_records, invalid_records = _scan_archive_records(
            root, {row["content_id"] for row in candidates}
        )
        results = []
        for candidate in candidates:
            plan = _plan_candidate(
                connection,
                candidate,
                archive_records.get(candidate["content_id"], []),
                invalid_records.get(candidate["content_id"], []),
            )
            if plan["action"] is None:
                results.append(_public_result(plan))
                continue
            if _has_completed_job(connection, candidate["content_id"]):
                results.append(
                    {
                        **_public_result(plan),
                        "status": "already_recovered",
                    }
                )
                continue
            results.append(_insert_recovery(connection, plan))
        connection.commit()
        return results
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _preview(connection: sqlite3.Connection, archive_root: Path) -> list[dict[str, Any]]:
    candidates = connection.execute(_CANDIDATES_SQL).fetchall()
    archive_records, invalid_records = _scan_archive_records(
        archive_root, {row["content_id"] for row in candidates}
    )
    return [
        _public_result(
            _plan_candidate(
                connection,
                candidate,
                archive_records.get(candidate["content_id"], []),
                invalid_records.get(candidate["content_id"], []),
            )
        )
        for candidate in candidates
    ]


def _scan_archive_records(
    archive_root: Path, content_ids: set[str]
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, str]]]]:
    records: dict[str, list[dict[str, Any]]] = {content_id: [] for content_id in content_ids}
    invalid: dict[str, list[dict[str, str]]] = {content_id: [] for content_id in content_ids}
    if not archive_root.is_dir():
        return records, invalid
    root = archive_root.resolve()
    for record_path in archive_root.rglob("record.json"):
        resolved_path = record_path.resolve()
        if root not in resolved_path.parents:
            continue
        try:
            value = json.loads(record_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            continue
        if not isinstance(value, dict):
            continue
        content_id = value.get("content_id")
        if not isinstance(content_id, str) or content_id not in content_ids:
            continue
        try:
            validate_record(value)
        except (ArchiveSchemaError, TypeError, KeyError) as error:
            invalid[content_id].append({"path": str(resolved_path), "reason": str(error)})
            continue
        records[content_id].append(
            {"record_path": resolved_path, "record": value}
        )
    return records, invalid


def _plan_candidate(
    connection: sqlite3.Connection,
    candidate: sqlite3.Row,
    archive_records: list[dict[str, Any]],
    invalid_records: list[dict[str, str]],
) -> dict[str, Any]:
    content_id = candidate["content_id"]
    completed_run = connection.execute(
        """SELECT id, settings_snapshot, prompt_version, created_at, updated_at
           FROM analysis_runs
           WHERE content_id = ? AND status = 'completed'
           ORDER BY created_at DESC, id DESC LIMIT 1""",
        (content_id,),
    ).fetchone()
    summary = connection.execute(
        "SELECT summary_text FROM content_summaries WHERE content_id = ?",
        (content_id,),
    ).fetchone()
    existing_runs = connection.execute(
        "SELECT id, status FROM analysis_runs WHERE content_id = ? ORDER BY created_at, id",
        (content_id,),
    ).fetchall()
    plan: dict[str, Any] = {
        "content_id": content_id,
        "title": candidate["title"],
        "has_summary": bool(candidate["has_summary"]),
        "completed_run_id": completed_run["id"] if completed_run else None,
        "preserved_runs": [
            {"id": row["id"], "status": row["status"]}
            for row in existing_runs
            if completed_run is None or row["id"] != completed_run["id"]
        ],
        "archive_candidates": [str(item["record_path"].parent) for item in archive_records],
        "invalid_archive_records": invalid_records,
        "action": None,
        "status": "insufficient_evidence",
        "reason": None,
        "file_capability_missing": [],
        "_completed_run": completed_run,
        "_summary_text": summary["summary_text"] if summary else None,
        "_archive": None,
        "_archive_metadata": {},
        "_completed_at": None,
        "_archive_analyzed_at": None,
    }
    if len(archive_records) > 1:
        plan.update(status="ambiguous_archive", reason="multiple_valid_archives")
        return plan

    if archive_records:
        archive = archive_records[0]
        directory = archive["record_path"].parent
        metadata = {"archive_path": str(directory)}
        for filename, key in (("index.md", "summary_path"), ("transcript.json", "transcript_path")):
            artifact = directory / filename
            if artifact.is_file():
                metadata[key] = str(artifact)
            else:
                plan["file_capability_missing"].append(key.removesuffix("_path"))
        plan["_archive"] = archive
        plan["_archive_metadata"] = metadata
        plan["_archive_analyzed_at"] = _parse_timestamp(
            archive["record"].get("analyzed_at")
        )
    else:
        plan["file_capability_missing"] = ["archive", "summary", "transcript"]

    if completed_run is not None:
        plan["action"] = "reuse_completed_run"
        if plan["_archive_analyzed_at"] is not None:
            plan["_completed_at"] = plan["_archive_analyzed_at"]
            plan["completion_time_source"] = "archive_analyzed_at"
        else:
            plan["_completed_at"] = _parse_timestamp(completed_run["updated_at"])
            plan["completion_time_source"] = (
                "analysis_run_updated_at"
                if plan["_completed_at"] is not None
                else "recovery_time"
            )
        if archive_records:
            plan.update(status="ready", reason=None)
        else:
            reason = "invalid_archive_record" if invalid_records else "archive_missing"
            plan.update(status="ready_db_only", reason=reason)
        return plan

    nonterminal_runs = [
        row for row in existing_runs if row["status"] not in {"failed", "cancelled"}
    ]
    if nonterminal_runs:
        plan.update(
            status="active_analysis_run_present",
            reason="nonterminal_analysis_run_present",
        )
        return plan

    summary_text = plan["_summary_text"]
    if not isinstance(summary_text, str) or not summary_text.strip():
        plan["reason"] = "summary_text_missing"
    elif not archive_records:
        plan["reason"] = (
            "invalid_archive_record" if invalid_records else "archive_required_for_recovery_run"
        )
    else:
        record = archive_records[0]["record"]
        if not isinstance(record.get("model"), str) or not record["model"].strip():
            plan["reason"] = "archive_model_missing"
        elif not isinstance(record.get("prompt_version"), str) or not record["prompt_version"].strip():
            plan["reason"] = "archive_prompt_version_missing"
        else:
            plan.update(
                action="create_recovery_run",
                status="ready",
                reason=None,
            )
    plan["completion_time_source"] = (
        "archive_analyzed_at"
        if plan["_archive_analyzed_at"] is not None
        else "recovery_time"
    )
    return plan


def _public_result(plan: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in plan.items() if not key.startswith("_") and key != "action"} | {
        "action": plan["action"]
    }


def _has_completed_job(connection: sqlite3.Connection, content_id: str) -> bool:
    return connection.execute(
        """SELECT 1 FROM analysis_runs run JOIN jobs job ON job.analysis_run_id = run.id
           WHERE run.content_id = ? AND job.state = 'completed' LIMIT 1""",
        (content_id,),
    ).fetchone() is not None


def _parse_timestamp(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat()


def _insert_recovery(connection: sqlite3.Connection, plan: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now(UTC).isoformat()
    run = plan["_completed_run"]
    created_run = plan["action"] == "create_recovery_run"
    if created_run:
        record = plan["_archive"]["record"]
        run_id = new_id("run")
        prompt_version = record["prompt_version"].strip()
        settings_snapshot = {
            "model": record["model"].strip(),
            "prompt_version": prompt_version,
            "strength": record.get("summary_strength") or "standard",
            "summary_engine": record.get("summary_engine"),
            "summary_provider": record.get("summary_provider"),
            "summary_template": record.get("summary_template") or "general",
            "summary_style": record.get("summary_style") or "general",
            "recovery_source": "orphan_recovery",
            "recovered_at": now,
        }
        connection.execute(
            """INSERT INTO analysis_runs
               (id, content_id, status, settings_snapshot, prompt_version, created_at, updated_at)
               VALUES (?, ?, 'completed', ?, ?, ?, ?)""",
            (
                run_id,
                plan["content_id"],
                json.dumps(settings_snapshot, ensure_ascii=False),
                prompt_version,
                now,
                now,
            ),
        )
        created_at = now
        completed_at = plan["_archive_analyzed_at"] or now
        completion_time_source = plan["completion_time_source"]
    else:
        run_id = run["id"]
        created_at = run["created_at"]
        completed_at = plan["_completed_at"] or now
        completion_time_source = plan["completion_time_source"]

    job_id = new_id("job")
    metadata = {
        **plan["_archive_metadata"],
        "recovery_source": "orphan_recovery",
        "recovered_at": now,
        "completion_time_source": completion_time_source,
    }
    connection.execute(
        """INSERT INTO jobs
           (id, analysis_run_id, type, state, attempt, progress, checkpoint, lease_until,
            worker_id, error_code, error_message, metadata_json, created_at, started_at,
            completed_at, priority, queue_position, updated_at, hidden_at)
           VALUES (?, ?, 'analyze', 'completed', 0, 100, NULL, NULL, NULL, NULL, NULL,
                   ?, ?, ?, ?, 0, NULL, ?, ?)""",
        (
            job_id,
            run_id,
            json.dumps(metadata, ensure_ascii=False),
            created_at,
            None,
            completed_at,
            now,
            now,
        ),
    )
    result = _public_result(plan)
    result.update(
        status="restored_db_only" if plan["status"] == "ready_db_only" else "restored",
        analysis_run_id=run_id,
        job_id=job_id,
        created_recovery_run=created_run,
    )
    return result
