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
    ContentRow,
    ContentSummaryRow,
    ContentTagRow,
    RagCoverageRow,
)
from app.db.store import _SQLITE_ID_CHUNK_SIZE, SQLiteStore
from app.domain.models import ContentItem
from app.knowledge.rag_catalog import TOPIC_BY_ID, TOPICS
from app.knowledge.prompts import TRIAGE_PREVIEW_PROMPT, TRIAGE_SUGGEST_PROMPT


_HIGH_EVIDENCE_SPECULATION = re.compile(
    r"^(可能|似乎|大概|也许|疑似)|可能是|似乎|大概讲|也许涉及"
)
_BOILERPLATE_HEADING = re.compile(
    r"^(内容总结|总结|正文总结|摘要|概述|前言|结语|附录|参考|其他|小结)$"
)
SUGGEST_MAX_GROUPS = 10
SUGGEST_SAMPLE_LIMIT = 300
_SUGGEST_BRIEF_MAX_CHARS = 120
_SUGGEST_CRITERION_MAX_CHARS = 80
_CARD_FALLBACK_SUMMARY_MAX_CHARS = 150
_CARD_SHORT_INTRO_THRESHOLD = 20
_CARD_LONG_SUMMARY_MIN_CHARS = 600
_CARD_MAX_HEADINGS = 4
_CARD_HEADING_MAX_CHARS = 24
_CONTAINER_GRANULARITY_RULES = {
    "domain": (
        "领域（固定词表）：只能从下方“库内其他未选同类型已有分组”（T01–T32）中挑选与样本实质匹配的既有领域，"
        "必须填写其 existing_group_id 并严格保持原组名，严禁自创新领域或改写组名；"
        "优先挑选覆盖样本主体的核心领域（结合各领域的 scope 边界），不要为了凑数拉入仅顺带提及或占比极低的领域。"
    ),
    "tag": (
        "标签：按“内容形态、方法维度或横切属性”划分的细分标记（开放词表，优先复用已有标签，确有缺口时可提议新建）；"
        "所有提议标签应保持相近的横切粒度与维度风格，不与宽泛大类混层，"
        "避免新建与常见主题领域（如“人工智能”“科技数码”“美食”等）同名且无方法或属性切分的笼统大类（除非用户分拣方向明确要求）。"
    ),
}
_PREVIEW_CARDINALITY_RULES = {
    "domain": (
        "领域：只匹配固定领域词表中的领域；每条内容通常实质属于 1–3 个核心主题领域（单条总数不得超过 5 个）。"
        "仅当内容实质讨论或明确属于该领域的 scope 时给 high；只是顺带提及行业词、工具名，"
        "或仅因表现形式（如通用记录即泛打 Vlog）而偏离主题实质时，不得给 high（边界交叉才给 maybe）。"
    ),
    "tag": (
        "标签：每条内容通常匹配 0–3 个适用标签；仅在内容实质体现或围绕该标签对应属性、方法或形态展开时给 high，"
        "只是顺带提及关键词或边缘相关时给 maybe 或不输出。"
    ),
}


def _extract_summary_fallback(summary: str, max_chars: int) -> str:
    """Return the first meaningful body paragraph from summary markdown, skipping bare headings."""

    blocks = [part.strip() for part in re.split(r"\n\s*\n", summary) if part.strip()]
    body_candidate = ""
    heading_candidate = ""
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        non_heading_lines = [line for line in lines if not re.match(r"^#{1,6}\s+", line)]
        if non_heading_lines:
            body_candidate = re.sub(r"\s+", " ", " ".join(non_heading_lines)).strip()
            if body_candidate:
                break
        elif not heading_candidate:
            cleaned = re.sub(r"^#{1,6}\s+", "", lines[0]).strip()
            if cleaned and not _BOILERPLATE_HEADING.fullmatch(cleaned):
                heading_candidate = cleaned
    chosen = body_candidate or heading_candidate
    return re.sub(r"\s+", " ", chosen).strip()[:max_chars]


def _extract_long_summary_headings(summary: str) -> list[str]:
    if len(summary) < _CARD_LONG_SUMMARY_MIN_CHARS:
        return []
    headings: list[str] = []
    seen: set[str] = set()
    for match in re.finditer(r"^#{2,3}\s+(.+?)\s*$", summary, re.MULTILINE):
        heading = re.sub(r"\s+", " ", match.group(1)).strip()
        heading = re.sub(r"^[*_`]+|[*_`]+$", "", heading).strip()
        if not heading or _BOILERPLATE_HEADING.fullmatch(heading):
            continue
        clipped = heading[:_CARD_HEADING_MAX_CHARS]
        if clipped in seen:
            continue
        seen.add(clipped)
        headings.append(clipped)
        if len(headings) >= _CARD_MAX_HEADINGS:
            break
    return headings


def build_triage_suggest_card(
    item: Mapping[str, Any] | ContentItem | dict[str, Any],
) -> dict[str, str] | None:
    """Build a compact id + title + brief card so grouping suggestions see up to 300 items."""

    material_level = _item_value(item, "material_level")
    introduction = re.sub(r"\s+", " ", str(_item_value(item, "introduction", "") or "")).strip()
    summary = str(_item_value(item, "summary_text", "") or "").strip()
    if material_level == "M0" or not (introduction or summary):
        return None

    title = str(_item_value(item, "title", "") or "").strip()[:60]
    brief = introduction
    if (not brief or len(brief) < _CARD_SHORT_INTRO_THRESHOLD) and summary:
        fallback = _extract_summary_fallback(summary, _SUGGEST_BRIEF_MAX_CHARS)
        if fallback and fallback not in brief:
            brief = f"{brief}；{fallback}" if brief else fallback
    brief = re.sub(r"\s+", " ", brief).strip()[:_SUGGEST_BRIEF_MAX_CHARS]
    return {
        "id": str(_item_value(item, "id", "") or ""),
        "title": title,
        "brief": brief,
    }


def build_triage_card(item: Mapping[str, Any] | ContentItem | dict[str, Any]) -> dict[str, str] | None:
    """Build an introduction-first preview card, adding compact section headings for long summaries."""

    material_level = _item_value(item, "material_level")
    introduction = re.sub(r"\s+", " ", str(_item_value(item, "introduction", "") or "")).strip()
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

    brief = introduction
    if (not brief or len(brief) < _CARD_SHORT_INTRO_THRESHOLD) and summary:
        fallback = _extract_summary_fallback(summary, _CARD_FALLBACK_SUMMARY_MAX_CHARS)
        if fallback and fallback not in brief:
            brief = f"{brief}；{fallback}" if brief else fallback
    feature_parts: list[str] = [brief] if brief else []
    headings = _extract_long_summary_headings(summary)
    if headings:
        feature_parts.append("小节：" + " / ".join(headings))

    return {
        "id": str(_item_value(item, "id", "") or ""),
        "title": title,
        "platform": platform,
        "duration_label": duration_label,
        "features": "\n".join(feature_parts).strip(),
    }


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
        card for record in _sample_evenly(eligible_records, SUGGEST_SAMPLE_LIMIT)
        if (card := build_triage_suggest_card(record)) is not None
    ]
    if not sampled_cards:
        return {"groups": [], "insufficient_ids": insufficient_ids}
    if target_kind == "tag":
        library_groups = store.list_tags()
        label = "标签"
    elif target_kind == "domain":
        library_groups = TOPICS
        label = "领域"
    else:
        raise ValueError("unsupported_triage_target_kind")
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
        {
            "id": group.id,
            "name": group.name,
            **({"scope": group.description} if getattr(group, "description", "") else {}),
            "total_count": int(getattr(group, "content_count", 0) or 0),
        }
        for group in library_groups
        if group.id not in selected_ids
    ]
    prompt = _replace_prompt(TRIAGE_SUGGEST_PROMPT, {
        "target_kind_label": label,
        "container_granularity_rule": _CONTAINER_GRANULARITY_RULES[target_kind],
        "scope_label_or_default": scope_label or "全部内容",
        "user_goal_or_none": goal or "无",
        "selected_groups_json": json.dumps(selected_groups_for_prompt, ensure_ascii=False),
        "unselected_existing_groups_json": json.dumps(unselected, ensure_ascii=False),
        "sampled_cards_json": json.dumps(sampled_cards, ensure_ascii=False),
    })
    response = _complete_json(summarizer_factory, prompt, _suggest_schema(target_kind))
    valid_ids = {card["id"] for card in sampled_cards}
    existing_group_by_id = {group.id: group for group in library_groups if group.id not in selected_ids}
    seen_temp_ids: set[str] = set()
    seen_existing_ids: set[str] = set()
    groups: list[dict[str, Any]] = []
    for item in response.get("groups", []) if isinstance(response.get("groups"), list) else []:
        if not isinstance(item, dict) or len(groups) >= SUGGEST_MAX_GROUPS:
            continue
        name = str(item.get("name") or "").strip()
        criterion = str(item.get("criterion") or "").strip()[:_SUGGEST_CRITERION_MAX_CHARS]
        temp_id = str(item.get("temp_id") or "").strip()
        rep_ids = list(dict.fromkeys(
            str(value) for value in item.get("rep_ids", []) if str(value) in valid_ids
        ))[:3] if isinstance(item.get("rep_ids"), list) else []
        existing_id = item.get("existing_group_id")
        existing_id_str = str(existing_id) if existing_id is not None else None
        if target_kind == "domain" and existing_id_str is None:
            continue
        if existing_id_str is not None:
            existing_group = existing_group_by_id.get(existing_id_str)
            if existing_group is None or existing_id_str in seen_existing_ids:
                continue
            name = existing_group.name
        if (
            item.get("kind") != target_kind
            or not temp_id
            or temp_id in seen_temp_ids
            or (existing_id_str is None and not 2 <= len(name) <= 12)
            or (existing_id_str is not None and not name)
            or len(criterion) < 8
            or not rep_ids
        ):
            continue
        seen_temp_ids.add(temp_id)
        if existing_id_str is not None:
            seen_existing_ids.add(existing_id_str)
        groups.append({
            "temp_id": temp_id,
            "name": name,
            "kind": target_kind,
            "criterion": criterion,
            "existing_group_id": existing_id_str,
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
            "already_in_ids": [],
            "needs_refine_ids": [],
        }
    if not groups:
        return {
            "insufficient_ids": insufficient_ids,
            "matches": [],
            "unmatched_ids": [card["id"] for card in cards],
            "already_in_ids": [],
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
        "target_kind_label": "领域" if target_kind == "domain" else "标签",
        "kind_cardinality_rule": _PREVIEW_CARDINALITY_RULES[target_kind],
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
    already_in_content_ids = set(already_in_by_content)
    already_in_ids = [card["id"] for card in cards if card["id"] in already_in_content_ids]
    unmatched_ids = [
        card["id"] for card in cards
        if card["id"] not in matched_content_ids
        and card["id"] not in already_in_content_ids
    ]
    needs_refine_ids = [
        card["id"] for card in cards
        if card["id"] not in high_content_ids
        and len((summaries.get(card["id"]) or "").strip()) > 900
    ]
    return {
        "insufficient_ids": insufficient_ids,
        "matches": matches,
        "unmatched_ids": unmatched_ids,
        "already_in_ids": already_in_ids,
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
        "target_kind_label": "领域" if target_kind == "domain" else "标签",
        "kind_cardinality_rule": _PREVIEW_CARDINALITY_RULES[target_kind],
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
        if target_kind == "domain":
            entries = store.list_history(archived_only=True, include_deleted=False)
            for client_id, existing_id in existing_by_client.items():
                all_rows = [
                    entry.content for entry in entries
                    if existing_id in entry.content.domain_ids
                ]
                available = [row for row in all_rows if row.id not in excluded]
                samples = _sample_evenly(available, 5)
                for row in all_rows:
                    if row.id in excluded:
                        already_in_pairs.add((client_id, row.id))
                        already_in_by_content.setdefault(row.id, []).append(client_id)
                topic = TOPIC_BY_ID.get(existing_id)
                rows.append({
                    "id": client_id,
                    "name": next((str(group["name"]) for group in groups if str(group["id"]) == client_id), ""),
                    **({"scope": topic.description} if topic else {}),
                    "criterion": next((str(group.get("criterion") or "") for group in groups if str(group["id"]) == client_id), ""),
                    "sample_items": [
                        {"title": item.title, "introduction": item.introduction or ""}
                        for item in samples
                    ],
                    "total_count": len(all_rows),
                })
        else:
            with store.session_factory() as session:
                for client_id, existing_id in existing_by_client.items():
                    query = (
                        select(ContentRow.id, ContentRow.title, ContentRow.introduction, ContentRow.created_at)
                        .join(ContentTagRow, ContentTagRow.content_id == ContentRow.id)
                        .where(
                            ContentTagRow.tag_id == existing_id,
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
    return bool(normalized_evidence and normalized_title and (
        normalized_evidence == normalized_title
        or (
            len(normalized_title) >= 10
            and normalized_evidence in normalized_title
            and len(normalized_evidence) >= len(normalized_title) * 0.85
        )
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
            max_output_tokens=4000,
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
            max_output_tokens=4000,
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
                "type": "array", "maxItems": SUGGEST_MAX_GROUPS,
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
