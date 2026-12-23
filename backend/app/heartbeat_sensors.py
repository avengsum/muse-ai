"""Read-only background sensors for Cooper's proactive heartbeat."""

from __future__ import annotations

import json
import re
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo

from .composio_service import composio_is_configured, get_composio_client, get_tool_states, restore_composio_session
from .firecrawl_service import firecrawl_is_configured, firecrawl_scrape_url

_SENSITIVE_PR_RE = re.compile(r"(auth|jwt|token|rbac|acl|permission|security|middleware|session|oauth|login)", re.I)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_REPO_RE = re.compile(r"\b([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)\b")
_URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.I)


def _safe_tz(tz_name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo((tz_name or "Asia/Kolkata").strip() or "Asia/Kolkata")
    except Exception:
        return ZoneInfo("Asia/Kolkata")


def _extract_result_data(res: Any) -> dict[str, Any]:
    if isinstance(res, dict):
        data = res.get("data", res)
        return data if isinstance(data, dict) else {"items": data}
    data = getattr(res, "data", None)
    if isinstance(data, dict):
        return data
    if isinstance(data, list):
        return {"items": data}
    return {}


def _exec_composio(user_id: str, account_id: str | None, slug: str, arguments: dict[str, Any]) -> dict[str, Any]:
    client = get_composio_client()
    kwargs: dict[str, Any] = {
        "slug": slug,
        "arguments": arguments,
        "user_id": user_id,
        "dangerously_skip_version_check": True,
    }
    if account_id:
        kwargs["connected_account_id"] = account_id
    res = client.tools.execute(**kwargs)
    if (isinstance(res, dict) and res.get("successful") is False) or getattr(res, "successful", None) is False:
        err = res.get("error") if isinstance(res, dict) else getattr(res, "error", None)
        raise RuntimeError(str(err or f"{slug} failed"))
    return _extract_result_data(res)


def _gmail_header(msg: dict[str, Any], name: str) -> str:
    payload = msg.get("payload") or {}
    headers = payload.get("headers") or msg.get("headers") or []
    if isinstance(headers, list):
        target = name.lower()
        for h in headers:
            if isinstance(h, dict) and str(h.get("name") or "").lower() == target:
                return str(h.get("value") or "")
    return str(msg.get(name.lower()) or msg.get(name) or "")


def _gmail_msg_ts(msg: dict[str, Any]) -> int:
    raw = msg.get("internalDate")
    if raw and str(raw).isdigit():
        val = int(str(raw))
        return val // 1000 if val > 10**12 else val
    for cand in (msg.get("messageTimestamp"), msg.get("date"), _gmail_header(msg, "Date")):
        if not cand:
            continue
        with suppress(Exception):
            dt = parsedate_to_datetime(str(cand))
            return int((dt if dt.tzinfo else dt.replace(tzinfo=UTC)).timestamp())
        with suppress(ValueError):
            dt = datetime.fromisoformat(str(cand).replace("Z", "+00:00"))
            return int((dt if dt.tzinfo else dt.replace(tzinfo=UTC)).timestamp())
    return 0


def _parse_gmail_messages(data: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("messages", "items", "emails"):
        val = data.get(key)
        if isinstance(val, list):
            return [m for m in val if isinstance(m, dict)]
    return []


def _fetch_gmail_deltas(
    user_id: str,
    account_id: str | None,
    cursors: dict[str, Any],
    now: datetime,
    self_email: str | None,
) -> list[dict[str, Any]]:
    deltas: list[dict[str, Any]] = []
    now_ts = int(now.timestamp())
    raw_since = int(cursors.get("gmail_ts") or 0)
    since_ts = max(0, raw_since - 300) if raw_since else (now_ts - 6 * 3600)
    own = (self_email or "").lower()

    data = _exec_composio(
        user_id,
        account_id,
        "GMAIL_FETCH_EMAILS",
        {
            "user_id": "me",
            "query": f"after:{since_ts} -category:promotions -category:social",
            "max_results": 15,
            "include_payload": True,
        },
    )
    max_ts = since_ts
    for msg in _parse_gmail_messages(data):
        msg_id = str(msg.get("messageId") or msg.get("id") or "")
        if not msg_id:
            continue
        thread_id = str(msg.get("threadId") or msg_id)
        sender = str(msg.get("sender") or _gmail_header(msg, "From") or "")
        if own and own in sender.lower():
            continue
        subject = str(msg.get("subject") or _gmail_header(msg, "Subject") or "(No subject)")
        snippet = str(msg.get("snippet") or msg.get("messageText") or msg.get("preview", {}).get("body", "") or "")[:600]
        msg_ts = _gmail_msg_ts(msg)
        if msg_ts > max_ts:
            max_ts = msg_ts
        email_match = _EMAIL_RE.search(sender)
        deltas.append(
            {
                "dedup_key": f"gmail:{msg_id}",
                "source": "gmail",
                "thread_key": f"gmail_thread:{thread_id}",
                "expected_recipients": [email_match.group(0)] if email_match else [],
                "payload": {
                    "kind": "inbound_email",
                    "message_id": msg_id,
                    "thread_id": thread_id,
                    "from": sender[:200],
                    "subject": subject[:200],
                    "snippet": snippet,
                },
            }
        )
    cursors["gmail_ts"] = max(max_ts, now_ts)

    # Check 48h stalled sent threads at most once every 6 hours
    last_stalled = int(cursors.get("stalled_check_ts") or 0)
    if now_ts - last_stalled >= 6 * 3600:
        sent_data = _exec_composio(
            user_id,
            account_id,
            "GMAIL_FETCH_EMAILS",
            {"user_id": "me", "query": "in:sent older_than:2d newer_than:7d", "max_results": 10},
        )
        seen_threads: set[str] = set()
        for msg in _parse_gmail_messages(sent_data):
            tid = str(msg.get("threadId") or "")
            if not tid or tid in seen_threads or len(seen_threads) >= 5:
                continue
            seen_threads.add(tid)
            with suppress(Exception):
                tdata = _exec_composio(user_id, account_id, "GMAIL_FETCH_MESSAGE_BY_THREAD_ID", {"user_id": "me", "thread_id": tid})
                thread_msgs = _parse_gmail_messages(tdata)
                if not thread_msgs:
                    continue
                dated = [(m, _gmail_msg_ts(m)) for m in thread_msgs]
                if any(ts for _, ts in dated):
                    dated.sort(key=lambda pair: pair[1])
                last_msg, last_ts = dated[-1]
                if not last_ts or now_ts - last_ts < 48 * 3600:
                    continue
                last_from = str(last_msg.get("sender") or _gmail_header(last_msg, "From") or "").lower()
                to_hdr = str(last_msg.get("to") or _gmail_header(last_msg, "To") or "")
                if own and own not in last_from:
                    continue
                recipient_match = _EMAIL_RE.search(to_hdr)
                if not recipient_match or (own and recipient_match.group(0).lower() == own):
                    continue
                deltas.append(
                    {
                        "dedup_key": f"stalled:{tid}",
                        "source": "gmail",
                        "thread_key": f"gmail_thread:{tid}",
                        "expected_recipients": [recipient_match.group(0)],
                        "payload": {
                            "kind": "stalled_sent_thread",
                            "thread_id": tid,
                            "recipient": recipient_match.group(0),
                            "subject": str(last_msg.get("subject") or _gmail_header(last_msg, "Subject") or "")[:200],
                            "snippet": str(last_msg.get("snippet") or last_msg.get("messageText") or "")[:500],
                        },
                    }
                )
        cursors["stalled_check_ts"] = now_ts
    return deltas


def _parse_event_dt(raw: dict[str, Any] | None, tz: ZoneInfo) -> datetime | None:
    if not isinstance(raw, dict):
        return None
    dt_str = raw.get("dateTime")
    if not dt_str:
        return None
    try:
        parsed = datetime.fromisoformat(str(dt_str).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=tz)
    except ValueError:
        return None


def find_calendar_clashes(events: list[dict[str, Any]], tz: ZoneInfo) -> tuple[list[dict[str, Any]], list[tuple[datetime, datetime]]]:
    timed: list[dict[str, Any]] = []
    for ev in events:
        if not isinstance(ev, dict) or ev.get("status") == "cancelled":
            continue
        start = _parse_event_dt(ev.get("start"), tz)
        end = _parse_event_dt(ev.get("end"), tz)
        if not start or not end or end <= start:
            continue
        timed.append(
            {
                "id": str(ev.get("id") or ""),
                "summary": str(ev.get("summary") or "Untitled event")[:120],
                "start": start,
                "end": end,
                "attendees": [str(a.get("email") or "") for a in (ev.get("attendees") or []) if isinstance(a, dict) and a.get("email")][:6],
            }
        )
    timed.sort(key=lambda e: (e["start"], e["end"]))
    busy = [(e["start"], e["end"]) for e in timed]
    clashes: list[dict[str, Any]] = []
    for idx in range(len(timed) - 1):
        a, b = timed[idx], timed[idx + 1]
        if b["start"] < a["end"] and a["id"] and b["id"] and a["id"] != b["id"]:
            duration = b["end"] - b["start"]
            candidate = max(a["end"], b["end"])
            day_end = candidate.replace(hour=22, minute=0, second=0, microsecond=0)
            suggested_start = None
            while candidate + duration <= day_end:
                if not any(candidate < bs_end and candidate + duration > bs_start for bs_start, bs_end in busy):
                    suggested_start = candidate
                    break
                candidate += timedelta(minutes=30)
            clashes.append(
                {
                    "event_a": {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in a.items()},
                    "event_b": {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in b.items()},
                    "suggested_start": suggested_start.isoformat() if suggested_start else None,
                    "suggested_end": (suggested_start + duration).isoformat() if suggested_start else None,
                }
            )
    return clashes, busy


def _fetch_calendar_deltas(
    user_id: str,
    account_id: str | None,
    rules: list[dict[str, Any]],
    now: datetime,
    tz: ZoneInfo,
) -> list[dict[str, Any]]:
    deltas: list[dict[str, Any]] = []
    data = _exec_composio(
        user_id,
        account_id,
        "GOOGLECALENDAR_EVENTS_LIST",
        {
            "calendarId": "primary",
            "timeMin": now.isoformat(),
            "timeMax": (now + timedelta(hours=24)).isoformat(),
            "singleEvents": True,
            "orderBy": "startTime",
            "maxResults": 25,
        },
    )
    events = data.get("items") or []
    if not isinstance(events, list):
        return deltas

    clashes, busy = find_calendar_clashes(events, tz)
    for clash in clashes:
        a, b = clash["event_a"], clash["event_b"]
        recipients = list({*a.get("attendees", []), *b.get("attendees", [])})
        deltas.append(
            {
                "dedup_key": f"cal_clash:{a['id']}:{b['id']}:{a['start']}",
                "source": "calendar",
                "expected_recipients": recipients,
                "expected_event_ids": [a["id"], b["id"]],
                "payload": {"kind": "calendar_clash", **clash},
            }
        )

    # Dinner rescue (Calendar + Swiggy)
    dinner_rules = [r for r in rules if "swiggy" in r["sources"] and "calendar" in r["sources"]]
    local_now = now.astimezone(tz)
    local_hour = local_now.hour + local_now.minute / 60.0
    if dinner_rules and 18.5 <= local_hour <= 21.0:
        for rule in dinner_rules:
            cfg = rule.get("rule_config") or {}
            if cfg.get("weekdays_only", True) and local_now.weekday() >= 5:
                continue
            cutoff = float(cfg.get("after_hour") or 20.5)
            has_late = any(
                end.astimezone(tz).date() == local_now.date()
                and (end.astimezone(tz).hour + end.astimezone(tz).minute / 60.0) >= cutoff
                for _, end in busy
            )
            if has_late:
                deltas.append(
                    {
                        "dedup_key": f"dinner_rescue:{local_now.date().isoformat()}",
                        "source": "swiggy",
                        "rule_id": rule["id"],
                        "payload": {
                            "kind": "dinner_rescue",
                            "date": local_now.date().isoformat(),
                            "max_price": int(cfg.get("max_price") or 450),
                            "instruction": rule["instruction"],
                        },
                    }
                )
                break
    return deltas


def _fetch_github_deltas(
    user_id: str,
    account_id: str | None,
    rules: list[dict[str, Any]],
    cursors: dict[str, Any],
    now: datetime,
) -> list[dict[str, Any]]:
    deltas: list[dict[str, Any]] = []
    now_ts = int(now.timestamp())
    since_ts = int(cursors.get("github_ts") or (now_ts - 24 * 3600))
    gh_rules = [r for r in rules if "github" in r["sources"]]
    seen_prs: set[str] = set()

    for rule in gh_rules:
        cfg = rule.get("rule_config") or {}
        repos = cfg.get("repos") or ([cfg["repo"]] if cfg.get("repo") else _REPO_RE.findall(rule["instruction"]))
        sensitive_filter = bool(cfg.get("sensitive_paths") or _SENSITIVE_PR_RE.search(rule["instruction"]))
        for full_repo in repos[:3]:
            if "/" not in str(full_repo):
                continue
            owner, repo = str(full_repo).split("/", 1)
            prs_data = _exec_composio(
                user_id,
                account_id,
                "GITHUB_LIST_PULL_REQUESTS",
                {"owner": owner, "repo": repo, "state": "open", "sort": "updated", "direction": "desc", "per_page": 5},
            )
            pr_list = prs_data.get("items") or prs_data.get("pull_requests") or prs_data.get("details") or []
            if not isinstance(pr_list, list):
                continue
            for pr in pr_list:
                if not isinstance(pr, dict):
                    continue
                pr_num = pr.get("number")
                head_sha = str((pr.get("head") or {}).get("sha") or pr.get("updated_at") or "")
                updated_raw = pr.get("updated_at")
                if updated_raw:
                    with suppress(ValueError):
                        if datetime.fromisoformat(str(updated_raw).replace("Z", "+00:00")).timestamp() < since_ts:
                            continue
                dedup = f"gh_pr:{owner}/{repo}#{pr_num}:{head_sha[:8]}"
                if not pr_num or dedup in seen_prs:
                    continue
                seen_prs.add(dedup)
                files_data = _exec_composio(
                    user_id,
                    account_id,
                    "GITHUB_LIST_PULL_REQUESTS_FILES",
                    {"owner": owner, "repo": repo, "pull_number": int(pr_num), "per_page": 20},
                )
                file_items = files_data.get("items") or files_data.get("files") or files_data.get("details") or []
                changed = [
                    {"filename": str(f.get("filename") or ""), "patch": str(f.get("patch") or "")[:300]}
                    for f in (file_items if isinstance(file_items, list) else [])
                    if isinstance(f, dict)
                ]
                if sensitive_filter and not any(_SENSITIVE_PR_RE.search(f["filename"] + " " + f["patch"]) for f in changed):
                    continue
                deltas.append(
                    {
                        "dedup_key": dedup,
                        "source": "github",
                        "expected_github_target": {"owner": owner, "repo": repo, "issue_number": int(pr_num)},
                        "payload": {
                            "kind": "github_pr",
                            "owner": owner,
                            "repo": repo,
                            "pull_number": int(pr_num),
                            "title": str(pr.get("title") or "")[:200],
                            "author": str((pr.get("user") or {}).get("login") or ""),
                            "files": changed[:10],
                        },
                    }
                )
    cursors["github_ts"] = now_ts
    return deltas


def _fetch_firecrawl_deltas(
    rules: list[dict[str, Any]],
    cursors: dict[str, Any],
    now: datetime,
    tz: ZoneInfo,
    *,
    force: bool = False,
) -> list[dict[str, Any]]:
    if not firecrawl_is_configured():
        return []
    deltas: list[dict[str, Any]] = []
    now_ts = int(now.timestamp())
    today_str = now.astimezone(tz).date().isoformat()
    run_map = cursors.setdefault("firecrawl_runs", {})
    for rule in rules:
        if "firecrawl" not in rule["sources"]:
            continue
        cfg = rule.get("rule_config") or {}
        url = str(cfg.get("url") or "").strip()
        if not url:
            m = _URL_RE.search(rule["instruction"])
            url = m.group(0) if m else ""
        if not url:
            continue
        interval_sec = max(360, int(cfg.get("check_every_minutes") or 360)) * 60
        last_ts = int(run_map.get(str(rule["id"])) or 0)
        if not force and (now_ts - last_ts) < interval_sec:
            continue
        with suppress(Exception):
            markdown, final_url = firecrawl_scrape_url(url)
            run_map[str(rule["id"])] = now_ts
            deltas.append(
                {
                    "dedup_key": f"firecrawl:{rule['id']}:{today_str}",
                    "source": "firecrawl",
                    "rule_id": rule["id"],
                    "ephemeral_unless_matched": True,
                    "payload": {
                        "kind": "price_or_page_check",
                        "rule_title": rule["title"],
                        "target_condition": str(cfg.get("target_condition") or rule["instruction"]),
                        "url": final_url,
                        "markdown": markdown[:1800],
                    },
                }
            )
    return deltas


def _fetch_quiet_context_deltas(
    user_id: str,
    states: dict[str, dict[str, Any]],
    cursors: dict[str, Any],
    now: datetime,
) -> list[dict[str, Any]]:
    deltas: list[dict[str, Any]] = []
    now_ts = int(now.timestamp())
    if states.get("drive", {}).get("connected") or states.get("docs", {}).get("connected"):
        drive_acc = (states.get("drive") or states.get("docs") or {}).get("account_id")
        since_iso = datetime.fromtimestamp(int(cursors.get("drive_ts") or (now_ts - 3600)), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        with suppress(Exception):
            d_data = _exec_composio(
                user_id,
                drive_acc,
                "GOOGLEDRIVE_LIST_FILES",
                {"q": f"modifiedTime > '{since_iso}' and trashed = false", "pageSize": 5},
            )
            for f in (d_data.get("files") or d_data.get("items") or []):
                if isinstance(f, dict) and f.get("id"):
                    mod = str(f.get("modifiedTime") or "")[:16]
                    deltas.append(
                        {
                            "dedup_key": f"drive:{f['id']}:{mod}",
                            "source": "docs",
                            "payload": {"kind": "drive_file", "name": str(f.get("name") or "")[:160], "mimeType": f.get("mimeType"), "modifiedTime": mod},
                        }
                    )
            cursors["drive_ts"] = now_ts
    if states.get("slack", {}).get("connected"):
        slack_acc = states["slack"].get("account_id")
        slack_ts = float(cursors.get("slack_ts") or (now_ts - 3600))
        with suppress(Exception):
            s_data = _exec_composio(user_id, slack_acc, "SLACK_SEARCH_MESSAGES", {"query": "to:me", "sort": "timestamp", "sort_dir": "desc", "count": 5})
            matches = ((s_data.get("messages") or {}).get("matches") if isinstance(s_data.get("messages"), dict) else s_data.get("items")) or []
            for m in matches:
                if isinstance(m, dict) and float(m.get("ts") or 0) > slack_ts:
                    deltas.append(
                        {
                            "dedup_key": f"slack:{m['ts']}",
                            "source": "slack",
                            "payload": {"kind": "slack_mention", "channel": str((m.get("channel") or {}).get("name") or ""), "text": str(m.get("text") or "")[:400]},
                        }
                    )
            cursors["slack_ts"] = now_ts
    return deltas


def collect_user_deltas(
    user_id: str,
    composio_session_id: str | None,
    rules: list[dict[str, Any]],
    state_dict: dict[str, Any],
    *,
    force_firecrawl: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run enabled read-only sensors and return (raw_deltas, updated_cursors)."""
    cursors = json.loads(json.dumps(state_dict.get("cursors") or {}))
    now = datetime.now(UTC)
    tz = _safe_tz(state_dict.get("timezone"))
    active_rules = [r for r in rules if r.get("is_active")]
    if not active_rules:
        return [], cursors

    deltas: list[dict[str, Any]] = []
    needed_sources = {src for r in active_rules for src in r.get("sources", [])}

    if composio_is_configured() and composio_session_id:
        with suppress(Exception):
            session = restore_composio_session(composio_session_id)
            tool_states = get_tool_states(session, include_account=True)
            if "gmail" in needed_sources and tool_states.get("gmail", {}).get("connected"):
                acct = tool_states["gmail"]
                self_email = acct.get("account") if acct.get("account") and "@" in str(acct.get("account")) else cursors.get("gmail_email")
                with suppress(Exception):
                    deltas.extend(_fetch_gmail_deltas(user_id, acct.get("account_id"), cursors, now, self_email))
            if "calendar" in needed_sources and tool_states.get("calendar", {}).get("connected"):
                with suppress(Exception):
                    deltas.extend(_fetch_calendar_deltas(user_id, tool_states["calendar"].get("account_id"), active_rules, now, tz))
            if "github" in needed_sources and tool_states.get("github", {}).get("connected"):
                with suppress(Exception):
                    deltas.extend(_fetch_github_deltas(user_id, tool_states["github"].get("account_id"), active_rules, cursors, now))
            if needed_sources & {"docs", "drive", "slack"}:
                deltas.extend(_fetch_quiet_context_deltas(user_id, tool_states, cursors, now))

    if "firecrawl" in needed_sources:
        deltas.extend(_fetch_firecrawl_deltas(active_rules, cursors, now, tz, force=force_firecrawl))

    return deltas, cursors
