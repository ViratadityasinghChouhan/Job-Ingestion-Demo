"""Stealth-aware async HTTP client.

This is where the "look like a plausible real client, not a script" behaviour
lives. None of it is exotic — that's the point. The cheap tells (default UA,
missing Accept-Language, no jitter, retry storms) are exactly the ones sites key
on first, and closing them buys most of the survivability for a low-risk source.

What this DOES do:
  * Rotates a realistic User-Agent + a matching, coherent header set per request.
  * Paces requests with randomized human-scale delays (jitter).
  * Retries transient failures with exponential backoff + jitter, and honors
    Retry-After when the server sends it.
  * Routes through an optional upstream proxy (the rotation hook for prod).

What it does NOT do: defeat CAPTCHAs, spoof TLS/JA3 fingerprints, or drive a
headless browser. Those belong to the hostile-source tier described in DESIGN.md
and are intentionally out of scope for the low-risk demo.
"""
from __future__ import annotations

import asyncio
import random
from typing import Optional

import httpx

from ..config import settings

# A small pool of current, real desktop-browser UAs. In prod this would be a
# larger list refreshed periodically; a stale UA is itself a fingerprint.
_USER_AGENTS = [
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
     "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
     "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:126.0) "
     "Gecko/20100101 Firefox/126.0"),
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:126.0) "
     "Gecko/20100101 Firefox/126.0"),
    ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
     "(KHTML, like Gecko) Version/17.4 Safari/605.1.15"),
]

_ACCEPT_LANGS = ["en-US,en;q=0.9", "en-GB,en;q=0.8", "en-US,en;q=0.9,es;q=0.6"]


def _is_chrome(ua: str) -> bool:
    return "Chrome/" in ua and "Firefox/" not in ua


def build_headers(accept: str) -> dict[str, str]:
    """A coherent header set. Incoherence (Chrome UA with Firefox Sec-CH headers,
    or no Accept-Language at all) is a classic automation tell — so we keep the
    whole set internally consistent with the chosen UA."""
    ua = random.choice(_USER_AGENTS)
    headers = {
        "User-Agent": ua,
        "Accept": accept,
        "Accept-Language": random.choice(_ACCEPT_LANGS),
        "Accept-Encoding": "gzip, deflate, br",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
    }
    if _is_chrome(ua):
        # Client Hints only make sense coming from a Chromium UA.
        headers.update({
            "sec-ch-ua": '"Chromium";v="125", "Google Chrome";v="125", "Not.A/Brand";v="24"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"macOS"' if "Mac OS" in ua else '"Windows"',
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
        })
    return headers


class FetchError(Exception):
    """Raised after retries are exhausted — signals the circuit breaker."""


class StealthClient:
    def __init__(self) -> None:
        self._proxy = settings.proxy_url or None

    async def _pace(self) -> None:
        await asyncio.sleep(random.uniform(settings.request_min_delay,
                                           settings.request_max_delay))

    async def get(self, url: str, *, accept: str = "application/json",
                  params: Optional[dict] = None) -> httpx.Response:
        """GET with pacing, coherent headers, retry/backoff, Retry-After respect.

        Raises FetchError when all attempts fail so callers/circuit breakers can
        react. Returns the response on any non-retryable status (caller checks).
        """
        last_exc: Optional[Exception] = None
        for attempt in range(settings.max_retries + 1):
            await self._pace()
            headers = build_headers(accept)
            try:
                async with httpx.AsyncClient(
                    timeout=settings.http_timeout,
                    follow_redirects=True,
                    proxy=self._proxy,
                    headers=headers,
                ) as client:
                    resp = await client.get(url, params=params)

                if resp.status_code in (429, 500, 502, 503, 504):
                    wait = self._retry_after(resp) or self._backoff(attempt)
                    last_exc = FetchError(f"{resp.status_code} from {url}")
                    if attempt < settings.max_retries:
                        await asyncio.sleep(wait)
                        continue
                    raise last_exc
                return resp
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                last_exc = exc
                if attempt < settings.max_retries:
                    await asyncio.sleep(self._backoff(attempt))
                    continue
                raise FetchError(f"transport error for {url}: {exc}") from exc
        raise FetchError(f"exhausted retries for {url}: {last_exc}")

    @staticmethod
    def _backoff(attempt: int) -> float:
        # Exponential with full jitter — avoids synchronized retry storms.
        raw = min(settings.backoff_cap, settings.backoff_base * (2 ** attempt))
        return random.uniform(0, raw)

    @staticmethod
    def _retry_after(resp: httpx.Response) -> Optional[float]:
        value = resp.headers.get("Retry-After")
        if not value:
            return None
        try:
            return float(value)
        except ValueError:
            return None  # HTTP-date form; fall back to computed backoff
