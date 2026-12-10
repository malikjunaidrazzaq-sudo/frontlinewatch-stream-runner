"""
Hardened HTTP helpers — explicit timeouts, bounded retries, shared session.

The pipeline talks to a lot of flaky third parties (Serper, DDG, RSS feeds,
LLM endpoints, TTS providers, article scrapers). A single hanging request
used to be able to stop the whole render. Every caller should go through
the helpers in this module so the timeout + retry policy lives in one
place and can be tuned globally.

Design notes
------------
* One shared `requests.Session` for APIs/RSS/CDN downloads.
* Optional `cloudscraper` session for article HTML (Cloudflare-protected news
  sites). Enabled via ``CLOUDSCRAPER_ENABLED`` when the package is installed.
* ``newspaper4k`` automatically routes through cloudscraper once installed.
* `(connect_timeout, read_timeout)` tuples are passed explicitly so a slow
  DNS lookup can't deadlock the read budget.
* Retries are bounded (default 2) with exponential backoff plus a small
  jitter. We retry on connection errors, read timeouts, and 5xx — never on
  4xx (those are caller bugs and won't get better on retry).
* `safe_article_download()` runs `newspaper.Article.download()` in a thread
  with a hard wall-clock timeout because `newspaper3k` ignores its own
  timeout setting on some hosts.
"""

from __future__ import annotations

import logging
import os
import random
import threading
import time
from typing import Any, Callable

import requests

import config

logger = logging.getLogger(__name__)


# ─── Shared session ─────────────────────────────────────────────────────────

_session_lock = threading.Lock()
_session: requests.Session | None = None

_cloudscraper_lock = threading.Lock()
_cloudscraper_session: requests.Session | None = None
_newspaper_cloudscraper_ready = False


def get_session() -> requests.Session:
    """Process-wide shared `requests.Session`. Lazily constructed."""
    global _session
    if _session is None:
        with _session_lock:
            if _session is None:  # double-checked under lock
                s = requests.Session()
                # A plain UA looks more like a regular client than `python-requests/2.x`,
                # which some news sites quietly 403.
                s.headers.update(
                    {
                        "User-Agent": (
                            "Mozilla/5.0 (compatible; FrontlineWatch/1.0; "
                            "+https://frontlinewatch.local)"
                        )
                    }
                )
                _session = s
    return _session


def cloudscraper_available() -> bool:
    """True when cloudscraper is installed and enabled in config."""
    if not config.CLOUDSCRAPER_ENABLED:
        return False
    try:
        import cloudscraper  # noqa: F401

        return True
    except ImportError:
        return False


def get_scrape_session() -> requests.Session:
    """Session for article/page HTML — cloudscraper when available, else requests."""
    global _cloudscraper_session
    if not cloudscraper_available():
        return get_session()
    if _cloudscraper_session is None:
        with _cloudscraper_lock:
            if _cloudscraper_session is None:
                import cloudscraper

                cs = cloudscraper.create_scraper(
                    browser={
                        "browser": "chrome",
                        "platform": "windows",
                        "desktop": True,
                    }
                )
                _cloudscraper_session = cs
                logger.info(
                    "Cloudscraper enabled for article and news-page scraping."
                )
    return _cloudscraper_session


def reset_session_for_tests() -> None:
    """Test-only: drop cached sessions so monkeypatching is reproducible."""
    global _session, _cloudscraper_session, _newspaper_cloudscraper_ready
    with _session_lock:
        _session = None
    with _cloudscraper_lock:
        _cloudscraper_session = None
        _newspaper_cloudscraper_ready = False


# ─── Retry policy ───────────────────────────────────────────────────────────


# These exception types are *worth* retrying. Everything else (e.g. SSL
# verification failures, malformed URLs) will not get better on a second try.
_RETRYABLE_EXCEPTIONS: tuple[type[BaseException], ...] = (
    requests.exceptions.ConnectionError,
    requests.exceptions.ReadTimeout,
    requests.exceptions.ChunkedEncodingError,
)

_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def _backoff_seconds(attempt: int, *, base: float = 0.5, cap: float = 6.0) -> float:
    """Exponential backoff with a small jitter, capped."""
    raw = min(cap, base * (2 ** attempt))
    jitter = random.uniform(0, raw * 0.25)
    return raw + jitter


def _normalize_timeout(
    timeout: float | tuple[float, float] | None,
    default_connect: float,
    default_read: float,
) -> tuple[float, float]:
    """Return `(connect, read)`. Single float means apply to both.

    Honours optional ``EXTERNAL_FETCH_TIMEOUT`` env cap (25s during Render prepare,
    30s during GitHub Actions render) so dead URLs never stall the pipeline.
    """
    if timeout is None:
        conn, read = (default_connect, default_read)
    elif isinstance(timeout, (int, float)):
        conn, read = (float(timeout), float(timeout))
    else:
        conn, read = (float(timeout[0]), float(timeout[1]))
    cap_raw = os.getenv("EXTERNAL_FETCH_TIMEOUT", "").strip()
    if cap_raw:
        try:
            cap = max(3.0, float(cap_raw))
            conn = min(conn, cap)
            read = min(read, cap)
        except ValueError:
            pass
    return (conn, read)


def _request_with_retry(
    method: str,
    url: str,
    *,
    max_retries: int,
    timeout: tuple[float, float],
    session: requests.Session | None = None,
    **kwargs: Any,
) -> requests.Response:
    client = session or get_session()
    last_exc: BaseException | None = None

    for attempt in range(max_retries + 1):
        try:
            resp = client.request(method, url, timeout=timeout, **kwargs)
        except _RETRYABLE_EXCEPTIONS as e:
            last_exc = e
            if attempt < max_retries:
                wait = _backoff_seconds(attempt)
                logger.warning(
                    "HTTP %s %s: %s — retry %s/%s in %.1fs",
                    method,
                    url,
                    type(e).__name__,
                    attempt + 1,
                    max_retries,
                    wait,
                )
                time.sleep(wait)
                continue
            raise
        # Got a response — decide whether to retry based on status code.
        if resp.status_code in _RETRYABLE_STATUS and attempt < max_retries:
            wait = _backoff_seconds(attempt)
            logger.warning(
                "HTTP %s %s -> %s — retry %s/%s in %.1fs",
                method,
                url,
                resp.status_code,
                attempt + 1,
                max_retries,
                wait,
            )
            time.sleep(wait)
            continue
        return resp

    # Should be unreachable — kept for type checkers.
    if last_exc:
        raise last_exc
    raise RuntimeError("http_safe: exhausted retries with no response")


# ─── Public helpers ─────────────────────────────────────────────────────────


def safe_get(
    url: str,
    *,
    timeout: float | tuple[float, float] | None = None,
    max_retries: int = 2,
    scrape: bool = False,
    **kwargs: Any,
) -> requests.Response:
    """GET with retries. Pass ``scrape=True`` for article/news HTML pages."""
    session = get_scrape_session() if scrape else get_session()
    return _request_with_retry(
        "GET",
        url,
        max_retries=max_retries,
        timeout=_normalize_timeout(timeout, default_connect=5.0, default_read=20.0),
        session=session,
        **kwargs,
    )


def safe_post(
    url: str,
    *,
    timeout: float | tuple[float, float] | None = None,
    max_retries: int = 2,
    **kwargs: Any,
) -> requests.Response:
    return _request_with_retry(
        "POST",
        url,
        max_retries=max_retries,
        timeout=_normalize_timeout(timeout, default_connect=5.0, default_read=120.0),
        **kwargs,
    )


def safe_head(
    url: str,
    *,
    timeout: float | tuple[float, float] | None = None,
    max_retries: int = 1,
    allow_redirects: bool = True,
    scrape: bool = False,
    **kwargs: Any,
) -> requests.Response:
    session = get_scrape_session() if scrape else get_session()
    return _request_with_retry(
        "HEAD",
        url,
        max_retries=max_retries,
        timeout=_normalize_timeout(timeout, default_connect=5.0, default_read=8.0),
        allow_redirects=allow_redirects,
        session=session,
        **kwargs,
    )


# ─── newspaper.Article hard-timeout wrapper ─────────────────────────────────


def _run_with_timeout(
    fn: Callable[[], Any], *, timeout: float, label: str
) -> Any:
    """Run `fn` in a daemon thread and abandon it after `timeout` seconds.

    The thread keeps running in the background — that's fine, Python will
    let it die with the process. We just stop waiting.
    """
    result: list[Any] = []
    error: list[BaseException] = []

    def _target() -> None:
        try:
            result.append(fn())
        except BaseException as e:
            error.append(e)

    t = threading.Thread(target=_target, name=f"http_safe:{label}", daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError(f"{label} exceeded {timeout:.1f}s wall-clock budget")
    if error:
        raise error[0]
    return result[0] if result else None


def _prime_newspaper_cloudscraper() -> None:
    """Ask newspaper4k to rebuild its HTTP session (picks up cloudscraper)."""
    global _newspaper_cloudscraper_ready
    if _newspaper_cloudscraper_ready or not cloudscraper_available():
        return
    try:
        from newspaper import network

        network.reset_session()
        _newspaper_cloudscraper_ready = True
        logger.debug("newspaper4k session reset — cloudscraper active.")
    except Exception as exc:  # noqa: BLE001
        logger.debug("newspaper cloudscraper priming skipped: %s", exc)


def safe_article_download(url: str, *, timeout: float = 12.0) -> Any | None:
    """`newspaper.Article(url).download()/parse()` with a hard wall-clock cap.

    Returns the parsed `Article` or `None` if anything went wrong (network
    error, timeout, bad HTML). Never raises — pipelines should treat a
    missing article body as "no extra image candidate" and move on.
    """
    try:
        from newspaper import Article  # heavy import, lazy
    except ImportError:
        return None

    _prime_newspaper_cloudscraper()

    def _do() -> Any:
        art = Article(url)
        # newspaper3k respects this on the *connect* side; we still wrap the
        # whole call in a thread timeout because some hosts hang on read.
        try:
            art.config.request_timeout = max(3, int(timeout) - 1)
        except Exception:
            pass
        art.download()
        art.parse()
        return art

    try:
        return _run_with_timeout(_do, timeout=timeout, label=f"article:{url[:60]}")
    except (TimeoutError, Exception) as e:  # noqa: BLE001 — deliberate broad catch
        logger.debug("safe_article_download(%s) failed: %s", url, e)
        return None
