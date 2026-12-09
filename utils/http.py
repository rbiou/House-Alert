"""
http.py

Shared async HTTP client powered by httpx with connection pooling,
realistic browser headers, and automatic exponential-backoff retries
on transient network/server errors.
"""

from __future__ import annotations

import asyncio
from io import BytesIO

from bs4 import BeautifulSoup
import httpx

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

DEFAULT_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.5",
}

_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
_MAX_RETRIES = 2


def create_async_client(timeout: float = 20.0) -> httpx.AsyncClient:
    """Create a shared async HTTP client with connection pooling and redirects enabled."""
    return httpx.AsyncClient(
        headers=DEFAULT_HEADERS,
        follow_redirects=True,
        timeout=httpx.Timeout(timeout, connect=10.0),
        limits=httpx.Limits(max_connections=30, max_keepalive_connections=15),
    )


async def _get_with_retries(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict | None = None,
    timeout: float | None = None,
    retries: int = _MAX_RETRIES,
) -> httpx.Response:
    """Perform an async GET request with exponential backoff on transient errors."""
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            kwargs: dict = {}
            if headers:
                kwargs["headers"] = headers
            if params:
                kwargs["params"] = params
            if timeout is not None:
                kwargs["timeout"] = timeout

            response = await client.get(url, **kwargs)
            if response.status_code in _RETRYABLE_STATUS_CODES and attempt < retries:
                await asyncio.sleep(1.5 * (2**attempt))
                continue
            response.raise_for_status()
            return response
        except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
            last_exc = exc
            is_retryable_status = (
                isinstance(exc, httpx.HTTPStatusError)
                and exc.response.status_code in _RETRYABLE_STATUS_CODES
            )
            if attempt < retries and (not isinstance(exc, httpx.HTTPStatusError) or is_retryable_status):
                await asyncio.sleep(1.5 * (2**attempt))
                continue
            raise

    assert last_exc is not None
    raise last_exc


async def fetch_soup(
    client: httpx.AsyncClient,
    url: str,
    *,
    encoding: str = "utf-8",
    headers: dict[str, str] | None = None,
    timeout: float | None = None,
) -> BeautifulSoup:
    """Fetch *url* asynchronously and return a parsed BeautifulSoup document."""
    response = await _get_with_retries(client, url, headers=headers, timeout=timeout)
    html_text = response.content.decode(encoding, errors="replace")
    return BeautifulSoup(html_text, "lxml")


async def fetch_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict | None = None,
    timeout: float | None = None,
) -> dict | list:
    """Fetch a JSON endpoint asynchronously."""
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    response = await _get_with_retries(
        client, url, headers=req_headers, params=params, timeout=timeout
    )
    return response.json()


async def download_images(
    client: httpx.AsyncClient,
    urls: list[str],
    *,
    headers: dict[str, str] | None = None,
    limit: int = 10,
    timeout: float = 10.0,
) -> list[BytesIO]:
    """Download up to *limit* images concurrently as ``BytesIO`` payloads for Telegram upload."""
    targets = [u.strip() for u in urls[:limit] if isinstance(u, str) and u.strip()]
    if not targets:
        return []

    async def _one(img_url: str) -> BytesIO | None:
        try:
            resp = await client.get(img_url, headers=headers, timeout=timeout)
            if resp.is_success and resp.content:
                return BytesIO(resp.content)
        except httpx.HTTPError:
            return None
        return None

    results = await asyncio.gather(*(_one(u) for u in targets))
    return [buf for buf in results if buf is not None]
