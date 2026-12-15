"""One place for outbound HTTP: a shared client, light retries, and a single error type."""

from __future__ import annotations

import time

import httpx

USER_AGENT = "job-hunter/0.1"
RETRY_STATUSES = {429, 500, 502, 503, 504}


class ApiError(Exception):
    """A remote service refused or failed a request."""

    def __init__(self, service: str, status: int | None, message: str):
        super().__init__(f"{service}: {status or 'network error'}: {message}")
        self.service = service
        self.status = status
        self.message = message


def new_client(timeout: float = 30.0) -> httpx.Client:
    return httpx.Client(timeout=timeout, headers={"User-Agent": USER_AGENT}, follow_redirects=True)


def request(client: httpx.Client, service: str, method: str, url: str, *, retries: int = 2,
            ok: tuple[int, ...] = (200,), **kwargs) -> httpx.Response:
    """Send a request, retrying briefly on rate limits and server errors.

    Returns the response when its status is in `ok`; raises ApiError otherwise.
    """
    last: ApiError | None = None
    for attempt in range(retries + 1):
        try:
            response = client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            last = ApiError(service, None, str(exc) or type(exc).__name__)
        else:
            if response.status_code in ok:
                return response
            last = ApiError(service, response.status_code, response.text[:300])
            if response.status_code not in RETRY_STATUSES:
                raise last
            retry_after = response.headers.get("Retry-After", "")
            if attempt < retries and retry_after.isdigit():
                time.sleep(min(int(retry_after), 30))
                continue
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    assert last is not None
    raise last
