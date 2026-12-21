"""TheTVDB v4 HTTP client: bearer-token cache, 429 backoff, pagination, TTL cache.

Design notes grounded in docs/route-map.md §2:
  * `/login` returns a token valid for one month (v4-swagger.yml:17-50) — log in once per
    process and refresh early rather than per request.
  * Auth header is `Authorization: Bearer <token>` (securitySchemes.bearerAuth, :2299-2302).
  * Documented endpoints answer `{status, data, links?}`; paginated ones expose `links.next`
    (`Links{next, prev, self, page_size, total_items}`). **`/status` is the measured exception** — it is
    undocumented in the pinned spec and answers a bare JSON string. Do not route it through an
    envelope-checking helper; see `probe_status()`.
  * Undocumented endpoints are probed, never assumed. An envelope check that a mocked fixture agrees
    with is not evidence about upstream (see trap 40 in CHANGELOG's trap list).
  * `/series/{id}/episodes/{season-type}` marks `page` as a **required** query param (:1812-1816),
    so pagination is never optional there.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import random
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx

from .cache import TTLCache
from .config import Settings

log = logging.getLogger("mptvseries_api.client")


class V4Error(RuntimeError):
    """Upstream failure that we can surface as a legacy XML error."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class V4ShapeError(V4Error):
    """Upstream answered 2xx with a body we cannot use.

    Split out of `V4Error` because it carries status 200, and a handler that maps "upstream broke"
    onto a 5xx has to be able to tell those apart. Measured against the real API the only endpoint
    that ever triggers it is `/status`, which answers a bare JSON string rather than the
    `{status, data}` envelope every other v4 route uses — see `probe_status()`.
    """


class V4NotFound(V4Error):
    def __init__(self, message: str) -> None:
        super().__init__(message, status=404)


def _decode_jwt_exp(token: str) -> float | None:
    """Best-effort `exp` claim so we refresh before the token actually dies."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        exp = claims.get("exp")
        return float(exp) if exp is not None else None
    except Exception:
        return None


@dataclass(slots=True)
class _Token:
    value: str
    expires_at: float


class V4Client:
    def __init__(self, settings: Settings, cache: TTLCache) -> None:
        self.settings = settings
        self.cache = cache
        self._token: _Token | None = None
        self._login_lock = asyncio.Lock()
        self._throttle_lock = asyncio.Lock()
        self._next_allowed = 0.0
        self._client = httpx.AsyncClient(
            base_url=settings.tvdb_v4_base_url,
            timeout=httpx.Timeout(settings.request_timeout),
            headers={"User-Agent": settings.user_agent, "Accept": "application/json"},
            follow_redirects=True,
        )

    # ------------------------------------------------------------------ lifecycle
    async def aclose(self) -> None:
        await self._client.aclose()

    # ----------------------------------------------------------------- auth layer
    async def _login(self) -> _Token:
        body: dict[str, str] = {"apikey": self.settings.tvdb_api_key}
        if self.settings.tvdb_pin:
            body["pin"] = self.settings.tvdb_pin

        response = await self._raw("POST", "/login", json_body=body, auth=False)
        data = response.get("data") or {}
        token = data.get("token")
        if not token:
            raise V4Error("v4 login returned no token", status=401)

        exp = _decode_jwt_exp(token)
        configured = time.time() + self.settings.token_ttl_seconds
        expires_at = min(exp, configured) if exp else configured
        # Refresh at ~80% of remaining lifetime so a long-running proxy never hits a dead token.
        if exp:
            expires_at = time.time() + max(60.0, (exp - time.time()) * 0.8)

        self._token = _Token(value=token, expires_at=expires_at)
        log.info("v4 login ok (token valid until %s)", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(expires_at)))
        return self._token

    async def _token_value(self) -> str:
        if self._token and self._token.expires_at > time.time() + 30:
            return self._token.value
        async with self._login_lock:
            if self._token and self._token.expires_at > time.time() + 30:
                return self._token.value
            return (await self._login()).value

    # --------------------------------------------------------------- transport
    async def _throttle(self) -> None:
        interval = self.settings.min_request_interval
        if interval <= 0:
            return
        async with self._throttle_lock:
            now = time.monotonic()
            wait = self._next_allowed - now
            if wait > 0:
                await asyncio.sleep(wait)
                now = time.monotonic()
            self._next_allowed = now + interval

    async def _raw(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        auth: bool = True,
    ) -> dict[str, Any]:
        last_status: int | None = None
        last_error: str = "unknown error"

        for attempt in range(1, self.settings.retry_max_attempts + 1):
            await self._throttle()
            headers: dict[str, str] = {}
            if auth:
                headers["Authorization"] = f"Bearer {await self._token_value()}"

            try:
                response = await self._client.request(method, path, params=params, json=json_body, headers=headers)
            except httpx.HTTPError as exc:
                last_error = f"transport error: {exc}"
                last_status = None
                log.warning("v4 %s %s failed (%s): %s", method, path, attempt, exc)
                await self._sleep_backoff(attempt, retry_after=None)
                continue

            if response.status_code == 200:
                try:
                    payload = response.json()
                except ValueError as exc:
                    raise V4Error(f"v4 returned non-JSON body for {path}: {exc}", status=200) from exc
                if not isinstance(payload, dict):
                    raise V4ShapeError(f"v4 returned unexpected shape for {path}", status=200)
                return payload

            last_status = response.status_code
            last_error = _error_text(response)

            # Expired/rotated token: re-login exactly once, then retry immediately.
            if response.status_code == 401 and auth:
                self._token = None
                log.info("v4 rejected token; re-authenticating for %s", path)
                continue

            if response.status_code in (408, 429, 500, 502, 503, 504):
                retry_after = _retry_after_seconds(response)
                log.warning(
                    "v4 %s %s -> %s; backing off %.1fs (attempt %d/%d)",
                    method,
                    path,
                    response.status_code,
                    retry_after or -1.0,
                    attempt,
                    self.settings.retry_max_attempts,
                )
                await self._sleep_backoff(attempt, retry_after=retry_after)
                continue

            # 400/404/etc are deterministic — do not burn retries on them.
            if response.status_code == 404:
                raise V4NotFound(last_error)
            raise V4Error(f"v4 {path} failed: {last_error}", status=response.status_code)

        raise V4Error(
            f"v4 {path} failed after {self.settings.retry_max_attempts} attempts: {last_error}",
            status=last_status,
        )

    async def _sleep_backoff(self, attempt: int, retry_after: float | None) -> None:
        if retry_after is not None and retry_after > 0:
            delay = min(retry_after, self.settings.backoff_max)
        else:
            base = self.settings.backoff_initial * (2 ** (attempt - 1))
            delay = min(base, self.settings.backoff_max)
            delay += random.uniform(0, delay * 0.25)  # jitter: avoid a synchronised stampede
        await asyncio.sleep(delay)

    # ------------------------------------------------------------------- helpers
    async def get_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        cache_key: str | None = None,
        ttl: int = 0,
    ) -> dict[str, Any]:
        if cache_key:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached

        payload = await self._raw("GET", path, params=params)
        if "data" not in payload:
            raise V4Error(f"v4 {path} response has no data field", status=200)

        if cache_key and ttl > 0:
            self.cache.set(cache_key, payload, ttl)
        return payload

    async def get_cached(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        cache_key: str,
        ttl: int,
    ) -> dict[str, Any]:
        """Cache-aware GET with single-flight protection."""

        async def factory() -> dict[str, Any]:
            return await self._raw("GET", path, params=params)

        return await self.cache.get_or_call(cache_key, ttl, factory)

    async def get_absolute_cached(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        cache_key: str,
        ttl: int,
    ) -> dict[str, Any]:
        """Keyless GET of a **full absolute URL**, with the same single-flight protection as `get_cached`.

        Why this exists as its own method rather than a flag on `get_json`: `self._client` is built with
        `base_url=settings.tvdb_v4_base_url`, and httpx only appends *relative* paths to that base — an argument
        carrying a scheme passes through `merge_url` unchanged. Verified against the installed httpx 0.28.1
        with a MockTransport: `request("GET", "https://api.thetvdb.com/languages")` on a client based at
        `https://api4.thetvdb.com/v4` arrives at exactly that URL, while `"/languages"` still resolves to the v4
        base. So one client can reach both tables; nothing here bypasses our timeout, throttle or retry rules.

        Two things it deliberately does not do:
          * **no `Authorization` header** (`auth=False`). Measured 2026-10-27: the legacy table answers keyless
            (HTTP 200, 183 records), while `api.thetvdb.com/api/v1/languages/` and a keyless v4 `/languages`
            both answer 401. Attaching our v4 bearer token to a different host's public endpoint would leak it
            for no benefit.
          * **no shape enforcement** beyond `_raw`'s dict check: this is a fallback table, so a caller that can
            live without it must be able to tell "the fallback also failed" from "the fallback returned junk".
        """

        async def factory() -> dict[str, Any]:
            return await self._raw("GET", url, params=params, auth=False)

        return await self.cache.get_or_call(cache_key, ttl, factory)

    async def paginate(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        max_pages: int = 20,
        page_param: str = "page",
        start_page: int = 0,
    ) -> AsyncIterator[Any]:
        """Yield `data` items across pages, following `links.next`.

        v4 pagination is a *relative URL* in links.next (e.g. "/updates?since=…&page=2"),
        so we parse it back into params instead of issuing a raw second request blind.
        """
        current_params = dict(params or {})
        current_params[page_param] = start_page

        # The page number travels in `current_params`; the loop only bounds how far we will go.
        for _attempt in range(max_pages):
            payload = await self._raw("GET", path, params=current_params)
            data = payload.get("data")
            if isinstance(data, list):
                for item in data:
                    yield item
            elif isinstance(data, dict):
                # Some endpoints wrap the page payload (series episodes -> {series, episodes}).
                yield data

            links = payload.get("links") or {}
            nxt = links.get("next")
            if not nxt:
                return
            derived = _params_from_link(nxt)
            if not derived:
                return
            merged = dict(params or {})
            merged.update(derived)
            if merged == current_params:
                return  # defensive: upstream echoed the same page
            current_params = merged

    async def probe_status(self) -> dict[str, Any]:
        """Ask v4 `/status` what it thinks, without assuming its shape.

        **`/status` is not an envelope.** Measured against api4.thetvdb.com: HTTP 200,
        `content-type: application/json; charset=UTF-8`, `content-length: 5`, body `"OK"` — a bare JSON
        *string*, not `{status, data}`. It is also absent from the pinned OpenAPI spec (searching the fetched
        copy at the permalink for a `/status:` path finds none; `tools/audit_swagger_citations.py` resolves the
        same pin), so nothing in this repository can
        cite what it ought to answer. Assuming the envelope made every caller of the old `health()`
        fail against a perfectly healthy upstream, which is why `_raw`'s envelope guard is bypassed here.

        Two things this reports rather than asserts:
          * It proves nothing about credentials. Measured: `/status` answers 200 `"OK"` behind a garbage
            bearer token. A caller must not read "upstream answered" as "credentials work" —
            `verify_credentials()` is what actually proves that, through `/login`.
          * It may legitimately fail (transport error, a dead token, 5xx). That is a *degraded* upstream
            and comes back in the dict, so a diagnostics route can still answer 200 with it.
        """
        try:
            # auth=False on purpose. Measured: `/status` answers 200 `"OK"` with no Authorization header at
            # all, so authenticating a liveness probe buys nothing and costs a `/login` — on a proxy whose
            # own docstring says caching is what keeps the key alive, spending a login to ask "are you up?"
            # is backwards. It also stops `probe_status()` conflating "upstream is down" with "our key is
            # bad": that second question belongs to verify_credentials().
            payload = await self._raw("GET", "/status", auth=False)
        except V4ShapeError:
            # A 2xx body that is not an envelope still came from a live, answering upstream. Reported as
            # healthy-with-a-caveat rather than as an error page — and worded as what upstream did, not as
            # our own exception text, because against the real API this branch is the NORMAL one and it
            # would otherwise print "unexpected shape" on every healthy health check.
            return {"upstream": "answered", "detail": "/status answered 200 with a non-envelope body"}
        except V4Error as exc:
            return {"upstream": "unavailable", "detail": str(exc)}

        value = payload.get("status")
        if isinstance(value, str) and value:
            return {"upstream": value}
        return {"upstream": "answered"}

    async def verify_credentials(self) -> dict[str, Any]:
        """Prove the proxy's own v4 key works, by logging in.

        `/login` is the only endpoint that can answer this. It is documented (v4-swagger.yml:17-50),
        every other call depends on it, and a rejection carries upstream's own reason
        (`HTTP 401: InvalidAPIKey: apikey invalid`). `/status` cannot answer it at all: measured against
        the real API it returns 200 `"OK"` whatever is in the Authorization header, so a credential check
        built on `/status` reports success against a dead key.

        Raises `V4Error` when the key is rejected — that *is* the answer, not something to swallow.
        """
        token = await self._token_value()
        expires_at = self._token.expires_at if self._token else None
        return {
            "upstream": "authenticated",
            "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(expires_at)) if expires_at else None,
            # A length only. The token itself never leaves here.
            "token_chars": len(token),
        }


def _params_from_link(link: str) -> dict[str, Any]:
    """Extract query params from a links.next value (absolute or relative URL)."""
    from urllib.parse import parse_qs, urlparse

    try:
        target = link if "://" in link else f"http://x{link}"
        query = urlparse(target).query
    except Exception:
        return {}
    out: dict[str, Any] = {}
    for key, values in parse_qs(query).items():
        if not values:
            continue
        raw = values[0]
        try:
            out[key] = int(raw)
        except ValueError:
            out[key] = raw
    return out


def _retry_after_seconds(response: httpx.Response) -> float | None:
    header = response.headers.get("Retry-After") or response.headers.get("X-RateLimit-Reset")
    if not header:
        return None
    try:
        value = float(header)
    except ValueError:
        return None
    # "Reset: epoch" style headers show up on some gateways.
    if value > 1_000_000_000:
        return max(0.0, value - time.time())
    return max(0.0, value)


def _error_text(response: httpx.Response) -> str:
    try:
        payload = response.json()
        if isinstance(payload, dict):
            for key in ("message", "error", "status"):
                value = payload.get(key)
                if isinstance(value, str) and value:
                    return f"HTTP {response.status_code}: {value}"
    except Exception:
        pass
    body = (response.text or "").strip()
    return f"HTTP {response.status_code}: {body[:200] or response.reason_phrase}"
