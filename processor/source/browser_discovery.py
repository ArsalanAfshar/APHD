from __future__ import annotations

import ctypes
import os
import re
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin

from processor.source.discovery import DiscoveryConfig, _video_url
from processor.source.pornhub import SourceRejected

AGE_MARKER = re.compile(
    r"(?:18\s*\+|18\s+or\s+older|over\s+18|über\s+18|18\s+years?\s+old|18\s+jahre\s+alt|"
    r"age\s+verification|age\s+confirmation|verify\s+your\s+age|confirm\s+your\s+age|"
    r"must\s+be\s+(?:at\s+least\s+)?18|are\s+you\s+18|volljährig)",
    re.IGNORECASE,
)
AGE_ACTION = re.compile(
    r"(?:\bi\s+am\b|\bi'm\b|\byes\b|\bja\b|\benter\b|\bweiter\b|\bcontinue\b|\bconfirm\b|"
    r"\bbestätigen\b|\bagree\b|\baccept\b|\bakzeptieren\b|\bentrar\b|\bentrer\b|"
    r"18\s*\+|over\s+18|über\s+18|18\s+years?\s+old|18\s+jahre\s+alt|legal\s+age|volljährig)",
    re.IGNORECASE,
)
AGE_EXPLICIT_ACTION = re.compile(
    r"(?:\bi\s+am\b.{0,32}(?:18|adult|legal)|\bi'm\b.{0,32}(?:18|adult|legal)|"
    r"18\s*\+|over\s+18|über\s+18|18\s+years?\s+old|18\s+jahre\s+alt|legal\s+age|volljährig)",
    re.IGNORECASE,
)
AGE_CONTROL_SELECTOR = (
    "button, a, input[type=button], input[type=submit], input[type=checkbox], "
    "[role=button], [onclick], [tabindex]"
)


def default_browser_profile_dir() -> Path:
    """Retained for compatibility; discovery no longer uses a persistent profile."""
    configured = os.environ.get("PH_BROWSER_PROFILE_DIR", "").strip()
    if configured:
        return Path(configured).expanduser()
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
    return base / "APHD" / "DiscoveryChromeProfile"


def _confirm_age_in_private_dialog(prompt: str) -> bool:
    """Show only the detected age-gate sentence in a local dialog, never the webpage."""
    if os.name != "nt":
        print("Age confirmation is required, but the private Windows confirmation dialog is unavailable.")
        return False
    message = (
        f'The page age-confirmation message says: "{prompt[:280]}"\n\n'
        "Continue only if you are legally an adult. The website stays hidden; only this dialog is shown."
    )
    result = ctypes.windll.user32.MessageBoxW(
        None,
        message,
        "APHD URL discovery — age confirmation",
        0x00000004 | 0x00000030 | 0x00000100,  # YES/NO, warning icon, default NO
    )
    return result == 6  # IDYES


def _inspect_age_gate(page) -> tuple[bool, list[tuple[int, int, str]], str]:
    """Find the age notice and its explicit action across the page's frames."""
    script = f"""() => {{
      const body = document.body?.innerText || '';
      const selectors = {AGE_CONTROL_SELECTOR!r};
      const semanticSelector = 'button, a, input[type=button], input[type=submit], input[type=checkbox], [role=button]';
      const all = [...document.querySelectorAll('*')];
      const controls = all.map((el, index) => {{
        const style = getComputedStyle(el), rect = el.getBoundingClientRect();
        if (style.visibility === 'hidden' || style.display === 'none' || rect.width <= 0 || rect.height <= 0) return null;
        const semantic = el.matches(semanticSelector), custom = el.matches('[onclick], [tabindex]'), pointer = style.cursor === 'pointer';
        if (!el.matches(selectors) && !pointer) return null;
        const labels = el.labels ? [...el.labels].map(label => label.innerText || '').join(' ') : '';
        const text = [el.innerText, el.value, el.getAttribute('aria-label'), el.getAttribute('title'), labels,
          el.getAttribute('name'), el.id, el.getAttribute('data-testid')].filter(Boolean).join(' ').trim();
        let depth = 0;
        for (let node = el; node; node = node.parentElement) depth++;
        return {{index, label: text, semantic, custom, pointer, depth}};
      }}).filter(Boolean);
      return {{body, controls}};
    }}"""
    frames = list(getattr(page, "frames", [page])) or [page]
    gate_message = ""
    candidates: dict[tuple[int, str], tuple[int, int, str]] = {}
    candidate_scores: dict[tuple[int, str], int] = {}
    candidate_semantic: dict[tuple[int, str], bool] = {}
    for frame_index, frame in enumerate(frames):
        try:
            state = frame.evaluate(script)
        except Exception:
            continue
        if not isinstance(state, dict):
            continue
        body = str(state.get("body", ""))
        marker = AGE_MARKER.search(body)
        if marker and not gate_message:
            sentences = re.split(r"(?<=[.!?])\s+|[\r\n]+", body)
            gate_message = next((sentence.strip() for sentence in sentences if AGE_MARKER.search(sentence)), marker.group(0))
        for item in state.get("controls", []):
            if not isinstance(item, dict):
                continue
            label = re.sub(r"\\s+", " ", str(item.get("label", ""))).strip()
            index = item.get("index")
            if not isinstance(index, int) or not AGE_ACTION.search(label):
                continue
            key = (frame_index, label.casefold())
            score = int(bool(item.get("semantic"))) * 100 + int(bool(item.get("pointer"))) * 10 + int(item.get("depth", 0))
            if score > candidate_scores.get(key, -1):
                candidates[key] = (frame_index, index, label)
                candidate_scores[key] = score
                candidate_semantic[key] = bool(item.get("semantic"))
    actions = list(candidates.values())
    explicit = [action for action in actions if AGE_EXPLICIT_ACTION.search(action[2])]
    semantic = [action for key, action in candidates.items() if candidate_semantic[key]]
    if len(explicit) == 1:
        actions = explicit
    elif len(semantic) == 1:
        actions = semantic
    return bool(gate_message), actions, gate_message


def _block_visual_media(route) -> None:
    if route.request.resource_type in {"image", "media"}:
        route.abort()
    else:
        route.continue_()


def discover_with_chromium(
    config: DiscoveryConfig,
    *,
    profile_dir: Path | None = None,
    age_wait_seconds: int = 180,
    age_confirm: Callable[[str], bool] | None = None,
) -> list[str]:
    """Collect only listing URLs in hidden Chrome; never expose page imagery on screen."""
    del profile_dir  # No personal or persistent browser profile is used.
    config.validate()
    if not 1 <= age_wait_seconds <= 600:
        raise ValueError("CHROME_AGE_WAIT_SECONDS must be between 1 and 600")

    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        raise RuntimeError("Playwright is missing; use scripts\\discover-submit.cmd to install it") from error

    seen: set[str] = set()
    urls: list[str] = []
    confirm = age_confirm or _confirm_age_in_private_dialog
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
        except PlaywrightError as error:
            raise RuntimeError("Could not start headless Google Chrome; install Chrome and retry") from error
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        context.route("**/*", _block_visual_media)
        try:
            page = context.new_page()
            per_listing_limit = max(1, (config.max_scan + len(config.discovery_urls) - 1) // len(config.discovery_urls))
            for listing_url in config.discovery_urls:
                if len(urls) >= config.max_scan:
                    break
                try:
                    response = page.goto(listing_url, wait_until="domcontentloaded", timeout=60_000)
                except PlaywrightTimeoutError as error:
                    raise SourceRejected("Chrome navigation timed out while opening a listing") from error
                status = response.status if response else None
                if status is not None and status >= 400:
                    raise SourceRejected(f"Chrome received HTTP {status} from a listing page")

                try:
                    page.wait_for_function(
                        "document.querySelectorAll(\"a[href*='viewkey=']\").length > 0 || "
                        "(/(?:18\\s*\\+|18\\s+or\\s+older|over\\s+18|18\\s+years?\\s+old|age\\s+verification|age\\s+confirmation|verify\\s+your\\s+age|confirm\\s+your\\s+age|must\\s+be\\s+(?:at\\s+least\\s+)?18|are\\s+you\\s+18)/i.test(document.body?.innerText || ''))",
                        timeout=age_wait_seconds * 1000,
                    )
                except PlaywrightTimeoutError:
                    pass

                gate_detected, actions, gate_message = _inspect_age_gate(page)
                if gate_detected:
                    if not confirm(gate_message):
                        raise SourceRejected("Age confirmation declined; no URLs were submitted")
                    if len(actions) != 1:
                        raise SourceRejected("Age confirmation was shown, but no single safe confirmation control was identified; nothing was clicked or submitted")
                    frame_index, control_index, _label = actions[0]
                    controls = page.frames[frame_index].locator("*")
                    controls.nth(control_index).click(timeout=10_000)
                    try:
                        page.wait_for_function(
                            "document.querySelectorAll(\"a[href*='viewkey=']\").length > 0",
                            timeout=age_wait_seconds * 1000,
                        )
                    except PlaywrightTimeoutError as error:
                        raise SourceRejected("Age confirmation was accepted, but no listing links appeared; no URLs were submitted") from error

                raw_hrefs = page.locator('a[href*="viewkey="]').evaluate_all(
                    "elements => elements.map(element => element.getAttribute('href'))"
                )
                accepted = 0
                for href in raw_hrefs:
                    if not isinstance(href, str):
                        continue
                    candidate = _video_url({"webpage_url": urljoin(listing_url, href)})
                    if candidate and candidate not in seen:
                        seen.add(candidate)
                        urls.append(candidate)
                        accepted += 1
                        if accepted >= per_listing_limit or len(urls) >= config.max_scan:
                            break

            if not urls:
                raise SourceRejected("Chrome loaded the configured pages but found no Pornhub video links")
        finally:
            context.close()
            browser.close()

    return urls
