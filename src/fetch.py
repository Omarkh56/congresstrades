"""Polite HTTP downloads from official sources.

Every download in this project goes through this module so the same rules
always apply:
- a descriptive User-Agent with a contact email (CONTACT_EMAIL in .env),
- at most one request per second,
- retries with exponential backoff, for temporary errors only,
- files already on disk are skipped (the cache), and
- anything skipped or failed is logged to data/processed/logs/downloads.csv.
"""

from __future__ import annotations

import time
from pathlib import Path

import requests

from src.config import get_contact_email, relative_to_root
from src.logs import log_issue

USER_AGENT_TEMPLATE = "congress-trades-research/0.1 (student portfolio project; contact: {email})"
MIN_SECONDS_BETWEEN_REQUESTS = 1.0
# Temporary problems worth retrying: rate limited (429) or server-side errors (5xx).
RETRY_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER_SECONDS = 60.0


class PoliteSession:
    """A requests session that enforces the project's download rules.

    Create one per script and pass it to every download, so the 1-request-per-
    second limit holds across all of them.
    """

    def __init__(
        self,
        contact_email: str | None = None,
        min_interval: float = MIN_SECONDS_BETWEEN_REQUESTS,
        max_retries: int = 3,
        timeout: float = 60.0,
    ) -> None:
        email = contact_email if contact_email is not None else get_contact_email()
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT_TEMPLATE.format(email=email)})
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.timeout = timeout
        self._last_request_at: float | None = None
        # Seconds each successful request took (send to last byte), for time estimates.
        self.request_seconds: list[float] = []
        # How many times a request was retried (each retry is also logged).
        self.retries = 0

    def _wait_for_turn(self) -> None:
        """Sleep just long enough that requests are at least min_interval seconds apart."""
        if self._last_request_at is not None:
            wait = self.min_interval - (time.monotonic() - self._last_request_at)
            if wait > 0:
                time.sleep(wait)
        self._last_request_at = time.monotonic()

    def get(self, url: str) -> requests.Response:
        """GET a URL, retrying temporary failures with exponential backoff.

        Retried: connection errors, timeouts, HTTP 429 and 5xx. Waits 2s, 4s, 8s
        between attempts, or the server's Retry-After header if it sends one.
        Any other error status (403 Forbidden, 404 Not Found, ...) raises at
        once: a 403 means access is refused, and we respect that.
        """
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self._wait_for_turn()
            retry_after: float | None = None
            started = time.monotonic()
            try:
                response = self.session.get(url, timeout=self.timeout)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_error = exc
            else:
                if response.status_code not in RETRY_STATUS_CODES:
                    response.raise_for_status()
                    self.request_seconds.append(time.monotonic() - started)
                    return response
                last_error = requests.HTTPError(
                    f"HTTP {response.status_code} for {url}", response=response
                )
                retry_after = _parse_retry_after(response)
            if attempt < self.max_retries:
                delay = retry_after if retry_after is not None else 2 ** (attempt + 1)
                self.retries += 1
                log_issue("downloads", "request", url, "retried",
                          f"attempt {attempt + 1} of {self.max_retries + 1} failed ({last_error}); "
                          f"waiting {delay:.0f} s")
                time.sleep(delay)
        assert last_error is not None
        raise last_error


def _parse_retry_after(response: requests.Response) -> float | None:
    """Read a Retry-After header given in seconds, capped at 60s. None if absent or a date."""
    value = response.headers.get("Retry-After", "").strip()
    if value.isdigit():
        return min(float(value), MAX_RETRY_AFTER_SECONDS)
    return None


def download_file(
    url: str,
    dest: Path,
    session: PoliteSession,
    expected_start: bytes | None = None,
    log_name: str = "downloads",
    quiet: bool = False,
) -> Path | None:
    """Download url to dest, unless dest already exists. Return the path, or None on failure.

    quiet=True stops the one-line "downloaded"/"cached" message per file (for big
    batches that print their own progress). Failures are always printed and logged.

    expected_start is how a valid file must begin (b"PK" for a zip, b"%PDF" for
    a PDF). If the server sends something else, such as an HTML error page or a
    bot check, it is not saved and not retried; the failure is logged instead.

    The file is written to "<name>.part" first and renamed when complete, so an
    interrupted download never looks like a finished, cached file.
    """
    if dest.exists() and dest.stat().st_size > 0:
        log_issue(log_name, "download", url, "skipped", f"already cached at {relative_to_root(dest)}")
        if not quiet:
            print(f"  cached:     {relative_to_root(dest)}")
        return dest

    try:
        response = session.get(url)
    except requests.RequestException as exc:
        log_issue(log_name, "download", url, "failed", str(exc))
        print(f"  FAILED:     {url} ({exc})")
        return None

    content = response.content
    if expected_start is not None and not content.startswith(expected_start):
        content_type = response.headers.get("Content-Type", "unknown")
        reason = (
            f"unexpected content (Content-Type {content_type}, starts with {content[:20]!r}); "
            "not saved, not retried"
        )
        log_issue(log_name, "download", url, "failed", reason)
        print(f"  FAILED:     {url} ({reason})")
        return None

    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".part")
    partial.write_bytes(content)
    partial.replace(dest)
    if not quiet:
        print(f"  downloaded: {relative_to_root(dest)} ({len(content) / 1024:,.0f} KB)")
    return dest
