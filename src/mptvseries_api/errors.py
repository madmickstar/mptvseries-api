"""Proxy-raised failures that are not upstream failures.

Why a separate module, and a separate type: `V4Error` means "TheTVDB said no". The two builders in
`search.py` and `updates.py` used to catch exactly that type and continue with an empty collection, which made
the proxy answer HTTP 200 with `<Series />` or `<Data time=…/>` holding nothing — indistinguishable from a
genuinely empty result set. The Windows curl run of 2026-10-25 measured it twice:

    T22 FAIL  GetSeries.php finds 'breaking bad'  -> HTTP 200, 0 seriesid
             hint: "an empty Series root means v4 /search answered nothing: check ... first
                    (an upstream 401 looks identical from curl)"
    T49 WARN  updates_all records carry id and time -> no Series rows in this window
             hint: "legitimately empty (nothing changed in the window) OR upstream /updates failed
                     - check the log for 'updates fetch failed'"

Both hints point at a *log file*, and that run reported `server log inspected: NOT FOUND`, so neither was
followable. The status code carried no information, and the body carried none either.

`UpstreamUnavailable` is what those paths raise instead, so the failure reaches `_register_error_handlers`
and becomes an XML `<Error>` document at 502 — the only answer in this surface that says "this emptiness is
not a result". Handlers live in `app.py`; this module only names the condition, which keeps `search.py` and
`updates.py` importable without pulling FastAPI into them.

Why not reuse Starlette's `HTTPException(502)`: `app.py::_register_starlette_404_as_xml` deliberately leaves
Starlette/FastAPI HTTP errors to FastAPI's own handlers so that `/debug/*` and `/healthz` stay JSON, and a
502 raised as an HTTPException would land in that same bucket — answering a *proxy* failure as JSON on the
plugin's XML surface. A dedicated type gets a dedicated handler instead of a shared one.

Why not let `V4Error` escape directly: several builder paths catch it for legitimate degradation (a missing
translation, an unavailable artwork-type table) and must keep degrading quietly. Rewriting those to raise on
`V4Error` would turn "no translation in this language" into a 502. Naming the new type per call site is what
keeps the two kinds of "we got nothing" apart.
"""

from __future__ import annotations


class UpstreamUnavailable(RuntimeError):
    """A v1 endpoint could not answer because its upstream fetch failed, and emptiness would lie.

    `status` carries what upstream actually sent (None for a transport failure), so the handler can pass a
    real upstream code through instead of flattening everything to 502 — the same rule `app.py` already
    applies to `V4Error`, where an upstream 401 must stay a 401 rather than become a gateway error.

    The message is echoed into the plugin's XML `<Error>` body and into the `x-mptvseries-api-upstream`
    response header, so it names the endpoint and the upstream reason: "why is this document empty?" has to be
    answerable from the response alone.
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status
