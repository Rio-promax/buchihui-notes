"""Local, zero-privacy usage telemetry counters and diagnostic overview report."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime
import hashlib
import json
import re
from threading import Lock
from typing import Any

from sqlalchemy import exists, func, select

from app.db.models import AnalysisRunRow, ContentRow, JobRow, SummaryVersionRow
from app.db.store import ContentNotFoundError
from app.domain.jobs import JobState
from app.logging_config import redact_log_text

USAGE_TELEMETRY_SETTING_KEY = "usage_telemetry_v1"
MAX_ACTIVE_DATES = 90
MAX_REUSED_CONTENT_HASHES = 200
MAX_OPEN_COUNT_ENTRIES = 500
MAX_COUNTER_DELTA = 100_000

ALLOWED_USAGE_COUNTER_KEYS: frozenset[str] = frozenset({
    # 1. 北极星：隔日有效复用
    "content_open_total",
    "content_open_cross_day",
    "reuse_copy_markdown",
    "reuse_export_file",
    "reuse_open_source_url",
    "reuse_ask_citation_open",
    # 3. 隔日检索找回
    "lib_search_count",
    "lib_filter_domain_count",
    "lib_filter_tag_count",
    "lib_filter_purpose_count",
    "lib_filter_platform_icon_count",
    "lib_filter_4d_count",
    "find_to_open_cross_day_count",
    # 4. 总览辅助判断
    "doc_outline_jump_count",
    "doc_quick_switch_count",
    # 5. 问答有依据完成
    "ask_queries_total",
    "ask_followup_queries",
    "ask_scope_all_count",
    "ask_scope_filtered_count",
    "ask_scope_items_count",
    # 功能使用热度
    "intake_single_link_submit",
    "intake_multi_link_submit",
    "intake_local_file_submit",
    "intake_account_scan_submit",
    "intake_new_only_filter_used",
    "summary_strength_quick",
    "summary_strength_standard",
    "summary_strength_deep",
    "extra_instruction_used",
    "lib_batch_organize_submit",
    "collection_drilldown_open",
    # 重复行为与体验摩擦信号
    "resummarize_submit_count",
    "doc_version_switch_count",
    "duplicate_preview_hit_count",
    "triage_reuse_count",
    "triage_continue_count",
    "triage_discard_count",
    "job_preempt_switch_count",
    "job_pause_resume_count",
    "job_manual_retry_count",
    "account_scan_modal_open_count",
    "account_scan_risk_paused_count",
    "ask_stop_clicked_count",
    "ask_retry_clicked_count",
    "platform_connect_bilibili_count",
    "platform_connect_xiaohongshu_count",
    "platform_check_clicked_count",
    # R9 本地体验计数
    "import_success_count",
    "summary_success_count",
    "archive_success_count",
    "ai_ask_enable_count",
    "ai_ask_submit_count",
})

_EXPERIENCE_EVENT_COUNTERS: dict[str, str] = {
    "import_success": "import_success_count",
    "summary_success": "summary_success_count",
    "archive_success": "archive_success_count",
    "ai_ask_enable": "ai_ask_enable_count",
    "ai_ask_submit": "ai_ask_submit_count",
}
_MAX_SEEN_EXPERIENCE_IDS = 2000

_HISTOGRAM_BUCKETS = ("0次(未读)", "1次", "2-3次", "4-5次", "6次以上")
_SAFE_ID_CHARS = re.compile(r"[^a-zA-Z0-9_-]")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_REUSE_HASH_FIELDS = ("reused_distinct_content_hashes", "reused_first_14d_content_hashes")
_TELEMETRY_LOCK = Lock()


def _default_state() -> dict[str, Any]:
    return {
        "first_recorded_date": None,
        "active_dates": [],
        "counters": {},
        "reused_distinct_content_hashes": [],
        "reused_first_14d_content_hashes": [],
        "content_open_counts": {},
        "ai_ask_first_enabled_at": None,
        "experience_first_recorded_at": None,
        "experience_last_recorded_at": None,
        "seen_experience_ids": {},
    }


def _local_date(dt: datetime) -> date:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone().date()


def _content_short_hash(content_id: str | None) -> str:
    cleaned = _SAFE_ID_CHARS.sub("", str(content_id or ""))
    if not cleaned:
        return ""
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:8]


def _parse_recorded_date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _normalize_state(raw: str | None) -> dict[str, Any]:
    state = _default_state()
    if not raw:
        return state
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        return state
    if not isinstance(parsed, dict):
        return state

    first_date = parsed.get("first_recorded_date")
    if isinstance(first_date, str) and _DATE_RE.match(first_date):
        state["first_recorded_date"] = first_date

    dates = parsed.get("active_dates")
    if isinstance(dates, list):
        valid_dates = sorted({
            item for item in dates if isinstance(item, str) and _DATE_RE.match(item)
        })
        state["active_dates"] = valid_dates[-MAX_ACTIVE_DATES:]

    counters = parsed.get("counters")
    if isinstance(counters, dict):
        state["counters"] = {
            key: int(value)
            for key, value in counters.items()
            if (
                key in ALLOWED_USAGE_COUNTER_KEYS
                and isinstance(value, int)
                and not isinstance(value, bool)
                and value >= 0
            )
        }

    for field in _REUSE_HASH_FIELDS:
        reused = parsed.get(field)
        if isinstance(reused, list):
            valid_hashes = dict.fromkeys(
                item for item in reused if isinstance(item, str) and re.fullmatch(r"[0-9a-f]{8}", item)
            )
            state[field] = list(valid_hashes)[-MAX_REUSED_CONTENT_HASHES:]

    if isinstance(parsed.get("ai_ask_first_enabled_at"), str):
        state["ai_ask_first_enabled_at"] = parsed["ai_ask_first_enabled_at"]
    if isinstance(parsed.get("experience_first_recorded_at"), str):
        state["experience_first_recorded_at"] = parsed["experience_first_recorded_at"]
    if isinstance(parsed.get("experience_last_recorded_at"), str):
        state["experience_last_recorded_at"] = parsed["experience_last_recorded_at"]
    seen_exp = parsed.get("seen_experience_ids")
    if isinstance(seen_exp, dict):
        state["seen_experience_ids"] = {
            kind: [str(x) for x in items[-_MAX_SEEN_EXPERIENCE_IDS:] if isinstance(x, str)]
            for kind, items in seen_exp.items()
            if kind in _EXPERIENCE_EVENT_COUNTERS and isinstance(items, list)
        }

    open_counts = parsed.get("content_open_counts")
    if isinstance(open_counts, dict):
        clean_counts: dict[str, int] = {}
        for key, value in open_counts.items():
            if (
                isinstance(key, str)
                and re.fullmatch(r"[0-9a-f]{8}", key)
                and isinstance(value, int)
                and not isinstance(value, bool)
                and value > 0
            ):
                clean_counts[key] = value
        if len(clean_counts) > MAX_OPEN_COUNT_ENTRIES:
            keys_to_keep = list(clean_counts.keys())[-MAX_OPEN_COUNT_ENTRIES:]
            clean_counts = {key: clean_counts[key] for key in keys_to_keep}
        state["content_open_counts"] = clean_counts

    return state


def validate_counter_deltas(counters: dict[str, int] | None) -> dict[str, int]:
    """Validate counter names against the strict allowlist and reject negative deltas."""

    if not counters:
        return {}
    validated: dict[str, int] = {}
    for key, value in counters.items():
        if key not in ALLOWED_USAGE_COUNTER_KEYS:
            raise ValueError(f"unknown_usage_counter:{key}")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > MAX_COUNTER_DELTA:
            raise ValueError(f"invalid_usage_counter_value:{key}")
        if value > 0:
            validated[key] = value
    return validated


def _is_cross_day_content(store, content_id: str, now: datetime) -> tuple[bool, bool]:
    """Return (exists_active, is_cross_day) for content_id."""

    try:
        content = store.get_content(content_id)
    except ContentNotFoundError:
        return False, False
    if content.deleted_at is not None:
        return False, False
    return True, _local_date(now) > _local_date(content.created_at)


def record_usage_telemetry(
    store,
    *,
    counters: dict[str, int] | None = None,
    content_opened_id: str | None = None,
    is_filtered_find: bool = False,
    reused_content_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Persist validated usage deltas and bounded per-content hashes into app_settings."""

    validated = validate_counter_deltas(counters)
    current_time = now or datetime.now(UTC)
    today = _local_date(current_time)
    today_str = today.isoformat()

    opened_hash = _content_short_hash(content_opened_id)
    opened_exists = False
    opened_cross_day = False
    if content_opened_id and opened_hash:
        opened_exists, opened_cross_day = _is_cross_day_content(store, content_opened_id, current_time)

    reused_hash = _content_short_hash(reused_content_id)
    reused_exists = False
    reused_cross_day = False
    if reused_content_id and reused_hash:
        reused_exists, reused_cross_day = _is_cross_day_content(store, reused_content_id, current_time)

    with _TELEMETRY_LOCK:
        state = _normalize_state(store.get_setting(USAGE_TELEMETRY_SETTING_KEY))
        if state["first_recorded_date"] is None:
            state["first_recorded_date"] = today_str
        active_dates = sorted({*state["active_dates"], today_str})
        state["active_dates"] = active_dates[-MAX_ACTIVE_DATES:]

        stored_counters: dict[str, int] = state["counters"]
        for key, delta in validated.items():
            stored_counters[key] = stored_counters.get(key, 0) + delta

        if content_opened_id and opened_hash:
            if "content_open_total" not in validated:
                stored_counters["content_open_total"] = stored_counters.get("content_open_total", 0) + 1
            open_counts: dict[str, int] = state["content_open_counts"]
            if opened_hash not in open_counts and len(open_counts) >= MAX_OPEN_COUNT_ENTRIES:
                oldest_key = next(iter(open_counts))
                open_counts.pop(oldest_key, None)
            open_counts[opened_hash] = open_counts.get(opened_hash, 0) + 1
            if opened_exists and opened_cross_day:
                stored_counters["content_open_cross_day"] = stored_counters.get("content_open_cross_day", 0) + 1
                if is_filtered_find:
                    stored_counters["find_to_open_cross_day_count"] = (
                        stored_counters.get("find_to_open_cross_day_count", 0) + 1
                    )

        if reused_content_id and reused_hash and reused_exists and reused_cross_day:
            start_date = _parse_recorded_date(state["first_recorded_date"])
            fields = ("reused_distinct_content_hashes",)
            if start_date is not None and 0 <= (today - start_date).days < 14:
                fields = _REUSE_HASH_FIELDS
            for field in fields:
                reused_hashes: list[str] = state[field]
                if reused_hash not in reused_hashes:
                    reused_hashes.append(reused_hash)
                    if len(reused_hashes) > MAX_REUSED_CONTENT_HASHES:
                        del reused_hashes[0]

        store.set_setting(
            USAGE_TELEMETRY_SETTING_KEY,
            json.dumps(state, ensure_ascii=False, separators=(",", ":")),
        )
        return state


def record_experience_event(
    store,
    event_kind: str,
    *,
    entity_id: str | None = None,
    count: int = 1,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Record an idempotent local experience counter event without PII."""

    counter_key = _EXPERIENCE_EVENT_COUNTERS.get(event_kind)
    if counter_key is None:
        raise ValueError(f"unsupported_experience_event:{event_kind}")
    delta = max(1, int(count))
    current_time = now or datetime.now(UTC)
    today_str = _local_date(current_time).isoformat()
    iso_now = current_time.isoformat()
    entity_hash = (
        hashlib.sha256(str(entity_id).encode("utf-8")).hexdigest()[:12]
        if entity_id
        else None
    )

    with _TELEMETRY_LOCK:
        state = _normalize_state(store.get_setting(USAGE_TELEMETRY_SETTING_KEY))
        seen_map: dict[str, list[str]] = state["seen_experience_ids"]
        if entity_hash is not None:
            seen_list = seen_map.setdefault(event_kind, [])
            if entity_hash in seen_list:
                return state
            seen_list.append(entity_hash)
            if len(seen_list) > _MAX_SEEN_EXPERIENCE_IDS:
                seen_map[event_kind] = seen_list[-_MAX_SEEN_EXPERIENCE_IDS:]

        if state["first_recorded_date"] is None:
            state["first_recorded_date"] = today_str
        state["active_dates"] = sorted({*state["active_dates"], today_str})[-MAX_ACTIVE_DATES:]
        if state["experience_first_recorded_at"] is None:
            state["experience_first_recorded_at"] = iso_now
        state["experience_last_recorded_at"] = iso_now
        if event_kind == "ai_ask_enable" and state["ai_ask_first_enabled_at"] is None:
            state["ai_ask_first_enabled_at"] = iso_now

        stored_counters: dict[str, int] = state["counters"]
        stored_counters[counter_key] = stored_counters.get(counter_key, 0) + delta
        store.set_setting(
            USAGE_TELEMETRY_SETTING_KEY,
            json.dumps(state, ensure_ascii=False, separators=(",", ":")),
        )
        return state


def _archived_snapshot_metrics(store, first_recorded_date: str | None) -> dict[str, Any]:
    completed_job_exists = exists(
        select(JobRow.id)
        .join(AnalysisRunRow, AnalysisRunRow.id == JobRow.analysis_run_id)
        .where(
            AnalysisRunRow.content_id == ContentRow.id,
            JobRow.state == JobState.COMPLETED.value,
        )
    )
    with store.session_factory() as session:
        archived_rows = session.execute(
            select(
                ContentRow.id, ContentRow.platform, ContentRow.kind, ContentRow.created_at,
                ContentRow.acquisition_method,
            ).where(
                ContentRow.deleted_at.is_(None),
                completed_job_exists,
            )
        ).all()
        multi_version_rows = session.execute(
            select(SummaryVersionRow.content_id)
            .join(ContentRow, ContentRow.id == SummaryVersionRow.content_id)
            .where(ContentRow.deleted_at.is_(None), completed_job_exists)
            .group_by(SummaryVersionRow.content_id)
            .having(func.count(SummaryVersionRow.id) >= 2)
        ).scalars().all()

    external_rows = [row for row in archived_rows if row.acquisition_method != "ai_authored"]
    by_platform = Counter(str(row.platform) for row in external_rows)
    by_kind = Counter(str(row.kind) for row in archived_rows)
    archived_hashes = {_content_short_hash(row.id) for row in archived_rows if row.id}

    first_7d_by_platform: Counter[str] = Counter()
    start_date = _parse_recorded_date(first_recorded_date)
    if start_date is not None:
        for row in external_rows:
            delta_days = (_local_date(row.created_at) - start_date).days
            if 0 <= delta_days < 7:
                first_7d_by_platform[str(row.platform)] += 1

    return {
        "archived_total_count": len(archived_rows),
        "archived_by_platform": dict(sorted(by_platform.items())),
        "archived_by_kind": dict(sorted(by_kind.items())),
        "first_7d_archived_count": sum(first_7d_by_platform.values()),
        "first_7d_archived_by_platform": dict(sorted(first_7d_by_platform.items())),
        "ai_authored_archived_count": len(archived_rows) - len(external_rows),
        "multi_version_content_count": len(multi_version_rows),
        "archived_hashes": archived_hashes,
    }


def _open_histogram(archived_hashes: set[str], open_counts: dict[str, int]) -> dict[str, int]:
    histogram = {bucket: 0 for bucket in _HISTOGRAM_BUCKETS}
    histogram["0次(未读)"] = sum(1 for cid_hash in archived_hashes if open_counts.get(cid_hash, 0) == 0)
    for count in open_counts.values():
        if count <= 0:
            continue
        if count == 1:
            histogram["1次"] += 1
        elif count <= 3:
            histogram["2-3次"] += 1
        elif count <= 5:
            histogram["4-5次"] += 1
        else:
            histogram["6次以上"] += 1
    return histogram


def _sanitize_report_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_log_text(value)
    if isinstance(value, list):
        return [_sanitize_report_value(item) for item in value]
    if isinstance(value, dict):
        return {redact_log_text(str(key)): _sanitize_report_value(item) for key, item in value.items()}
    return value


def build_usage_report(store, *, app_version: str | None = None) -> dict[str, Any]:
    """Aggregate local counters and read-only store distributions into usage_report."""

    state = _normalize_state(store.get_setting(USAGE_TELEMETRY_SETTING_KEY))
    counters: dict[str, int] = state["counters"]
    c = lambda key: int(counters.get(key, 0))  # noqa: E731

    snapshot = _archived_snapshot_metrics(store, state["first_recorded_date"])
    archived_by_platform = snapshot["archived_by_platform"]
    first_7d = snapshot["first_7d_archived_count"]
    first_7d_by_platform = snapshot["first_7d_archived_by_platform"]
    reused_count = len(state["reused_distinct_content_hashes"])
    first_14d_reused_count = len(state["reused_first_14d_content_hashes"])
    reuse_actions_total = (
        c("reuse_copy_markdown")
        + c("reuse_export_file")
        + c("reuse_open_source_url")
        + c("reuse_ask_citation_open")
    )
    active_dates = state["active_dates"]

    report = {
        "schema_version": "usage-report-v1",
        "app_version": app_version,
        "period": {
            "first_recorded_date": state["first_recorded_date"],
            "last_recorded_date": active_dates[-1] if active_dates else None,
            "active_days_count": len(active_dates),
            "active_dates": active_dates,
        },
        "experience_counts": {
            "app_version": app_version,
            "since": state.get("experience_first_recorded_at") or state["first_recorded_date"],
            "until": state.get("experience_last_recorded_at") or (active_dates[-1] if active_dates else None),
            "import_success_count": c("import_success_count"),
            "summary_success_count": c("summary_success_count"),
            "archive_success_count": c("archive_success_count"),
            "ai_ask_enable_count": c("ai_ask_enable_count"),
            "ai_ask_first_enabled_at": state.get("ai_ask_first_enabled_at"),
            "ai_ask_submit_count": c("ai_ask_submit_count"),
        },
        "north_star": {
            "north_star_achieved": reused_count >= 1,
            "reused_distinct_content_count": reused_count,
            "first_14d_reused_distinct_content_count": first_14d_reused_count,
            "first_14d_reuse_signal_achieved": first_14d_reused_count >= 1,
            "content_open_total": c("content_open_total"),
            "content_open_cross_day": c("content_open_cross_day"),
            "reuse_copy_markdown": c("reuse_copy_markdown"),
            "reuse_export_file": c("reuse_export_file"),
            "reuse_open_source_url": c("reuse_open_source_url"),
            "reuse_ask_citation_open": c("reuse_ask_citation_open"),
            "reuse_actions_total": reuse_actions_total,
        },
        "process_metrics": {
            "seven_day_multisource": {
                "seven_day_multisource_achieved": first_7d >= 3 and len(first_7d_by_platform) >= 2,
                "first_7d_archived_count": first_7d,
                "first_7d_distinct_platform_count": len(first_7d_by_platform),
                "first_7d_archived_by_platform": first_7d_by_platform,
                "ai_authored_archived_count": snapshot["ai_authored_archived_count"],
                "archived_total_count": snapshot["archived_total_count"],
                "distinct_platform_count": len(archived_by_platform),
                "archived_by_platform": archived_by_platform,
                "archived_by_kind": snapshot["archived_by_kind"],
            },
            "cross_day_retrieval": {
                "lib_search_count": c("lib_search_count"),
                "lib_filter_domain_count": c("lib_filter_domain_count"),
                "lib_filter_tag_count": c("lib_filter_tag_count"),
                "lib_filter_purpose_count": c("lib_filter_purpose_count"),
                "lib_filter_platform_icon_count": c("lib_filter_platform_icon_count"),
                "lib_filter_4d_count": c("lib_filter_4d_count"),
                "find_to_open_cross_day_count": c("find_to_open_cross_day_count"),
            },
            "overview_judgment": {
                "doc_outline_jump_count": c("doc_outline_jump_count"),
                "doc_quick_switch_count": c("doc_quick_switch_count"),
                "reuse_open_source_url": c("reuse_open_source_url"),
            },
            "ask_with_evidence": {
                "ask_queries_total": c("ask_queries_total"),
                "ask_followup_queries": c("ask_followup_queries"),
                "ask_scope_all_count": c("ask_scope_all_count"),
                "ask_scope_filtered_count": c("ask_scope_filtered_count"),
                "ask_scope_items_count": c("ask_scope_items_count"),
                "reuse_ask_citation_open": c("reuse_ask_citation_open"),
            },
        },
        "feature_usage": {
            "intake_single_link_submit": c("intake_single_link_submit"),
            "intake_multi_link_submit": c("intake_multi_link_submit"),
            "intake_local_file_submit": c("intake_local_file_submit"),
            "intake_account_scan_submit": c("intake_account_scan_submit"),
            "intake_new_only_filter_used": c("intake_new_only_filter_used"),
            "summary_strength_quick": c("summary_strength_quick"),
            "summary_strength_standard": c("summary_strength_standard"),
            "summary_strength_deep": c("summary_strength_deep"),
            "extra_instruction_used": c("extra_instruction_used"),
            "lib_batch_organize_submit": c("lib_batch_organize_submit"),
            "collection_drilldown_open": c("collection_drilldown_open"),
        },
        "repetition_signals": {
            "content_open_histogram": _open_histogram(
                snapshot["archived_hashes"], state["content_open_counts"]
            ),
            "resummarize": {
                "resummarize_submit_count": c("resummarize_submit_count"),
                "doc_version_switch_count": c("doc_version_switch_count"),
                "multi_version_content_count": snapshot["multi_version_content_count"],
            },
            "duplicate_triage": {
                "duplicate_preview_hit_count": c("duplicate_preview_hit_count"),
                "triage_reuse_count": c("triage_reuse_count"),
                "triage_continue_count": c("triage_continue_count"),
                "triage_discard_count": c("triage_discard_count"),
            },
            "queue_manual_scheduling": {
                "job_preempt_switch_count": c("job_preempt_switch_count"),
                "job_pause_resume_count": c("job_pause_resume_count"),
                "job_manual_retry_count": c("job_manual_retry_count"),
            },
            "account_scan_friction": {
                "account_scan_modal_open_count": c("account_scan_modal_open_count"),
                "intake_account_scan_submit": c("intake_account_scan_submit"),
                "account_scan_risk_paused_count": c("account_scan_risk_paused_count"),
            },
            "ask_friction": {
                "ask_stop_clicked_count": c("ask_stop_clicked_count"),
                "ask_retry_clicked_count": c("ask_retry_clicked_count"),
            },
            "platform_connection": {
                "platform_connect_bilibili_count": c("platform_connect_bilibili_count"),
                "platform_connect_xiaohongshu_count": c("platform_connect_xiaohongshu_count"),
                "platform_check_clicked_count": c("platform_check_clicked_count"),
            },
        },
    }
    return _sanitize_report_value(report)


def format_usage_overview_text(report: dict[str, Any]) -> str:
    """Format usage_report into a human-readable, redacted Chinese overview text."""

    period = report["period"]
    north = report["north_star"]
    process = report["process_metrics"]
    multisource = process["seven_day_multisource"]
    retrieval = process["cross_day_retrieval"]
    overview = process["overview_judgment"]
    ask = process["ask_with_evidence"]
    feat = report["feature_usage"]
    rep = report["repetition_signals"]
    hist = rep["content_open_histogram"]
    resum = rep["resummarize"]
    dup = rep["duplicate_triage"]
    queue = rep["queue_manual_scheduling"]
    scan = rep["account_scan_friction"]
    ask_fric = rep["ask_friction"]
    conn = rep["platform_connection"]

    platforms_text = (
        "、".join(f"{k}:{v}" for k, v in multisource["archived_by_platform"].items())
        or "暂无"
    )
    kinds_text = (
        "、".join(f"{k}:{v}" for k, v in multisource["archived_by_kind"].items())
        or "暂无"
    )
    hist_text = " | ".join(f"{bucket}: {hist.get(bucket, 0)}" for bucket in _HISTOGRAM_BUCKETS)

    lines = [
        "=== 产品使用概览（零隐私本地计数）===",
        "",
        "【统计周期与活跃天数】",
        f"- 首次记录日期：{period['first_recorded_date'] or '尚无记录'}",
        f"- 最近记录日期：{period['last_recorded_date'] or '尚无记录'}",
        f"- 累计活跃天数：{period['active_days_count']} 天",
        "",
        "【1. 北极星与核心过程指标】",
        f"- 北极星达标（隔日有效复用 >= 1 篇）：{'是' if north['north_star_achieved'] else '否'}（独立复用 {north['reused_distinct_content_count']} 篇）",
        (
            "- 首14日跨日复用行为信号（不单独等同于真实任务价值达成）："
            f"{'是' if north['first_14d_reuse_signal_achieved'] else '否'}"
            f"（独立复用 {north['first_14d_reused_distinct_content_count']} 篇）"
        ),
        f"- 详情打开：总计 {north['content_open_total']} 次 / 隔日打开 {north['content_open_cross_day']} 次",
        (
            f"- 有效复用动作：总计 {north['reuse_actions_total']} 次"
            f"（复制正文 {north['reuse_copy_markdown']} / 导出文件 {north['reuse_export_file']}"
            f" / 回源链接 {north['reuse_open_source_url']} / 问答引用打开 {north['reuse_ask_citation_open']}）"
        ),
        (
            f"- 七日多源归档达标：{'是' if multisource['seven_day_multisource_achieved'] else '否'}"
            f"（首7日归档 {multisource['first_7d_archived_count']} 篇 / 总归档 {multisource['archived_total_count']} 篇"
            f" / 平台数 {multisource['distinct_platform_count']}）"
        ),
        f"  · 平台分布：{platforms_text}",
        f"  · 形态分布：{kinds_text}",
        (
            f"- 隔日检索找回：搜索 {retrieval['lib_search_count']} / 领域筛选 {retrieval['lib_filter_domain_count']}"
            f" / 标签筛选 {retrieval['lib_filter_tag_count']} / 用处筛选 {retrieval['lib_filter_purpose_count']}"
            f" / 平台图标筛选 {retrieval['lib_filter_platform_icon_count']}"
            f" / 四维筛选 {retrieval['lib_filter_4d_count']} / 检索后隔日打开 {retrieval['find_to_open_cross_day_count']}"
        ),
        (
            f"- 总览辅助判断：目录锚点跳转 {overview['doc_outline_jump_count']}"
            f" / 连续切篇 {overview['doc_quick_switch_count']} / 回源核对 {overview['reuse_open_source_url']}"
        ),
        (
            f"- AI 问答有依据完成：提问 {ask['ask_queries_total']}（其中追问 {ask['ask_followup_queries']}）"
            f" / 范围[全库 {ask['ask_scope_all_count']} | 分组筛选 {ask['ask_scope_filtered_count']}"
            f" | 逐条 {ask['ask_scope_items_count']}]"
            f" / 引用跳转 {ask['reuse_ask_citation_open']}"
        ),
        "",
        "【2. 功能使用热度】",
        (
            f"- 接入通道提交：单链接 {feat['intake_single_link_submit']} / 多链接 {feat['intake_multi_link_submit']}"
            f" / 本地文件 {feat['intake_local_file_submit']} / 账号收藏 {feat['intake_account_scan_submit']}"
            f"（仅看未导入筛选 {feat['intake_new_only_filter_used']} 次）"
        ),
        (
            f"- 总结强度偏好：快速 {feat['summary_strength_quick']}"
            f" / 标准 {feat['summary_strength_standard']} / 深度 {feat['summary_strength_deep']}"
            f"（填写补充要求 {feat['extra_instruction_used']} 次）"
        ),
        f"- 知识库整理：批量整理提交 {feat['lib_batch_organize_submit']} 次 / 合集下钻 {feat['collection_drilldown_open']} 次",
        "",
        "【3. 重复行为与体验摩擦信号】",
        f"- 单篇重复打开分布：{hist_text}",
        (
            f"- 同内容重总结与多版本：重新总结提交 {resum['resummarize_submit_count']}"
            f" / 版本切换 {resum['doc_version_switch_count']} / 已有>=2版本归档 {resum['multi_version_content_count']} 篇"
        ),
        (
            f"- 重复链接分流：预览命中重复 {dup['duplicate_preview_hit_count']}"
            f" / 默认复用 {dup['triage_reuse_count']} / 继续导入 {dup['triage_continue_count']} / 舍弃 {dup['triage_discard_count']}"
        ),
        (
            f"- 任务手工调度：插队 {queue['job_preempt_switch_count']}"
            f" / 暂停或继续 {queue['job_pause_resume_count']} / 失败手动重试 {queue['job_manual_retry_count']}"
        ),
        (
            f"- 账号收藏扫描摩擦：打开弹窗 {scan['account_scan_modal_open_count']}"
            f" / 实际提交 {scan['intake_account_scan_submit']} / 风控或扫码暂停 {scan['account_scan_risk_paused_count']}"
        ),
        f"- 问答等待与失败摩擦：中途停止 {ask_fric['ask_stop_clicked_count']} / 失败重试 {ask_fric['ask_retry_clicked_count']}",
        (
            f"- 平台连接维护：连接B站 {conn['platform_connect_bilibili_count']}"
            f" / 连接小红书 {conn['platform_connect_xiaohongshu_count']} / 检查连接 {conn['platform_check_clicked_count']}"
        ),
    ]
    return redact_log_text("\n".join(lines) + "\n")
