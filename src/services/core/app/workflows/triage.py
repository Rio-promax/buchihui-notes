"""AI-assisted grouping suggestions and content matching."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy import select

from app.adapters.summary.openai_compatible import (
    OpenAICompatibleSummarizer,
    SummaryProviderError,
)
from app.db.models import (
    ContentFavoriteFolderRow,
    ContentRow,
    ContentSummaryRow,
    ContentTagRow,
    RagCoverageRow,
)
from app.db.store import _SQLITE_ID_CHUNK_SIZE, SQLiteStore
from app.domain.models import ContentItem
from app.knowledge.prompts import TRIAGE_PREVIEW_PROMPT, TRIAGE_SUGGEST_PROMPT


_HIGH_EVIDENCE_SPECULATION = re.compile(
    r"^(可能|似乎|大概|也许|疑似)|可能是|似乎|大概讲|也许涉及"
)


def build_triage_card(item: Mapping[str, Any] | ContentItem | dict[str, Any]) -> dict[str, str] | None:
    """Build a compact, deterministic card shared by suggestions and preview."""

    material_level = _item_value(item, "material_level")
    introduction = str(_item_value(item, "introduction", "") or "").strip()
    summary = str(_item_value(item, "summary_text", "") or "").strip()
    if material_level == "M0" or not (introduction or summary):
        return None

    title = str(_item_value(item, "title", "") or "").strip()
    platform = _item_value(item, "platform")
    if platform is None:
        source = _item_value(item, "source")
        platform = getattr(source, "platform", "")
    platform = str(getattr(platform, "value", platform) or "")
    kind = _item_value(item, "kind", "")
    kind = str(getattr(kind, "value", kind) or "")
    duration_seconds = _item_value(item, "duration_seconds")
    if kind in {"article", "image", "pdf"}:
        duration_label = "图文"
    elif duration_seconds is None:
        duration_label = ""
    elif float(duration_seconds) < 300:
        duration_label = "<5分钟"
    elif float(duration_seconds) <= 1200:
        duration_label = "5-20分钟"
    else:
        duration_label = ">20分钟"

    card = {
        "id": str(_item_value(item, "id", "") or ""),
        "title": title,
        "platform": platform,
        "duration_label": duration_label,
        "features": "",
    }
    if len(json.dumps(card, ensure_ascii=False)) > 350:
        while card["title"] and len(json.dumps(card, ensure_ascii=False)) > 350:
            card["title"] = card["title"][:-1]
    feature_parts: list[str] = []

    def append_text(value: str, *, reserve_chars: int = 0) -> bool:
        value = value.strip()
        if not value:
            return True
        separator_json_len = 2 if feature_parts else 0
        available = 350 - len(json.dumps(card, ensure_ascii=False)) - separator_json_len - reserve_chars
        if available <= 0:
            return False
        text = value[:available]
        feature_parts.append(text)
        card["features"] = "\n".join(feature_parts)
        while len(json.dumps(card, ensure_ascii=False)) > 350:
            if feature_parts[-1]:
                feature_parts[-1] = feature_parts[-1][:-1]
            else:
                feature_parts.pop()
                card["features"] = "\n".join(feature_parts)
                return False
            card["features"] = "\n".join(feature_parts)
        if not feature_parts[-1]:
            feature_parts.pop()
            card["features"] = "\n".join(feature_parts)
            return False
        return len(feature_parts[-1]) == len(value)

    if introduction:
        append_text(introduction)

    headings = [
        match.group(1).strip()
        for match in re.finditer(r"^#{2,3}\s+(.+?)\s*$", summary, re.MULTILINE)
        if match.group(1).strip()
    ][:5]
    for heading in headings:
        if not append_text(heading):
            break

    paragraphs = [
        re.sub(r"^#{1,6}\s+", "", part.strip(), flags=re.MULTILINE).strip()
        for part in re.split(r"\n\s*\n", summary)
        if part.strip()
    ]
    paragraphs = [part for part in paragraphs if part]
    if len(json.dumps(card, ensure_ascii=False)) < 310 and paragraphs:
        first = paragraphs[0]
        last = paragraphs[-1]
        if first == last:
            append_text(first)
        else:
            append_text(first, reserve_chars=40)
            append_text(last)

    card["features"] = "\n".join(feature_parts)
    return card


def suggest_groups(
    store: SQLiteStore,
    *,
    content_ids: list[str],
    target_kind: str,
    scope_label: str | None,
    goal: str | None,
    selected_groups: list[dict[str, Any]],
    summarizer_factory: Callable[[], OpenAICompatibleSummarizer],
) -> dict[str, Any]:
    eligible_records, insufficient_ids, _summaries = _load_card_records(store, content_ids)
    if not eligible_records:
        return {"groups": [], "insufficient_ids": insufficient_ids}

    sampled_cards = [
        card for record in _sample_evenly(eligible_records, 40)
        if (card := build_triage_card(record)) is not None
    ]
    if not sampled_cards:
        return {"groups": [], "insufficient_ids": insufficient_ids}
    if target_kind == "tag":
        library_groups = store.list_tags()
        label = "标签"
    else:
        library_groups = store.list_favorite_folders()
        label = "收藏夹"
    selected_ids = {str(group.get("id")) for group in selected_groups if group.get("id")}
    selected_existing_groups = [
        {
            "id": str(group["id"]),
            "existing_id": str(group["id"]),
            "name": str(group.get("name") or ""),
            "criterion": str(group.get("criterion") or ""),
        }
        for group in selected_groups
        if group.get("id")
    ]
    selected_group_context, _already_in_pairs, _already_in_by_content = _target_group_context(
        store, target_kind, selected_existing_groups, content_ids,
    )
    selected_group_context_by_id = {
        group["id"]: group for group in selected_group_context
    }
    selected_groups_for_prompt = [
        {
            **group,
            **selected_group_context_by_id.get(str(group.get("id") or ""), {}),
        }
        for group in selected_groups
    ]
    unselected = [
        {"id": group.id, "name": group.name}
        for group in library_groups
        if group.id not in selected_ids
    ]
    prompt = _replace_prompt(TRIAGE_SUGGEST_PROMPT, {
        "target_kind_label": label,
        "scope_label_or_default": scope_label or "全部内容",
        "user_goal_or_none": goal or "无",
        "selected_groups_json": json.dumps(selected_groups_for_prompt, ensure_ascii=False),
        "unselected_existing_groups_json": json.dumps(unselected, ensure_ascii=False),
        "sampled_cards_json": json.dumps(sampled_cards, ensure_ascii=False),
    })
    response = _complete_json(summarizer_factory, prompt, _suggest_schema(target_kind))
    valid_ids = {card["id"] for card in sampled_cards}
    valid_existing_ids = {group.id for group in library_groups if group.id not in selected_ids}
    seen_temp_ids: set[str] = set()
    groups: list[dict[str, Any]] = []
    for item in response.get("groups", []) if isinstance(response.get("groups"), list) else []:
        if not isinstance(item, dict) or len(groups) >= 6:
            continue
        name = str(item.get("name") or "").strip()
        criterion = str(item.get("criterion") or "").strip()
        temp_id = str(item.get("temp_id") or "").strip()
        rep_ids = list(dict.fromkeys(
            str(value) for value in item.get("rep_ids", []) if str(value) in valid_ids
        )) if isinstance(item.get("rep_ids"), list) else []
        existing_id = item.get("existing_group_id")
        if (
            item.get("kind") != target_kind
            or not temp_id
            or temp_id in seen_temp_ids
            or not 2 <= len(name) <= 8
            or not 15 <= len(criterion) <= 35
            or not 2 <= len(rep_ids) <= 3
            or (existing_id is not None and str(existing_id) not in valid_existing_ids)
        ):
            continue
        seen_temp_ids.add(temp_id)
        groups.append({
            "temp_id": temp_id,
            "name": name,
            "kind": target_kind,
            "criterion": criterion,
            "existing_group_id": str(existing_id) if existing_id is not None else None,
            "rep_ids": rep_ids,
        })
    return {"groups": groups, "insufficient_ids": insufficient_ids}


def preview_matches(
    store: SQLiteStore,
    *,
    batch_content_ids: list[str],
    target_kind: str,
    groups: list[dict[str, Any]],
    summarizer_factory: Callable[[], OpenAICompatibleSummarizer],
) -> dict[str, Any]:
    cards, insufficient_ids, summaries = _load_cards(store, batch_content_ids)
    if not cards:
        return {
            "insufficient_ids": insufficient_ids,
            "matches": [],
            "unmatched_ids": [],
            "needs_refine_ids": [],
        }
    if not groups:
        return {
            "insufficient_ids": insufficient_ids,
            "matches": [],
            "unmatched_ids": [card["id"] for card in cards],
            "needs_refine_ids": _needs_refine(cards, summaries, []),
        }

    target_groups, already_in_pairs, already_in_by_content = _target_group_context(
        store, target_kind, groups, batch_content_ids,
    )
    prompt_cards = [
        {**card, "already_in": already_in_by_content.get(card["id"], [])}
        for card in cards
    ]
    prompt = _replace_prompt(TRIAGE_PREVIEW_PROMPT, {
        "target_kind_label": "收藏夹" if target_kind == "folder" else "标签",
        "kind_cardinality_rule：收藏夹通常 0–2 个；标签通常 0–3 个": (
            "收藏夹通常 0–2 个；标签通常 0–3 个"
        ),
        "target_groups_json": json.dumps(target_groups, ensure_ascii=False),
        "batch_items_json": json.dumps(prompt_cards, ensure_ascii=False),
    })
    response = _complete_json(summarizer_factory, prompt, _preview_schema())
    valid_content_ids = {card["id"] for card in cards}
    valid_group_ids = {str(group["id"]) for group in groups}
    matches: list[dict[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for item in response.get("matches", []) if isinstance(response.get("matches"), list) else []:
        if not isinstance(item, dict):
            continue
        group_id = str(item.get("group_id") or "")
        content_id = str(item.get("content_id") or "")
        pair = (group_id, content_id)
        tier = str(item.get("tier") or "")
        if (
            group_id not in valid_group_ids
            or content_id not in valid_content_ids
            or pair in seen_pairs
            or pair in already_in_pairs
            or tier not in {"high", "maybe"}
        ):
            continue
        seen_pairs.add(pair)
        evidence = str(item.get("evidence") or "").strip()[:25]
        title = next(card["title"] for card in cards if card["id"] == content_id)
        if tier == "high" and _should_downgrade_high(evidence, title):
            tier = "maybe"
        matches.append({
            "group_id": group_id,
            "content_id": content_id,
            "tier": tier,
            "evidence": evidence,
        })

    matched_content_ids = {item["content_id"] for item in matches}
    high_content_ids = {item["content_id"] for item in matches if item["tier"] == "high"}
    unmatched_ids = [card["id"] for card in cards if card["id"] not in matched_content_ids]
    needs_refine_ids = [
        card["id"] for card in cards
        if card["id"] not in high_content_ids
        and len((summaries.get(card["id"]) or "").strip()) > 900
    ]
    return {
        "insufficient_ids": insufficient_ids,
        "matches": matches,
        "unmatched_ids": unmatched_ids,
        "needs_refine_ids": needs_refine_ids,
    }


def refine_maybe(
    store: SQLiteStore,
    *,
    batch_content_ids: list[str],
    target_kind: str,
    groups: list[dict[str, Any]],
    prior_maybe: list[dict[str, str]],
    summarizer_factory: Callable[[], OpenAICompatibleSummarizer],
) -> dict[str, list[dict[str, str]]]:
    cards, _insufficient_ids, summaries = _load_cards(store, batch_content_ids)
    card_by_id = {card["id"]: card for card in cards}
    valid_content_ids: set[str] = set()
    items = []
    for content_id in batch_content_ids:
        card = card_by_id.get(content_id)
        summary_text = (summaries.get(content_id) or "").strip()
        if card is None or not summary_text:
            continue
        valid_content_ids.add(content_id)
        items.append({
            "card": card,
            "summary_text": summary_text[:3000],
        })
    allowed_pairs = {
        (str(item.get("group_id") or ""), str(item.get("content_id") or ""))
        for item in prior_maybe
        if str(item.get("content_id") or "") in card_by_id
        and str(item.get("content_id") or "") in valid_content_ids
    }
    target_groups, _already_in_pairs, _already_in_by_content = _target_group_context(
        store, target_kind, groups, batch_content_ids,
    )
    if not items or not allowed_pairs:
        return {"updates": []}

    prompt = _replace_prompt(TRIAGE_PREVIEW_PROMPT, {
        "target_kind_label": "收藏夹" if target_kind == "folder" else "标签",
        "kind_cardinality_rule：收藏夹通常 0–2 个；标签通常 0–3 个": (
            "收藏夹通常 0–2 个；标签通常 0–3 个"
        ),
        "target_groups_json": json.dumps(target_groups, ensure_ascii=False),
        "batch_items_json": json.dumps(items, ensure_ascii=False),
    }) + "\n\n【全文复核】只复核 prior_maybe 中的候选关系；每篇全文最多 3000 字。无充分证据返回 tier=none。\n" + json.dumps(
        [dict(group_id=group_id, content_id=content_id) for group_id, content_id in sorted(allowed_pairs)],
        ensure_ascii=False,
    )
    response = _complete_json(summarizer_factory, prompt, _refine_schema())
    valid_group_ids = {str(group["id"]) for group in groups}
    updates: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in response.get("updates", []) if isinstance(response.get("updates"), list) else []:
        if not isinstance(item, dict):
            continue
        group_id = str(item.get("group_id") or "")
        content_id = str(item.get("content_id") or "")
        pair = (group_id, content_id)
        tier = str(item.get("tier") or "")
        if pair not in allowed_pairs or pair in seen or group_id not in valid_group_ids:
            continue
        if tier not in {"high", "maybe", "none"}:
            continue
        seen.add(pair)
        evidence = str(item.get("evidence") or "").strip()[:25]
        if tier == "high" and _should_downgrade_high(evidence, card_by_id[content_id]["title"]):
            tier = "maybe"
        updates.append({
            "group_id": group_id,
            "content_id": content_id,
            "tier": tier,
            "evidence": evidence,
        })
    return {"updates": updates}


def _load_card_records(
    store: SQLiteStore,
    content_ids: list[str],
) -> tuple[list[dict[str, Any]], list[str], dict[str, str | None]]:
    unique_ids = list(dict.fromkeys(content_ids))
    if not unique_ids:
        return [], [], {}

    rows_by_id: dict[str, dict[str, Any]] = {}
    with store.session_factory() as session:
        for start in range(0, len(unique_ids), _SQLITE_ID_CHUNK_SIZE):
            chunk_ids = unique_ids[start:start + _SQLITE_ID_CHUNK_SIZE]
            query = (
                select(
                    ContentRow.id,
                    ContentRow.title,
                    ContentRow.platform,
                    ContentRow.kind,
                    ContentRow.duration_seconds,
                    ContentRow.introduction,
                    ContentSummaryRow.summary_text,
                    RagCoverageRow.material_level,
                )
                .outerjoin(ContentSummaryRow, ContentSummaryRow.content_id == ContentRow.id)
                .outerjoin(RagCoverageRow, RagCoverageRow.content_id == ContentRow.id)
                .where(ContentRow.id.in_(chunk_ids))
            )
            for row in session.execute(query):
                rows_by_id[row.id] = {
                    "id": row.id,
                    "title": row.title,
                    "platform": row.platform,
                    "kind": row.kind,
                    "duration_seconds": row.duration_seconds,
                    "introduction": row.introduction,
                    "summary_text": row.summary_text,
                    "material_level": row.material_level,
                }

    eligible_records: list[dict[str, Any]] = []
    insufficient_ids: list[str] = []
    summaries: dict[str, str | None] = {}
    for content_id in unique_ids:
        record = rows_by_id.get(content_id)
        if record is None:
            insufficient_ids.append(content_id)
            continue
        summary = record["summary_text"]
        summaries[content_id] = summary
        introduction = str(record["introduction"] or "").strip()
        summary_clean = str(summary or "").strip()
        if record["material_level"] == "M0" or not (introduction or summary_clean):
            insufficient_ids.append(content_id)
        else:
            eligible_records.append(record)
    return eligible_records, insufficient_ids, summaries


def _load_cards(
    store: SQLiteStore,
    content_ids: list[str],
) -> tuple[list[dict[str, str]], list[str], dict[str, str | None]]:
    eligible_records, insufficient_ids, summaries = _load_card_records(store, content_ids)
    cards: list[dict[str, str]] = []
    for record in eligible_records:
        card = build_triage_card(record)
        if card is None:
            insufficient_ids.append(record["id"])
        else:
            cards.append(card)
    return cards, insufficient_ids, summaries


def _target_group_context(
    store: SQLiteStore,
    target_kind: str,
    groups: list[dict[str, Any]],
    excluded_content_ids: list[str],
) -> tuple[list[dict[str, Any]], set[tuple[str, str]], dict[str, list[str]]]:
    rows: list[dict[str, Any]] = []
    existing_groups = [group for group in groups if group.get("existing_id")]
    existing_by_client = {str(group["id"]): str(group["existing_id"]) for group in existing_groups}
    excluded = set(excluded_content_ids)
    already_in_pairs: set[tuple[str, str]] = set()
    already_in_by_content: dict[str, list[str]] = {}
    if existing_by_client:
        with store.session_factory() as session:
            for client_id, existing_id in existing_by_client.items():
                if target_kind == "tag":
                    membership = ContentTagRow
                    group_column = ContentTagRow.tag_id
                else:
                    membership = ContentFavoriteFolderRow
                    group_column = ContentFavoriteFolderRow.folder_id
                query = (
                    select(ContentRow.id, ContentRow.title, ContentRow.introduction, ContentRow.created_at)
                    .join(membership, membership.content_id == ContentRow.id)
                    .where(
                        group_column == existing_id,
                        ContentRow.deleted_at.is_(None),
                    )
                    .order_by(ContentRow.created_at.asc(), ContentRow.id.asc())
                )
                all_rows = session.execute(query).all()
                available = [row for row in all_rows if row.id not in excluded]
                samples = _sample_evenly(available, 5)
                for row in all_rows:
                    if row.id in excluded:
                        already_in_pairs.add((client_id, row.id))
                        already_in_by_content.setdefault(row.id, []).append(client_id)
                rows.append({
                    "id": client_id,
                    "name": next((str(group["name"]) for group in groups if str(group["id"]) == client_id), ""),
                    "criterion": next((str(group.get("criterion") or "") for group in groups if str(group["id"]) == client_id), ""),
                    "sample_items": [
                        {"title": item.title, "introduction": item.introduction or ""}
                        for item in samples
                    ],
                    "total_count": len(all_rows),
                })
    existing_client_ids = set(existing_by_client)
    for group in groups:
        client_id = str(group["id"])
        if client_id in existing_client_ids:
            continue
        rows.append({
            "id": client_id,
            "name": str(group.get("name") or ""),
            "criterion": str(group.get("criterion") or ""),
            "sample_items": [],
            "total_count": 0,
        })
    return rows, already_in_pairs, already_in_by_content


def _sample_evenly(items: list[Any], limit: int) -> list[Any]:
    if len(items) <= limit:
        return list(items)
    if limit <= 1:
        return [items[len(items) // 2]]
    indexes = [round(index * (len(items) - 1) / (limit - 1)) for index in range(limit)]
    return [items[index] for index in indexes]


def _needs_refine(
    cards: list[dict[str, str]], summaries: dict[str, str | None], high_content_ids: list[str]
) -> list[str]:
    high_ids = set(high_content_ids)
    return [
        card["id"] for card in cards
        if card["id"] not in high_ids and len((summaries.get(card["id"]) or "").strip()) > 900
    ]


def _should_downgrade_high(evidence: str, title: str) -> bool:
    if len(evidence.strip()) < 4 or _HIGH_EVIDENCE_SPECULATION.search(evidence.strip()):
        return True

    def without_punctuation(value: str) -> str:
        return "".join(
            character for character in value
            if not unicodedata.category(character).startswith("P") and not character.isspace()
        )

    normalized_evidence = without_punctuation(evidence)
    normalized_title = without_punctuation(title)
    return bool(normalized_evidence and (
        normalized_evidence == normalized_title
        or normalized_evidence in normalized_title
    ))


def _complete_json(
    summarizer_factory: Callable[[], OpenAICompatibleSummarizer],
    prompt: str,
    schema: dict[str, Any],
) -> dict[str, Any]:
    summarizer = summarizer_factory()
    try:
        response, _metadata = summarizer.complete_json(
            prompt, schema, timeout=summarizer.settings.timeout_seconds,
            max_output_tokens=3000,
        )
    except SummaryProviderError as error:
        if "HTTP 400" not in str(error).upper() or summarizer.json_object_mode:
            raise
        fallback = OpenAICompatibleSummarizer(
            summarizer.settings, json_object_mode=True,
            disable_qwen_thinking=summarizer.disable_qwen_thinking,
        )
        response, _metadata = fallback.complete_json(
            prompt, schema, timeout=fallback.settings.timeout_seconds,
            max_output_tokens=3000,
        )
    return response


def _replace_prompt(template: str, values: dict[str, str]) -> str:
    for key, value in values.items():
        template = template.replace("{" + key + "}", value)
    return template


def _item_value(item: Mapping[str, Any] | ContentItem, key: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(key, default)
    if key == "platform":
        return getattr(getattr(item, "source", None), "platform", default)
    return getattr(item, key, default)


def _suggest_schema(target_kind: str) -> dict[str, Any]:
    return {
        "type": "object", "additionalProperties": False,
        "properties": {
            "groups": {
                "type": "array", "maxItems": 6,
                "items": {
                    "type": "object", "additionalProperties": False,
                    "properties": {
                        "temp_id": {"type": "string"},
                        "name": {"type": "string"},
                        "kind": {"type": "string", "enum": [target_kind]},
                        "criterion": {"type": "string"},
                        "existing_group_id": {"type": ["string", "null"]},
                        "rep_ids": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["temp_id", "name", "kind", "criterion", "existing_group_id", "rep_ids"],
                },
            },
        },
        "required": ["groups"],
    }


def _preview_schema() -> dict[str, Any]:
    return {
        "type": "object", "additionalProperties": False,
        "properties": {
            "matches": {
                "type": "array",
                "items": {
                    "type": "object", "additionalProperties": False,
                    "properties": {
                        "group_id": {"type": "string"},
                        "content_id": {"type": "string"},
                        "tier": {"type": "string", "enum": ["high", "maybe"]},
                        "evidence": {"type": "string"},
                    },
                    "required": ["group_id", "content_id", "tier", "evidence"],
                },
            },
        },
        "required": ["matches"],
    }


def _refine_schema() -> dict[str, Any]:
    return {
        "type": "object", "additionalProperties": False,
        "properties": {
            "updates": {
                "type": "array",
                "items": {
                    "type": "object", "additionalProperties": False,
                    "properties": {
                        "group_id": {"type": "string"},
                        "content_id": {"type": "string"},
                        "tier": {"type": "string", "enum": ["high", "maybe", "none"]},
                        "evidence": {"type": "string"},
                    },
                    "required": ["group_id", "content_id", "tier", "evidence"],
                },
            },
        },
        "required": ["updates"],
    }
