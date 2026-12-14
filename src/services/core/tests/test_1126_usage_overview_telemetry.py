from __future__ import annotations

from datetime import UTC, datetime, timedelta
import io
import json
import socket
import threading
import zipfile

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.main import create_app
from app.api.schemas import UsageTelemetryRequest
from app.db.models import ContentRow
from app.domain.jobs import JobState
from app.domain.models import AnalysisSettings, ContentKind, SourcePlatform
from app.workflows.diagnostic_bundle import build_diagnostic_bundle
from app.workflows.usage_telemetry import (
    MAX_ACTIVE_DATES,
    MAX_OPEN_COUNT_ENTRIES,
    MAX_REUSED_CONTENT_HASHES,
    USAGE_TELEMETRY_SETTING_KEY,
    build_usage_report,
    record_usage_telemetry,
)


class _DirectResponse:
    def __init__(self, status_code: int, payload: object) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return json.loads(json.dumps(self._payload, default=str))


class _DirectAppClient:
    """Synchronous FastAPI route invoker for sandboxes without loopback socketpair."""

    def __init__(self, app) -> None:
        self._routes: dict[tuple[str, str], APIRoute] = {}
        for route in app.routes:
            if isinstance(route, APIRoute):
                for method in route.methods:
                    self._routes[(method.upper(), route.path)] = route

    def post(self, path: str, *, json: dict | None = None) -> _DirectResponse:
        route = self._routes[("POST", path)]
        try:
            body = UsageTelemetryRequest.model_validate_json(
                __import__("json").dumps(json or {})
            )
        except ValidationError as error:
            return _DirectResponse(422, {"detail": error.errors()})
        result = route.endpoint(body)
        payload = result.model_dump() if hasattr(result, "model_dump") else result
        return _DirectResponse(200, payload)

    def get(self, path: str) -> _DirectResponse:
        route = self._routes[("GET", path)]
        result = route.endpoint()
        payload = result.model_dump() if hasattr(result, "model_dump") else result
        return _DirectResponse(200, payload)


def _socketpair_available() -> bool:
    ready = threading.Event()
    ok = False

    def _probe() -> None:
        nonlocal ok
        try:
            a, b = socket.socketpair()
            a.close()
            b.close()
            ok = True
        except OSError:
            ok = False
        finally:
            ready.set()

    thread = threading.Thread(target=_probe, daemon=True)
    thread.start()
    ready.wait(timeout=0.25)
    return ok


def _make_client(app):
    return TestClient(app) if _socketpair_available() else _DirectAppClient(app)


def _create_archived_content(
    store,
    *,
    title: str,
    platform: SourcePlatform,
    kind: ContentKind = ContentKind.VIDEO,
    canonical_url: str | None = None,
    created_at: datetime | None = None,
    version_count: int = 1,
    acquisition_method: str = "adapter",
):
    content = store.create_content(
        kind=kind,
        title=title,
        platform=platform,
        canonical_url=canonical_url,
        acquisition_method=acquisition_method,
    )
    if created_at is not None:
        with store.session_factory.begin() as session:
            row = session.get(ContentRow, content.id)
            assert row is not None
            row.created_at = created_at
            row.updated_at = created_at
    _run, job = store.create_analysis_run(content.id, AnalysisSettings(model="test-model"))
    job.state = JobState.COMPLETED
    store.save_job(job)
    for idx in range(version_count):
        store.create_summary_version(
            content.id,
            f"# Summary v{idx + 1}\nBody",
            template="general",
            origin="original" if idx == 0 else "partial",
        )
    return store.get_content(content.id)


def test_telemetry_api_accumulates_and_rejects_invalid_inputs() -> None:
    app = create_app("sqlite:///:memory:")
    client = _make_client(app)

    res1 = client.post(
        "/api/v1/telemetry/usage",
        json={
            "counters": {
                "intake_single_link_submit": 1,
                "summary_strength_deep": 1,
                "ask_queries_total": 2,
                "ask_followup_queries": 1,
                "ask_scope_filtered_count": 1,
            }
        },
    )
    assert res1.status_code == 200
    assert res1.json() == {"status": "ok"}

    res2 = client.post(
        "/api/v1/telemetry/usage",
        json={"counters": {"intake_single_link_submit": 2, "lib_search_count": 3}},
    )
    assert res2.status_code == 200

    unknown_key = client.post(
        "/api/v1/telemetry/usage",
        json={"counters": {"unknown_free_text_key": 1}},
    )
    assert unknown_key.status_code == 422

    negative_val = client.post(
        "/api/v1/telemetry/usage",
        json={"counters": {"lib_search_count": -1}},
    )
    assert negative_val.status_code == 422

    bool_val = client.post(
        "/api/v1/telemetry/usage",
        json={"counters": {"lib_search_count": True}},
    )
    assert bool_val.status_code == 422

    extra_field = client.post(
        "/api/v1/telemetry/usage",
        json={"counters": {"lib_search_count": 1}, "secret_url": "https://example.com"},
    )
    assert extra_field.status_code == 422

    report_res = client.get("/api/v1/telemetry/usage")
    assert report_res.status_code == 200
    report = report_res.json()
    assert report["feature_usage"]["intake_single_link_submit"] == 3
    assert report["feature_usage"]["summary_strength_deep"] == 1
    assert report["process_metrics"]["cross_day_retrieval"]["lib_search_count"] == 3
    assert report["process_metrics"]["ask_with_evidence"]["ask_queries_total"] == 2
    assert report["process_metrics"]["ask_with_evidence"]["ask_followup_queries"] == 1
    assert report["process_metrics"]["ask_with_evidence"]["ask_scope_filtered_count"] == 1
    assert report["north_star"]["north_star_achieved"] is False


def test_cross_day_reuse_north_star_and_multisource_metrics() -> None:
    app = create_app("sqlite:///:memory:")
    store = app.state.store
    client = _make_client(app)

    now = datetime.now(UTC)
    old_time = now - timedelta(days=2)

    old_bili = _create_archived_content(
        store,
        title="CrossDay Bilibili Video",
        platform=SourcePlatform.BILIBILI,
        canonical_url="https://www.bilibili.com/video/BV1xx411c7mD",
        created_at=old_time,
        version_count=2,
    )
    old_xhs = _create_archived_content(
        store,
        title="CrossDay XHS Note",
        platform=SourcePlatform.XIAOHONGSHU,
        kind=ContentKind.ARTICLE,
        canonical_url="https://www.xiaohongshu.com/explore/67890abcdef",
        created_at=old_time,
    )
    same_day_zhihu = _create_archived_content(
        store,
        title="SameDay Zhihu Article",
        platform=SourcePlatform.ZHIHU,
        kind=ContentKind.ARTICLE,
        created_at=now,
    )

    # Same-day open and reuse should NOT trigger cross-day or north star achievement.
    client.post(
        "/api/v1/telemetry/usage",
        json={"content_opened_id": same_day_zhihu.id, "is_filtered_find": True},
    )
    client.post(
        "/api/v1/telemetry/usage",
        json={"counters": {"reuse_copy_markdown": 1}, "reused_content_id": same_day_zhihu.id},
    )
    mid = client.get("/api/v1/telemetry/usage").json()
    assert mid["north_star"]["content_open_total"] == 1
    assert mid["north_star"]["content_open_cross_day"] == 0
    assert mid["north_star"]["reuse_copy_markdown"] == 1
    assert mid["north_star"]["reused_distinct_content_count"] == 0
    assert mid["north_star"]["north_star_achieved"] is False

    # Cross-day filtered find open + four reuse actions across two distinct old contents.
    client.post(
        "/api/v1/telemetry/usage",
        json={"content_opened_id": old_bili.id, "is_filtered_find": True},
    )
    client.post(
        "/api/v1/telemetry/usage",
        json={"counters": {"reuse_copy_markdown": 1}, "reused_content_id": old_bili.id},
    )
    client.post(
        "/api/v1/telemetry/usage",
        json={"counters": {"reuse_export_file": 1}, "reused_content_id": old_bili.id},
    )
    client.post(
        "/api/v1/telemetry/usage",
        json={"counters": {"reuse_open_source_url": 1}, "reused_content_id": old_xhs.id},
    )
    client.post(
        "/api/v1/telemetry/usage",
        json={"counters": {"reuse_ask_citation_open": 1}, "reused_content_id": old_xhs.id},
    )

    # Also add two more today contents so >= 3 contents created within 7 days of first_recorded_date.
    _create_archived_content(store, title="Today Item 2", platform=SourcePlatform.BILIBILI, created_at=now)
    _create_archived_content(store, title="Today Item 3", platform=SourcePlatform.LOCAL, created_at=now)

    report = client.get("/api/v1/telemetry/usage").json()
    north = report["north_star"]
    assert north["content_open_total"] == 2
    assert north["content_open_cross_day"] == 1
    assert north["reuse_copy_markdown"] == 2
    assert north["reuse_export_file"] == 1
    assert north["reuse_open_source_url"] == 1
    assert north["reuse_ask_citation_open"] == 1
    assert north["reuse_actions_total"] == 5
    assert north["reused_distinct_content_count"] == 2
    assert north["north_star_achieved"] is True

    retrieval = report["process_metrics"]["cross_day_retrieval"]
    assert retrieval["find_to_open_cross_day_count"] == 1

    multisource = report["process_metrics"]["seven_day_multisource"]
    assert multisource["first_7d_archived_count"] == 3
    assert multisource["archived_total_count"] == 5
    assert multisource["distinct_platform_count"] == 4
    assert multisource["seven_day_multisource_achieved"] is True
    assert report["repetition_signals"]["resummarize"]["multi_version_content_count"] == 1


def test_seven_day_multisource_excludes_second_platform_added_on_day_eight() -> None:
    store = create_app("sqlite:///:memory:").state.store
    start = datetime(2026, 11, 26, 12, tzinfo=UTC)
    record_usage_telemetry(store, now=start)
    for day in (0, 3, 6):
        _create_archived_content(
            store, title=f"Bilibili day {day}", platform=SourcePlatform.BILIBILI,
            created_at=start + timedelta(days=day),
        )
    _create_archived_content(
        store, title="Day eight", platform=SourcePlatform.LOCAL,
        created_at=start + timedelta(days=7),
    )

    metrics = build_usage_report(store)["process_metrics"]["seven_day_multisource"]
    assert metrics["first_7d_archived_count"] == 3
    assert metrics["first_7d_distinct_platform_count"] == 1
    assert metrics["first_7d_archived_by_platform"] == {SourcePlatform.BILIBILI.value: 3}
    assert metrics["distinct_platform_count"] == 2
    assert metrics["seven_day_multisource_achieved"] is False


def test_seven_day_multisource_counts_ai_authored_articles_separately() -> None:
    store = create_app("sqlite:///:memory:").state.store
    start = datetime(2026, 11, 26, 12, tzinfo=UTC)
    record_usage_telemetry(store, now=start)
    for platform in (SourcePlatform.BILIBILI, SourcePlatform.ZHIHU):
        _create_archived_content(
            store, title=platform.value, platform=platform, created_at=start,
        )
    _create_archived_content(
        store, title="AI article", platform=SourcePlatform.LOCAL, kind=ContentKind.ARTICLE,
        created_at=start, acquisition_method="ai_authored",
    )

    metrics = build_usage_report(store)["process_metrics"]["seven_day_multisource"]
    external_platforms = {SourcePlatform.BILIBILI.value: 1, SourcePlatform.ZHIHU.value: 1}
    assert metrics["archived_total_count"] == 3
    assert metrics["ai_authored_archived_count"] == 1
    assert metrics["archived_by_platform"] == external_platforms
    assert metrics["distinct_platform_count"] == 2
    assert metrics["first_7d_archived_by_platform"] == external_platforms
    assert metrics["first_7d_distinct_platform_count"] == 2
    assert metrics["first_7d_archived_count"] == 2
    assert metrics["seven_day_multisource_achieved"] is False


def test_first_14d_reuse_signal_preserves_legacy_state_and_excludes_day_fifteen() -> None:
    store = create_app("sqlite:///:memory:").state.store
    start = datetime(2026, 11, 26, 12, tzinfo=UTC)
    day_fourteen = _create_archived_content(
        store, title="Reused on day fourteen", platform=SourcePlatform.LOCAL, created_at=start,
    )
    day_fifteen = _create_archived_content(
        store, title="Reused on day fifteen", platform=SourcePlatform.LOCAL, created_at=start,
    )
    store.set_setting(USAGE_TELEMETRY_SETTING_KEY, json.dumps({
        "first_recorded_date": start.astimezone().date().isoformat(),
        "reused_distinct_content_hashes": ["deadbeef"],
    }))

    legacy = build_usage_report(store)["north_star"]
    assert legacy["reused_distinct_content_count"] == 1
    assert legacy["north_star_achieved"] is True
    assert legacy["first_14d_reused_distinct_content_count"] == 0
    assert legacy["first_14d_reuse_signal_achieved"] is False

    record_usage_telemetry(store, reused_content_id=day_fourteen.id, now=start)
    assert build_usage_report(store)["north_star"]["first_14d_reused_distinct_content_count"] == 0
    for _ in range(2):
        record_usage_telemetry(
            store, reused_content_id=day_fourteen.id, now=start + timedelta(days=13),
        )
    record_usage_telemetry(
        store, reused_content_id=day_fifteen.id, now=start + timedelta(days=14),
    )

    north = build_usage_report(store)["north_star"]
    assert north["reused_distinct_content_count"] == 3
    assert north["first_14d_reused_distinct_content_count"] == 1
    assert north["first_14d_reuse_signal_achieved"] is True


def test_first_14d_reuse_hashes_are_validated_deduplicated_and_capped() -> None:
    store = create_app("sqlite:///:memory:").state.store
    start = datetime(2026, 11, 26, 12, tzinfo=UTC)
    content = _create_archived_content(
        store, title="Cross-day reuse", platform=SourcePlatform.LOCAL, created_at=start,
    )
    hashes = [f"{idx:08x}" for idx in range(MAX_REUSED_CONTENT_HASHES + 2)]
    store.set_setting(USAGE_TELEMETRY_SETTING_KEY, json.dumps({
        "first_recorded_date": start.astimezone().date().isoformat(),
        "reused_first_14d_content_hashes": [*hashes, hashes[-1], "1234567", "xyz12345", 42],
    }))

    record_usage_telemetry(store, now=start)
    state = json.loads(store.get_setting(USAGE_TELEMETRY_SETTING_KEY))
    assert state["reused_first_14d_content_hashes"] == hashes[-200:]

    record_usage_telemetry(store, reused_content_id=content.id, now=start + timedelta(days=1))
    state = json.loads(store.get_setting(USAGE_TELEMETRY_SETTING_KEY))
    assert state["reused_first_14d_content_hashes"] == [
        *hashes[-199:], *state["reused_distinct_content_hashes"],
    ]


def test_open_count_histogram_buckets() -> None:
    app = create_app("sqlite:///:memory:")
    store = app.state.store
    client = _make_client(app)

    c_unread = _create_archived_content(store, title="Unread", platform=SourcePlatform.LOCAL)
    c_1 = _create_archived_content(store, title="Open 1", platform=SourcePlatform.LOCAL)
    c_3 = _create_archived_content(store, title="Open 3", platform=SourcePlatform.LOCAL)
    c_5 = _create_archived_content(store, title="Open 5", platform=SourcePlatform.LOCAL)
    c_7 = _create_archived_content(store, title="Open 7", platform=SourcePlatform.LOCAL)
    assert c_unread.id

    for content_item, times in ((c_1, 1), (c_3, 3), (c_5, 5), (c_7, 7)):
        for _ in range(times):
            res = client.post("/api/v1/telemetry/usage", json={"content_opened_id": content_item.id})
            assert res.status_code == 200

    report = client.get("/api/v1/telemetry/usage").json()
    histogram = report["repetition_signals"]["content_open_histogram"]
    assert histogram == {
        "0次(未读)": 1,
        "1次": 1,
        "2-3次": 1,
        "4-5次": 1,
        "6次以上": 1,
    }


def test_diagnostic_bundle_includes_redacted_usage_report_and_chinese_overview(tmp_path) -> None:
    app = create_app("sqlite:///:memory:")
    store = app.state.store
    log_dir = tmp_path / "logs"
    archive_root = tmp_path / "archive"
    log_dir.mkdir()
    archive_root.mkdir()
    app.state.log_dir = log_dir
    app.state.archive_root = archive_root
    app.state.asr_model_root = tmp_path / "models"

    secret_title = "绝密视频标题_PRIVATE_TITLE_XYZ"
    secret_url = "https://www.bilibili.com/video/BV1SECRET999?token=raw-secret-token"
    secret_key = "sk-super-secret-usage-key-123456"
    store.set_setting("summary_api_key", secret_key)

    old_item = _create_archived_content(
        store,
        title=secret_title,
        platform=SourcePlatform.BILIBILI,
        canonical_url=secret_url,
        created_at=datetime.now(UTC) - timedelta(days=3),
    )

    client = _make_client(app)
    client.post(
        "/api/v1/telemetry/usage",
        json={
            "counters": {
                "lib_search_count": 4,
                "reuse_copy_markdown": 1,
                "job_preempt_switch_count": 2,
                "platform_connect_bilibili_count": 1,
            },
            "content_opened_id": old_item.id,
            "is_filtered_find": True,
            "reused_content_id": old_item.id,
        },
    )

    expected_report = client.get("/api/v1/telemetry/usage").json()
    bundle_bytes = build_diagnostic_bundle(
        store,
        log_dir=log_dir,
        archive_root=archive_root,
        model_root=tmp_path / "models",
        app_version="test-version",
    )

    with zipfile.ZipFile(io.BytesIO(bundle_bytes)) as zf:
        names = set(zf.namelist())
        assert "stats.json" in names
        assert "usage_report.json" in names
        assert "产品使用概览.txt" in names

        usage_report_raw = zf.read("usage_report.json").decode("utf-8")
        overview_txt = zf.read("产品使用概览.txt").decode("utf-8")

    exported_report = json.loads(usage_report_raw)
    assert exported_report["app_version"] == "test-version"
    assert exported_report["experience_counts"]["app_version"] == "test-version"
    expected_report["app_version"] = "test-version"
    expected_report["experience_counts"]["app_version"] = "test-version"
    assert exported_report == expected_report
    assert "【统计周期与活跃天数】" in overview_txt
    assert "【1. 北极星与核心过程指标】" in overview_txt
    assert "【2. 功能使用热度】" in overview_txt
    assert "【3. 重复行为与体验摩擦信号】" in overview_txt
    assert "北极星达标（隔日有效复用 >= 1 篇）：是" in overview_txt
    assert "首14日跨日复用行为信号（不单独等同于真实任务价值达成）：是" in overview_txt

    for leaked in (secret_title, secret_url, "BV1SECRET999", "raw-secret-token", secret_key, old_item.id):
        assert leaked not in usage_report_raw
        assert leaked not in overview_txt


def test_telemetry_storage_stays_bounded_under_16kb() -> None:
    app = create_app("sqlite:///:memory:")
    store = app.state.store
    base_now = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)

    for idx in range(550):
        content = _create_archived_content(
            store,
            title=f"Item {idx}",
            platform=SourcePlatform.LOCAL,
            created_at=base_now - timedelta(days=2),
        )
        record_usage_telemetry(
            store,
            counters={"content_open_total": 1, "reuse_copy_markdown": 1},
            content_opened_id=content.id,
            reused_content_id=content.id if idx < 250 else None,
            now=base_now - timedelta(days=idx % 120),
        )

    raw = store.get_setting(USAGE_TELEMETRY_SETTING_KEY)
    assert raw is not None
    assert len(raw.encode("utf-8")) < 16 * 1024
    parsed = json.loads(raw)
    assert len(parsed["active_dates"]) <= MAX_ACTIVE_DATES
    assert len(parsed["reused_distinct_content_hashes"]) <= MAX_REUSED_CONTENT_HASHES
    assert len(parsed["reused_first_14d_content_hashes"]) <= MAX_REUSED_CONTENT_HASHES
    assert len(parsed["content_open_counts"]) <= MAX_OPEN_COUNT_ENTRIES
