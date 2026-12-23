import json
import logging
import re
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import select

from .database import SessionLocal
from .model_config import create_llm_client, get_llm_model_name, get_llm_provider
from .models import UserMemory


logger = logging.getLogger("cooper_ai")

_PINNED_CATEGORIES = frozenset({"dietary", "constraint", "location"})
_ESSENTIAL_TERMS = re.compile(
    r"\b(allerg|vegetarian|vegan|jain|halal|kosher|gluten|lactose|peanut|medical|diabetes|budget|rupee|currency|never auto|always ask)\b|₹",
    re.I,
)
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "user", "prefers",
        "prefer", "located", "lives", "live", "always", "never", "must", "need", "want",
        "using", "have", "has", "their", "preferred", "is", "in", "on", "at", "to",
        "of", "by", "or", "be", "are", "was", "my", "an", "as", "it",
    }
)
_DOMAIN_CATEGORY_HINTS: tuple[tuple[set[str], set[str]], ...] = (
    ({"food", "dinner", "lunch", "breakfast", "eat", "swiggy", "order", "restaurant", "meal", "snack", "veg", "diet"}, {"dietary", "constraint", "location"}),
    ({"flight", "train", "cab", "uber", "hotel", "travel", "commute", "home", "address", "mumbai", "bengaluru", "bangalore", "weather"}, {"location", "preference"}),
    ({"work", "code", "repo", "github", "gmail", "email", "calendar", "meeting", "client", "project", "stack", "api", "saas", "deadline"}, {"work", "preference", "constraint"}),
)


def _meaningful_tokens(text: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9₹]{2,}", (text or "").lower())
        if tok not in _STOPWORDS
    }


def _is_pinned_memory(memory: UserMemory) -> bool:
    category = (memory.category or "").strip().lower()
    return category in _PINNED_CATEGORIES or bool(_ESSENTIAL_TERMS.search(memory.fact or ""))


def _relevance_score(memory: UserMemory, query: str | None) -> tuple[float, int, float]:
    updated = memory.updated_at or datetime.min.replace(tzinfo=UTC)
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=UTC)
    recency = updated.timestamp()
    importance = int(memory.importance or 3)
    if not query:
        return (0.0, importance, recency)

    q_tokens = _meaningful_tokens(query)
    if not q_tokens:
        return (0.0, importance, recency)

    m_tokens = _meaningful_tokens(f"{memory.category} {memory.fact}")
    overlap = len(q_tokens & m_tokens)
    cat = (memory.category or "").strip().lower()
    cat_boost = 0.0
    for triggers, cats in _DOMAIN_CATEGORY_HINTS:
        if (q_tokens & triggers) and cat in cats:
            cat_boost += 2.0
    score = (overlap * 3.0) + cat_boost + (importance * 0.4)
    return (score, importance, recency)


MEMORY_EXTRACTOR_PROMPT = """
You are the long-term memory extractor for personal assistant Cooper.
Examine the recent conversation and extract only durable facts, preferences,
or instructions explicitly stated by the USER.

Rules:
1. Ignore greetings, questions, casual chat, one-off actions, and facts only
   stated by the assistant.
2. Check EXISTING ACTIVE MEMORIES before adding: do NOT re-extract facts that are
   already captured, even in slightly different phrasing.
3. Categories:
   - dietary: vegetarian/vegan/allergies/food dislikes/dietary rules
   - constraint: hard rules, budgets, currency, medical notes, approval rules
   - location: home/office city, address, timezone context
   - preference: recurring tone, contact email, likes, sports, habits
   - work: job, tech stack, projects, clients
   - personal: family, pets, milestones
4. If the user changes an existing fact, use action "update" and put the replaced
   memory's "#id" or exact distinctive phrase in "supersedes".
5. Never infer sensitive facts or preferences that the user did not state.
6. If no durable fact was mentioned, return has_memories=false and memories=[].

Return only valid JSON matching this shape:
{"has_memories": false, "memories": []}
""".strip()


MEMORY_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "user_memory_extraction",
        "strict": True,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "has_memories": {"type": "boolean"},
                "memories": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "category": {
                                "type": "string",
                                "enum": [
                                    "dietary",
                                    "constraint",
                                    "location",
                                    "preference",
                                    "work",
                                    "personal",
                                ],
                            },
                            "fact": {"type": "string"},
                            "action": {"type": "string", "enum": ["add", "update"]},
                            "supersedes": {
                                "anyOf": [{"type": "string"}, {"type": "null"}]
                            },
                            "importance": {
                                "type": "integer",
                            },
                        },
                        "required": [
                            "category",
                            "fact",
                            "action",
                            "supersedes",
                            "importance",
                        ],
                    },
                },
            },
            "required": ["has_memories", "memories"],
        },
    },
}


def get_user_memory_context(
    database,
    user_id: str,
    limit: int = 25,
    query: str | None = None,
) -> str:
    pinned_candidates = database.scalars(
        select(UserMemory)
        .where(
            UserMemory.user_id == user_id,
            UserMemory.is_active.is_(True),
            UserMemory.category.in_(_PINNED_CATEGORIES),
        )
        .order_by(UserMemory.importance.desc(), UserMemory.updated_at.desc())
        .limit(50)
    ).all()
    general_candidates = database.scalars(
        select(UserMemory)
        .where(UserMemory.user_id == user_id, UserMemory.is_active.is_(True))
        .order_by(UserMemory.importance.desc(), UserMemory.updated_at.desc())
        .limit(200)
    ).all()

    by_id: dict[int, UserMemory] = {m.id: m for m in general_candidates}
    for m in pinned_candidates:
        by_id.setdefault(m.id, m)
    if not by_id:
        return ""

    pinned = [m for m in by_id.values() if _is_pinned_memory(m)]
    pinned.sort(key=lambda m: _relevance_score(m, query), reverse=True)
    kept_pinned = pinned[: min(15, max(limit, 0))]
    pinned_ids = {m.id for m in kept_pinned}

    remaining_budget = max(0, limit - len(kept_pinned))
    rest = [m for m in by_id.values() if m.id not in pinned_ids]
    rest.sort(key=lambda m: _relevance_score(m, query), reverse=True)
    kept_rest = rest[:remaining_budget]

    lines: list[str] = []
    if kept_pinned:
        lines.append("# Core Constraints & Preferences (Always Active):")
        lines.extend(f"- [{m.category.upper()}] {m.fact}" for m in kept_pinned)
    if kept_rest:
        lines.append("# Relevant User Context:")
        lines.extend(f"- [{m.category.upper()}] {m.fact}" for m in kept_rest)
    return "\n".join(lines)


def _parse_extractor_response(content: str) -> dict:
    cleaned = content.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    data = json.loads(cleaned)
    return data if isinstance(data, dict) else {}


def _memory_items(data: dict) -> Iterable[dict]:
    memories = data.get("memories")
    if not data.get("has_memories") or not isinstance(memories, list):
        return []
    return (item for item in memories if isinstance(item, dict))


def _memory_response_format() -> dict:
    if get_llm_provider() in {"deepseek", "groq"}:
        return {"type": "json_object"}
    return MEMORY_RESPONSE_FORMAT


def _deactivate_superseded(active_rows: list[UserMemory], category: str, supersedes: str) -> None:
    target = supersedes.strip()
    if not target:
        return

    id_cand = target.lstrip("#").strip()
    if id_cand.isdigit():
        for row in active_rows:
            if str(row.id) == id_cand and row.is_active:
                row.is_active = False
                return

    cat_rows = [r for r in active_rows if r.is_active and (r.category or "").lower() == category.lower()]
    pool = cat_rows if cat_rows else ([r for r in active_rows if r.is_active] if len(target) >= 4 else [])

    lower_target = target.lower()
    if len(lower_target) >= 3:
        matched = [r for r in pool if lower_target in (r.fact or "").lower()]
        if not matched and cat_rows and len(target) >= 4:
            matched = [r for r in active_rows if r.is_active and lower_target in (r.fact or "").lower()]
        if matched:
            for row in matched:
                row.is_active = False
            return

    target_toks = _meaningful_tokens(target)
    if target_toks and cat_rows:
        scored = [(len(target_toks & _meaningful_tokens(r.fact)), r) for r in cat_rows]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        best_overlap, best_row = scored[0]
        if best_overlap >= max(2, int(len(target_toks) * 0.6)):
            best_row.is_active = False


def _find_duplicate_memory(active_rows: list[UserMemory], category: str, fact: str) -> UserMemory | None:
    norm_fact = fact.strip().rstrip(".! ").lower()
    new_toks = _meaningful_tokens(fact)
    for row in active_rows:
        if not row.is_active:
            continue
        if (row.fact or "").strip().rstrip(".! ").lower() == norm_fact:
            return row
        if new_toks and (row.category or "").lower() == category.lower():
            old_toks = _meaningful_tokens(row.fact or "")
            if old_toks and len(new_toks & old_toks) / max(len(new_toks), len(old_toks)) >= 0.8:
                return row
    return None


async def extract_and_persist_memories(
    user_id: str,
    messages: list[dict[str, str]],
):
    conversation_snippet = "\n".join(
        f"{message.get('role', 'user').upper()}: {str(message.get('content', ''))[:1200]}"
        for message in messages[-10:]
        if message.get("content")
    )
    if not conversation_snippet.strip():
        return

    with SessionLocal() as database:
        existing_rows = database.scalars(
            select(UserMemory)
            .where(UserMemory.user_id == user_id, UserMemory.is_active.is_(True))
            .order_by(UserMemory.importance.desc(), UserMemory.updated_at.desc())
            .limit(60)
        ).all()
    existing_block = (
        "EXISTING ACTIVE MEMORIES:\n"
        + "\n".join(f"#{r.id} [{r.category}] {r.fact}" for r in existing_rows)
        + "\n\n"
        if existing_rows
        else ""
    )

    client = None
    try:
        client = create_llm_client()
        response = await client.chat.completions.create(
            model=get_llm_model_name(memory=True),
            messages=[
                {"role": "system", "content": MEMORY_EXTRACTOR_PROMPT},
                {
                    "role": "user",
                    "content": f"{existing_block}Extract memories from:\n{conversation_snippet}",
                },
            ],
            response_format=_memory_response_format(),
            temperature=0.0,
        )
        content = response.choices[0].message.content or "{}"
        items = _memory_items(_parse_extractor_response(content))

        with SessionLocal() as database:
            active_rows = list(
                database.scalars(
                    select(UserMemory).where(
                        UserMemory.user_id == user_id,
                        UserMemory.is_active.is_(True),
                    )
                ).all()
            )
            saved_count = 0
            for item in items:
                fact = str(item.get("fact") or "").strip()
                if not fact:
                    continue

                category = str(item.get("category") or "preference").strip().lower()[:50] or "preference"
                supersedes = str(item.get("supersedes") or "").strip()
                if item.get("action") == "update" and supersedes:
                    _deactivate_superseded(active_rows, category, supersedes)

                try:
                    importance = max(1, min(5, int(item.get("importance", 3))))
                except (TypeError, ValueError):
                    importance = 3

                duplicate = _find_duplicate_memory(active_rows, category, fact)
                if duplicate is not None:
                    if importance > int(duplicate.importance or 3):
                        duplicate.importance = importance
                    continue

                new_row = UserMemory(
                    user_id=user_id,
                    category=category,
                    fact=fact,
                    importance=importance,
                    is_active=True,
                )
                database.add(new_row)
                database.flush()
                active_rows.append(new_row)
                saved_count += 1

            database.commit()
            if saved_count:
                logger.info("Saved %d memory facts for user %s", saved_count, user_id)
    except Exception as error:
        logger.warning("Background memory extraction failed: %s", error)
    finally:
        if client is not None:
            await client.close()
