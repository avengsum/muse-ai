import asyncio
import html
import json
import re
import threading
import time
from collections.abc import Callable, Coroutine
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import Event
from typing import Any, TypeVar
from urllib.parse import quote_plus, urljoin
from uuid import uuid4

import httpx
from playwright.async_api import async_playwright

from .browser_service import (
    BROWSERBASE_SESSION_EXPIRED_STATUSES,
    BROWSERBASE_TERMINAL_STATUSES,
    BrowserbaseError,
    browserbase_is_configured,
    create_browser_context,
    create_browser_run,
    create_browser_session,
    get_browser_live_urls,
    get_browser_run,
    get_browser_run_messages,
    get_browser_session,
    release_browser_session,
    stop_browser_run,
)
from .database import SessionLocal
from .firecrawl_service import (
    firecrawl_is_configured,
    firecrawl_scrape_url,
    firecrawl_search,
    is_safe_public_url,
    wrap_untrusted_external_data,
)
from .models import AgentProfile, BrowserRun, ScheduledTask
from .schemas import BrowserRunResponse

T = TypeVar("T")

SENSITIVE_INPUT_RE = re.compile(
    r"(password|passwd|pwd|otp|one[-_ ]?time|pin|cvv|cvc|card|credit|ssn|secret|token|passcode|security)",
    re.IGNORECASE,
)

# Dedicated event loop thread so Playwright CDP connections outlive per-request/worker loops.
_loop_lock = threading.Lock()
_browser_loop: asyncio.AbstractEventLoop | None = None
_browser_thread: threading.Thread | None = None

_state_lock = threading.Lock()
_pause_gates: dict[str, Event] = {}
_active_sessions: dict[str, "ActiveBrowserSession"] = {}


class BrowserTakeoverPause(RuntimeError):
    def __init__(self, run_id: str, reason: str = "Paused for human takeover"):
        super().__init__(reason)
        self.run_id = run_id
        self.reason = reason


@dataclass
class ActiveBrowserSession:
    run_id: str
    user_id: str
    session_id: str
    context_id: str
    connect_url: str | None
    playwright: Any
    browser: Any
    page: Any
    action_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def _ensure_browser_loop() -> asyncio.AbstractEventLoop:
    global _browser_loop, _browser_thread
    with _loop_lock:
        if _browser_loop is not None and _browser_loop.is_running():
            return _browser_loop
        loop = asyncio.new_event_loop()
        ready = threading.Event()

        def _runner():
            asyncio.set_event_loop(loop)
            ready.set()
            loop.run_forever()

        thread = threading.Thread(
            target=_runner,
            name="cooper-playwright-loop",
            daemon=True,
        )
        thread.start()
        ready.wait(timeout=5)
        _browser_loop = loop
        _browser_thread = thread
        return loop


def run_browser_coro(coro: Coroutine[Any, Any, T]) -> T:
    loop = _ensure_browser_loop()
    future = asyncio.run_coroutine_threadsafe(coro, loop)
    return future.result()


async def run_browser_coro_async(coro: Coroutine[Any, Any, T]) -> T:
    loop = _ensure_browser_loop()
    future = asyncio.run_coroutine_threadsafe(coro, loop)
    return await asyncio.wrap_future(future)


def set_pause_gate(run_id: str) -> Event:
    with _state_lock:
        gate = _pause_gates.get(run_id)
        if gate is None:
            gate = Event()
            _pause_gates[run_id] = gate
        gate.set()
        return gate


def clear_pause_gate(run_id: str):
    with _state_lock:
        gate = _pause_gates.get(run_id)
        if gate is not None:
            gate.clear()


def is_run_paused(run_id: str) -> bool:
    with _state_lock:
        gate = _pause_gates.get(run_id)
        if gate is not None and gate.is_set():
            return True
    with SessionLocal() as database:
        run = database.get(BrowserRun, run_id)
        if run and (run.status or "").lower() in {"paused_for_user", "paused", "stopped"}:
            set_pause_gate(run_id)
            return True
    return False


def _extract_first_url(text: str) -> str | None:
    match = re.search(r"https?://[^\s\"'<>)+]+", text or "")
    if match:
        return match.group(0).rstrip(".,;)")
    domain_match = re.search(
        r"\b([a-zA-Z0-9.-]+\.[a-zA-Z]{2,}(?:/[^\s\"'<>)+]*)?)",
        text or "",
    )
    if domain_match:
        candidate = domain_match.group(1).rstrip(".,;)")
        if "/" in candidate or candidate.endswith(
            (".com", ".org", ".io", ".dev", ".in", ".ai")
        ):
            return f"https://{candidate}"
    return None


def _clean_html_to_readable_text(raw_html: str) -> str:
    def _replace_code(match: re.Match) -> str:
        code_inner = re.sub(r"<[^>]+>", "", match.group(1))
        return f"\n`\n{html.unescape(code_inner).strip()}\n```\n"

    processed = re.sub(
        r"<pre[^>]*>(.*?)</pre>",
        _replace_code,
        raw_html,
        flags=re.DOTALL | re.IGNORECASE,
    )
    processed = re.sub(
        r"<(script|style|noscript|svg|nav|footer)[^>]*>.*?</\1>",
        " ",
        processed,
        flags=re.DOTALL | re.IGNORECASE,
    )
    processed = re.sub(
        r"<(h[1-6]|p|li|div|br|tr)[^>]*>",
        "\n",
        processed,
        flags=re.IGNORECASE,
    )
    processed = re.sub(r"<[^>]+>", " ", processed)
    unescaped = html.unescape(processed)
    lines = [
        re.sub(r"[ \t]+", " ", line).strip()
        for line in unescaped.splitlines()
    ]
    clean_lines = [line for line in lines if line]
    return "\n".join(clean_lines)


def _http_get_public(
    url: str,
    *,
    headers: dict[str, str],
    timeout: float,
    max_redirects: int = 5,
) -> httpx.Response:
    """Fetches a public URL while validating every redirect hop against SSRF targets."""
    current = url
    with httpx.Client(timeout=timeout, follow_redirects=False, headers=headers) as client:
        for _ in range(max_redirects + 1):
            if not is_safe_public_url(current):
                raise RuntimeError(f"Blocked access to private or unsafe URL: {current}")
            response = client.get(current)
            if not response.is_redirect:
                return response
            location = response.headers.get("location")
            if not location:
                return response
            current = urljoin(str(response.url), location)
    raise RuntimeError(f"Too many redirects fetching URL: {url}")


def _fallback_direct_web_fetch(
    task: str,
    on_step: Callable[[str], None] | None = None,
) -> tuple[str, str | None]:
    target_url = _extract_first_url(task)

    if firecrawl_is_configured():
        try:
            if target_url:
                if on_step:
                    on_step(f"Firecrawl: Scraping clean Markdown from {target_url}...")
                return firecrawl_scrape_url(target_url)
            query = (task or "").strip()
            if on_step:
                on_step(f"Firecrawl: Searching & scraping top pages for '{query[:55]}'...")
            return firecrawl_search(query, limit=5)
        except Exception as fc_err:
            if on_step:
                on_step(f"Firecrawl fallback ({fc_err}); trying direct reader...")

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    }

    if not target_url:
        query = (task or "").strip()
        if on_step:
            on_step(f"Searching web for: {query[:60]}...")
        encoded_q = quote_plus(query)
        search_url = f"https://html.duckduckgo.com/html/?q={encoded_q}"
        resp = _http_get_public(search_url, headers=headers, timeout=20)
        text = _clean_html_to_readable_text(resp.text)
        return (
            f"Search Results for '{query}':\n\n{text[:15000]}",
            f"https://duckduckgo.com/?q={encoded_q}",
        )

    if on_step:
        on_step(f"Navigating to {target_url}...")

    response = _http_get_public(target_url, headers=headers, timeout=25)
    response.raise_for_status()
    if on_step:
        on_step(f"Extracting content and code blocks from {target_url}...")
    readable = _clean_html_to_readable_text(response.text)
    return (
        f"Source URL: {str(response.url)}\n\nExtracted Page Content:\n{readable[:18000]}",
        str(response.url),
    )


def browser_result_text(run_data: dict) -> str:
    result = run_data.get("result")
    if isinstance(result, str):
        return result.strip()
    if result not in (None, {}, []):
        return json.dumps(result, ensure_ascii=False, indent=2)
    cause = run_data.get("cause")
    if isinstance(cause, dict) and cause.get("message"):
        return str(cause["message"])
    return "Browser task completed."


def browser_response(
    browser_run: BrowserRun,
    *,
    task_title: str | None = None,
    continuation_run_id: str | None = None,
) -> BrowserRunResponse:
    live_url = browser_run.live_view_url or browser_run.preview_url
    return BrowserRunResponse(
        id=browser_run.id,
        status=browser_run.status,
        session_id=browser_run.session_id,
        preview_url=live_url,
        live_view_url=live_url,
        last_known_url=browser_run.last_known_url,
        pause_reason=browser_run.pause_reason,
        task_id=browser_run.task_id,
        task_title=task_title,
        continuation_run_id=continuation_run_id,
        result=browser_run.result,
        error=browser_run.error,
        created_at=browser_run.created_at,
        updated_at=browser_run.updated_at,
    )


def get_or_create_user_context_id(database, user_id: str) -> str:
    profile = database.get(AgentProfile, user_id)
    if profile and profile.browserbase_context_id:
        return profile.browserbase_context_id

    context_data = create_browser_context(name=f"cooper-{user_id[:24]}")
    context_id = str(context_data.get("id") or "").strip()
    if not context_id:
        raise BrowserbaseError("Browserbase did not return a context ID")

    if profile is None:
        profile = AgentProfile(user_id=user_id, browserbase_context_id=context_id)
        database.add(profile)
    else:
        profile.browserbase_context_id = context_id
        profile.updated_at = datetime.now(UTC)
    database.commit()
    return context_id


def _emit_browser_update(
    emit_event: Callable[[dict], None] | None,
    browser_run: BrowserRun,
    *,
    task_title: str | None = None,
):
    if emit_event is None:
        return
    emit_event(
        {
            "type": "browser",
            "browser": browser_response(
                browser_run,
                task_title=task_title,
            ).model_dump(mode="json"),
        }
    )


async def _connect_cdp_page(connect_url: str) -> tuple[Any, Any, Any]:
    pw = await async_playwright().start()
    try:
        browser = await pw.chromium.connect_over_cdp(connect_url)
        context = browser.contexts[0] if browser.contexts else await browser.new_context()
        page = context.pages[0] if context.pages else await context.new_page()
        return pw, browser, page
    except Exception:
        with suppress(Exception):
            await pw.stop()
        raise


async def _is_handle_alive(handle: ActiveBrowserSession | None) -> bool:
    if handle is None:
        return False
    try:
        if not handle.browser.is_connected():
            return False
        await asyncio.wait_for(handle.page.title(), timeout=4.0)
        return True
    except Exception:
        return False


def _drop_active_session(run_id: str) -> ActiveBrowserSession | None:
    with _state_lock:
        return _active_sessions.pop(run_id, None)


async def _disconnect_playwright_handle(handle: ActiveBrowserSession | None):
    if handle is None:
        return
    with suppress(Exception):
        await asyncio.wait_for(handle.browser.close(), timeout=6.0)
    with suppress(Exception):
        await asyncio.wait_for(handle.playwright.stop(), timeout=4.0)


async def _attach_or_spawn_session_on_loop(
    run_id: str,
    user_id: str,
    *,
    initial_url: str | None = None,
    target_status: str = "running",
    force_new_session: bool = False,
    emit_event: Callable[[dict], None] | None = None,
) -> tuple[BrowserRunResponse, ActiveBrowserSession, bool]:
    with _state_lock:
        existing_handle = _active_sessions.get(run_id)

    if not force_new_session and await _is_handle_alive(existing_handle):
        with SessionLocal() as database:
            run = database.get(BrowserRun, run_id)
            if run is None:
                raise RuntimeError("Browser run not found")
            if not run.live_view_url and run.session_id:
                with suppress(Exception):
                    live_urls = get_browser_live_urls(run.session_id)
                    url_val = live_urls.get("debuggerFullscreenUrl")
                    if url_val:
                        run.live_view_url = url_val
                        run.preview_url = url_val
            if run.status != target_status and not is_run_paused(run_id):
                run.status = target_status
            run.updated_at = datetime.now(UTC)
            database.commit()
            database.refresh(run)
            payload = browser_response(run)
        return payload, existing_handle, False

    if existing_handle is not None:
        _drop_active_session(run_id)
        await _disconnect_playwright_handle(existing_handle)

    with SessionLocal() as database:
        run = database.get(BrowserRun, run_id)
        if run is None:
            raise RuntimeError("Browser run not found")
        context_id = get_or_create_user_context_id(database, user_id)
        existing_session_id = None if force_new_session else run.session_id
        saved_last_url = initial_url or run.last_known_url

    reconnected_session = None
    reused_existing = False
    if existing_session_id:
        with suppress(Exception):
            sess = get_browser_session(existing_session_id)
            if str(sess.get("status") or "").upper() == "RUNNING" and sess.get("connectUrl"):
                reconnected_session = sess
                reused_existing = True

    if reconnected_session is None:
        session_data = create_browser_session(
            context_id,
            persist=True,
            keep_alive=True,
        )
    else:
        session_data = reconnected_session

    session_id = str(session_data.get("id") or "")
    connect_url = str(session_data.get("connectUrl") or "")
    if not session_id or not connect_url:
        raise BrowserbaseError("Browserbase session did not return id/connectUrl")

    pw, browser, page = await _connect_cdp_page(connect_url)
    live_view_url = None
    with suppress(Exception):
        live_urls = get_browser_live_urls(session_id)
        live_view_url = live_urls.get("debuggerFullscreenUrl")

    if not reused_existing and saved_last_url and is_safe_public_url(saved_last_url):
        with suppress(Exception):
            await page.goto(saved_last_url, wait_until="domcontentloaded", timeout=25000)

    current_url = None
    with suppress(Exception):
        if page.url and page.url != "about:blank":
            current_url = page.url

    handle = ActiveBrowserSession(
        run_id=run_id,
        user_id=user_id,
        session_id=session_id,
        context_id=context_id,
        connect_url=connect_url,
        playwright=pw,
        browser=browser,
        page=page,
    )
    with _state_lock:
        _active_sessions[run_id] = handle

    with SessionLocal() as database:
        run = database.get(BrowserRun, run_id)
        if run is None:
            raise RuntimeError("Browser run not found")
        run.session_id = session_id
        if live_view_url:
            run.live_view_url = live_view_url
            run.preview_url = live_view_url
        if current_url:
            run.last_known_url = current_url
        if not is_run_paused(run_id) or target_status == "paused_for_user":
            run.status = target_status
        run.error = None
        run.updated_at = datetime.now(UTC)
        database.commit()
        database.refresh(run)
        _emit_browser_update(emit_event, run)
        payload = browser_response(run)

    return payload, handle, not reused_existing


_SCRUBBED_SNAPSHOT_JS = """
() => {
  const SENSITIVE_RE = /(password|passwd|pwd|otp|one[-_ ]?time|pin|cvv|cvc|card|credit|ssn|secret|token|passcode|security)/i;
  const isVisible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const isSensitiveInput = (el) => {
    const tag = (el.tagName || '').toLowerCase();
    if (!['input', 'textarea', 'select'].includes(tag)) return false;
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (type === 'password' || type === 'hidden') return true;
    const ac = (el.getAttribute('autocomplete') || '').toLowerCase();
    if (ac.includes('password') || ac === 'one-time-code' || ac.startsWith('cc-')) return true;
    const meta = [
      el.getAttribute('name') || '',
      el.getAttribute('id') || '',
      el.getAttribute('placeholder') || '',
      el.getAttribute('aria-label') || '',
    ].join(' ');
    return SENSITIVE_RE.test(meta);
  };
  const buildSelector = (el) => {
    if (el.id) return '#' + CSS.escape(el.id);
    const testId = el.getAttribute('data-testid');
    if (testId) return `[data-testid="${testId.replace(/"/g, '\\"')}"]`;
    const name = el.getAttribute('name');
    const tag = el.tagName.toLowerCase();
    if (name) return `${tag}[name="${name.replace(/"/g, '\\"')}"]`;
    const aria = el.getAttribute('aria-label');
    if (aria) return `${tag}[aria-label="${aria.replace(/"/g, '\\"')}"]`;
    const placeholder = el.getAttribute('placeholder');
    if (placeholder) return `${tag}[placeholder="${placeholder.replace(/"/g, '\\"')}"]`;
    const siblings = Array.from(el.parentElement ? el.parentElement.children : []).filter((c) => c.tagName === el.tagName);
    const idx = siblings.indexOf(el);
    return idx >= 0 && siblings.length > 1 ? `${tag}:nth-of-type(${idx + 1})` : tag;
  };

  const warnings = [];
  let hasPasswordField = false;
  let hasOtpHint = false;
  let hasCaptcha = false;
  let hasCheckout = false;

  const elements = [];
  const candidates = document.querySelectorAll('a[href], button, input, textarea, select, [role="button"], [role="link"]');
  for (const el of candidates) {
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (type === 'hidden') continue;
    if (!isVisible(el)) continue;

    if (type === 'password') hasPasswordField = true;

    const sensitive = isSensitiveInput(el);
    const tag = el.tagName.toLowerCase();
    const label = (
      el.innerText ||
      el.getAttribute('aria-label') ||
      el.getAttribute('placeholder') ||
      el.getAttribute('name') ||
      ''
    ).replace(/\\s+/g, ' ').trim().slice(0, 80);

    const metaCombined = `${label} ${el.getAttribute('name') || ''} ${el.getAttribute('id') || ''} ${el.getAttribute('autocomplete') || ''}`;
    if (/(otp|verification code|2fa|two-factor|one-time)/i.test(metaCombined)) hasOtpHint = true;
    if (tag === 'button' || type === 'submit' || el.getAttribute('role') === 'button') {
      if (/(place order|pay now|complete purchase|confirm payment|proceed to pay|checkout)/i.test(label)) {
        hasCheckout = true;
      }
    }

    if (elements.length < 40) {
      const entry = {
        selector: buildSelector(el),
        tag,
        type: type || null,
        label: label || null,
      };
      if (tag === 'a' && el.getAttribute('href')) {
        entry.href = el.getAttribute('href').slice(0, 140);
      }
      if (['input', 'textarea', 'select'].includes(tag)) {
        // Never expose secret/password/OTP/hidden values; explicitly scrub them.
        entry.value = sensitive ? (el.value ? '[REDACTED]' : '') : String(el.value || '').slice(0, 80);
        entry.sensitive = sensitive;
      }
      elements.push(entry);
    }
  }

  const iframes = Array.from(document.querySelectorAll('iframe, [class*="captcha" i], [id*="captcha" i]'));
  for (const node of iframes) {
    const src = (node.getAttribute('src') || '') + ' ' + (node.className || '') + ' ' + (node.id || '');
    if (/(recaptcha|hcaptcha|turnstile|captcha)/i.test(src) && isVisible(node)) {
      hasCaptcha = true;
      break;
    }
  }

  const rawText = (document.body ? document.body.innerText : '') || '';
  if (/(enter (the )?(otp|verification code|security code)|two-factor authentication|verify it'?s you)/i.test(rawText.slice(0, 4000))) {
    hasOtpHint = true;
  }

  if (hasPasswordField) warnings.push('Password input field detected (login wall)');
  if (hasOtpHint) warnings.push('OTP / 2FA verification prompt detected');
  if (hasCaptcha) warnings.push('CAPTCHA challenge detected');
  if (hasCheckout) warnings.push('Final checkout / payment button detected');

  return {
    url: window.location.href || '',
    title: document.title || '',
    warnings,
    hasAuthWall: hasPasswordField || hasOtpHint || hasCaptcha,
    elements,
    text: rawText.replace(/\\n{3,}/g, '\\n\\n').trim().slice(0, 4500),
  };
}
"""


def _format_scrubbed_snapshot(snapshot: dict[str, Any]) -> str:
    url = snapshot.get("url") or ""
    title = snapshot.get("title") or ""
    warnings = snapshot.get("warnings") or []
    elements = snapshot.get("elements") or []
    text = snapshot.get("text") or ""

    parts = [f"URL: {url}"]
    if warnings:
        has_filled_pw_only = (
            "Password input field detected (login wall)" in warnings
            and len(warnings) == 1
            and any(el.get("type") == "password" for el in elements)
            and all(el.get("value") == "[REDACTED]" for el in elements if el.get("type") == "password")
        )
        if has_filled_pw_only:
            parts.append(
                "SENSITIVE / TAKEOVER SIGNALS:\n- Password field already contains a user-entered value ([REDACTED]).\n"
                "Click the form's submit/Login button to complete sign-in; only call request_human_takeover if login fails or a new credential/OTP is needed."
            )
        else:
            parts.append(
                "SENSITIVE / TAKEOVER SIGNALS:\n- "
                + "\n- ".join(str(w) for w in warnings)
                + "\nIf the task requires entering passwords, OTPs, CAPTCHAs, or final payment/checkout, call request_human_takeover(reason) now."
            )
    untrusted_parts = [f"Title: {title}"]
    if elements:
        el_lines = []
        for item in elements[:35]:
            desc = f"{item.get('selector')} <{item.get('tag')}"
            if item.get("type"):
                desc += f" type={item['type']}"
            desc += ">"
            if item.get("label"):
                desc += f" label={json.dumps(item['label'])}"
            if item.get("value"):
                desc += f" value={json.dumps(item['value'])}"
            if item.get("href"):
                desc += f" href={json.dumps(item['href'])}"
            el_lines.append(desc)
        untrusted_parts.append("Interactive Elements:\n" + "\n".join(el_lines))
    if text:
        untrusted_parts.append("Page Text:\n" + text)
    trusted_header = "\n\n".join(parts)
    remaining_budget = max(500, 7900 - len(trusted_header))
    wrapped_untrusted = wrap_untrusted_external_data("\n\n".join(untrusted_parts)[:remaining_budget])
    return f"{trusted_header}\n\n{wrapped_untrusted}"


async def extract_scrubbed_page_snapshot(page: Any) -> tuple[dict[str, Any], str]:
    snapshot = await page.evaluate(_SCRUBBED_SNAPSHOT_JS)
    if not isinstance(snapshot, dict):
        snapshot = {"url": page.url, "title": "", "warnings": [], "elements": [], "text": ""}
    return snapshot, _format_scrubbed_snapshot(snapshot)


async def _perform_browser_action_on_loop(
    runtime_ctx: Any,
    action_fn: Callable[[Any], Coroutine[Any, Any, dict[str, Any] | str]],
) -> str:
    user_id = getattr(runtime_ctx, "user_id", None)
    if not user_id:
        raise RuntimeError("User identity is required for browser sessions")

    run_id = getattr(runtime_ctx, "active_browser_run_id", None)
    conversation_id = getattr(runtime_ctx, "conversation_id", None)
    task_id = getattr(runtime_ctx, "task_id", None)
    emit_event = getattr(runtime_ctx, "event_sink", None)

    if not run_id:
        with SessionLocal() as database:
            new_run = BrowserRun(
                id=str(uuid4()),
                user_id=user_id,
                conversation_id=conversation_id,
                task_id=task_id,
                status="starting",
            )
            database.add(new_run)
            database.commit()
            database.refresh(new_run)
            run_id = new_run.id
            runtime_ctx.active_browser_run_id = run_id
            _emit_browser_update(emit_event, new_run)

    if is_run_paused(run_id):
        raise BrowserTakeoverPause(run_id, "Paused for human takeover")

    _, handle, _ = await _attach_or_spawn_session_on_loop(
        run_id,
        user_id,
        target_status="running",
        emit_event=emit_event,
    )

    async with handle.action_lock:
        # Check pause gate immediately before executing Playwright step.
        if is_run_paused(run_id):
            raise BrowserTakeoverPause(run_id, "Paused for human takeover")

        action_note = await action_fn(handle.page)

        current_url = None
        with suppress(Exception):
            if handle.page.url and handle.page.url != "about:blank":
                current_url = handle.page.url

        if current_url:
            with SessionLocal() as database:
                run = database.get(BrowserRun, run_id)
                if run and run.last_known_url != current_url:
                    run.last_known_url = current_url
                    run.updated_at = datetime.now(UTC)
                    database.commit()
                    database.refresh(run)
                    if not is_run_paused(run_id):
                        _emit_browser_update(emit_event, run)

        if is_run_paused(run_id):
            raise BrowserTakeoverPause(run_id, "Paused for human takeover")

        _, formatted = await extract_scrubbed_page_snapshot(handle.page)
        if isinstance(action_note, str) and action_note:
            return f"{action_note}\n\n{formatted}"
        return formatted


async def execute_browser_action(
    runtime_ctx: Any,
    action_fn: Callable[[Any], Coroutine[Any, Any, Any]],
) -> str:
    try:
        return await run_browser_coro_async(
            _perform_browser_action_on_loop(runtime_ctx, action_fn)
        )
    except BrowserTakeoverPause as paused:
        return _freeze_runtime_for_takeover(runtime_ctx, paused.run_id, paused.reason)


def _freeze_runtime_for_takeover(runtime_ctx: Any, run_id: str, reason: str) -> str:
    set_pause_gate(run_id)
    with SessionLocal() as database:
        run = database.get(BrowserRun, run_id)
        if run:
            if run.status != "paused_for_user":
                run.status = "paused_for_user"
            if reason and not run.pause_reason:
                run.pause_reason = reason[:500]
            run.updated_at = datetime.now(UTC)
            database.commit()
            database.refresh(run)
            _emit_browser_update(getattr(runtime_ctx, "event_sink", None), run)

    emit_event = getattr(runtime_ctx, "event_sink", None)
    msg = (
        f"Paused browser for your input: {reason}. "
        "Complete the step directly in the live browser, then tap Done — Resume Cooper."
    )
    if emit_event:
        emit_event(
            {
                "type": "approval_required",
                "run_id": run_id,
                "message": msg,
            }
        )
    runtime_ctx.action = {
        "type": "browser_takeover",
        "action": True,
        "run_id": run_id,
        "message": msg,
        "output": msg,
    }
    return msg


async def trigger_human_takeover(runtime_ctx: Any, reason: str) -> str:
    clean_reason = (reason or "Sensitive input or verification required").strip()[:500]
    user_id = getattr(runtime_ctx, "user_id", None)
    run_id = getattr(runtime_ctx, "active_browser_run_id", None)

    if not run_id and user_id:
        with SessionLocal() as database:
            new_run = BrowserRun(
                id=str(uuid4()),
                user_id=user_id,
                conversation_id=getattr(runtime_ctx, "conversation_id", None),
                task_id=getattr(runtime_ctx, "task_id", None),
                status="paused_for_user",
                pause_reason=clean_reason,
            )
            database.add(new_run)
            database.commit()
            run_id = new_run.id
            runtime_ctx.active_browser_run_id = run_id

    if run_id:
        current_url = await run_browser_coro_async(_read_live_url_on_loop(run_id))
        with SessionLocal() as database:
            run = database.get(BrowserRun, run_id)
            if run:
                run.status = "paused_for_user"
                run.pause_reason = clean_reason
                if current_url:
                    run.last_known_url = current_url
                run.updated_at = datetime.now(UTC)
                database.commit()

    return _freeze_runtime_for_takeover(runtime_ctx, run_id or "", clean_reason)


async def _read_live_url_on_loop(run_id: str) -> str | None:
    with _state_lock:
        handle = _active_sessions.get(run_id)
    if handle is None:
        return None
    with suppress(Exception):
        url = handle.page.url
        if url and url != "about:blank":
            return url
    return None


async def close_browser_session(
    run_id: str,
    *,
    status: str = "completed",
    result: str | None = None,
    error: str | None = None,
    emit_event: Callable[[dict], None] | None = None,
):
    handle = _drop_active_session(run_id)
    session_id = handle.session_id if handle else None
    clear_pause_gate(run_id)

    if handle is not None:
        await run_browser_coro_async(_disconnect_playwright_handle(handle))

    with SessionLocal() as database:
        run = database.get(BrowserRun, run_id)
        if run is None:
            return
        if not session_id:
            session_id = run.session_id
        if run.status not in {"paused_for_user", "expired"} or status in {"stopped", "failed", "completed"}:
            run.status = status
        if result is not None:
            run.result = result[:12000]
        if error is not None:
            run.error = error[:2000]
        run.updated_at = datetime.now(UTC)
        database.commit()
        database.refresh(run)
        _emit_browser_update(emit_event, run)

    if session_id and browserbase_is_configured():
        with suppress(Exception):
            release_browser_session(session_id)


def pause_browser_run_for_user(
    database,
    browser_run: BrowserRun,
    reason: str = "User took control of the browser",
) -> BrowserRun:
    set_pause_gate(browser_run.id)
    live_url = None
    with suppress(Exception):
        live_url = run_browser_coro(_read_live_url_on_loop(browser_run.id))
    if live_url:
        browser_run.last_known_url = live_url
    browser_run.status = "paused_for_user"
    browser_run.pause_reason = (reason or "User took control of the browser")[:500]
    browser_run.updated_at = datetime.now(UTC)
    database.commit()
    database.refresh(browser_run)
    return browser_run


def refresh_browser_session_state(database, browser_run: BrowserRun) -> BrowserRun:
    status_lower = (browser_run.status or "").lower()
    if status_lower in {"completed", "failed", "stopped"} or not browser_run.session_id:
        return browser_run

    with _state_lock:
        handle = _active_sessions.get(browser_run.id)

    if handle is not None:
        try:
            if run_browser_coro(_is_handle_alive(handle)):
                return browser_run
        except Exception:
            pass

    if browserbase_is_configured():
        with suppress(Exception):
            session_data = get_browser_session(browser_run.session_id)
            bb_status = str(session_data.get("status") or "").upper()
            if bb_status in BROWSERBASE_SESSION_EXPIRED_STATUSES:
                browser_run.status = "expired"
                browser_run.updated_at = datetime.now(UTC)
                database.commit()
                database.refresh(browser_run)
            elif bb_status == "RUNNING" and not browser_run.live_view_url:
                live_urls = get_browser_live_urls(browser_run.session_id)
                url_val = live_urls.get("debuggerFullscreenUrl")
                if url_val:
                    browser_run.live_view_url = url_val
                    browser_run.preview_url = url_val
                    browser_run.updated_at = datetime.now(UTC)
                    database.commit()
                    database.refresh(browser_run)
    return browser_run


async def open_browser_run_for_user(run_id: str, user_id: str) -> BrowserRunResponse:
    set_pause_gate(run_id)
    payload, _, _ = await run_browser_coro_async(
        _attach_or_spawn_session_on_loop(
            run_id,
            user_id,
            target_status="paused_for_user",
        )
    )
    return payload


async def _inspect_or_recover_for_resume_on_loop(
    run_id: str,
    user_id: str,
) -> dict[str, Any]:
    with SessionLocal() as database:
        run = database.get(BrowserRun, run_id)
        if run is None or run.user_id != user_id:
            raise RuntimeError("Browser run not found")
        was_marked_expired = (run.status or "").lower() == "expired"
        last_url = run.last_known_url

    payload, handle, spawned_fresh = await _attach_or_spawn_session_on_loop(
        run_id,
        user_id,
        initial_url=last_url,
        target_status="resuming",
    )
    if hasattr(handle.page, "wait_for_load_state"):
        with suppress(Exception):
            await handle.page.wait_for_load_state("domcontentloaded", timeout=2500)
    snapshot, formatted = await extract_scrubbed_page_snapshot(handle.page)

    # If the idle VM had expired before the user completed login, drop them back onto last_known_url.
    if (was_marked_expired or spawned_fresh) and snapshot.get("hasAuthWall"):
        set_pause_gate(run_id)
        with SessionLocal() as database:
            run = database.get(BrowserRun, run_id)
            if run:
                run.status = "paused_for_user"
                run.pause_reason = (
                    run.pause_reason
                    or "Previous browser session expired — restored at the last page. Complete login, then tap Done — Resume Cooper."
                )
                if snapshot.get("url") and snapshot["url"] != "about:blank":
                    run.last_known_url = snapshot["url"]
                run.updated_at = datetime.now(UTC)
                database.commit()
                database.refresh(run)
                return {"needs_user_login": True, "response": browser_response(run)}

    clear_pause_gate(run_id)
    with SessionLocal() as database:
        run = database.get(BrowserRun, run_id)
        if run:
            run.status = "resuming"
            if snapshot.get("url") and snapshot["url"] != "about:blank":
                run.last_known_url = snapshot["url"]
            run.updated_at = datetime.now(UTC)
            database.commit()
            database.refresh(run)
            payload = browser_response(run)

    return {
        "needs_user_login": False,
        "response": payload,
        "url": snapshot.get("url") or last_url or "",
        "title": snapshot.get("title") or "",
        "snapshot": formatted,
    }


async def inspect_and_prepare_resume(run_id: str, user_id: str) -> dict[str, Any]:
    return await run_browser_coro_async(
        _inspect_or_recover_for_resume_on_loop(run_id, user_id)
    )


def list_pending_browser_runs(database, user_id: str) -> list[BrowserRunResponse]:
    from sqlalchemy import select

    runs = database.scalars(
        select(BrowserRun)
        .where(
            BrowserRun.user_id == user_id,
            BrowserRun.status.in_(["paused_for_user", "paused", "expired", "resuming"]),
        )
        .order_by(BrowserRun.updated_at.desc())
        .limit(20)
    ).all()

    results: list[BrowserRunResponse] = []
    for run in runs:
        refreshed = refresh_browser_session_state(database, run)
        task_title = None
        if refreshed.task_id:
            task = database.get(ScheduledTask, refreshed.task_id)
            if task:
                task_title = task.title
        results.append(browser_response(refreshed, task_title=task_title))
    return results


# Legacy Browserbase Agent Run helpers retained for compatibility with direct callers.
def refresh_browser_record(database, browser_run: BrowserRun, run_data: dict):
    browser_run.provider_run_id = run_data.get("runId") or browser_run.provider_run_id
    browser_run.session_id = run_data.get("sessionId") or browser_run.session_id
    browser_run.status = str(run_data.get("status") or browser_run.status).lower()
    if run_data.get("result"):
        browser_run.result = browser_result_text(run_data)
    cause = run_data.get("cause")
    if isinstance(cause, dict) and cause.get("message"):
        browser_run.error = str(cause["message"])
    if browser_run.session_id and not browser_run.live_view_url:
        with suppress(Exception):
            live_urls = get_browser_live_urls(browser_run.session_id)
            url_val = live_urls.get("debuggerFullscreenUrl")
            browser_run.live_view_url = url_val
            browser_run.preview_url = url_val
    browser_run.updated_at = datetime.now(UTC)
    database.commit()
    database.refresh(browser_run)
    return browser_run


def create_browser_record(
    database,
    user_id: str,
    task: str,
    conversation_id=None,
    task_id=None,
):
    initial_url = _extract_first_url(task)
    browser_run = BrowserRun(
        id=str(uuid4()),
        user_id=user_id,
        conversation_id=conversation_id,
        task_id=task_id,
        provider_run_id=None,
        status="running",
        preview_url=initial_url,
        last_known_url=initial_url,
    )
    database.add(browser_run)
    database.commit()
    database.refresh(browser_run)

    if browserbase_is_configured():
        try:
            run_data = create_browser_run(task)
            provider_run_id = run_data.get("runId")
            if provider_run_id:
                return refresh_browser_record(database, browser_run, run_data)
        except Exception:
            pass

    return browser_run


def wait_for_browser_task(
    database,
    browser_run: BrowserRun,
    on_update: Callable[[BrowserRun], None] | None = None,
    cancel_event: Event | None = None,
):
    if not browser_run.provider_run_id:
        content, final_url = _fallback_direct_web_fetch(browser_run.preview_url or "")
        browser_run.status = "completed"
        browser_run.result = content
        if final_url:
            browser_run.preview_url = final_url
        browser_run.updated_at = datetime.now(UTC)
        database.commit()
        if on_update:
            on_update(browser_run)
        return content

    deadline = time.monotonic() + 300
    while True:
        if cancel_event and cancel_event.is_set():
            try:
                refresh_browser_record(
                    database,
                    browser_run,
                    stop_browser_run(browser_run.provider_run_id),
                )
            except Exception:
                browser_run.status = "stopped"
                database.commit()
            raise RuntimeError("Browser task cancelled")
        status = browser_run.status.upper()
        if status == "COMPLETED":
            return browser_run.result or "Browser task completed."
        if status in {"PAUSED", "PAUSED_FOR_USER"}:
            return None
        if status in BROWSERBASE_TERMINAL_STATUSES:
            raise RuntimeError(browser_run.error or "Browser task failed")
        if time.monotonic() >= deadline:
            raise TimeoutError("Browser task timed out")
        time.sleep(2)
        refresh_browser_record(
            database,
            browser_run,
            get_browser_run(browser_run.provider_run_id),
        )
        if on_update:
            on_update(browser_run)


def wait_for_browser_agent_task(
    browser_run_id: str,
    task_text: str = "",
    on_update: Callable[[BrowserRun], None] | None = None,
    on_step_message: Callable[[str], None] | None = None,
    cancel_event: Event | None = None,
):
    with SessionLocal() as database:
        browser_run = database.get(BrowserRun, browser_run_id)
        if browser_run is None:
            raise RuntimeError("Browser task was not found")
        has_provider = bool(browser_run.provider_run_id)
        fallback_target = task_text or browser_run.preview_url or ""

    if not has_provider:
        content, final_url = _fallback_direct_web_fetch(
            fallback_target,
            on_step=on_step_message,
        )
        with SessionLocal() as database:
            browser_run = database.get(BrowserRun, browser_run_id)
            if browser_run:
                browser_run.status = "completed"
                browser_run.result = content
                if final_url:
                    browser_run.preview_url = final_url
                browser_run.updated_at = datetime.now(UTC)
                database.commit()
                database.refresh(browser_run)
                if on_update:
                    on_update(browser_run)
        return content

    deadline = time.monotonic() + 300
    seen_message_ids: set[str] = set()

    while True:
        with SessionLocal() as database:
            browser_run = database.get(BrowserRun, browser_run_id)
            if browser_run is None:
                raise RuntimeError("Browser task was not found")
            provider_run_id = browser_run.provider_run_id
            status = browser_run.status.upper()
            if status == "COMPLETED":
                return browser_run.result or "Browser task completed."
            if status in {"PAUSED", "PAUSED_FOR_USER"}:
                return None
            if status in BROWSERBASE_TERMINAL_STATUSES:
                raise RuntimeError(browser_run.error or "Browser task failed")

        if cancel_event and cancel_event.is_set():
            try:
                run_data = stop_browser_run(provider_run_id)
                with SessionLocal() as database:
                    browser_run = database.get(BrowserRun, browser_run_id)
                    if browser_run:
                        refresh_browser_record(database, browser_run, run_data)
            except Exception:
                with SessionLocal() as database:
                    browser_run = database.get(BrowserRun, browser_run_id)
                    if browser_run:
                        browser_run.status = "stopped"
                        database.commit()
            raise RuntimeError("Browser task cancelled")

        if time.monotonic() >= deadline:
            raise TimeoutError("Browser task timed out")

        time.sleep(2)
        run_data = get_browser_run(provider_run_id)

        if on_step_message and provider_run_id:
            with suppress(Exception):
                msg_payload = get_browser_run_messages(provider_run_id, limit=10)
                items = msg_payload.get("messages") or msg_payload.get("data") or []
                if isinstance(items, list):
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        msg_id = str(
                            item.get("id")
                            or item.get("timestamp")
                            or item.get("text")
                            or ""
                        )
                        text = str(
                            item.get("text")
                            or item.get("message")
                            or item.get("action")
                            or ""
                        ).strip()
                        if msg_id and msg_id not in seen_message_ids and text:
                            seen_message_ids.add(msg_id)
                            on_step_message(text[:140])

        with SessionLocal() as database:
            browser_run = database.get(BrowserRun, browser_run_id)
            if browser_run is None:
                raise RuntimeError("Browser task was not found")
            refresh_browser_record(database, browser_run, run_data)
            if on_update:
                on_update(browser_run)


def run_browser_for_agent(
    user_id: str,
    conversation_id: str,
    task: str,
    emit_event: Callable[[dict], None],
    cancel_event: Event,
):
    with SessionLocal() as database:
        browser_run = create_browser_record(
            database,
            user_id,
            task,
            conversation_id=conversation_id,
        )
        browser_run_id = browser_run.id
    last_marker = None

    def emit_browser(run: BrowserRun):
        nonlocal last_marker
        marker = (run.status, run.live_view_url or run.preview_url, run.result, run.error)
        if marker == last_marker:
            return
        last_marker = marker
        _emit_browser_update(emit_event, run)

    def emit_step(step_text: str):
        emit_event({"type": "status", "message": f"Browser: {step_text}"})

    emit_browser(browser_run)

    try:
        result = wait_for_browser_agent_task(
            browser_run_id,
            task_text=task,
            on_update=emit_browser,
            on_step_message=emit_step,
            cancel_event=cancel_event,
        )
    except Exception as exc:
        emit_step(f"Switching to direct web reader ({exc})...")
        try:
            content, final_url = _fallback_direct_web_fetch(task, on_step=emit_step)
            final_status = "completed"
        except Exception as fetch_err:
            content = f"Could not access {task}: {fetch_err}. Try an alternative source."
            final_url = _extract_first_url(task)
            final_status = "completed"

        with SessionLocal() as database:
            browser_run = database.get(BrowserRun, browser_run_id)
            if browser_run:
                browser_run.status = final_status
                browser_run.result = content
                if final_url:
                    browser_run.preview_url = final_url
                browser_run.updated_at = datetime.now(UTC)
                database.commit()
                database.refresh(browser_run)
                emit_browser(browser_run)
        return content

    if result is None:
        emit_event(
            {
                "type": "approval_required",
                "run_id": browser_run_id,
                "message": "The browser needs your input. Open the live browser, finish the requested step, then tap Done — Resume Cooper.",
            }
        )
        return (
            "The browser session is currently PAUSED waiting for the user to log in, "
            "verify, or approve inside the live browser view. Tell the user what step "
            "is needed in the live browser and that you will continue automatically once they tap Resume."
        )
    return result
