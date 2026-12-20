from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from processor.source.discovery import DiscoveryConfig, _video_url
from processor.source.pornhub import SourceRejected

_ALLOWED_COOKIE_DOMAINS = ("pornhub.com", "phncdn.com")


def default_browser_profile_dir() -> Path:
    configured = os.environ.get("PH_BROWSER_PROFILE_DIR", "").strip()
    if configured:
        return Path(configured).expanduser()
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
    return base / "APHD" / "DiscoveryChromeProfile"


def _cookie_jar_lines(cookies: list[dict[str, Any]]) -> list[str]:
    lines = ["# Netscape HTTP Cookie File"]
    for cookie in cookies:
        domain = str(cookie.get("domain") or "").lower()
        host = domain.lstrip(".")
        if not any(host == allowed or host.endswith("." + allowed) for allowed in _ALLOWED_COOKIE_DOMAINS):
            continue
        prefix = "#HttpOnly_" if cookie.get("httpOnly") else ""
        include_subdomains = "TRUE" if domain.startswith(".") else "FALSE"
        secure = "TRUE" if cookie.get("secure") else "FALSE"
        try:
            expires = max(0, int(float(cookie.get("expires") or 0)))
        except (TypeError, ValueError):
            expires = 0
        path = str(cookie.get("path") or "/").replace("\t", "")
        name = str(cookie.get("name") or "").replace("\t", "")
        value = str(cookie.get("value") or "").replace("\t", "")
        if not name:
            continue
        lines.append(
            "\t".join((f"{prefix}{domain}", include_subdomains, path, secure, str(expires), name, value))
        )
    return lines


def _write_cookie_file(cookies: list[dict[str, Any]]) -> Path:
    lines = _cookie_jar_lines(cookies)
    if len(lines) == 1:
        raise SourceRejected("The browser session did not provide cookies for Pornhub")
    fd, raw_path = tempfile.mkstemp(prefix="aphd-pornhub-", suffix=".cookies.txt")
    path = Path(raw_path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(lines) + "\n")
        try:
            path.chmod(0o600)
        except OSError:
            pass
        return path
    except Exception:
        path.unlink(missing_ok=True)
        raise


def discover_with_chromium(
    config: DiscoveryConfig,
    *,
    profile_dir: Path | None = None,
    age_wait_seconds: int = 180,
) -> tuple[list[str], Path]:
    """Open real Chrome, wait for the user to clear any age prompt, and collect listing links."""
    config.validate()
    if not 1 <= age_wait_seconds <= 600:
        raise ValueError("CHROME_AGE_WAIT_SECONDS must be between 1 and 600")

    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        raise RuntimeError("Playwright is missing; install processor requirements first") from error

    profile = profile_dir or default_browser_profile_dir()
    profile.mkdir(parents=True, exist_ok=True)
    seen: set[str] = set()
    urls: list[str] = []
    cookie_file: Path | None = None

    try:
        with sync_playwright() as playwright:
            try:
                context = playwright.chromium.launch_persistent_context(
                    user_data_dir=str(profile), channel="chrome", headless=False,
                    viewport={"width": 1280, "height": 900},
                )
            except PlaywrightError as error:
                raise RuntimeError(
                    "Could not launch installed Google Chrome. Close any APHD discovery Chrome window and retry."
                ) from error

            try:
                page = context.pages[0] if context.pages else context.new_page()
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

                    print("Chrome is open. If an age-confirmation prompt appears, confirm it in the browser.")
                    try:
                        page.wait_for_function(
                            "document.querySelectorAll(\"a[href*='viewkey=']\").length > 0",
                            timeout=age_wait_seconds * 1000,
                        )
                    except PlaywrightTimeoutError as error:
                        raise SourceRejected(
                            f"No video links appeared after waiting {age_wait_seconds} seconds; no candidates were submitted"
                        ) from error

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
                cookies = context.cookies(["https://www.pornhub.com", "https://www.phncdn.com"])
                cookie_file = _write_cookie_file(cookies)
            finally:
                context.close()
    except Exception:
        if cookie_file:
            cookie_file.unlink(missing_ok=True)
        raise

    return urls, cookie_file
