"""FastAPI application exposing the legacy TheTVDB v1 flat-file surface.

URL anatomy (docs/route-map.md §0). MP-TVSeries builds every URL from a mirror record:

    Interface            {mirrorpath}/api/{legacy_key}/         -> XML endpoints
    InterfaceWithoutKey  {mirrorpath}/api/                     -> GetSeries.php, ratings, favourites
    ZipInterface         {mirrorpath}//api/{legacy_key}/       -> series bundles, updates   (note //)
    Banners              {mirrorpath}//banners/                -> artwork                  (note //)

So the router has to cope with two things before it can match anything:

  1. **Double slashes.** `ZipInterface`/`Banners` concatenate `mirrorpath + "/"` and then
     `AppendAPI` adds another, so requests physically arrive as `//api/...` and `//banners/...`.
     `_CollapseSlashes` rewrites the ASGI scope before routing (Starlette would otherwise 404).
  2. **The legacy apikey segment.** It sits between `/api` and the real endpoint and its value is
     meaningless to us (locked-in choice: the proxy owns its own v4 credentials). We strip it, but only
     when the following segment is not a known endpoint — otherwise `languages.xml` under a key that
     happens to be named `languages` would be mangled.

The plugin's own key is accepted, never forwarded upstream, and kept out of the log — see
`_normalise_path`, which returns the segment it removed precisely so the one line that prints a path can
redact it. Before 0.1.5 this claim was only half true: the *proxy's* debug line masked the key while
uvicorn's access line printed the whole raw path, key included.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from starlette.types import Receive, Scope, Send

from . import __version__
from .cache import DiskCache, TTLCache
from .config import UPDATE_WINDOWS, Settings, get_settings
from .errors import UpstreamUnavailable
from .fanart import ASSET_HOST, FanartClient
from .gui import build_router
from .langs import LANGUAGE_CODE_KEYS, LanguageRecordView, language_record_view
from .logsetup import configure_logging, resolve_level
from .search import SeriesSearch
from .series import SeriesBuilder
from .tmdb import LANGUAGES, NOTICE, TmdbClient, TmdbSearch, TmdbSeriesBuilder, TmdbUpdatesBuilder
from .updates import UpdatesBuilder
from .v4client import V4Client, V4Error, V4NotFound
from .xmlout import child, element, error_document, status_document, to_bytes

_TMDB_IMAGE = re.compile(r"tmdb/[a-z]+/(original|w\d+)/([A-Za-z0-9_-]+\.(?:jpg|png|svg))")
_FANART_IMAGE = re.compile(r"fanart/series/([A-Za-z0-9_\-./()]+\.(?:jpg|png))")
log = logging.getLogger("mptvseries_api.app")

XML_MEDIA_TYPE = "application/xml; charset=utf-8"
ZIP_MEDIA_TYPE = "application/zip"

# First path segments that are real endpoints (checked after `/api` and the key are removed).
_ENDPOINT_SEGMENTS = {
    "mirrors",
    "languages",
    "getseries.php",
    "user_rating.php",
    "getratingsforuser.php",
    "user_favorites.php",
    "series",
    "updates",
    "banners",
    "healthz",
    "debug",
}

_KEY_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_LEGACY_EXTENSION_RE = re.compile(r"\.(xml|zip)$", re.IGNORECASE)

#: What `_split_key` puts in place of a removed apikey segment. Every log line this app writes about a
#: request path is built from a masked path, so the marker itself is what an auditor sees.
_MASKED_KEY_MARK = "***masked***"

#: Path prefixes whose 404 must stay FastAPI's JSON. `/debug/*` and `/healthz` are answered by this app
#: with JSON on purpose; the plugin never reaches them, and wrapping their "no such diagnostic" answer in
#: an XML `<Error>` document would make a diagnostics endpoint lie about what kind of thing it is.
_JSON_DIAGNOSTIC_PREFIXES = ("/debug", "/healthz")

#: Response header carrying the languages filter's own counts, on every `/languages.xml` answer.
#: The measured gap this exists for: the Windows run of 2026-10-25 reported `server log inspected: NOT
#: FOUND - log-based checks were skipped`, so T17/T66 skipped and the INFO line that was supposed to
#: disambiguate an empty `<Languages />` could not be read at all. A class-1 defect (an upstream failure
#: that looks like success) is only detectable through an oracle, and until now this proxy's only oracle
#: lived in a file on the server. This header puts the oracle in the response.
#: It is a HEADER, never body content: MP-TVSeries iterates `<Language>` children of the root and reads only
#: `id`/`name`/`abbreviation` (GetLanguages.cs:52-70), so nothing here can reach its parse path — the same
#: posture as `/debug/*`, which the harness already reads (T03-T08) while the plugin never touches it.
_LANGUAGES_HEADER = "x-mptvseries-api-languages"

#: The same idea for the two endpoints that used to answer 200 with an empty body after an upstream failure:
#: `GetSeries.php` and `updates_*`. Both now say whether the emptiness was upstream's silence or a genuinely
#: quiet window, in the response rather than only in a log nobody reads.
_UPSTREAM_STATUS_HEADER = "x-mptvseries-api-upstream"

#: How long one diagnostic detail may get. The cap is not decoration: these values are interpolated verbatim
#: into a header, and CRLF (or a stray `:`) upstream would otherwise turn a diagnostic field into a second
#: header line — a response-framing bug hiding inside a diagnostics feature.
_DIAGNOSTIC_DETAIL_LIMIT = 160


def _is_endpoint_segment(segment: str) -> bool:
    """True when a path segment names an endpoint rather than the legacy apikey.

    Format.Xml/Format.Zip append `.xml`/`.zip` to the whole URL (OnlineAPI.cs:435-443), so the
    first segment after the key can be `mirrors.xml` — compare on the stem, not the raw segment,
    or a key-less `/api/mirrors.xml` would be mistaken for a key and stripped.
    """
    stem = _LEGACY_EXTENSION_RE.sub("", segment).lower()
    return stem in _ENDPOINT_SEGMENTS


def _split_key(remainder: str) -> tuple[str, str | None]:
    """Decide whether the first segment of `remainder` is the legacy apikey or an endpoint.

    Returns `(path, key_segment)`; `key_segment` is the literal text removed, or None when nothing was
    removed. The second half of that pair exists because of a measured leak: `_normalise_path`'s caller
    logs which path it rewrote, and a path is only maskable if the segment to mask is named rather than
    guessed at afterwards (see `CollapseSlashes.__call__`).

    `/api/{key}/{endpoint}` and key-less `/api/{endpoint}` both occur, so a bare name test is not
    enough — a real key could be literally named `languages`. The decisive signal is structural:
    if the first segment *were* the key then the following segment must be an endpoint. So a known
    endpoint is only preserved when what follows it could not itself be an endpoint.

        /api/KEY/mirrors.xml            -> mirrors.xml      (KEY is not an endpoint)
        /api/languages/mirrors.xml      -> mirrors.xml      (mirrors.xml is an endpoint, so
                                                              `languages` must be the key)
        /api/series/7880/all/en.zip     -> unchanged        (`7880` is not an endpoint, so
                                                              `series` cannot be a key)
    """
    first, sep, rest = remainder.partition("/")

    if not sep:
        # Single segment: it is either the endpoint (key-less URL) or a bare key with nothing after.
        if _is_endpoint_segment(first):
            return "/" + remainder, None
        # A bare key with no endpoint behind it. Still reported as removed, because it is what gets
        # masked on the way to `/` — the leak test asks "did any line name this string?", and a
        # `/api/whatever-key-123` probe must answer that honestly too.
        return "/", first

    next_segment = rest.partition("/")[0]
    if _is_endpoint_segment(first) and not _is_endpoint_segment(next_segment):
        return "/" + remainder, None

    if _KEY_SEGMENT_RE.match(first):
        return "/" + rest, first

    return "/" + remainder, None


@dataclass(slots=True)
class AppState:
    settings: Settings
    cache: TTLCache
    disk: DiskCache
    client: V4Client
    images: httpx.AsyncClient
    series: SeriesBuilder
    search: SeriesSearch | TmdbSearch
    updates: UpdatesBuilder
    tmdb: TmdbClient | None = None
    fanart: FanartClient | None = None
    #: Requests still using this state, and whether a reload has replaced it.
    active: int = 0
    retired: bool = False

    async def aclose(self) -> None:
        await self.client.aclose()
        if self.tmdb:
            await self.tmdb.aclose()
        if self.fanart:
            await self.fanart.aclose()
        await self.images.aclose()


class PinState:
    """Give each request one AppState for its whole life, so a reload cannot change it half way through.

    A replaced state is closed by whichever request finishes with it last.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        current: AppState | None = getattr(scope["app"].state, "proxy", None) if "app" in scope else None
        if scope["type"] != "http" or current is None:
            await self.app(scope, receive, send)
            return
        scope["mptvseries_state"] = current
        current.active += 1
        try:
            await self.app(scope, receive, send)
        finally:
            current.active -= 1
            if current.retired and not current.active:
                await current.aclose()


# --------------------------------------------------------------------- middleware
class CollapseSlashes:
    """Pure-ASGI middleware: `//api/...` -> `/api/...`, and drop the legacy apikey segment.

    Implemented as raw ASGI rather than BaseHTTPMiddleware so the rewrite happens before
    Starlette's router inspects the path, and so streaming responses stay unbuffered.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        original = scope.get("path", "")
        rewritten, key_segment = _normalise_path(original)

        if rewritten != original:
            # Mutate the scope in place; do NOT copy it. uvicorn builds its own scope dict
            # (uvicorn/protocols/http/h11_impl.py:205-220), hands that same object to the request cycle
            # (h11_impl.py:243, stored at :389) and logs from it:
            # `get_path_with_query_string(self.scope)` at h11_impl.py:482-487, which reads `scope["path"]`
            # (uvicorn/protocols/utils.py:58-62). Measured against uvicorn 0.52.4 with a real server:
            # the previous `scope = dict(scope)` routed the copy while uvicorn kept logging the ORIGINAL,
            # so the plugin's apikey appeared verbatim in the access line of every `//api/...` request.
            # Copying also discards the `raw_path` uvicorn derived from the wire bytes (h11_impl.py:202-216),
            # which is exactly why the routed path and the logged path disagreed.
            scope["path"] = rewritten
            # path_params/routing derive from `path`; keep raw_path consistent too so access
            # logs and any downstream URL reconstruction agree.
            prefix = scope.get("root_path") or ""
            scope["raw_path"] = (prefix + rewritten).encode("utf-8", "surrogateescape")
            # The one line this app writes about a request path, and it names the MASKED incoming form.
            # Printing `original` here would leak the plugin's key exactly like uvicorn's access line did:
            # the rewrite is only safe to log once the segment it removed has been replaced by a marker.
            # Nothing downstream needs the key value again — the proxy owns its own v4 credentials.
            log.debug(
                "path normalised %r -> %r (apikey segment %s)",
                _mask_key_segment(original, key_segment),
                rewritten,
                _MASKED_KEY_MARK if key_segment else "absent",
            )

        await self.app(scope, receive, send)


def _normalise_path(path: str) -> tuple[str, str | None]:
    """Rewrite one incoming request path into a routable one, and report the apikey it removed.

    Returned as `(path, key_segment)` rather than a bare path so the caller can mask exactly what was
    taken out. `CollapseSlashes.__call__` is the only place that prints a path before routing has had a
    chance to hide it, and uvicorn's access line prints whatever the scope says — see that method.
    """
    # 1. Collapse runs of slashes produced by ZipInterface/Banners concatenation.
    collapsed = re.sub(r"//+", "/", path)
    if not collapsed.startswith("/"):
        collapsed = "/" + collapsed

    # 2. Strip the `/api` prefix, then a legacy key segment when one is present.
    remainder = (
        collapsed[len("/api") :]
        if collapsed == "/api"
        else (collapsed[len("/api") :] if collapsed.startswith("/api/") else None)
    )

    if remainder is None:
        return collapsed, None

    remainder = remainder.lstrip("/")
    if not remainder:
        return "/", None

    return _split_key(remainder)


def _mask_key_segment(path: str, key_segment: str | None) -> str:
    """`path` with the apikey `_split_key` removed replaced by the marker, in place.

    Needed because the *incoming* form of a path is the only interesting one to log (it is where
    `//api/...` and the key segment are visible at all), and it is therefore the only form that can leak.
    The rewritten path needs no masking: the key is not in it by construction.

    The match is a whole slash-delimited segment, anchored on both sides, rather than a substring
    replacement: a key is operator-supplied text (`_KEY_SEGMENT_RE` allows `.`/`-`), and replacing the
    first occurrence of a bare substring would mask part of some *other* segment that happens to contain
    it while leaving the real key in place.
    """
    if not key_segment:
        return path
    pattern = re.compile(r"(?<=/)" + re.escape(key_segment) + r"(?=/|$)")
    return pattern.sub(_MASKED_KEY_MARK, path, count=1)


# ---------------------------------------------------------------------- lifespan
def _build_state(settings: Settings) -> AppState:
    cache = TTLCache(max_entries=8192)
    client = V4Client(settings, cache)
    tmdb = TmdbClient(settings, cache) if settings.metadata_provider == "tmdb" else None
    fanart = FanartClient(settings, cache) if tmdb and settings.fanart_api_key else None
    state = AppState(
        settings=settings,
        cache=cache,
        disk=DiskCache(settings.cache_dir),
        client=client,
        images=httpx.AsyncClient(
            timeout=httpx.Timeout(settings.request_timeout, read=60.0),
            headers={"User-Agent": settings.user_agent},
            follow_redirects=True,
        ),
        series=TmdbSeriesBuilder(tmdb, settings, fanart) if tmdb else SeriesBuilder(client, settings),
        search=TmdbSearch(tmdb, settings) if tmdb else SeriesSearch(client, settings),
        updates=TmdbUpdatesBuilder(tmdb, settings) if tmdb else UpdatesBuilder(client, settings),
        tmdb=tmdb,
        fanart=fanart,
    )
    if tmdb:
        log.info(NOTICE)
    return state


async def reload_settings(app: FastAPI) -> Settings:
    """Read the settings again and apply them without restarting.

    Nothing changes if they are invalid. HOST, PORT and the certificate belong to the listening socket, so
    those still need a restart.
    """
    settings: Settings = app.state.load_settings()
    level = resolve_level(settings.log_level)
    old: AppState | None = getattr(app.state, "proxy", None)
    configure_logging(settings)
    # uvicorn sets its own loggers' levels at startup, which would otherwise outlive the old LOG_LEVEL.
    for name in ("uvicorn.error", "uvicorn.access"):
        if logging.getLogger(name).level:
            logging.getLogger(name).setLevel(level)
    if old is not None:
        app.state.proxy = _build_state(settings)
        old.retired = True
        if not old.active:
            await old.aclose()
    app.state.settings = settings
    log.info("settings reloaded (metadata_provider=%s)", settings.metadata_provider)
    return settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: Settings = app.state.settings
    app.state.proxy = _build_state(settings)

    log.info(
        "mptvseries_api %s ready (season_type=%s actors=%s banners_in_updates=%s)",
        __version__,
        settings.season_type,
        settings.enable_actors,
        settings.updates_include_banners,
    )
    try:
        yield
    finally:
        await app.state.proxy.aclose()


# ------------------------------------------------------------------- app factory
def create_app(settings: Settings | None = None, load: Callable[[], Settings] = Settings) -> FastAPI:
    """`load` reads the settings again on reload; the CLI passes one that keeps its command line overrides."""
    resolved = settings or get_settings()
    # Handlers go on the root logger so uvicorn's own records (startup + one line per request)
    # land in the rotating file too. cli.py has to hand uvicorn `log_config=None` for that to hold.
    configure_logging(resolved)

    app = FastAPI(
        title="mptvseries_api",
        version=__version__,
        summary="MP-TVSeries metadata proxy (legacy TheTVDB v1 API -> TVDB v4 or TMDb).",
        lifespan=lifespan,
        docs_url="/debug/docs",
        openapi_url="/debug/openapi.json",
    )
    app.state.settings = resolved
    app.state.load_settings = load
    app.add_middleware(PinState)
    app.add_middleware(CollapseSlashes)
    app.include_router(build_router(resolved, lambda: app.state.settings, lambda: reload_settings(app)))

    _register_error_handlers(app)
    _register_routes(app)
    # After the routes: this replaces Starlette's own 404 handler, which FastAPI has already installed.
    # Ordering is load-bearing — registering it before `_register_routes` would let FastAPI's JSON default
    # overwrite it and every unmatched path would be back to answering `{"detail":"Not Found"}`.
    _register_starlette_404_as_xml(app)
    return app


# ------------------------------------------------------------- error translation
def _register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(V4NotFound)
    async def _not_found(request: Request, exc: V4NotFound) -> Response:
        log.info("not found: %s (%s)", request.url.path, exc)
        return Response(error_document(str(exc)), media_type=XML_MEDIA_TYPE, status_code=404)

    @app.exception_handler(V4Error)
    async def _upstream(request: Request, exc: V4Error) -> Response:
        log.error("upstream failure on %s: %s", request.url.path, exc)
        # A shape error carries status=200 because that is literally what upstream sent. Reporting a
        # failure with a success code is how `curl` says "it worked" while the body is an error page,
        # so anything that is not a real upstream success code gets promoted to 502.
        status = 502 if exc.status is None or 200 <= exc.status < 300 or exc.status >= 500 else exc.status
        return _failure_response(request, f"upstream error: {exc}", status)

    @app.exception_handler(httpx.HTTPError)
    async def _transport(request: Request, exc: httpx.HTTPError) -> Response:
        log.error("transport failure on %s: %s", request.url.path, exc)
        return _failure_response(request, f"transport error: {exc}", 502)

    @app.exception_handler(UpstreamUnavailable)
    async def _unavailable(request: Request, exc: UpstreamUnavailable) -> Response:
        """An empty document that came from a failed upstream fetch is reported as one.

        The whole point of this handler: `search.py` and `updates.py` used to catch `V4Error`, log it, and hand
        back an empty collection, so the proxy answered 200 with `<Series />` / `<Data time=…/>` — a response
        whose status, body, and (previously) log line disagreed with each other. Raising instead of swallowing
        puts the failure where the plugin can act on it:

          * OnlineAPI.cs:541 `GetResponse()` throws on a non-2xx, :548-557 returns a null stream, Generic
            returns a null node (:514), and GetUpdates.cs:47-50 then logs "Failed to get updates from 'zip'
            file, trying 'xml'..." and retries the .xml form — i.e. the plugin's own documented recovery path
            is only reachable through a failed request, never through a successful empty one.
          * GetLanguages.cs:49 and GetSeries.cs:121 both branch on a null root, so an XML `<Error>` at 502 is
            parseable and lands in the branch that means "no data", while a 200-with-nothing lands in the
            branch that means "no results".

        Status handling mirrors the V4Error rule above: a real upstream code survives translation (a 401 must
        stay a 401 — T22's whole complaint was that an upstream 401 looked identical to a zero-hit search), and
        anything else, including a transport failure with no status, becomes 502.
        """
        log.error("upstream unavailable on %s: %s", request.url.path, exc)
        status = exc.status if exc.status is not None and 400 <= exc.status < 500 else 502
        return _failure_response(request, f"upstream unavailable: {exc}", status, upstream_status=status)


def _register_starlette_404_as_xml(app: FastAPI) -> None:
    """Make an unmatched path answer 404 in XML, the only language the plugin can read.

    The measured defect (CURL_TESTING.md §11 promises "errors arrive as XML"): every failure this app
    raises itself — `V4NotFound`, `V4Error`, an unknown update window — was already an XML `<Error>`
    document, but a path that matches no route at all never reached those handlers. Starlette's router
    raised its own `HTTPException(404)` and FastAPI's default answered it with JSON:

        GET /api/{key}/no-such-endpoint.xml   -> 404 application/json {"detail":"Not Found"}

    The status code was honest; the body language was not. OnlineAPI.cs:482-506 hands every response body
    to `XmlDocument.LoadXml`, which throws on `{"detail":…}` — so a plugin that mistypes an endpoint, or
    points at a proxy built without one, gets an exception where the guide promised a parseable error.

    Why this is not just `app.exception_handler(StarletteHTTPException)`:
      * FastAPI's own handler for that exception type is registered on the shared exception middleware,
        and overriding it changes what `/debug/*` and `/healthz` answer too — including the 404 FastAPI
        raises for its own missing docs/OpenAPI routes. Those endpoints are JSON by contract; wrapping
        them in `<Data><Error>` would make a diagnostics endpoint describe itself as something it is not.
      * Replacing `router.default` is the seam Starlette leaves open: `Router.__init__` sets
        `self.default = self.not_found` (starlette 1.6.0 routing.py:588), `Router.not_found` is what raises
        the JSON 404 (routing.py:616-629), and `await self.default(...)` is the last thing `Router.app`
        does when nothing matched (routing.py:720). Substituting it changes only genuinely-unmatched paths,
        so every response this app builds deliberately — including JSON `/healthz` — is untouched.
      * A method mismatch does NOT land here. Starlette keeps the first partial route match and dispatches
        it before `default` runs (starlette 1.6.0 routing.py:692-701), and the route raises its own 405
        (routing.py:275). So this handler only ever sees paths no route recognised — exactly a 404.
        Deriving 405 from the request method here would invent a status the router never earned.
    """
    router = app.router
    original_default = router.default

    # Starlette's own aliases, not `dict[str, Any]`: `Router.default` is typed as
    # `Callable[[Scope, Receive, Send], Awaitable[None]]` where Scope is `MutableMapping[str, Any]`
    # (starlette/types.py:19-27), and a narrower `dict[...]` parameter is unsound for an assignment mypy
    # checks in both directions — a caller may hand any MutableMapping.
    async def not_found(scope: Scope, receive: Receive, send: Send) -> None:
        # Report the route path, not the raw scope path. Starlette routes on `get_route_path(scope)`
        # (routing.py:704, defined at _utils.py:96-105: `path` minus `root_path`, returning `path` unchanged
        # when root_path is empty or is not a prefix). Under a root_path mount, an error naming
        # scope["path"] would quote a prefix the proxy never advertised — the same "which path is real?"
        # ambiguity logsetup's startup line exists to remove. Reproduced here rather than imported: it is
        # four lines of public semantics against a private name (`starlette._utils`), and a proxy that
        # refuses to start because a helper moved is worse than one that states the rule it follows.
        route_path = scope.get("path", "")
        root_path = scope.get("root_path") or ""
        if root_path and route_path.startswith(root_path):
            route_path = route_path[len(root_path) :] or "/"
        if route_path.startswith(_JSON_DIAGNOSTIC_PREFIXES):
            # /debug/docs, /debug/openapi.json and anything under a mistyped /debug/… stay FastAPI-shaped.
            await original_default(scope, receive, send)
            return

        # Routing runs after CollapseSlashes, so this path is already normalised: the apikey segment is gone
        # by construction and cannot be echoed into an error body. No masking call belongs here — adding one
        # would imply the key could still be present.
        # Same shape as every other failure this proxy emits: a declaration (OnlineAPI.cs:503-504 reads
        # FirstChild.NextSibling, so without one the root is null and the response parses as "no data") and
        # an <Error> node carrying a human-readable reason.
        body = Response(
            error_document(f"no such endpoint: {route_path}"),
            media_type=XML_MEDIA_TYPE,
            status_code=404,
        )
        log.info("unmatched path %s -> HTTP 404 as XML", route_path)
        await body(scope, receive, send)

    router.default = not_found


def _failure_response(request: Request, reason: str, status: int, *, upstream_status: int | None = None) -> Response:
    """One failure answer, in the language the caller can actually read.

    Two rules kept in one place, because they used to be spelled out separately in three handlers and one of
    those spellings was wrong:

      * On the plugin's surface the body is XML. `OnlineAPI.cs:482-506` hands every response body to
        `XmlDocument.LoadXml`, so a JSON `{"detail":…}` there throws where the guide promises an error.
      * On `/debug/*` and `/healthz` the body stays JSON — `_JSON_DIAGNOSTIC_PREFIXES`, the same rule
        `_register_starlette_404_as_xml` already applies to 404s. Measured 2026-10-25, before this existed:
        `GET /debug/languages` against an unreachable upstream answered **502 + XML** while `/healthz` and
        `/debug/routes` on the same broken server answered JSON. A diagnostics endpoint that changes language
        precisely when the thing it reports on is broken is the least useful shape it could have: the operator
        reaches for `jq`, gets "Expecting value: line 1 column 1", and is back to guessing.

    The status code is deliberately not softened. A degraded diagnostic is still reported as degraded; only the
    form changes, so that reading the answer does not require a second kind of parser.
    """
    headers: dict[str, str] = {}
    if upstream_status is not None:
        # The reason travels with the status. Measured 2026-10-27 on the user's run: a failed `updates_all`
        # answered HTTP 400 with an XML `<Error>` naming upstream's own complaint, while the header said only
        # `endpoint=request failed=400`. The harness then asserted that string for PRESENCE and scored it as a
        # healthy endpoint. A failure header must name what failed, because "failed=400" is indistinguishable
        # from a 400 the plugin asked for (a bad update type, an empty seriesname).
        headers[_UPSTREAM_STATUS_HEADER] = _safe_header_value(f"endpoint=request failed={status} reason={reason}")
    if request.url.path.startswith(_JSON_DIAGNOSTIC_PREFIXES):
        return JSONResponse(
            {"error": reason, "status": status, "path": request.url.path, "degraded": True},
            status_code=status,
            headers=headers,
        )
    return Response(error_document(reason), media_type=XML_MEDIA_TYPE, status_code=status, headers=headers)


# ------------------------------------------------------------------------ routes
def _register_routes(app: FastAPI) -> None:
    def state(request: Request) -> AppState:
        return request.scope.get("mptvseries_state") or request.app.state.proxy

    def public_base(request: Request) -> str:
        configured = state(request).settings.public_base_url
        if configured:
            return configured
        forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
        scheme = forwarded_proto or request.url.scheme
        host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost"
        return f"{scheme}://{host}".rstrip("/")

    # ---------------------------------------------------------------- mirrors
    @app.get("/mirrors.xml", response_class=Response, tags=["legacy"])
    @app.get("/mirrors", include_in_schema=False)
    async def mirrors(request: Request) -> Response:
        base = public_base(request)
        root = element(None, "mirrors")
        mirror = child(root, "mirror")
        child(mirror, "id", 1)
        # <mirrorpath> is the ONLY value used to build URLs (DBOnlineMirrors.cs:172-176);
        # <interface>/<banners> are parsed into columns but never used. No trailing slash:
        # AppendAPI() adds one itself.
        child(mirror, "mirrorpath", base)
        child(mirror, "typemask", 7)  # XML=1 | Banners=2 | Zip=4
        child(mirror, "interface", base)
        child(mirror, "banners", base)
        return Response(to_bytes(root), media_type=XML_MEDIA_TYPE)

    # ------------------------------------------------------------- languages
    @app.get("/languages.xml", response_class=Response, tags=["legacy"])
    @app.get("/languages", include_in_schema=False)
    async def languages(request: Request) -> Response:
        ctx = state(request)
        if ctx.settings.metadata_provider == "tmdb":
            view = LanguageRecordView(rows=list(LANGUAGES), record_count=len(LANGUAGES), source="tmdb_static")
        else:
            view = await _language_view(ctx)
        root = element(None, "Languages")
        for language_id, name, code in view.rows:
            record = child(root, "Language")
            child(record, "id", language_id)
            child(record, "name", name)
            child(record, "abbreviation", code)
        # The body is byte-for-byte what it was before this diagnostic existed: the ONLY addition is a header.
        # That split is the guard tests/test_plugin_contract_compliance.py pins — the plugin's parse path
        # (GetLanguages.cs:52-70, `<Language>` children read for id/name/abbreviation) cannot see any of it,
        # so making class 1 visible cannot itself become a class-2 defect.
        return Response(
            to_bytes(root),
            media_type=XML_MEDIA_TYPE,
            headers={_LANGUAGES_HEADER: _languages_header(view)},
        )

    # ----------------------------------------------------------- GetSeries.php
    @app.get("/GetSeries.php", response_class=Response, tags=["legacy"])
    @app.get("/getseries.php", include_in_schema=False)
    async def get_series(request: Request) -> Response:
        name = request.query_params.get("seriesname") or request.query_params.get("q") or ""
        language = request.query_params.get("language") or "en"
        if not name.strip():
            return Response(error_document("seriesname is required"), media_type=XML_MEDIA_TYPE, status_code=400)
        # `search_xml` now raises `UpstreamUnavailable` when v4 /search failed, which the V4Error-style handler
        # below turns into an XML 502. What survives to this line is a real answer: either hits, or a genuine
        # zero-hit document (which GetSeries.cs:124-126 needs in order to retry with "en").
        outcome = await state(request).search.search_xml(name, language)
        return Response(
            outcome.document,
            media_type=XML_MEDIA_TYPE,
            headers={_UPSTREAM_STATUS_HEADER: _safe_header_value(outcome.header_value())},
        )

    # ------------------------------------------------- series/{id}/all/{lang}.zip
    @app.get("/series/{series_id}/all/{language}", response_class=Response, tags=["legacy"])
    async def series_bundle(request: Request, series_id: int, language: str) -> Response:
        language = _strip_extension(language, ".zip")
        ctx = state(request)
        cache_key = f"bundle:{series_id}:{language}"
        if ctx.settings.metadata_provider == "tmdb":
            cache_key = f"tmdb:{cache_key}"
            if ctx.settings.fanart_api_key:
                cache_key = f"fanart:{cache_key}"

        cached = ctx.disk.get(cache_key, ctx.settings.ttl_series + ctx.settings.ttl_episodes)
        if cached is not None:
            return Response(cached, media_type=ZIP_MEDIA_TYPE, headers=_zip_headers(cache_key))

        bundle = await ctx.series.build_bundle(series_id, language)
        payload = bundle.as_zip()
        ctx.disk.set(cache_key, payload)
        return Response(payload, media_type=ZIP_MEDIA_TYPE, headers=_zip_headers(cache_key))

    # ------------------------------------------------- updates/updates_{type}.*
    @app.get("/updates/updates_{update_type}.zip", response_class=Response, tags=["legacy"])
    @app.get("/updates/updates_{update_type}.xml", response_class=Response, tags=["legacy"])
    async def updates(request: Request, update_type: str) -> Response:
        if update_type not in UPDATE_WINDOWS:
            return Response(
                error_document(f"unknown update type {update_type!r}"), media_type=XML_MEDIA_TYPE, status_code=404
            )
        ctx = state(request)
        # Collect once, then serialise. The counts (series/episode/banner) are the diagnostic; the document is
        # what gets served. Doing both from one `collect()` call is also what keeps the header numbers and the
        # body records describing the same upstream read.
        sets = await ctx.updates.collect(update_type)
        document = ctx.updates.document(sets)
        header = _safe_header_value(_updates_header_value(update_type, sets))

        if request.url.path.endswith(".xml"):
            return Response(document, media_type=XML_MEDIA_TYPE, headers={_UPSTREAM_STATUS_HEADER: header})
        payload, _ = ctx.updates.zip_for(update_type, document)
        return Response(
            payload,
            media_type=ZIP_MEDIA_TYPE,
            headers={**_zip_headers(f"updates:{update_type}"), _UPSTREAM_STATUS_HEADER: header},
        )

    # ------------------------------------------------- user endpoints (no-ops)
    @app.api_route("/User_Rating.php", methods=["GET", "POST"], response_class=Response, tags=["legacy"])
    async def submit_rating(request: Request) -> Response:
        item_id = request.query_params.get("itemid", "")
        rating = request.query_params.get("rating", "")
        log.info(
            "rating no-op accepted: itemtype=%s itemid=%s rating=%s",
            request.query_params.get("itemtype"),
            item_id,
            rating,
        )
        return Response(status_document("OK"), media_type=XML_MEDIA_TYPE)

    @app.api_route("/GetRatingsForUser.php", methods=["GET", "POST"], response_class=Response, tags=["legacy"])
    async def get_ratings(request: Request) -> Response:
        # GetUserRatings.cs:113-117 treats /Data/Error as an expected outcome (log + return),
        # so this is the graceful way to say "the proxy does not carry ratings".
        return Response(error_document("ratings are not available through this proxy"), media_type=XML_MEDIA_TYPE)

    @app.api_route("/User_Favorites.php", methods=["GET", "POST"], response_class=Response, tags=["legacy"])
    async def favorites(request: Request) -> Response:
        if request.query_params.get("type"):
            return Response(status_document("OK"), media_type=XML_MEDIA_TYPE)
        root = element(None, "Data")  # empty list: GetUserFavourites.cs iterates <Series> children
        return Response(to_bytes(root), media_type=XML_MEDIA_TYPE)

    # ------------------------------------------------------ artwork re-hosting
    @app.api_route("/banners/{path:path}", methods=["GET", "HEAD"], response_class=Response, tags=["artwork"])
    async def banners(request: Request, path: str) -> Response:
        ctx = state(request)
        # Upstream artwork URLs always carry a `banners/` segment
        # (`https://artworks.thetvdb.com/banners/v4/series/7880/posters/x.jpg`), but
        # `relative_artwork_path()` deliberately strips it so the plugin can concatenate the path
        # onto `{mirrorpath}//banners/` (DBOnlineMirrors.cs:176 + OnlineAPI.cs:305). Re-add it here
        # or every proxied image resolves to a 404 shape (`/v4/series/...`) and 502s at the origin.
        # Tolerated both ways so hand-built smoke-test URLs with the prefix still work.
        relative = path.lstrip("/")
        if not relative.lower().startswith("banners/"):
            relative = "banners/" + relative
        url = f"{ctx.settings.tvdb_artwork_origin.rstrip('/')}/{relative}"
        if path.lstrip("/").startswith("tmdb/"):
            match = _TMDB_IMAGE.fullmatch(path.lstrip("/"))
            if match is None:
                return Response(status_code=404)
            url = f"{ctx.settings.tmdb_image_origin.rstrip('/')}/{match[1]}/{match[2]}"
        if path.lstrip("/").startswith("fanart/"):
            match = _FANART_IMAGE.fullmatch(path.lstrip("/"))
            if match is None or ".." in match[1]:
                return Response(status_code=404)
            url = f"https://{ASSET_HOST}/{match[1]}"
        try:
            upstream = await ctx.images.send(ctx.images.build_request("GET", url))
        except httpx.HTTPError as exc:
            log.warning("artwork fetch failed for %s: %s", url, exc)
            return Response(status_code=502)

        if upstream.status_code != 200:
            status = upstream.status_code
            await upstream.aclose()
            return Response(status_code=status if status in (403, 404) else 502)

        media_type = upstream.headers.get("content-type", "application/octet-stream")
        headers = {
            # Artwork paths are content-addressed, so a long TTL is safe and keeps the plugin's
            # image downloader from re-fetching banners it already has.
            "cache-control": "public, max-age=2592000",
            "content-length": upstream.headers.get("content-length", ""),
        }
        headers = {key: value for key, value in headers.items() if value}

        async def stream():
            try:
                async for chunk in upstream.aiter_bytes():
                    yield chunk
            finally:
                await upstream.aclose()

        return StreamingResponse(stream(), media_type=media_type, status_code=200, headers=headers)

    # ----------------------------------------------------------------- credits
    @app.get("/about", response_class=HTMLResponse, tags=["diagnostics"])
    async def about(request: Request) -> HTMLResponse:
        logo_path = state(request).settings.tmdb_logo_path
        logo = '<p><a href="/about/tmdb-logo"><img src="/about/tmdb-logo" alt="TMDB" width="120"></a></p>'
        return HTMLResponse(
            "<!doctype html><meta charset=utf-8><title>About mptvseries_api</title>"
            f"<h1>mptvseries_api {__version__}</h1><h2>Credits</h2>"
            f"{logo if logo_path and logo_path.is_file() else ''}<p>{NOTICE}</p>"
            '<p>Series banners from <a href="https://fanart.tv">fanart.tv</a>.</p>'
            '<p><a href="https://www.themoviedb.org">themoviedb.org</a></p>'
        )

    @app.get("/about/tmdb-logo", include_in_schema=False)
    async def tmdb_logo(request: Request) -> Response:
        logo_path = state(request).settings.tmdb_logo_path
        if not logo_path or not logo_path.is_file():
            return Response(status_code=404)
        return FileResponse(logo_path)

    # ------------------------------------------------------------- diagnostics
    @app.get("/healthz", tags=["diagnostics"])
    async def healthz(request: Request) -> JSONResponse:
        """Always answers 200 with JSON, and says which part is degraded.

        `/healthz` is a diagnostics endpoint, not part of the v1 surface the plugin parses. Two things
        it used to get wrong, both measured:
          * A failing upstream probe let `V4Error` escape into the XML error handler, so the health
            check answered **XML** — and, because the exception carried status 200, did so with a success
            code. A health endpoint that cannot report illness is not one.
          * It probed `/status` only, which answers 200 `"OK"` behind a garbage token, so it could never
            have reported a bad key. `credentials` is checked through `/login`, separately, and its
            failure is reported as a field rather than raised.

        The status code stays 200 even when both probes fail: this endpoint's job is to describe the
        proxy, and "degraded" is a description, not an HTTP error. Read `.status`/`.upstream`/`.credentials`.
        """
        ctx = state(request)
        if ctx.settings.metadata_provider == "tmdb":
            return JSONResponse({"status": "ok", "version": __version__, "provider": "tmdb", "attribution": NOTICE})
        upstream = await ctx.client.probe_status()
        try:
            credentials = await ctx.client.verify_credentials()
        except V4Error as exc:
            credentials = {"upstream": "rejected", "detail": str(exc)}

        probes = {"upstream": upstream, "credentials": credentials}
        degraded = [name for name, result in probes.items() if _probe_failed(result)]
        return JSONResponse(
            {
                "status": "degraded" if degraded else "ok",
                "degraded": degraded,
                "version": __version__,
                "upstream": upstream,
                "credentials": credentials,
                "cache": ctx.cache.stats(),
                "settings": {
                    "season_type": ctx.settings.season_type,
                    "enable_actors": ctx.settings.enable_actors,
                    "updates_include_banners": ctx.settings.updates_include_banners,
                    "public_base_url": ctx.settings.public_base_url,
                },
            }
        )

    @app.get("/debug/routes", tags=["diagnostics"])
    async def routes(request: Request) -> JSONResponse:
        return JSONResponse(
            {
                # Mounts and ASGI sub-applications have no `path`, hence the getattr guard.
                "routes": sorted({p for p in (getattr(r, "path", "") for r in request.app.routes) if p}),
                "update_windows": UPDATE_WINDOWS,
            }
        )

    @app.get("/debug/languages", tags=["diagnostics"])
    async def debug_languages(request: Request) -> JSONResponse:
        """Say exactly why `languages.xml` is empty, without a server log and without a probe script.

        Why a route rather than only the INFO log line (measured 2026-10-25): the Windows run reported
        `server log inspected: NOT FOUND - log-based checks were skipped`, so T17/T66 skipped, T18/T19 failed,
        and the one line that could have told the operator "upstream returned nothing" from "our filter dropped
        everything" was unreachable. The response header carries the counts; this route carries the *words*,
        including which field names upstream actually used.

        JSON on purpose, like `/healthz` and `/debug/routes`: it is a diagnostics endpoint, and
        `_JSON_DIAGNOSTIC_PREFIXES` keeps its 404 FastAPI-shaped for the same reason. It is NOT part of the v1
        surface and the plugin never requests it — which is also why nothing here can regress
        tests/plugin_contract.py.
        """
        view = await _language_view(state(request))
        return JSONResponse(
            {
                "endpoint": "/languages.xml",
                "publishable_rows": len(view.rows),
                "abbreviations": sorted({row[2] for row in view.rows}),
                "verdict": view.verdict,
                "empty_because": _language_empty_reason(view),
                "counts": view.counts(),
                # The class-1 evidence: what upstream's records are actually keyed by. Live legacy table answers
                # [abbreviation, englishName, id, name]; the pinned spec/fixture say [id, name, nativeName,
                # shortCode]. A reader who can see these two lists does not need my source to diagnose.
                "code_keys_seen": view.key_names(),
                # Which accepted code field names were PRESENT and null. Measured 2026-10-27 on real v4:
                # {shortCode: 185}. Read this next to `payload_field_names` and the emptiness explains itself;
                # before this field existed the header claimed "no code field" beside a tally listing that same
                # field on every record.
                "null_code_fields": dict(sorted(view.null_code_fields.items())),
                "payload_field_names": dict(sorted(view.payload_field_names.items())),
                "accepted_code_fields": list(LANGUAGE_CODE_KEYS),
                # Where the published rows came from, and what went wrong if a fallback was tried and failed.
                "source": view.source,
                "fallback_error": view.fallback_error,
                "fallback_url": state(request).settings.languages_fallback_target,
                "cache": {"key": _LANGUAGES_CACHE_KEY, "ttl_seconds": state(request).settings.ttl_languages},
            }
        )


# --------------------------------------------------------------------- languages
_LANGUAGES_CACHE_KEY = "languages"


async def _language_view(ctx: AppState) -> LanguageRecordView:
    """Publishable v1 language rows plus the account of how they were derived, from the TTL cache.

    The cached value used to be the row list alone. It is now the whole `LanguageRecordView`, because a
    diagnostic that is recomputed per request and a diagnostic that is served from cache disagree the moment
    either one is wrong — and `/languages.xml` (header) and `/debug/languages` (JSON) must state the same
    counts as each other and as the INFO line, or the reader is back to guessing which of three numbers to
    believe. One computation, three views of it.

    This used to read `ctx.cache.get("languages")` and never write it, so the branch was always a miss:
    every plugin run re-fetched `/languages`, `ttl_languages` was referenced nowhere in `src/`, and a
    measured five proxy requests produced five upstream calls (while `updates_month.xml` x3 produced
    three calls inside the first request and none after). cache.py's own docstring says caching "is what
    keeps the upstream key alive" — a read-only cache is a guard that never engages.

    Two keys, because they answer two different questions:
      * `languages:records` holds the raw upstream payload (single-flight protected), so concurrent
        requests collapse to one call and a filter bug cannot poison what upstream said.
      * `languages` holds the derived view — rows plus counts — which is what actually gets served.
    """
    cached = ctx.cache.get(_LANGUAGES_CACHE_KEY)
    if isinstance(cached, LanguageRecordView):
        return cached

    payload = await ctx.client.get_cached(
        "/languages",
        cache_key=f"{_LANGUAGES_CACHE_KEY}:records",
        ttl=ctx.settings.ttl_languages,
    )
    records = payload.get("data") or []

    # The filtering itself lives in langs.language_record_view, shared with `mptvseries-api check` through
    # publishable_language_rows, so the number this route logs is the number it emits and the number `check`
    # prints are one number.
    view = language_record_view(records)
    view.source = "v4"

    # `fallback_worthy`, not "empty": only present-but-null is another table's problem to solve. An empty
    # `<Languages />` caused by field names we do not recognise is OUR reader's problem, and one caused by codes
    # our culture table rejects is OUR mapping table's problem — rescuing either would hide it.
    if view.fallback_worthy and ctx.settings.languages_fallback_target:
        view = await _language_view_with_fallback(ctx, view)

    # The old line said "(%d filtered as unmappable/duplicate)" for every gap between records and rows. That
    # phrasing is what misdirected the 2026-10-25 investigation: 183 live records produced 0 rows because the
    # code field was named `abbreviation` and the filter read `shortCode`/`code`, so nothing here was filtered
    # as unmappable. The counts are printed in one fixed shape (so a reader or a grep can rely on them) and the
    # verdict states which mechanism actually fired, from data, never from a default.
    # One shape only: `verdict()` opens with the same `%d publishable row(s) from %d record(s)` prefix in every
    # branch, so adding it here too would print one number twice and invite a reader to look for a difference
    # between the two copies. Log line, header and JSON are three views of one computation (see _language_view).
    log.info("languages.xml: %s", view.verdict)
    if view.missing_code_field:
        log.warning(
            "languages.xml: %d record(s) carry none of the accepted code field names %s; upstream fields seen: %s",
            view.record_count,
            "/".join(LANGUAGE_CODE_KEYS),
            ",".join(sorted(view.payload_field_names)) or "(none)",
        )
    if view.code_field_present_but_null and not view.rows:
        # The 2026-10-27 v4 shape. Named separately from the warning above because the fix is opposite: nothing
        # has to be recognised, the field is already recognised and empty.
        log.warning(
            "languages.xml: %d record(s) carry an accepted code field that is null on every one of them (%s); "
            "source=%s",
            view.record_count,
            ",".join(f"{key}={count}" for key, count in sorted(view.null_code_fields.items())),
            view.source,
        )

    ctx.cache.set(_LANGUAGES_CACHE_KEY, view, ctx.settings.ttl_languages)
    return view


async def _language_view_with_fallback(ctx: AppState, v4_view: LanguageRecordView) -> LanguageRecordView:
    """Ask the keyless legacy language table when v4's table produced no codes at all.

    Why a fallback is legitimate here and not elsewhere: this is reference data, not user data. The plugin asks
    for a list of languages; `api.thetvdb.com/languages` (measured 2026-10-27: HTTP 200 keyless, 183 records,
    `abbreviation` populated) is the same reference data in the shape `GetLanguages.cs:59` reads. Serving it
    turns "the language picker is empty" into a working picker instead of an error the plugin cannot act on.

    What it refuses to do:
      * fire when v4 returned codes our table rejected (`code_found_but_unmappable`) — that is our mapping
        table's problem, and quietly answering from another table would hide it;
      * report success when the fallback also failed. The v4 view is returned unchanged apart from
        `fallback_error`, so header/JSON/log still describe the original emptiness and name why the rescue did
        not work. "Both tables failed" must not read as "there are no languages".
    """
    url = ctx.settings.languages_fallback_target
    assert url is not None  # caller checked settings.languages_fallback_target
    log.warning(
        "languages.xml: v4 produced 0 publishable rows from %d record(s) (source=v4); trying the keyless "
        "legacy table at %s",
        v4_view.record_count,
        url,
    )
    try:
        payload = await ctx.client.get_absolute_cached(
            url,
            cache_key=f"{_LANGUAGES_CACHE_KEY}:legacy:records",
            ttl=ctx.settings.ttl_languages,
        )
    except V4Error as exc:
        log.warning("languages.xml: legacy language table %s failed: %s", url, exc)
        v4_view.fallback_error = _safe_header_value(f"{url}: {exc}")
        return v4_view

    fallback = language_record_view(payload.get("data") or [])
    if not fallback.rows:
        log.warning(
            "languages.xml: legacy table %s produced 0 publishable rows from %d record(s) too; serving the v4 "
            "diagnosis instead",
            url,
            fallback.record_count,
        )
        v4_view.fallback_error = _safe_header_value(f"{url}: 0 publishable rows from {fallback.record_count} record(s)")
        return v4_view

    fallback.source = "v4+legacy_fallback"
    log.info(
        "languages.xml: rows served from the keyless legacy table after v4 /languages produced none (%s)",
        fallback.verdict,
    )
    return fallback


def _languages_header(view: LanguageRecordView) -> str:
    """Sanitise the diagnostic for transport in a header value.

    `LanguageRecordView.verdict`/`header_value` are ASCII by construction, but the payload field names they
    quote come from upstream. httpx rejects a newline inside a header value, and letting upstream's data break
    our response framing would be a new defect created by a diagnostics feature — so anything outside printable
    ASCII is dropped here rather than trusted.
    """
    return _safe_header_value(view.header_value())


def _language_empty_reason(view: LanguageRecordView) -> str | None:
    """One machine-readable token for the emptiness, so a harness can branch on it.

    `ok` is a real value rather than an absence: "the endpoint worked and produced rows" has to be reportable,
    or a check that only fires on trouble cannot distinguish 'clean' from 'not measured' — the same reason this
    project's tools never fold exit 0 and exit 2 together.
    """
    if view.rows:
        return "ok"
    if view.no_records:
        return "upstream_returned_nothing"
    if view.missing_code_field:
        return "code_field_name_not_recognised"
    if view.code_field_present_but_null:
        # Distinct from the token above, because the two read opposite things off the same payload: one says
        # "no accepted field name appeared" (widen the reader), the other says "the field is there and empty on
        # every record" (fetch a table that carries codes — see _language_view_with_fallback). Reporting the
        # second as the first is what made the 2026-10-27 header contradict its own field tally.
        return "code_field_present_but_null"
    if view.label_valued_code_fields:
        # Distinct from `codes_unmappable_by_our_table` on purpose, because the fixes are opposite: one says
        # "widen the culture table", the other says "the field you are reading is not a code table at all".
        return "codes_are_labels_not_abbreviations"
    if view.code_found_but_unmappable:
        return "codes_unmappable_by_our_table"
    return "all_records_dropped_as_duplicate_or_idless"


def _updates_header_value(update_type: str, sets: Any) -> str:
    """Counts for the updates diagnostic header.

    `empty=1` is the field that answers T49's unanswerable hint. The report said:
        "legitimately empty (nothing changed in the window) OR upstream /updates failed - check the log"
    With a 502 raised on failure, an HTTP 200 + `empty=1` now means the first branch and only the first branch;
    `degraded=[...]` names anything that was survivable (the opt-in artwork walk) so "short feed" is never
    silently reported as "no changes".

    `since=`/`lookback_days=` name the window that was actually requested upstream. Without them a 400 from
    upstream is unattributable: `updates_all` failed on the 2026-10-27 run with HTTP 400, and nothing in the
    response said what we had asked for, so "our lookback is outside upstream's 3-month window" and "upstream is
    refusing everything" looked identical. `clamped=1` is the same story from the other side — a feed shorter
    than configured, stated instead of quietly served.
    """
    return (
        f"endpoint=updates type={update_type} series={len(sets.series)} episodes={len(sets.episodes)} "
        f"banners={len(sets.banners)} empty={1 if sets.is_empty() else 0} "
        f"degraded=[{','.join(sets.degraded) if sets.degraded else '-'}] "
        f"since={sets.since} lookback_days={sets.lookback_days} clamped={1 if sets.clamped else 0}"
    )


def _safe_header_value(raw: str) -> str:
    """Keep a diagnostic header value inside what HTTP can carry.

    Every diagnostic here quotes upstream's own text (exception messages, field names). A CR or LF in that text
    would otherwise be a second header line, and httpx raises on one — so a diagnostics feature could break the
    response it is attached to. Non-printable characters are replaced rather than trusted, then the value is
    capped.
    """
    safe = "".join(character if 0x20 <= ord(character) < 0x7F else "?" for character in raw)
    return safe[: _DIAGNOSTIC_DETAIL_LIMIT * 3]


def _probe_failed(result: dict[str, Any]) -> bool:
    """True when a `/healthz` probe did not come back healthy.

    `probe_status()`/`verify_credentials()` report illness in their return value rather than raising, so
    the classification lives here — one place, testable, instead of scattered across the route.
    """
    return str(result.get("upstream", "")) not in ("success", "answered", "authenticated")


def _strip_extension(value: str, extension: str) -> str:
    lowered = value.lower()
    if lowered.endswith(extension):
        return value[: -len(extension)]
    return value


def _zip_headers(cache_key: str) -> dict[str, str]:
    """Cache-identity headers for a bundle/updates response.

    `cache_key` is not inert text: the bundle key is built from the `{language}` **path segment**, so whatever
    the client puts there ends up in a response header. Measured 2026-10-25 with real uvicorn + httptools, a
    percent-encoded newline (`/all/en%0Ax-mptvseries-api-forged%3A%20yes.zip`) reached this value verbatim and
    httptools answered the request by raising `RuntimeError("Invalid HTTP header value.")` — the connection was
    closed with **zero response bytes**, i.e. a plugin that mistyped a language got no document at all rather
    than an error it could parse. `_safe_header_value` is applied here for the same reason it is applied to the
    diagnostics headers; `tests/test_empty_but_200.py` drives the raw path to prove it.
    """
    return {"cache-control": "no-cache", "x-mptvseries-api-key": _safe_header_value(cache_key[:80])}
