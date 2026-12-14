from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.archive.schema import build_record, render_markdown
from app.adapters.summary.openai_compatible import OpenAICompatibleSummarizer, SummaryProviderError
from app.api.main import create_app
from app.db.rag_store import RagStore


def _create_content(client: TestClient, title: str) -> str:
    response = client.post(
        "/api/v1/contents",
        json={"kind": "video", "title": title, "platform": "local"},
    )
    assert response.status_code == 201
    return response.json()["id"]


def _configure_summary_model(client: TestClient) -> None:
    store = client.app.state.store
    store.set_setting("summary_api_url", "https://example.test/v1/chat/completions")
    store.set_setting("summary_model", "triage-test-model")
    store.set_secret_setting("summary_api_key", "test-key", purpose="总结模型 API Key")


def _attach_portable_archive(client: TestClient, content_id: str, archive_dir: Path) -> None:
    store = client.app.state.store
    _configure_summary_model(client)
    run = client.post(f"/api/v1/contents/{content_id}/analysis-runs", json={"model": "test-model"})
    assert run.status_code == 201
    record = build_record(
        store.get_content(content_id),
        model="test-model",
        prompt_version="test-v1",
        transcript_source="text",
        analyzed_at=datetime(2026, 11, 29, tzinfo=UTC),
    )
    archive_dir.mkdir(parents=True, exist_ok=True)
    (archive_dir / "record.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    (archive_dir / "index.md").write_text(render_markdown(record, "正文"), encoding="utf-8")
    job = store.get_history_entry(content_id).job
    job.metadata["archive_path"] = str(archive_dir)
    store.save_job(job)


def test_batch_organize_tags_sync_archive_metadata_and_report_idempotently(tmp_path: Path) -> None:
    client = TestClient(create_app("sqlite:///:memory:", tmp_path / "archive"))
    first = _create_content(client, "批量整理一")
    second = _create_content(client, "批量整理二")
    old_tag = client.post("/api/v1/tags", json={"name": "旧标签"}).json()["id"]
    new_tag = client.post("/api/v1/tags", json={"name": "新标签"}).json()["id"]
    assert client.patch(f"/api/v1/contents/{first}", json={"tag_ids": [old_tag]}).status_code == 200

    appended = client.post(
        "/api/v1/contents/batch-organize",
        json={"ids": [first, second], "operation": "add_tags", "tag_ids": [new_tag]},
    )
    assert appended.status_code == 200
    assert appended.json()["succeeded"] == [first, second]
    first_row = client.get(f"/api/v1/contents/{first}").json()
    second_row = client.get(f"/api/v1/contents/{second}").json()
    assert set(first_row["tag_ids"]) == {old_tag, new_tag}
    assert first_row["starred"] is False
    assert second_row["starred"] is False
    assert "favorite_folder_ids" not in first_row

    repeated = client.post(
        "/api/v1/contents/batch-organize",
        json={"ids": [first, second], "operation": "add_tags", "tag_ids": [new_tag]},
    )
    assert repeated.status_code == 200
    assert repeated.json()["skipped"] == [first, second]
    assert set(client.get(f"/api/v1/contents/{first}").json()["tag_ids"]) == {old_tag, new_tag}

    store = client.app.state.store
    _configure_summary_model(client)
    analysis = client.post(f"/api/v1/contents/{first}/analysis-runs", json={"model": "test-model"})
    assert analysis.status_code == 201
    content = store.get_content(first)
    record = build_record(
        content,
        model="test-model",
        prompt_version="test-v1",
        transcript_source="text",
        analyzed_at=datetime(2026, 11, 29, tzinfo=UTC),
    )
    archive_dir = tmp_path / "archive" / "portable-item"
    archive_dir.mkdir(parents=True)
    (archive_dir / "record.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    (archive_dir / "index.md").write_text(render_markdown(record, "正文"), encoding="utf-8")
    job = store.get_history_entry(first).job
    job.metadata["archive_path"] = str(archive_dir)
    store.save_job(job)
    archive_tag = client.post("/api/v1/tags", json={"name": "归档标签"}).json()["id"]
    synced = client.post(
        "/api/v1/contents/batch-organize",
        json={"ids": [first], "operation": "add_tags", "tag_ids": [archive_tag]},
    )
    assert synced.status_code == 200
    stored_record = json.loads((archive_dir / "record.json").read_text(encoding="utf-8"))
    expected_tags = store.tag_names(first)
    assert set(expected_tags) == {"旧标签", "新标签", "归档标签"}
    assert stored_record["tags"] == expected_tags
    assert f"- 标签：{'、'.join(expected_tags)}" in (archive_dir / "index.md").read_text(encoding="utf-8")

    synchronized = client.post(
        "/api/v1/contents/batch-organize",
        json={"ids": [first], "operation": "replace_tags", "tag_ids": [old_tag]},
    )
    assert synchronized.status_code == 200
    first_row = client.get(f"/api/v1/contents/{first}").json()
    assert first_row["tag_ids"] == [old_tag]

    removed = client.post(
        "/api/v1/contents/batch-organize",
        json={"ids": [second], "operation": "remove_tags", "tag_ids": [new_tag]},
    )
    assert removed.status_code == 200
    second_row = client.get(f"/api/v1/contents/{second}").json()
    assert second_row["tag_ids"] == []


def test_triage_preview_short_circuits_content_without_summary() -> None:
    client = TestClient(create_app("sqlite:///:memory:"))
    content_id = _create_content(client, "没有正文的内容")

    response = client.post(
        "/api/v1/triage/preview",
        json={
            "batch_content_ids": [content_id],
            "target_kind": "tag",
            "groups": [{"id": "target-1", "name": "教程", "criterion": "操作步骤"}],
        },
    )

    assert response.status_code == 200
    assert response.json()["insufficient_ids"] == [content_id]
    assert response.json()["matches"] == []


def test_triage_preview_skips_m0_even_when_summary_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(create_app("sqlite:///:memory:"))
    content_id = _create_content(client, "M0 元数据")
    store = client.app.state.store
    store.upsert_summary(content_id, "已有总结正文")
    RagStore(store).set_coverage(
        content_id, source_version="v1", material_level="M0", status="metadata_only",
    )
    _configure_summary_model(client)
    monkeypatch.setattr(
        OpenAICompatibleSummarizer, "complete_json",
        lambda *_args, **_kwargs: pytest.fail("M0 content must not be sent to the model"),
    )

    response = client.post(
        "/api/v1/triage/preview",
        json={"batch_content_ids": [content_id], "target_kind": "tag", "groups": [{"id": "g1", "name": "教程"}]},
    )

    assert response.status_code == 200
    assert response.json()["insufficient_ids"] == [content_id]


def test_triage_feature_card_uses_introduction_first_with_long_headings_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TestClient(create_app("sqlite:///:memory:"))
    content_id = _create_content(client, "竖屏剪辑课程")
    store = client.app.state.store
    introduction = "《剪辑方法》拆解镜头节奏切分、动作连贯控制与转场时长校准全流程，含前后对照样例。"
    store.update_content(content_id, introduction=introduction)
    store.upsert_summary(content_id, "## 内容总结\n\n首段说明素材按镜头节奏切分。\n\n最终结论是先校准节奏。")
    _configure_summary_model(client)
    monkeypatch.setattr(OpenAICompatibleSummarizer, "complete_json", lambda *_args, **_kwargs: ({"matches": []}, {}))
    response = client.post(
        "/api/v1/triage/preview",
        json={"batch_content_ids": [content_id], "target_kind": "tag", "groups": [{"id": "g1", "name": "剪辑"}]},
    )
    assert response.status_code == 200

    from app.workflows.triage import build_triage_card

    short_card = build_triage_card({
        "id": content_id, "title": "竖屏剪辑课程", "platform": "bilibili", "kind": "video",
        "duration_seconds": 420, "introduction": introduction,
        "summary_text": "## 内容总结\n\n首段说明素材按镜头节奏切分。\n\n最终结论是先校准节奏。",
    })
    assert short_card is not None
    assert short_card["features"] == introduction

    long_summary = (
        "## 内容总结\n\n"
        "## 镜头节奏切分\n\n" + "甲" * 200 + "\n\n"
        "## 动作连续性控制\n\n" + "乙" * 200 + "\n\n"
        "## 转场时长校准\n\n" + "丙" * 200 + "\n\n"
        "## 音画对齐检查\n\n" + "丁" * 100 + "\n\n"
        "## 第五小节应截断\n\n尾部内容"
    )
    long_card = build_triage_card({
        "id": content_id, "title": "竖屏剪辑课程", "platform": "bilibili", "kind": "video",
        "duration_seconds": 1500, "introduction": introduction,
        "summary_text": long_summary,
    })
    assert long_card is not None
    assert long_card["features"].startswith(introduction)
    assert "小节：镜头节奏切分 / 动作连续性控制 / 转场时长校准 / 音画对齐检查" in long_card["features"]
    assert "内容总结" not in long_card["features"]
    assert "第五小节应截断" not in long_card["features"]

    fallback_card = build_triage_card({
        "id": content_id, "title": "无简介条目", "platform": "xiaohongshu", "kind": "article",
        "duration_seconds": None, "introduction": "",
        "summary_text": "## 内容总结\n\n实测用 MarkItDown 先将 PDF 转 Markdown 再喂 AI，减少页眉页脚噪声。",
    })
    assert fallback_card is not None
    assert "MarkItDown" in fallback_card["features"]
    assert "内容总结" not in fallback_card["features"]


def test_triage_preview_samples_five_existing_group_items_without_current_batch_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TestClient(create_app("sqlite:///:memory:"))
    store = client.app.state.store
    tag = store.create_tag("已有主题")
    member_ids = []
    for number in range(8):
        content_id = _create_content(client, f"样例条目{number}")
        store.update_content(content_id, tag_ids=[tag.id])
        store.update_content(content_id, introduction=f"代表样例简介{number}")
        store.upsert_summary(content_id, f"样例正文{number}")
        member_ids.append(content_id)
    incoming = _create_content(client, "新条目")
    store.upsert_summary(incoming, "新条目正文足以用于本轮分组匹配。")
    _configure_summary_model(client)
    captured: dict[str, str] = {}

    def complete_json(_self, prompt, _schema, **_kwargs):
        captured["prompt"] = prompt
        return {"matches": [{
            "group_id": "client-g1", "content_id": member_ids[0],
            "tier": "high", "evidence": "本轮不应重复推荐已有归属",
        }]}, {}

    monkeypatch.setattr(OpenAICompatibleSummarizer, "complete_json", complete_json)
    response = client.post(
        "/api/v1/triage/preview",
        json={
            "batch_content_ids": [member_ids[0], incoming],
            "target_kind": "tag",
            "groups": [{"id": "client-g1", "existing_id": tag.id, "name": tag.name}],
        },
    )

    assert response.status_code == 200
    target_text = captured["prompt"].split("【全量目标分组】\n", 1)[1].split("\n\n【本批待判定条目", 1)[0]
    group = json.loads(target_text)[0]
    assert len(group["sample_items"]) == 5
    assert all("样例条目0" not in item["title"] for item in group["sample_items"])
    assert group["total_count"] == 8
    assert response.json()["matches"] == []
    assert response.json()["already_in_ids"] == [member_ids[0]]
    assert response.json()["unmatched_ids"] == [incoming]


def test_triage_suggest_samples_selected_groups_without_current_content_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TestClient(create_app("sqlite:///:memory:"))
    store = client.app.state.store
    tag = store.create_tag("已选主题")
    member_ids = []
    for number in range(8):
        content_id = _create_content(client, f"已选样例{number}")
        store.update_content(content_id, tag_ids=[tag.id])
        store.update_content(content_id, introduction=f"样例简介{number}")
        store.upsert_summary(content_id, f"样例正文{number}")
        member_ids.append(content_id)
    incoming = _create_content(client, "新待分拣条目")
    store.upsert_summary(incoming, "新内容正文用于本轮分组建议。")
    _configure_summary_model(client)
    captured: dict[str, str] = {}

    def complete_json(_self, prompt, _schema, **_kwargs):
        captured["prompt"] = prompt
        return {"groups": []}, {}

    monkeypatch.setattr(OpenAICompatibleSummarizer, "complete_json", complete_json)
    response = client.post(
        "/api/v1/triage/suggest",
        json={
            "content_ids": [member_ids[0], incoming],
            "target_kind": "tag",
            "selected_groups": [{"id": tag.id, "name": tag.name, "criterion": "复用已选主题"}],
        },
    )

    assert response.status_code == 200
    selected_text = captured["prompt"].split(
        "- 用户已选目标分组（禁止同义重复）：", 1
    )[1].split("\n- 库内其他未选同类型已有分组", 1)[0]
    selected = json.loads(selected_text)
    assert len(selected[0]["sample_items"]) == 5
    assert all(item["title"] != "已选样例0" for item in selected[0]["sample_items"])
    assert all("introduction" in item for item in selected[0]["sample_items"])
    assert selected[0]["total_count"] == 8


def test_triage_preview_downgrades_speculative_high_but_keeps_title_with_possible(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(create_app("sqlite:///:memory:"))
    first = _create_content(client, "可能性分析实验")
    second = _create_content(client, "内容分组依据")
    third = _create_content(client, "产品经理的埋点检查清单｜7项记录，从需求评审查到上线观察")
    fourth = _create_content(client, "番茄炒蛋家常做法")
    store = client.app.state.store
    store.upsert_summary(first, "对照实验中流程稳定性提升，并记录了样本数量和运行时长。")
    store.upsert_summary(second, "材料按步骤组织，作者提供了清晰的检索方法。")
    store.upsert_summary(third, "拆解课程购买链路的七项埋点记录模板与四层验收证据。")
    store.upsert_summary(fourth, "鸡蛋和番茄分别下锅炒熟，最后合并收汁。")
    _configure_summary_model(client)
    monkeypatch.setattr(OpenAICompatibleSummarizer, "complete_json", lambda *_args, **_kwargs: (
        {"matches": [
            {"group_id": "g1", "content_id": first, "tier": "high", "evidence": "对照实验显示流程稳定性提升"},
            {"group_id": "g1", "content_id": second, "tier": "high", "evidence": "可能涉及此类分组方法"},
            {"group_id": "g1", "content_id": third, "tier": "high", "evidence": "产品经理的埋点检查清单"},
            {"group_id": "g1", "content_id": fourth, "tier": "high", "evidence": "番茄炒蛋家常做法"},
        ]}, {},
    ))

    response = client.post(
        "/api/v1/triage/preview",
        json={"batch_content_ids": [first, second, third, fourth], "target_kind": "tag", "groups": [{"id": "g1", "name": "教程"}]},
    )

    assert response.status_code == 200
    tiers = {item["content_id"]: item["tier"] for item in response.json()["matches"]}
    assert tiers == {first: "high", second: "maybe", third: "high", fourth: "maybe"}


def test_triage_preview_retries_json_schema_400_with_json_object_request(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(create_app("sqlite:///:memory:"))
    content_id = _create_content(client, "兼容模式测试")
    client.app.state.store.upsert_summary(content_id, "简介明确描述了可执行步骤与最终结果。")
    _configure_summary_model(client)
    requests = []

    def request(_self, payload, **_kwargs):
        requests.append(payload)
        if len(requests) == 1:
            raise SummaryProviderError("总结服务返回错误（HTTP 400）：不支持 json_schema")
        return {"choices": [{"message": {"content": "{\"matches\": []}"}}]}

    monkeypatch.setattr(OpenAICompatibleSummarizer, "_request", request)
    response = client.post(
        "/api/v1/triage/preview",
        json={"batch_content_ids": [content_id], "target_kind": "tag", "groups": [{"id": "g1", "name": "教程"}]},
    )

    assert response.status_code == 200
    assert len(requests) == 2
    assert requests[0]["response_format"]["type"] == "json_schema"
    assert requests[1]["response_format"]["type"] == "json_object"


def test_triage_preview_uses_deepseek_chat_json_with_responses_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TestClient(create_app("sqlite:///:memory:"))
    content_id = _create_content(client, "番茄炒蛋")
    store = client.app.state.store
    store.upsert_summary(content_id, "将打散的鸡蛋和番茄分开炒熟，再一起收汁。")
    _configure_summary_model(client)
    store.set_setting("summary_api_url", "https://api.deepseek.com/responses")
    store.set_setting("summary_api_mode", "responses")
    store.set_setting("summary_model", "deepseek-flash")

    def request(summarizer, payload, **_kwargs):
        if summarizer.settings.api_url != "https://api.deepseek.com/chat/completions":
            return {"output_text": "这条内容是家常菜做法。"}
        if payload.get("response_format") != {"type": "json_object"}:
            raise SummaryProviderError("不支持请求的 JSON 格式")
        match = dict(group_id="food", content_id=content_id, tier="high", evidence="鸡蛋与番茄分开炒熟")
        return {"choices": [{"message": {"content": json.dumps({"matches": [match]})}}]}

    monkeypatch.setattr(OpenAICompatibleSummarizer, "_request", request)
    response = client.post(
        "/api/v1/triage/preview",
        json={
            "batch_content_ids": [content_id],
            "target_kind": "tag",
            "groups": [{"id": "food", "name": "美食"}],
        },
    )

    assert response.status_code == 200
    assert [(item["content_id"], item["group_id"]) for item in response.json()["matches"]] == [
        (content_id, "food"),
    ]


def test_triage_suggest_and_refine_maybe_use_valid_ids_and_capped_full_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TestClient(create_app("sqlite:///:memory:"))
    first = _create_content(client, "剪辑节奏教程")
    second = _create_content(client, "剪辑复盘记录")
    store = client.app.state.store
    store.upsert_summary(first, "教程分段说明剪辑步骤和验证结果。")
    long_summary = "甲" * 3000 + "超出上限的尾部内容"
    store.upsert_summary(second, long_summary)
    _configure_summary_model(client)
    prompts: list[str] = []

    def suggest_json(_self, prompt, _schema, **_kwargs):
        prompts.append(prompt)
        return {"groups": [{
            "temp_id": "suggested-1", "name": "剪辑教程", "kind": "tag",
            "criterion": "包含具体剪辑步骤并说明操作结果，排除单纯观点",
            "existing_group_id": None, "rep_ids": [first, second],
        }]}, {}

    monkeypatch.setattr(OpenAICompatibleSummarizer, "complete_json", suggest_json)
    suggested = client.post(
        "/api/v1/triage/suggest",
        json={"content_ids": [first, second], "target_kind": "tag"},
    )

    assert suggested.status_code == 200
    assert suggested.json()["groups"][0]["temp_id"] == "suggested-1"
    assert first in prompts[0] and second in prompts[0]

    missing_content_id = "missing-content"

    def refine_json(_self, prompt, _schema, **_kwargs):
        prompts.append(prompt)
        return {"updates": [
            {
                "group_id": "g1", "content_id": second, "tier": "high",
                "evidence": "正文列出具体步骤和完成后的检查项",
            },
            {
                "group_id": "g1", "content_id": missing_content_id, "tier": "high",
                "evidence": "无对应卡片",
            },
        ]}, {}

    monkeypatch.setattr(OpenAICompatibleSummarizer, "complete_json", refine_json)
    refined = client.post(
        "/api/v1/triage/refine-maybe",
        json={
            "batch_content_ids": [second, missing_content_id], "target_kind": "tag",
            "groups": [{"id": "g1", "name": "剪辑教程", "criterion": "具体步骤"}],
            "prior_maybe": [
                {"group_id": "g1", "content_id": second, "evidence": "步骤说明"},
                {"group_id": "g1", "content_id": missing_content_id, "evidence": "无对应卡片"},
            ],
        },
    )

    assert refined.status_code == 200
    assert [item["content_id"] for item in refined.json()["updates"]] == [second]
    assert refined.json()["updates"][0]["tier"] == "high"
    assert 3000 <= prompts[1].count("甲") < 3350
    assert "超出上限的尾部内容" not in prompts[1]


def test_triage_apply_token_is_idempotent_and_preserves_side_effects(tmp_path: Path) -> None:
    client = TestClient(create_app("sqlite:///:memory:", tmp_path / "archive"))
    tag_content = _create_content(client, "归档标签应用")
    store = client.app.state.store
    tag = store.create_tag("目标标签")
    archive_dir = tmp_path / "archive" / "tag-content"
    _attach_portable_archive(client, tag_content, archive_dir)
    payload = {
        "apply_token": "apply-token-1",
        "target_kind": "tag",
        "groups": [{"client_id": "g1", "existing_id": tag.id, "name": tag.name, "kind": "tag"}],
        "assignments": [{"group_client_id": "g1", "content_id": tag_content}],
    }

    applied = client.post("/api/v1/triage/apply", json=payload)
    repeated = client.post("/api/v1/triage/apply", json=payload)
    receipt = client.get("/api/v1/triage/apply/apply-token-1")
    removed_target = client.post("/api/v1/triage/apply", json={
        "apply_token": "apply-token-2", "target_kind": "folder",
        "groups": [{"client_id": "g2", "name": "旧收藏夹", "kind": "folder"}],
        "assignments": [{"group_client_id": "g2", "content_id": tag_content}],
    })

    assert applied.status_code == repeated.status_code == receipt.status_code == 200
    assert removed_target.status_code == 422
    assert applied.json() == repeated.json() == receipt.json()
    assert applied.json()["assigned_count"] == 1
    assert store.tag_ids(tag_content) == [tag.id]
    assert json.loads((archive_dir / "record.json").read_text(encoding="utf-8"))["tags"] == [tag.name]


def test_triage_apply_reuses_casefolded_group_name_and_skips_deleted_content() -> None:
    client = TestClient(create_app("sqlite:///:memory:"))
    content_id = _create_content(client, "同名分组内容")
    deleted_id = _create_content(client, "已删除内容")
    store = client.app.state.store
    existing = store.create_tag("Existing-Tag")
    store.soft_delete_content(deleted_id)

    reused = client.post("/api/v1/triage/apply", json={
        "apply_token": "reuse-casefold",
        "target_kind": "tag",
        "groups": [{"client_id": "g1", "name": "existing-tag", "kind": "tag"}],
        "assignments": [{"group_client_id": "g1", "content_id": content_id}],
    })
    skipped = client.post("/api/v1/triage/apply", json={
        "apply_token": "skip-deleted",
        "target_kind": "tag",
        "groups": [{"client_id": "g2", "name": "不应新建", "kind": "tag"}],
        "assignments": [{"group_client_id": "g2", "content_id": deleted_id}],
    })

    assert reused.status_code == skipped.status_code == 200
    assert reused.json()["created_groups"] == []
    assert reused.json()["updated_groups"] == [{"id": existing.id, "name": existing.name, "kind": "tag"}]
    assert reused.json()["assigned_count"] == 1
    assert skipped.json()["created_groups"] == []
    assert skipped.json()["skipped"] == [{"content_id": deleted_id, "title": "已删除内容", "reason": "内容已删除"}]
    assert all(item.name != "不应新建" for item in store.list_tags())


def test_build_triage_card_preserves_full_introduction_with_long_title_and_escaped_chars() -> None:
    from app.workflows.triage import build_triage_card

    introduction = '对比拆解"三种"方法：\n第一行\\说明，拆解智能体循环设计与上下文压缩实践。'
    summary = "## 第一节\"带引号\"标题\n\n" + "甲" * 400 + "\n\n## 第二节验收清单\n\n" + "乙" * 300
    card = build_triage_card({
        "id": "content_escaped_budget",
        "title": "【2026最新】AI Agent+Loop Engineering保姆级面试教程，绝对是B站讲的最好的！ - 12、Agent Loop的概念",
        "platform": "bilibili",
        "kind": "video",
        "duration_seconds": 1500,
        "introduction": introduction,
        "summary_text": summary,
        "material_level": "M2",
    })

    assert card is not None
    assert '对比拆解"三种"方法： 第一行\\说明，拆解智能体循环设计与上下文压缩实践。' in card["features"]
    assert '小节：第一节"带引号"标题 / 第二节验收清单' in card["features"]
    assert not card["features"].endswith("\n")


def test_suggest_groups_batches_readonly_and_samples_before_card_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import text
    from app.db.store import SQLiteStore
    from app.domain.models import ContentKind, SourcePlatform
    from app.workflows import triage

    store = SQLiteStore("sqlite:///:memory:")
    eligible_ids: list[str] = []
    for index in range(50):
        item = store.create_content(
            kind=ContentKind.VIDEO,
            title=f"内容标题 {index}",
            platform=SourcePlatform.BILIBILI,
            canonical_url=f"https://example.test/{index}",
            introduction=f"内容简介 {index}",
            _content_id=f"c-{index:02d}",
        )
        store.upsert_summary(item.id, f"内容总结正文 {index}")
        eligible_ids.append(item.id)

    m0_item = store.create_content(
        kind=ContentKind.VIDEO,
        title="仅元数据条目",
        platform=SourcePlatform.BILIBILI,
        canonical_url="https://example.test/m0",
        introduction="应被 M0 过滤",
        _content_id="c-m0",
    )
    store.upsert_summary(m0_item.id, "M0 总结")
    with store.session_factory.begin() as session:
        session.execute(text(
            "INSERT INTO rag_coverage (content_id, source_version, material_level, status, trace, updated_at) "
            "VALUES ('c-m0', 'v1', 'M0', 'metadata_only', '{}', CURRENT_TIMESTAMP)"
        ))

    build_calls = 0
    original_build = triage.build_triage_suggest_card

    def counting_build(item):
        nonlocal build_calls
        build_calls += 1
        return original_build(item)

    monkeypatch.setattr(triage, "SUGGEST_SAMPLE_LIMIT", 40)
    monkeypatch.setattr(triage, "build_triage_suggest_card", counting_build)

    class DummySummarizer:
        settings = type("S", (), {"timeout_seconds": 30})()
        json_object_mode = True
        disable_qwen_thinking = False

        def complete_json(self, _prompt, _schema, **_kwargs):
            return {"groups": []}, {}

    result = triage.suggest_groups(
        store,
        content_ids=[*eligible_ids, "c-m0", "c-missing"],
        target_kind="tag",
        scope_label="全部",
        goal=None,
        selected_groups=[],
        summarizer_factory=lambda: DummySummarizer(),
    )

    assert build_calls == 40
    assert result["insufficient_ids"] == ["c-m0", "c-missing"]
    with store.session_factory() as session:
        topic_count = session.execute(text("SELECT COUNT(*) FROM rag_topics")).scalar_one()
    assert topic_count == 0


def test_regenerate_content_introduction_updates_content_and_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TestClient(create_app("sqlite:///:memory:", tmp_path / "archive"))
    store = client.app.state.store
    content_id = _create_content(client, "简介重新生成测试")
    _configure_summary_model(client)
    archive_dir = tmp_path / "archive" / "regen-item"
    _attach_portable_archive(client, content_id, archive_dir)

    missing_summary = client.post(f"/api/v1/contents/{content_id}/introduction/regenerate", json={})
    assert missing_summary.status_code == 422

    store.upsert_summary(content_id, "## 总结\n\n默认正文总结内容。")
    v1 = store.create_summary_version(
        content_id,
        markdown="## v1\n\n第一版总结重点。",
        template="general",
        origin="initial",
        summary_strength="standard",
        summary_style="general",
        material_level="M2",
        source_version="v1",
        source_scope={"kind": "full"},
        processed_source_refs=["1"],
        expected_source_refs=["1"],
        provider="deepseek",
        model="test-model",
        prompt_version="p1",
    )
    calls: list[str] = []

    def fake_generate(self, *, title: str, summary_markdown: str, prompt: str = "") -> str:
        calls.append(summary_markdown)
        return f"围绕{title}：{'第一版重点' if '第一版' in summary_markdown else '默认重点'}"

    monkeypatch.setattr(OpenAICompatibleSummarizer, "generate_introduction", fake_generate)

    default_resp = client.post(f"/api/v1/contents/{content_id}/introduction/regenerate", json={})
    assert default_resp.status_code == 200
    assert default_resp.json()["introduction"] == "围绕简介重新生成测试：默认重点"
    assert json.loads((archive_dir / "record.json").read_text(encoding="utf-8"))["introduction"] == "围绕简介重新生成测试：默认重点"
    assert "- 简介：围绕简介重新生成测试：默认重点" in (archive_dir / "index.md").read_text(encoding="utf-8")

    version_resp = client.post(
        f"/api/v1/contents/{content_id}/introduction/regenerate",
        json={"version_id": v1.id},
    )
    assert version_resp.status_code == 200
    assert version_resp.json()["introduction"] == "围绕简介重新生成测试：第一版重点"
    assert len(calls) == 2

    not_found_version = client.post(
        f"/api/v1/contents/{content_id}/introduction/regenerate",
        json={"version_id": "missing-version"},
    )
    assert not_found_version.status_code == 404


def test_suggest_groups_caps_at_ten_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.knowledge.prompts import TRIAGE_SUGGEST_PROMPT
    from app.workflows import triage

    assert "0–10" in TRIAGE_SUGGEST_PROMPT
    assert triage._suggest_schema("tag")["properties"]["groups"]["maxItems"] == 10

    client = TestClient(create_app("sqlite:///:memory:"))
    store = client.app.state.store
    content_ids = []
    for index in range(6):
        content_id = _create_content(client, f"分拣样本{index}")
        store.upsert_summary(content_id, f"包含明确特征和案例说明的正文内容{index}。")
        content_ids.append(content_id)
    _configure_summary_model(client)

    def suggest_eleven(_self, _prompt, _schema, **_kwargs):
        return {
            "groups": [
                {
                    "temp_id": f"suggested-{index}",
                    "name": f"分组{index}",
                    "kind": "tag",
                    "criterion": f"包含第{index}类明确实操特征且涵盖同类子场景",
                    "existing_group_id": None,
                    "rep_ids": [content_ids[0], content_ids[1]],
                }
                for index in range(1, 12)
            ]
        }, {}

    monkeypatch.setattr(OpenAICompatibleSummarizer, "complete_json", suggest_eleven)
    response = client.post(
        "/api/v1/triage/suggest",
        json={"content_ids": content_ids, "target_kind": "tag"},
    )

    assert response.status_code == 200
    assert [group["temp_id"] for group in response.json()["groups"]] == [
        f"suggested-{index}" for index in range(1, 11)
    ]


def test_triage_refine_maybe_accepts_more_than_five_prior_pairs(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(create_app("sqlite:///:memory:"))
    store = client.app.state.store
    content_ids = []
    for index in range(5):
        cid = _create_content(client, f"长文复核样本{index}")
        store.upsert_summary(cid, f"完整长文总结第{index}篇，包含多组相关实践事实。" * 20)
        content_ids.append(cid)
    _configure_summary_model(client)
    prior_maybe = [
        {"group_id": group_id, "content_id": cid, "evidence": "待复核候选"}
        for cid in content_ids
        for group_id in ("g1", "g2")
    ]
    monkeypatch.setattr(
        OpenAICompatibleSummarizer, "complete_json",
        lambda *_args, **_kwargs: ({"updates": [
            {"group_id": "g1", "content_id": content_ids[0], "tier": "high", "evidence": "正文包含多组相关实践事实"},
            {"group_id": "g2", "content_id": content_ids[4], "tier": "high", "evidence": "正文包含跨组实践证据"},
        ]}, {}),
    )
    response = client.post(
        "/api/v1/triage/refine-maybe",
        json={
            "batch_content_ids": content_ids,
            "target_kind": "tag",
            "groups": [{"id": "g1", "name": "分组一"}, {"id": "g2", "name": "分组二"}],
            "prior_maybe": prior_maybe,
        },
    )
    assert response.status_code == 200
    assert len(response.json()["updates"]) == 2


def test_suggest_groups_accepts_relaxed_lengths_and_compact_cards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.workflows import triage

    assert triage.SUGGEST_SAMPLE_LIMIT == 300

    client = TestClient(create_app("sqlite:///:memory:"))
    store = client.app.state.store
    content_ids = []
    for index in range(4):
        content_id = _create_content(client, f"川西旅游攻略样本{index}")
        store.upsert_summary(content_id, f"## 行程\n\n川西自驾路线与鱼子西日照金山机位实测{index}。")
        content_ids.append(content_id)
    _configure_summary_model(client)

    captured_prompts: list[str] = []

    def suggest_relaxed(_self, prompt, _schema, **_kwargs):
        captured_prompts.append(prompt)
        return {
            "groups": [
                {
                    "temp_id": "g-long-criterion",
                    "name": "川西自驾与美食攻略",
                    "kind": "tag",
                    "criterion": "包含川西、康定、鱼子西、新都桥等地的自驾路线、天气实况、日照金山观赏与当地美食推荐，排除纯抽象风景感慨",
                    "existing_group_id": None,
                    "rep_ids": content_ids,
                },
                {
                    "temp_id": "g-single-rep",
                    "name": "独立开发复盘",
                    "kind": "tag",
                    "criterion": "包含个人软件项目开源与产品复盘内容",
                    "existing_group_id": None,
                    "rep_ids": [content_ids[0]],
                },
            ]
        }, {}

    monkeypatch.setattr(OpenAICompatibleSummarizer, "complete_json", suggest_relaxed)
    response = client.post(
        "/api/v1/triage/suggest",
        json={"content_ids": content_ids, "target_kind": "tag"},
    )

    assert response.status_code == 200
    groups = response.json()["groups"]
    assert [group["temp_id"] for group in groups] == ["g-long-criterion", "g-single-rep"]
    assert len(groups[0]["criterion"]) == 51
    assert groups[0]["rep_ids"] == content_ids[:3]
    assert groups[1]["rep_ids"] == [content_ids[0]]
    assert '"brief":' in captured_prompts[0]
    assert "川西自驾路线与鱼子西日照金山机位实测0" in captured_prompts[0]
    assert '"features":' not in captured_prompts[0]


def test_suggest_prompt_is_domain_neutral_isolates_kind_and_preserves_existing_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.knowledge.prompts import TRIAGE_PREVIEW_PROMPT, TRIAGE_SUGGEST_PROMPT
    from app.workflows import triage

    assert "川西" not in TRIAGE_SUGGEST_PROMPT
    assert "{container_granularity_rule}" in TRIAGE_SUGGEST_PROMPT
    assert "{kind_cardinality_rule}" in TRIAGE_PREVIEW_PROMPT

    client = TestClient(create_app("sqlite:///:memory:"))
    store = client.app.state.store
    existing_tag = store.create_tag("原名分组")
    content_id = _create_content(client, "系统设计笔记")
    store.upsert_summary(content_id, "围绕高并发系统的队列与缓存设计进行拆解。")
    _configure_summary_model(client)

    captured_prompts: list[str] = []

    def suggest_existing(_self, prompt, _schema, **_kwargs):
        captured_prompts.append(prompt)
        return {
            "groups": [
                {
                    "temp_id": "g-existing",
                    "name": "模型擅自改写名",
                    "kind": "tag",
                    "criterion": "包含系统架构设计与工程实践拆解内容",
                    "existing_group_id": existing_tag.id,
                    "rep_ids": [content_id],
                },
                {
                    "temp_id": "g-existing-dup",
                    "name": "重复推荐同组",
                    "kind": "tag",
                    "criterion": "包含系统架构设计与工程实践拆解内容",
                    "existing_group_id": existing_tag.id,
                    "rep_ids": [content_id],
                },
            ]
        }, {}

    monkeypatch.setattr(OpenAICompatibleSummarizer, "complete_json", suggest_existing)
    response = client.post(
        "/api/v1/triage/suggest",
        json={"content_ids": [content_id], "target_kind": "tag", "scope_label": "标签：总库"},
    )
    assert response.status_code == 200
    groups = response.json()["groups"]
    assert len(groups) == 1
    assert groups[0]["existing_group_id"] == existing_tag.id
    assert groups[0]["name"] == "原名分组"
    assert "组间低重叠自检" in captured_prompts[0]
    assert "标签：按“内容形态、方法维度或横切属性”" in captured_prompts[0]
    assert "固定的 T01–T32" not in captured_prompts[0]
    assert '"total_count": 0' in captured_prompts[0]
    assert "标签：总库" in captured_prompts[0]

    assert triage._should_downgrade_high("大厂产品求职复盘", "大厂产品求职复盘记") is False
    assert triage._should_downgrade_high("番茄炒蛋家常做法", "番茄炒蛋家常做法") is True
    assert triage._should_downgrade_high("超长标题复读超过百分之八十五文本内容", "超长标题复读超过百分之八十五文本内容啊") is True



def test_domain_triage_suggest_and_preview_include_official_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.knowledge.rag_catalog import TOPIC_BY_ID

    client = TestClient(create_app("sqlite:///:memory:"))
    store = client.app.state.store
    content_id = _create_content(client, "大模型推理优化实测")
    store.upsert_summary(content_id, "对比 KV Cache 量化与吞吐变化。")
    _configure_summary_model(client)
    captured: list[str] = []

    def fake_complete(_self, prompt, _schema, **_kwargs):
        captured.append(prompt)
        if "【待分拣内容列表" in prompt:
            return {
                "groups": [{
                    "temp_id": "d-1",
                    "name": "忽略改写",
                    "kind": "domain",
                    "criterion": "讨论大模型算法原理、推理优化及工程应用的内容",
                    "existing_group_id": "T15",
                    "rep_ids": [content_id],
                }]
            }, {}
        return {"matches": []}, {}

    monkeypatch.setattr(OpenAICompatibleSummarizer, "complete_json", fake_complete)

    suggest_res = client.post(
        "/api/v1/triage/suggest",
        json={
            "content_ids": [content_id],
            "target_kind": "domain",
            "selected_groups": [{"id": "T16", "name": "科技数码", "criterion": ""}],
        },
    )
    assert suggest_res.status_code == 200
    assert suggest_res.json()["groups"][0]["name"] == "人工智能"
    suggest_prompt = captured[0]
    assert TOPIC_BY_ID["T16"].description in suggest_prompt
    assert TOPIC_BY_ID["T15"].description in suggest_prompt
    assert "严格保持原组名，严禁自创新领域或改写组名" in suggest_prompt

    preview_res = client.post(
        "/api/v1/triage/preview",
        json={
            "batch_content_ids": [content_id],
            "target_kind": "domain",
            "groups": [{"id": "existing-T15", "existing_id": "T15", "name": "人工智能"}],
        },
    )
    assert preview_res.status_code == 200
    preview_prompt = captured[1]
    assert TOPIC_BY_ID["T15"].description in preview_prompt
    assert "实质属于 1–3 个核心主题领域" in preview_prompt
