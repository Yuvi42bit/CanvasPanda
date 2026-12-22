"""Thin Canvas HTTP client: auth, pagination, retries and rate limiting.

Knows nothing about courses or assignments; see tools.py for those.
"""

from __future__ import annotations

import os
import time
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests
from dotenv import load_dotenv

TIMEOUT_SECONDS = 60
MAX_ATTEMPTS = 4
# Canvas gives each token a bucket of roughly 700 units that refills constantly.
LOW_QUOTA = 100.0


class CanvasError(RuntimeError):
    """A Canvas request failed. `status` is None if there was no response."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class CanvasClient:
    def __init__(self, base_url: str, token: str) -> None:
        if not base_url or not token:
            raise CanvasError("Set CANVAS_BASE_URL and CANVAS_API_TOKEN in .env")
        if "://" not in base_url:
            base_url = "https://" + base_url
        parts = urlsplit(base_url.strip())
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self._token = token.strip()
        self._session = requests.Session()

    def is_canvas_url(self, url: str) -> bool:
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}".lower() == self.origin.lower()

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """GET one API resource, e.g. get("/files/12")."""
        return self._json(self._request(self._api_url(path), params))

    def get_all(self, path: str, params: dict[str, Any] | None = None) -> list[dict]:
        """GET a list resource, following every page."""
        url: str | None = self._api_url(path)
        query: dict[str, Any] | None = {"per_page": 100, **(params or {})}
        results: list[dict] = []
        while url:
            resp = self._request(url, query)
            page = self._json(resp)
            if not isinstance(page, list):
                raise CanvasError(f"Expected a list from {path}")
            results.extend(page)
            next_url = resp.links.get("next", {}).get("url")
            url = urljoin(url, next_url) if next_url else None
            query = None  # the next link already carries the query string
        return results

    def download(self, url: str) -> bytes:
        """Download a file. Canvas usually redirects these to a storage host."""
        return self._request(urljoin(self.origin, url), None).content

    def _api_url(self, path: str) -> str:
        return f"{self.origin}/api/v1/{path.lstrip('/')}"

    @staticmethod
    def _json(resp: requests.Response) -> Any:
        try:
            return resp.json()
        except ValueError as exc:
            raise CanvasError(
                "Canvas did not return JSON; check CANVAS_BASE_URL"
            ) from exc

    def _request(self, url: str, params: dict[str, Any] | None) -> requests.Response:
        # The token only ever goes to Canvas itself; requests also drops the
        # header when Canvas redirects to another host.
        headers = (
            {"Authorization": f"Bearer {self._token}"} if self.is_canvas_url(url) else {}
        )
        where = urlsplit(url).path  # query strings can hold file access tokens
        error = CanvasError(f"Request to {where} failed")
        for attempt in range(MAX_ATTEMPTS):
            if attempt:
                time.sleep(2 ** (attempt - 1))
            try:
                resp = self._session.get(
                    url, params=params, headers=headers, timeout=TIMEOUT_SECONDS
                )
            except requests.RequestException as exc:
                error = CanvasError(f"Request to {where} failed: {type(exc).__name__}")
                continue
            if resp.ok:
                self._throttle(resp)
                return resp
            error = CanvasError(
                f"Canvas returned {resp.status_code} for {where}", resp.status_code
            )
            if resp.status_code == 401:
                error = CanvasError(
                    f"Canvas returned 401 for {where}; check CANVAS_API_TOKEN", 401
                )
            # Canvas reports throttling as 403 with this text, or as 429.
            throttled = resp.status_code == 429 or (
                resp.status_code == 403 and "rate limit exceeded" in resp.text.lower()
            )
            if not throttled and resp.status_code < 500:
                break
        raise error

    @staticmethod
    def _throttle(resp: requests.Response) -> None:
        """Slow down as the remaining quota approaches zero."""
        try:
            remaining = float(resp.headers["X-Rate-Limit-Remaining"])
        except (KeyError, ValueError):
            return
        if remaining < LOW_QUOTA:
            time.sleep(1 + 4 * (1 - max(remaining, 0) / LOW_QUOTA))


@lru_cache(maxsize=1)
def get_client() -> CanvasClient:
    """The shared client, configured from .env."""
    load_dotenv(Path(__file__).resolve().parent / ".env")
    return CanvasClient(
        os.getenv("CANVAS_BASE_URL", ""), os.getenv("CANVAS_API_TOKEN", "")
    )
