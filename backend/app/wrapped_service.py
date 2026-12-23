"""Cooper Wrapped: Gmail-first data harvesting, E2B Python analytics, and story-card synthesis."""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
import os
import re
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from pydantic import BaseModel, Field
from sqlalchemy import select

from .composio_service import composio_is_configured, get_tool_states
from .conversation_service import get_agent_session
from .database import SessionLocal
from .heartbeat_sensors import (
    _exec_composio,
    _gmail_header,
    _parse_event_dt,
    _parse_gmail_messages,
    _safe_tz,
)
from .model_config import create_llm_client, get_llm_model_name, get_llm_provider, llm_is_configured
from .models import FoodOrder, ProactiveFeedItem, UserSettings, WrappedReport
from .notification_service import send_user_push
from .sandbox_service import _get_e2b_api_key, e2b_is_configured
from .schemas import WrappedCardResponse, WrappedCardViz, WrappedReportResponse
from .swiggy_runtime import swiggy_connection_token
from .swiggy_service import SwiggyFoodClient, cart_total

logger = logging.getLogger("cooper_ai")

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = BACKEND_DIR.parent

# ==============================================================================
# Change this number (or set WRAPPED_LOOKBACK_DAYS in .env) to control how many
# days of Gmail / order / calendar history Cooper analyzes on demand.
# ==============================================================================
DEFAULT_WRAPPED_LOOKBACK_DAYS: int = 30
_BOOT_DEFAULT_LOOKBACK_DAYS: int = DEFAULT_WRAPPED_LOOKBACK_DAYS
_DEFAULT_DAYS_RE = re.compile(r"^DEFAULT_WRAPPED_LOOKBACK_DAYS\s*(?::\s*int)?\s*=\s*(\d+)", re.M)


def get_wrapped_lookback_days() -> int:
    load_dotenv(BACKEND_DIR / ".env", override=True)
    load_dotenv(PROJECT_DIR / ".env", override=True)
    raw = os.getenv("WRAPPED_LOOKBACK_DAYS", "").strip()
    if raw.isdigit():
        return max(1, min(365, int(raw)))
    if DEFAULT_WRAPPED_LOOKBACK_DAYS != _BOOT_DEFAULT_LOOKBACK_DAYS:
        return max(1, min(365, int(DEFAULT_WRAPPED_LOOKBACK_DAYS)))
    with suppress(OSError):
        header = Path(__file__).read_text(encoding="utf-8")[:2600]
        match = _DEFAULT_DAYS_RE.search(header)
        if match:
            return max(1, min(365, int(match.group(1))))
    return DEFAULT_WRAPPED_LOOKBACK_DAYS


_CURRENCY_RE = re.compile(r"(?:₹|Rs\.?|INR|\$)\s?\d[\d,]*(?:\.\d{1,2})?", re.IGNORECASE)
_AMOUNT_IN_EMAIL_RE = re.compile(
    r"(?:total|grand\s*total|paid|amount|bill|order\s*total|to\s*pay)?\s*[:\-]?\s*(₹|Rs\.?|INR|\$)\s*([\d,]+(?:\.\d{1,2})?)",
    re.IGNORECASE,
)
_FOOD_MERCHANTS = ("swiggy", "zomato", "blinkit", "zepto", "instamart", "eatsure", "dominos", "mcdonald", "starbucks")
_COMMERCE_MERCHANTS = _FOOD_MERCHANTS + ("uber", "ola", "amazon", "flipkart", "myntra", "rapido", "apple", "netflix", "spotify")
_ASYNC_MEETING_RE = re.compile(r"\b(sync|standup|stand-up|check[- ]?in|catch[- ]?up|quick call|status|touchbase|update|1:1|1-on-1|fyi)\b", re.I)
_CAL_INVITE_SUBJECT_RE = re.compile(r"^(Invitation|Updated invitation|Canceled event|Cancelled event|Accepted|Declined)\s*:", re.I)


class _NarrativeCard(BaseModel):
    card_type: str
    kicker: str
    headline: str
    subtext: str


class _NarrativeBatch(BaseModel):
    persona_title: str = Field(max_length=120)
    persona_subtitle: str = Field(max_length=240)
    cards: list[_NarrativeCard] = Field(default_factory=list)


def _safe_json_loads(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def mask_currency_text(text: str) -> tuple[list[str], str]:
    raw = str(text or "")
    found: list[str] = []

    def _repl(match: re.Match) -> str:
        token = match.group(0)
        if token not in found:
            found.append(token)
        prefix = "$" if "$" in token else "₹"
        return f"{prefix}••••"

    return found, _CURRENCY_RE.sub(_repl, raw)


def resolve_period(period: str, tz_name: str) -> tuple[str, str, datetime, datetime, int]:
    tz = _safe_tz(tz_name)
    now_local = datetime.now(UTC).astimezone(tz)
    clean = (period or "recent").strip().lower()

    if clean == "last_month":
        first_this = now_local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        end_local = first_this - timedelta(seconds=1)
        start_local = end_local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        days = max(1, (first_this.date() - start_local.date()).days)
        return start_local.strftime("%Y-%m"), start_local.strftime("%B %Y"), start_local.astimezone(UTC), first_this.astimezone(UTC), days

    if re.fullmatch(r"\d{4}-\d{2}", clean):
        year, month = [int(p) for p in clean.split("-")]
        start_local = datetime(year, month, 1, tzinfo=tz)
        if month == 12:
            next_local = datetime(year + 1, 1, 1, tzinfo=tz)
        else:
            next_local = datetime(year, month + 1, 1, tzinfo=tz)
        days = max(1, (next_local.date() - start_local.date()).days)
        return clean, start_local.strftime("%B %Y"), start_local.astimezone(UTC), next_local.astimezone(UTC), days

    days_match = re.fullmatch(r"last_(\d+)d", clean)
    days = max(1, min(365, int(days_match.group(1)))) if days_match else get_wrapped_lookback_days()
    start_local = (now_local - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    label = "Last 24 Hours" if days == 1 else f"Last {days} Days"
    return f"last_{days}d", label, start_local.astimezone(UTC), datetime.now(UTC), days


def _gmail_body_text(msg: dict[str, Any]) -> str:
    pieces = [
        str(msg.get("subject") or _gmail_header(msg, "Subject") or ""),
        str(msg.get("snippet") or msg.get("messageText") or ""),
        str((msg.get("preview") or {}).get("body") or ""),
    ]
    payload = msg.get("payload") or {}
    for part in payload.get("parts") or []:
        if not isinstance(part, dict):
            continue
        mime = str(part.get("mimeType") or "").lower()
        data = (part.get("body") or {}).get("data")
        if data and mime in {"text/plain", "text/html"}:
            with suppress(Exception):
                padded = data + "=" * (-len(data) % 4)
                decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="ignore")
                pieces.append(re.sub(r"<[^>]+>", " ", decoded))
    text = re.sub(r"\s+", " ", " ".join(pieces)).strip()
    return text[:1800]


def _msg_local_dt(msg: dict[str, Any], tz: ZoneInfo) -> datetime | None:
    raw_ms = msg.get("internalDate")
    if raw_ms and str(raw_ms).isdigit():
        return datetime.fromtimestamp(int(raw_ms) / 1000, tz=UTC).astimezone(tz)
    date_hdr = msg.get("messageTimestamp") or _gmail_header(msg, "Date")
    if date_hdr:
        with suppress(Exception):
            parsed = datetime.fromisoformat(str(date_hdr).replace("Z", "+00:00"))
            return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).astimezone(tz)
    return None


def _detect_merchant(sender: str, text: str) -> str:
    combined = f"{sender} {text}".lower()
    for name in _COMMERCE_MERCHANTS:
        if name in combined:
            return name.title()
    domain_m = re.search(r"@([a-z0-9-]+)\.", sender.lower())
    return domain_m.group(1).title() if domain_m else "Merchant"


def _extract_receipt_amount(text: str) -> tuple[float | None, str]:
    matches = []
    for sym, num_str in _AMOUNT_IN_EMAIL_RE.findall(text):
        with suppress(ValueError):
            val = float(num_str.replace(",", ""))
            if 10 <= val <= 150000:
                matches.append((val, "$" if "$" in sym else "₹"))
    if not matches:
        return None, "₹"
    # Prefer the largest plausible order total (receipts list item prices before Grand Total)
    best_val, best_sym = max(matches, key=lambda x: x[0])
    return best_val, best_sym


def _extract_gmail_records(
    user_id: str,
    gmail_account_id: str | None,
    start_utc: datetime,
    end_utc: datetime,
    tz: ZoneInfo,
    lookback_days: int = 2,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], int]:
    start_ts = int(start_utc.timestamp())
    end_ts = int(end_utc.timestamp())
    receipt_limit = min(50, max(12, lookback_days * 8))
    activity_limit = min(60, max(15, lookback_days * 10))
    sent_limit = min(50, max(12, lookback_days * 8))

    receipts_data = _exec_composio(
        user_id,
        gmail_account_id,
        "GMAIL_FETCH_EMAILS",
        {
            "user_id": "me",
            "query": (
                f"after:{start_ts} before:{end_ts} "
                "(from:swiggy OR from:zomato OR from:blinkit OR from:zepto OR from:uber OR from:ola "
                "OR subject:(receipt OR order OR delivered OR invoice OR bill OR payment))"
            ),
            "max_results": receipt_limit,
            "include_payload": True,
        },
    )
    activity_data = _exec_composio(
        user_id,
        gmail_account_id,
        "GMAIL_FETCH_EMAILS",
        {
            "user_id": "me",
            "query": f"after:{start_ts} before:{end_ts} -category:promotions -category:social",
            "max_results": activity_limit,
            "include_payload": True,
        },
    )
    sent_data = _exec_composio(
        user_id,
        gmail_account_id,
        "GMAIL_FETCH_EMAILS",
        {"user_id": "me", "query": f"in:sent after:{start_ts} before:{end_ts}", "max_results": sent_limit},
    )

    orders: list[dict[str, Any]] = []
    emails: list[dict[str, Any]] = []
    invite_events: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for msg in _parse_gmail_messages(receipts_data):
        mid = str(msg.get("messageId") or msg.get("id") or "")
        if mid and mid in seen_ids:
            continue
        if mid:
            seen_ids.add(mid)
        dt = _msg_local_dt(msg, tz)
        sender = str(msg.get("sender") or _gmail_header(msg, "From") or "")
        subject = str(msg.get("subject") or _gmail_header(msg, "Subject") or "")
        body = _gmail_body_text(msg)
        merchant = _detect_merchant(sender, subject)
        amount, currency = _extract_receipt_amount(body)
        if amount is not None:
            is_food = merchant.lower() in _FOOD_MERCHANTS or any(k in body.lower() for k in ("restaurant", "delivered", "dish", "swiggy", "zomato"))
            orders.append(
                {
                    "source": "gmail_receipt",
                    "merchant": merchant,
                    "is_food": is_food,
                    "amount": amount,
                    "currency": currency,
                    "hour": dt.hour if dt else 13,
                    "weekday": dt.weekday() if dt else 0,
                    "date": dt.date().isoformat() if dt else "",
                    "items_text": f"{subject} {body[:450]}",
                }
            )

    for msg in _parse_gmail_messages(activity_data):
        dt = _msg_local_dt(msg, tz)
        sender = str(msg.get("sender") or _gmail_header(msg, "From") or "")
        subject = str(msg.get("subject") or _gmail_header(msg, "Subject") or "")
        snippet = str(msg.get("snippet") or msg.get("messageText") or "")[:300]
        is_cal = "calendar-notification@google.com" in sender.lower() or bool(_CAL_INVITE_SUBJECT_RE.search(subject))
        domain_m = re.search(r"@([a-z0-9.-]+)", sender.lower())
        emails.append(
            {
                "hour": dt.hour if dt else 11,
                "weekday": dt.weekday() if dt else 0,
                "date": dt.date().isoformat() if dt else "",
                "sender_domain": domain_m.group(1) if domain_m else "",
                "is_calendar_notice": is_cal,
            }
        )
        if is_cal and dt:
            lower_s = subject.lower()
            is_cancelled = lower_s.startswith(("canceled event", "cancelled event"))
            was_rescheduled = is_cancelled or lower_s.startswith("updated invitation")
            clean_title = _CAL_INVITE_SUBJECT_RE.sub("", subject).split("@")[0].strip() or "Calendar invite"
            invite_events.append(
                {
                    "summary": clean_title[:100],
                    "weekday": dt.weekday(),
                    "start_hour": dt.hour + dt.minute / 60.0,
                    "end_hour": min(23.9, dt.hour + (dt.minute + 30) / 60.0),
                    "duration_min": 30,
                    "attendees_count": 2,
                    "status": "cancelled" if is_cancelled else "confirmed",
                    "was_rescheduled": was_rescheduled,
                    "looks_async": bool(_ASYNC_MEETING_RE.search(clean_title)),
                    "date": dt.date().isoformat(),
                }
            )

    sent_count = len(_parse_gmail_messages(sent_data))
    return orders, emails, invite_events, sent_count


def _extract_calendar_events(
    user_id: str,
    account_id: str | None,
    start_utc: datetime,
    end_utc: datetime,
    tz: ZoneInfo,
) -> list[dict[str, Any]]:
    data = _exec_composio(
        user_id,
        account_id,
        "GOOGLECALENDAR_EVENTS_LIST",
        {
            "calendarId": "primary",
            "timeMin": start_utc.isoformat(),
            "timeMax": end_utc.isoformat(),
            "singleEvents": True,
            "orderBy": "startTime",
            "maxResults": 250,
        },
    )
    out: list[dict[str, Any]] = []
    for ev in data.get("items") or []:
        if not isinstance(ev, dict):
            continue
        start = _parse_event_dt(ev.get("start"), tz)
        end = _parse_event_dt(ev.get("end"), tz)
        if not start or not end or end <= start:
            continue
        start_local = start.astimezone(tz)
        end_local = end.astimezone(tz)
        duration_min = max(1, int((end_local - start_local).total_seconds() // 60))
        summary = str(ev.get("summary") or "Meeting")[:120]
        attendees = [a for a in (ev.get("attendees") or []) if isinstance(a, dict)]
        status = str(ev.get("status") or "confirmed").lower()

        was_rescheduled = status == "cancelled" or "rescheduled" in summary.lower()
        created_raw, updated_raw = ev.get("created"), ev.get("updated")
        if not was_rescheduled and created_raw and updated_raw:
            with suppress(ValueError):
                c_dt = datetime.fromisoformat(str(created_raw).replace("Z", "+00:00"))
                u_dt = datetime.fromisoformat(str(updated_raw).replace("Z", "+00:00"))
                if (u_dt - c_dt) > timedelta(hours=2):
                    was_rescheduled = True

        looks_async = bool(_ASYNC_MEETING_RE.search(summary)) or (duration_min <= 30 and 1 <= len(attendees) <= 4)
        out.append(
            {
                "summary": summary,
                "weekday": start_local.weekday(),
                "start_hour": start_local.hour + start_local.minute / 60.0,
                "end_hour": end_local.hour + end_local.minute / 60.0,
                "duration_min": min(duration_min, 480),
                "attendees_count": len(attendees),
                "status": status,
                "was_rescheduled": was_rescheduled,
                "looks_async": looks_async,
                "date": start_local.date().isoformat(),
            }
        )
    return out


def _extract_swiggy_orders(
    database,
    user_id: str,
    start_utc: datetime,
    end_utc: datetime,
    tz: ZoneInfo,
) -> list[dict[str, Any]]:
    orders: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def _append_order(raw: dict[str, Any], created_fallback: datetime | None = None):
        oid = str(raw.get("orderId") or raw.get("order_id") or raw.get("id") or "")
        if oid and oid in seen_ids:
            return
        if oid:
            seen_ids.add(oid)
        total = cart_total(raw)
        if total is None:
            return
        dt = created_fallback
        for ts_key in ("orderTime", "createdAt", "orderedAt", "created_at"):
            val = raw.get(ts_key)
            if val:
                with suppress(Exception):
                    dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
                    break
        local_dt = (dt or end_utc).astimezone(tz)
        if dt and (dt < start_utc or dt > end_utc):
            return
        items = raw.get("items") or (raw.get("cart") or {}).get("items") or []
        item_names = [str(i.get("name") or i.get("itemName") or "") for i in items if isinstance(i, dict)]
        restaurant = str(raw.get("restaurantName") or raw.get("restaurant_name") or "Swiggy")
        orders.append(
            {
                "source": "swiggy",
                "merchant": restaurant[:80],
                "is_food": True,
                "amount": float(total),
                "currency": "₹",
                "hour": local_dt.hour,
                "weekday": local_dt.weekday(),
                "date": local_dt.date().isoformat(),
                "items_text": f"{restaurant} {' '.join(item_names)}",
            }
        )

    token = swiggy_connection_token(database, user_id)
    if token:
        with suppress(Exception):
            res = SwiggyFoodClient(token).call_tool("get_food_orders", {})
            raw_list = res.get("orders") or res.get("items") or (res if isinstance(res, list) else [])
            if isinstance(raw_list, list):
                for item in raw_list[:40]:
                    if isinstance(item, dict):
                        _append_order(item)

    db_orders = database.scalars(
        select(FoodOrder).where(
            FoodOrder.user_id == user_id,
            FoodOrder.created_at >= start_utc,
            FoodOrder.created_at <= end_utc,
        )
    ).all()
    for row in db_orders:
        parsed = _safe_json_loads(row.payload_json, {})
        if isinstance(parsed, dict):
            _append_order(parsed, row.created_at)

    return orders


def compute_wrapped_metrics(payload: dict) -> dict:
    """Pure-stdlib analytics engine designed to run identically inside E2B or locally."""
    from collections import Counter

    orders = payload.get("orders") or []
    events = payload.get("events") or []
    emails = payload.get("emails") or []
    sent_count = int(payload.get("sent_count") or 0)
    sources_used = list(payload.get("sources_used") or [])
    weekdays = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

    # Deduplicate overlapping Swiggy + Gmail receipt rows by (date, rounded amount)
    dedup_orders = []
    seen_order_keys = set()
    for o in sorted(orders, key=lambda x: 0 if x.get("source") == "swiggy" else 1):
        amt = round(float(o.get("amount") or 0))
        key = (str(o.get("date") or ""), amt)
        if amt > 0 and key in seen_order_keys:
            continue
        if amt > 0:
            seen_order_keys.add(key)
        dedup_orders.append(o)

    food_orders = [o for o in dedup_orders if o.get("is_food")]
    currency = next((o.get("currency") for o in dedup_orders if o.get("currency")), "₹")

    total_food_spend = round(sum(float(o.get("amount") or 0) for o in food_orders))
    late_food = [o for o in food_orders if int(o.get("hour") or 0) >= 23 or int(o.get("hour") or 0) < 4]
    late_spend = round(sum(float(o.get("amount") or 0) for o in late_food))
    late_share_pct = round(100 * late_spend / total_food_spend) if total_food_spend > 0 else 0

    food_keywords = (
        "paneer", "biryani", "pizza", "burger", "coffee", "chai", "dosa",
        "momos", "chicken", "bowl", "thali", "roll", "noodles", "pasta", "dessert",
    )
    kw_pool = late_food or food_orders
    kw_counts = Counter()
    for o in kw_pool:
        txt = str(o.get("items_text") or "").lower()
        matched = [kw for kw in food_keywords if kw in txt]
        for kw in matched[:2]:
            kw_counts[kw] += 1
    top_kw, top_kw_n = kw_counts.most_common(1)[0] if kw_counts else ("", 0)
    top_kw_pct = round(100 * top_kw_n / len(kw_pool)) if kw_pool and top_kw else 0

    merchant_spend = Counter()
    for o in dedup_orders:
        merchant_spend[str(o.get("merchant") or "Merchant")] += float(o.get("amount") or 0)
    top_merchants = [{"name": k, "spend": round(v)} for k, v in merchant_spend.most_common(4)]

    # 6 time-of-day food buckets
    bucket_labels = ["6a", "10a", "2p", "6p", "10p", "11p+"]
    bucket_vals = [0] * 6
    for o in food_orders:
        h = int(o.get("hour") or 12)
        idx = 5 if (h >= 23 or h < 4) else (0 if h < 10 else (1 if h < 14 else (2 if h < 18 else (3 if h < 22 else 4))))
        bucket_vals[idx] += 1

    # Meetings & Focus Streaks
    active_events = [e for e in events if e.get("status") != "cancelled"]
    total_meeting_min = sum(int(e.get("duration_min") or 0) for e in active_events)
    async_events = [e for e in active_events if e.get("looks_async")]
    async_min = sum(int(e.get("duration_min") or 0) for e in async_events)

    day_minutes = Counter()
    for e in active_events:
        day_minutes[int(e.get("weekday") or 0)] += int(e.get("duration_min") or 0)
    busiest_day = weekdays[day_minutes.most_common(1)[0][0]] if day_minutes else "Wednesday"

    friday_events = [e for e in events if int(e.get("weekday") or 0) == 4]
    friday_rescheduled = [e for e in friday_events if e.get("was_rescheduled") or e.get("status") == "cancelled"]
    friday_rescheduled_pct = round(100 * len(friday_rescheduled) / len(friday_events)) if friday_events else 0

    # Hourly weekday busyness (9..17 -> 9AM..6PM)
    hour_load = {h: 0.0 for h in range(9, 18)}
    for e in active_events:
        if int(e.get("weekday") or 0) < 5:
            sh, eh = float(e.get("start_hour") or 9), float(e.get("end_hour") or 10)
            for h in range(9, 18):
                overlap = max(0.0, min(eh, h + 1) - max(sh, h))
                hour_load[h] += overlap * 60.0
    if not active_events:
        for em in emails:
            h = int(em.get("hour") or 11)
            if int(em.get("weekday") or 0) < 5 and 9 <= h <= 17:
                hour_load[h] += 12.0 if em.get("is_calendar_notice") else 4.0

    max_load = max(hour_load.values() or [1.0]) or 1.0
    focus_scores = [round(max(10.0, 100.0 - (hour_load[h] / max_load) * 85.0)) for h in range(9, 18)]
    best_start_idx = max(range(len(focus_scores) - 2), key=lambda i: sum(focus_scores[i : i + 3]))
    start_h = 9 + best_start_idx
    end_h = start_h + 3

    def _fmt_h(h: int) -> str:
        return f"{h % 12 or 12} {'AM' if h < 12 else 'PM'}"

    best_streak_label = f"{_fmt_h(start_h)}–{_fmt_h(end_h)}"

    # Cross-habit: late work + late food on same day
    late_work_dates = {e.get("date") for e in active_events if float(e.get("end_hour") or 0) >= 20 and e.get("date")}
    late_work_dates.update(em.get("date") for em in emails if int(em.get("hour") or 0) >= 20 and em.get("date"))
    late_food_dates = {o.get("date") for o in food_orders if int(o.get("hour") or 0) >= 20 and o.get("date")}
    overlap_nights = len(late_work_dates & late_food_dates)

    email_hours = Counter(int(em.get("hour") or 11) for em in emails)
    peak_email_h = email_hours.most_common(1)[0][0] if email_hours else 11
    late_emails = sum(1 for em in emails if int(em.get("hour") or 0) >= 23 or int(em.get("hour") or 0) < 4)

    return {
        "sources_used": sources_used,
        "food": {
            "currency": currency,
            "total_spend": total_food_spend,
            "order_count": len(food_orders),
            "late_night_spend": late_spend,
            "late_night_count": len(late_food),
            "late_night_share_pct": late_share_pct,
            "top_keyword": top_kw,
            "top_keyword_pct": top_kw_pct,
            "keyword_breakdown": [{"label": k.title(), "count": v} for k, v in kw_counts.most_common(4)],
            "hourly_labels": bucket_labels,
            "hourly_counts": bucket_vals,
        },
        "meetings": {
            "total_hours": round(total_meeting_min / 60.0, 1),
            "meeting_count": len(active_events),
            "email_candidate_hours": round(async_min / 60.0, 1),
            "email_candidate_count": len(async_events),
            "email_candidate_list": [
                {"summary": e["summary"], "duration_min": e["duration_min"], "date": e["date"]}
                for e in async_events[:6]
            ],
            "friday_total": len(friday_events),
            "friday_rescheduled_pct": friday_rescheduled_pct,
            "busiest_day": busiest_day,
        },
        "focus": {
            "best_streak_label": best_streak_label,
            "hourly_labels": [_fmt_h(h).replace(" ", "") for h in range(9, 18)],
            "hourly_scores": focus_scores,
        },
        "inbox": {
            "currency": currency,
            "received_count": len(emails),
            "sent_count": sent_count,
            "receipt_count": len(dedup_orders),
            "total_receipt_spend": round(sum(float(o.get("amount") or 0) for o in dedup_orders)),
            "late_night_emails": late_emails,
            "peak_email_hour": _fmt_h(peak_email_h),
            "top_merchants": top_merchants,
        },
        "cross_habit": {
            "late_work_food_nights": overlap_nights,
        },
    }


def _run_analytics_in_e2b(payload: dict[str, Any]) -> tuple[dict[str, Any], str]:
    if e2b_is_configured():
        with suppress(Exception):
            from e2b_code_interpreter import Sandbox

            api_key = _get_e2b_api_key()
            encoded = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
            fn_src = inspect.getsource(compute_wrapped_metrics)
            script = (
                "import base64, json\n"
                f"{fn_src}\n"
                f"data = json.loads(base64.b64decode('{encoded}').decode('utf-8'))\n"
                "print('__WRAPPED_JSON__' + json.dumps(compute_wrapped_metrics(data), ensure_ascii=False))\n"
            )
            sbx = Sandbox.create(api_key=api_key, timeout=60) if hasattr(Sandbox, "create") else Sandbox(api_key=api_key, timeout=60)
            try:
                exec_res = sbx.run_code(script)
                stdout = "\n".join(str(x) for x in (getattr(getattr(exec_res, "logs", None), "stdout", []) or []))
                for line in stdout.splitlines():
                    if line.startswith("__WRAPPED_JSON__"):
                        return json.loads(line[len("__WRAPPED_JSON__") :]), "e2b"
            finally:
                with suppress(Exception):
                    sbx.kill()

    return compute_wrapped_metrics(payload), "local"


def _build_card_skeletons(metrics: dict[str, Any], period_label: str) -> list[dict[str, Any]]:
    food = metrics["food"]
    cur = food["currency"]
    mt = metrics["meetings"]
    fc = metrics["focus"]
    inbox = metrics["inbox"]
    ch = metrics["cross_habit"]
    cards: list[dict[str, Any]] = []

    # Card 1: Food / Late-Night Spend (if food receipts/orders exist) or Top Receipt Spend
    if food["order_count"] > 0:
        has_late = food["late_night_count"] > 0 and food["late_night_spend"] > 0
        amt = food["late_night_spend"] if has_late else food["total_spend"]
        kw_note = f"—{food['top_keyword_pct']}% was {food['top_keyword']}." if food["top_keyword"] and food["top_keyword_pct"] >= 20 else "."
        headline = (
            f"You spent {cur}{amt:,} on late-night orders after 11 PM{kw_note}"
            if has_late
            else f"You ordered food {food['order_count']} times totaling {cur}{amt:,}{kw_note}"
        )
        cards.append(
            {
                "id": "late_night_food",
                "card_type": "late_night_food",
                "kicker": "LATE NIGHT FUEL" if has_late else "FOOD RECEIPTS",
                "hero_stat": f"{cur}{amt:,}",
                "hero_stat_label": "After 11 PM spend" if has_late else f"{food['order_count']} food orders",
                "headline": headline,
                "subtext": f"{food['late_night_share_pct']}% of your food budget happened after 11 PM." if has_late else f"Peak cravings hit around {food['hourly_labels'][max(range(6), key=lambda i: food['hourly_counts'][i])]}.",
                "theme": "midnight_ember",
                "viz": {"type": "bars", "labels": food["hourly_labels"], "values": food["hourly_counts"], "highlight_index": 5 if has_late else None},
            }
        )
    elif inbox["receipt_count"] > 0:
        top_m = inbox["top_merchants"][0] if inbox["top_merchants"] else {"name": "Receipts", "spend": inbox["total_receipt_spend"]}
        cards.append(
            {
                "id": "receipt_spend",
                "card_type": "late_night_food",
                "kicker": "RECEIPT TRAIL",
                "hero_stat": f"{cur}{inbox['total_receipt_spend']:,}",
                "hero_stat_label": f"Across {inbox['receipt_count']} email receipts",
                "headline": f"You spent {cur}{inbox['total_receipt_spend']:,} across {inbox['receipt_count']} receipts; {top_m['name']} led at {cur}{top_m['spend']:,}.",
                "subtext": "Every checkout confirmation left a trail in your inbox.",
                "theme": "midnight_ember",
                "viz": {
                    "type": "bars",
                    "labels": [m["name"][:7] for m in inbox["top_merchants"]] or ["Total"],
                    "values": [m["spend"] for m in inbox["top_merchants"]] or [inbox["total_receipt_spend"]],
                    "highlight_index": 0,
                },
            }
        )

    # Card 2: Meetings That Could Have Been Emails
    if mt["meeting_count"] > 0:
        async_hrs = mt["email_candidate_hours"]
        headline = (
            f"You spent {async_hrs} hours in meetings that could have been emails."
            if async_hrs >= 0.5
            else f"You logged {mt['total_hours']} hours across {mt['meeting_count']} meetings, peaking on {mt['busiest_day']}."
        )
        cards.append(
            {
                "id": "meeting_audit",
                "card_type": "meeting_audit",
                "kicker": "MEETING AUDIT",
                "hero_stat": f"{async_hrs if async_hrs >= 0.5 else mt['total_hours']} hrs",
                "hero_stat_label": "Could have been emails" if async_hrs >= 0.5 else f"{mt['meeting_count']} calendar events",
                "headline": headline,
                "subtext": f"Out of {mt['total_hours']} total meeting hours, {mt['email_candidate_count']} were quick syncs or check-ins.",
                "theme": "cobalt_pulse",
                "viz": {
                    "type": "bars",
                    "labels": ["Async-Ready", "Deep Sync"],
                    "values": [async_hrs, max(0.0, round(mt["total_hours"] - async_hrs, 1))],
                    "highlight_index": 0,
                },
            }
        )

    # Card 3: Focus Streak & Friday Reschedules
    fri_note = f"; you reschedule {mt['friday_rescheduled_pct']}% of Friday calls." if mt["friday_total"] > 0 and mt["friday_rescheduled_pct"] > 0 else "."
    cards.append(
        {
            "id": "focus_rhythm",
            "card_type": "focus_rhythm",
            "kicker": "FOCUS STREAK",
            "hero_stat": fc["best_streak_label"],
            "hero_stat_label": "Sharpest uninterrupted window",
            "headline": f"Your sharpest focus streak is {fc['best_streak_label']}{fri_note}",
            "subtext": f"Busiest interruption day: {mt['busiest_day']}. Protect that morning block.",
            "theme": "emerald_focus",
            "viz": {"type": "bars", "labels": fc["hourly_labels"], "values": fc["hourly_scores"]},
        }
    )

    # Card 4: Inbox Pulse / Cross-Habit Finale
    cards.append(
        {
            "id": "inbox_cross_habit",
            "card_type": "cross_habit",
            "kicker": "INBOX & LATE-NIGHT RHYTHM",
            "hero_stat": f"{inbox['received_count'] + inbox['sent_count']}",
            "hero_stat_label": f"Emails ({period_label})",
            "headline": (
                f"You worked past 8 PM and ordered delivery on {ch['late_work_food_nights']} nights—and sent {inbox['sent_count']} emails."
                if ch["late_work_food_nights"] > 0
                else f"You fielded {inbox['received_count']} emails and sent {inbox['sent_count']}, peaking around {inbox['peak_email_hour']}."
            ),
            "subtext": f"{inbox['late_night_emails']} messages fired off after 11 PM.",
            "theme": "violet_night",
            "viz": {"type": "bars", "labels": ["Received", "Sent", "Receipts"], "values": [inbox["received_count"], inbox["sent_count"], inbox["receipt_count"]], "highlight_index": 1},
        }
    )

    return cards[:5]


async def _polish_cards_with_llm(skeletons: list[dict[str, Any]], metrics: dict[str, Any], period_label: str, agent_name: str) -> tuple[str, str, list[dict[str, Any]]]:
    default_title = f"Your {period_label}, Unfiltered"
    default_sub = f"{agent_name} crunched your Gmail, receipts & schedule in Python."
    if not llm_is_configured():
        return default_title, default_sub, skeletons

    prompt_facts = [
        {"card_type": c["card_type"], "hero_stat": c["hero_stat"], "base_headline": c["headline"], "base_subtext": c["subtext"]}
        for c in skeletons
    ]
    sys_msg = (
        f"You are {agent_name}, Cooper AI's sharp, witty Spend & Habit Recap storyteller.\n"
        "Rewrite the persona title/subtitle and each card's headline/subtext to be clever, punchy, and human—NOT corporate.\n"
        "STRICT RULE: Keep every single number, percentage, currency figure, time window, and count 100% identical to the base text. Never invent numbers.\n"
        'Return strict JSON: {"persona_title": str, "persona_subtitle": str, "cards": [{"card_type": str, "kicker": str, "headline": str, "subtext": str}]}'
    )
    client = create_llm_client()
    try:
        kwargs: dict[str, Any] = {
            "model": get_llm_model_name(memory=True),
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": json.dumps({"period": period_label, "cards": prompt_facts, "metrics_hint": metrics["cross_habit"]}, ensure_ascii=False)},
            ],
            "temperature": 0.6,
            "max_tokens": 450,
            "response_format": {"type": "json_object"},
        }
        if get_llm_provider() not in {"deepseek", "groq"}:
            kwargs["response_format"] = {"type": "json_object"}
        resp = await client.chat.completions.create(**kwargs)
        parsed = _NarrativeBatch.model_validate_json(resp.choices[0].message.content or "{}")
        by_type = {c.card_type: c for c in parsed.cards}
        for card in skeletons:
            polished = by_type.get(card["card_type"])
            if polished:
                card["kicker"] = (polished.kicker or card["kicker"])[:40].upper()
                card["headline"] = (polished.headline or card["headline"])[:200]
                card["subtext"] = (polished.subtext or card["subtext"])[:200]
        return parsed.persona_title or default_title, parsed.persona_subtitle or default_sub, skeletons
    except Exception as exc:
        logger.warning("Wrapped LLM polish skipped (%s); using verified base copy", exc)
        return default_title, default_sub, skeletons
    finally:
        await client.close()


def _finalize_card_privacy(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    finalized: list[dict[str, Any]] = []
    for card in cards:
        a1, masked_stat = mask_currency_text(card["hero_stat"])
        a2, masked_head = mask_currency_text(card["headline"])
        a3, masked_sub = mask_currency_text(card["subtext"])
        finalized.append(
            {
                **card,
                "sensitive_amounts": list(dict.fromkeys(a1 + a2 + a3)),
                "masked_hero_stat": masked_stat,
                "masked_headline": masked_head,
                "masked_subtext": masked_sub,
            }
        )
    return finalized


def report_to_response(row: WrappedReport | None, *, gmail_connected: bool) -> WrappedReportResponse:
    if row is None:
        days = get_wrapped_lookback_days()
        return WrappedReportResponse(
            id=None,
            period_key=f"last_{days}d",
            period_label="Last 24 Hours" if days == 1 else f"Last {days} Days",
            status="gmail_not_connected" if not gmail_connected else "empty",
            gmail_connected=gmail_connected,
            sources_used=[],
            computed_in="local",
            cards=[],
        )
    cards_raw = _safe_json_loads(row.cards_json, [])
    cards = [WrappedCardResponse(**c) for c in cards_raw if isinstance(c, dict)]
    return WrappedReportResponse(
        id=row.id,
        period_key=row.period_key,
        period_label=row.period_label,
        status=row.status,
        gmail_connected=gmail_connected,
        sources_used=_safe_json_loads(row.sources_used_json, []),
        computed_in=row.computed_in,
        persona_title=row.persona_title,
        persona_subtitle=row.persona_subtitle,
        cards=cards,
        error=row.error,
        created_at=row.created_at,
    )


def get_gmail_connection_status(database, user_id: str) -> tuple[bool, dict[str, Any], Any]:
    if not composio_is_configured():
        return False, {}, None
    session = get_agent_session(database, user_id)
    if session is None:
        return False, {}, None
    states = get_tool_states(session, include_account=False)
    return bool(states.get("gmail", {}).get("connected")), states, session


def get_latest_wrapped_for_user(database, user_id: str) -> WrappedReportResponse:
    gmail_ok, _, _ = get_gmail_connection_status(database, user_id)
    days = get_wrapped_lookback_days()
    active_key = f"last_{days}d"
    latest = database.scalar(
        select(WrappedReport)
        .where(
            WrappedReport.user_id == user_id,
            WrappedReport.status == "ready",
            WrappedReport.period_key == active_key,
        )
        .order_by(WrappedReport.created_at.desc())
        .limit(1)
    )
    return report_to_response(latest, gmail_connected=gmail_ok)


async def generate_wrapped_for_user(
    user_id: str,
    *,
    period: str = "recent",
    timezone_name: str = "Asia/Kolkata",
    force: bool = False,
    notify: bool = False,
) -> WrappedReportResponse:
    period_key, period_label, start_utc, end_utc, lookback_days = resolve_period(period, timezone_name)
    tz = _safe_tz(timezone_name)

    with SessionLocal() as database:
        gmail_ok, states, _ = get_gmail_connection_status(database, user_id)
        settings = database.get(UserSettings, user_id)
        agent_name = (settings.agent_name if settings and settings.agent_name else "Cooper").strip()
        if not gmail_ok:
            return WrappedReportResponse(
                id=None,
                period_key=period_key,
                period_label=period_label,
                status="gmail_not_connected",
                gmail_connected=False,
                sources_used=[],
                computed_in="local",
                error=f"Connect Gmail first so {agent_name} can build your Spend & Habit Recap from receipts, orders, and schedule patterns.",
            )

        if not force:
            cached = database.scalar(
                select(WrappedReport)
                .where(
                    WrappedReport.user_id == user_id,
                    WrappedReport.period_key == period_key,
                    WrappedReport.status == "ready",
                )
                .order_by(WrappedReport.created_at.desc())
                .limit(1)
            )
            if cached and (datetime.now(UTC) - cached.created_at.replace(tzinfo=UTC) if cached.created_at.tzinfo is None else datetime.now(UTC) - cached.created_at) < timedelta(hours=12):
                return report_to_response(cached, gmail_connected=True)

        gmail_acc_id = (states.get("gmail") or {}).get("account_id")
        cal_acc_id = (states.get("calendar") or {}).get("account_id") if states.get("calendar", {}).get("connected") else None
        swiggy_orders = _extract_swiggy_orders(database, user_id, start_utc, end_utc, tz)

    orders, emails, invite_events, sent_count = await asyncio.to_thread(
        _extract_gmail_records, user_id, gmail_acc_id, start_utc, end_utc, tz, lookback_days
    )
    all_orders = swiggy_orders + orders
    sources_used = ["gmail"]
    if swiggy_orders:
        sources_used.append("swiggy")

    events = invite_events
    if cal_acc_id:
        with suppress(Exception):
            cal_events = await asyncio.to_thread(_extract_calendar_events, user_id, cal_acc_id, start_utc, end_utc, tz)
            if cal_events:
                events = cal_events
                sources_used.append("calendar")

    if len(all_orders) == 0 and len(events) == 0 and len(emails) < 3 and sent_count < 2:
        return WrappedReportResponse(
            id=None,
            period_key=period_key,
            period_label=period_label,
            status="insufficient_data",
            gmail_connected=True,
            sources_used=sources_used,
            computed_in="local",
            error=f"Not enough Gmail activity in {period_label} yet to build your Spend & Habit Recap.",
        )

    raw_payload = {
        "period_label": period_label,
        "orders": all_orders,
        "events": events,
        "emails": emails,
        "sent_count": sent_count,
        "sources_used": sources_used,
    }
    metrics, computed_in = await asyncio.to_thread(_run_analytics_in_e2b, raw_payload)
    skeletons = _build_card_skeletons(metrics, period_label)
    persona_title, persona_subtitle, polished_cards = await _polish_cards_with_llm(skeletons, metrics, period_label, agent_name)
    cards = _finalize_card_privacy(polished_cards)

    report = WrappedReport(
        id=str(uuid4()),
        user_id=user_id,
        period_key=period_key,
        period_label=period_label,
        status="ready",
        persona_title=persona_title[:120],
        persona_subtitle=persona_subtitle[:240],
        metrics_json=json.dumps(metrics, ensure_ascii=False),
        cards_json=json.dumps(cards, ensure_ascii=False),
        sources_used_json=json.dumps(sources_used),
        computed_in=computed_in,
    )
    with SessionLocal() as database:
        database.add(report)
        if notify:
            headline_teaser = cards[0]["headline"] if cards else persona_subtitle
            database.add(
                ProactiveFeedItem(
                    user_id=user_id,
                    item_type="wrapped",
                    priority="medium",
                    title=f"{period_label} Spend & Habit Recap Is Ready",
                    body=headline_teaser[:300],
                    source="wrapped",
                )
            )
        database.commit()
        database.refresh(report)
        if notify:
            send_user_push(
                database,
                user_id,
                f"Your {period_label} Spend & Habit Recap is ready",
                cards[0]["headline"][:150] if cards else persona_title,
                {"type": "wrapped", "report_id": report.id, "url": f"/wrapped?report_id={report.id}"},
            )
        return report_to_response(report, gmail_connected=True)
