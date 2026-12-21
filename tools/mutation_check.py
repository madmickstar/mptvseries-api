"""Mutation test: revert each fixed defect one at a time and require the suite to fail.

WHY THIS EXISTS
Traps 31/36 established this discipline by hand — three deliberate breakages, each of which had to
fail the suite, all reverted afterwards. That worked, and it found a mutation no test could otherwise see. But
it was prose describing something a person did once in a shell. This makes it re-runnable, so "the guards catch
the bug" is a claim you can check rather than a claim you can cite.

It earned its keep immediately: the first run of this tool found TWO gaps in tests written minutes earlier —
deleting the `id == 0` guard left every case green (the only id==0 row in the fixture is also a duplicate
shortCode, so an earlier branch removes it first), and one mutation target did not exist at all. Neither was
visible from a green suite.

WHAT IT DOES
For each entry in MUTATIONS: rewrite one specific line, run `pytest -m "not live"`, restore the file byte for
byte, and record whether the suite failed. A fix whose removal leaves the suite green has no working guard.

EXIT CODES (same 0/1/2 convention as tools/check_version.py — trap 39: never fold "cannot check" into "failed")
  0  every mutation was applied AND caught, and the suite is green again afterwards
  1  a mutation was applied and NOT caught — a fix has no guard
  2  a mutation target could not be found — inconclusive, not a pass and not a defect

Target-not-found is reported distinctly because source lines move. If this tool starts exiting 2 after you edit
`app.py`, that means its targets need re-deriving from the current source; it does NOT mean a guard broke.

DELIBERATELY NOT IN CI, and not in README §Development's ordinary gate list: it runs the suite once per mutation,
so cost scales with the table below. Run it when a guard is added, when a fix is reverted, or before publishing.
"""

from __future__ import annotations

# This tool's whole job is to run the test suite once per mutation.
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SUITE = [sys.executable, "-m", "pytest", "-m", "not live", "-x", "--no-header", "-p", "no:cacheprovider"]

# (label, file, exact line(s) to find, replacement that reintroduces the defect).
# Each target must match the current source exactly; run with --list to see them without editing anything.
MUTATIONS: list[tuple[str, str, str, str]] = [
    # --- §12: /status is not an envelope (trap 40) ---------------------------------------------
    (
        "probe_status assumes the documented envelope again",
        "src/mptvseries_api/v4client.py",
        'payload = await self._raw("GET", "/status", auth=False)',
        'payload = await self._raw("GET", "/status", auth=True)\n'
        '            if "data" not in payload:\n'
        '                raise V4Error("no envelope", status=200)',
    ),
    (
        "V4ShapeError flattened back into a plain V4Error",
        "src/mptvseries_api/v4client.py",
        'raise V4ShapeError(f"v4 returned unexpected shape for {path}", status=200)',
        'raise V4Error(f"v4 returned unexpected shape for {path}", status=200)',
    ),
    # --- §12: a failure must not report a success code (trap 42) -------------------------------
    (
        "app.py echoes a 2xx failure code instead of promoting it",
        "src/mptvseries_api/app.py",
        "status = 502 if exc.status is None or 200 <= exc.status < 300 or exc.status >= 500 else exc.status",
        "status = 502 if not exc.status or exc.status >= 500 else exc.status",
    ),
    # --- §12: /healthz must be able to report illness (defect C) -------------------------------
    (
        "/healthz lets a failing upstream escape into the XML error handler",
        "src/mptvseries_api/app.py",
        "upstream = await ctx.client.probe_status()",
        "upstream = await ctx.client.verify_credentials()",
    ),
    # --- §12: single-flight must preserve the upstream error type (trap 44) --------------------
    (
        "cache single-flight substitutes its own RuntimeError",
        "src/mptvseries_api/cache.py",
        "raise value.cause",
        'raise RuntimeError("upstream fetch failed (single-flight)")',
    ),
    # --- §12: the languages cache must actually be written (trap 43) ---------------------------
    (
        "languages rows are derived but never cached (ttl_languages dead again)",
        "src/mptvseries_api/app.py",
        "ctx.cache.set(_LANGUAGES_CACHE_KEY, view, ctx.settings.ttl_languages)",
        "# mutated: cache write removed",
    ),
    # --- §12: one filter, shared by the endpoint and `check` (trap 45) -------------------------
    (
        "`check` re-implements the languages filter instead of reusing it",
        "src/mptvseries_api/cli.py",
        "            view = language_record_view(records)\n            rows = view.rows",
        "            from .langs import is_publishable, legacy_code as _lc\n"
        "            rows = [\n"
        '                (int(r["id"]), "", _lc(str(r.get("shortCode", ""))))\n'
        "                for r in records\n"
        '                if isinstance(r, dict) and is_publishable(_lc(str(r.get("shortCode", ""))))\n'
        "            ]\n"
        "            view = _CheckViewShim(rows, records)",
    ),
    (
        "the languages filter drops its `id == 0` guard",
        "src/mptvseries_api/langs.py",
        "if language_id == 0:",
        "if False:",  # keeps the shape of the branch, disables the rule
    ),
    # --- fixture-side: the fixture is what hid the defect, so it gets mutated too (trap 40) ----
    (
        "conftest mocks /status as an envelope again",
        "tests/conftest.py",
        "return_value=httpx.Response(200, content=b'\"OK\"\\n', "
        'headers={"content-type": "application/json; charset=UTF-8"})',
        'return_value=httpx.Response(200, json={"status": "success", "data": {"message": "OK"}})',
    ),
    (
        "v4_mock yields the respx module instead of its router (trap 47)",
        "tests/conftest.py",
        "yield respx_mock",
        "yield respx",
    ),
    # --- 0.1.5 defect (i): the plugin's apikey reached the log twice ---------------------------
    # Measured against a real uvicorn 0.52.4 + mock v4 before the fix: our own DEBUG line printed the raw
    # incoming path, and uvicorn's access line printed it too because the middleware mutated a COPY of the
    # scope while uvicorn kept logging the dict it built. Two mutations, because there were two leaks, and
    # only one of them was visible from any response.
    (
        "CollapseSlashes copies the scope again, so uvicorn keeps logging the raw path",
        "src/mptvseries_api/app.py",
        '            scope["path"] = rewritten',
        '            scope = dict(scope)\n            scope["path"] = rewritten',
    ),
    (
        "the normalisation log line prints the unmasked incoming path again",
        "src/mptvseries_api/app.py",
        "                _mask_key_segment(original, key_segment),",
        "                original,",
    ),
    # --- 0.1.5 defect (ii): unmatched paths answered FastAPI's JSON ----------------------------
    (
        "unmatched paths fall back to FastAPI's JSON 404 instead of an XML <Error>",
        "src/mptvseries_api/app.py",
        "    _register_starlette_404_as_xml(app)",
        "    # mutated: the XML catch-all is not installed",
    ),
    (
        "_split_key stops reporting the segment it removed, so nothing can be masked",
        "src/mptvseries_api/app.py",
        '        return "/" + rest, first',
        '        return "/" + rest, None',
    ),
    # --- 2026-10-25 class 1: upstream failure that looked like success (Windows T18/T19/T22/T49) ---------
    # The three Windows FAILs were all "HTTP 200 + an empty document". None of them was detectable from the
    # response, and the run had no server log to consult (`log-based checks were skipped`). Each target below
    # reverts ONE of the new guards; a suite that stays green over any of them means that guard does not work.
    (
        "the language code is read only from shortCode/code again (T18/T19: 0 rows from 183 records)",
        "src/mptvseries_api/langs.py",
        'LANGUAGE_CODE_KEYS: tuple[str, ...] = ("abbreviation", "shortCode", "code")',
        'LANGUAGE_CODE_KEYS: tuple[str, ...] = ("shortCode", "code")',
    ),
    (
        "the languages filter stops counting records that carry no code field",
        "src/mptvseries_api/langs.py",
        "                view.records_without_code_field += 1",
        "                pass  # mutated: the missing-code-field state is not recorded",
    ),
    # --- present-but-null code fields (curl report 2026-10-27, T18/T21) ----------------------
    (
        "present-but-null code fields counted as a MISSING field again (the self-contradicting header)",
        "src/mptvseries_api/langs.py",
        "            present_and_null = [key for key in LANGUAGE_CODE_KEYS "
        "if key in record and record.get(key) is None]\n",
        "            present_and_null: list[str] = []  # mutated: presence is never inspected\n",
    ),
    (
        "the null-code count is dropped from the header, so no_code_field contradicts payload_fields again",
        "src/mptvseries_api/langs.py",
        "            f\"null_code_field={counts['code_present_but_null']} \"\n",
        "            # mutated: null_code_field is not reported\n",
    ),
    (
        "the present-but-null verdict branch is removed, so the emptiness gets described as a missing name",
        "src/mptvseries_api/langs.py",
        "        if self.code_field_present_but_null:\n",
        "        if False:  # mutated: the state has no verdict of its own\n",
    ),
    (
        "/debug/languages loses its own token for the state, so a harness cannot branch on it",
        "src/mptvseries_api/app.py",
        '        return "code_field_present_but_null"\n',
        "        # mutated: no machine-readable token for this state\n",
    ),
    (
        "the language fallback fires for ANY empty table, hiding our own mapping/reader defects",
        "src/mptvseries_api/app.py",
        "    if view.fallback_worthy and ctx.settings.languages_fallback_target:\n",
        "    if not view.rows and ctx.settings.languages_fallback_target:  # mutated: every emptiness is rescued\n",
    ),
    (
        "the keyless legacy fetch is given our v4 bearer token (a credential on another origin)",
        "src/mptvseries_api/v4client.py",
        '            return await self._raw("GET", url, params=params, auth=False)\n',
        '            return await self._raw("GET", url, params=params, auth=True)  # mutated: token attached\n',
    ),
    (
        "the header no longer says which table produced the rows",
        "src/mptvseries_api/langs.py",
        '            f"source={self.source}"\n',
        "            # mutated: source is not surfaced in the header\n",
    ),
    (
        "a fallback that supplied the rows reports itself as plain v4 data",
        "src/mptvseries_api/app.py",
        '    fallback.source = "v4+legacy_fallback"\n',
        '    fallback.source = "v4"  # mutated: provenance lost\n',
    ),
    (
        "a label in a code field is reported as an unmappable language code again",
        "src/mptvseries_api/langs.py",
        "        return [code for code in self.unmappable_codes if _looks_like_a_language_code(code)]",
        "        return list(self.unmappable_codes)",
    ),
    (
        "/languages.xml answers with no diagnostic header (class 1 is invisible from curl again)",
        "src/mptvseries_api/app.py",
        "            headers={_LANGUAGES_HEADER: _languages_header(view)},",
        "            # mutated: no x-mptvseries-api-languages header",
    ),
    (
        "/debug/languages is not registered, so emptiness needs a server log to explain",
        "src/mptvseries_api/app.py",
        '    @app.get("/debug/languages", tags=["diagnostics"])',
        "    # mutated: the languages diagnostics route is not registered",
    ),
    (
        "the emptiness reason stops distinguishing upstream silence from our filter",
        "src/mptvseries_api/app.py",
        '        return "code_field_name_not_recognised"',
        '        return "codes_unmappable_by_our_table"',
    ),
    (
        "a diagnostic leaks into the served XML body (class 2 created by a diagnostics feature)",
        "src/mptvseries_api/app.py",
        '        root = element(None, "Languages")',
        '        root = element(None, "Languages", attrib={"diagnostic": view.verdict})',
    ),
    (
        "GetSeries.php swallows a failed v4 /search into an empty 200 again (T22)",
        "src/mptvseries_api/search.py",
        '            raise UpstreamUnavailable(f"v4 /search failed for {query!r}: {exc}", status=exc.status) from exc',
        "            return []",
    ),
    (
        "updates_* swallows a failed v4 /updates into an empty window again (T49)",
        "src/mptvseries_api/updates.py",
        "            raise UpstreamUnavailable(\n"
        '                f"updates_{update_type} could not be built: v4 /updates (type={entity_type}) failed: {exc}",\n'
        "                status=exc.status,\n"
        "            ) from exc",
        "            return",
    ),
    (
        "UpstreamUnavailable has no handler, so a closed swallow answers FastAPI 500 with no XML",
        "src/mptvseries_api/app.py",
        "    @app.exception_handler(UpstreamUnavailable)",
        "    # mutated: the handler is not registered",
    ),
    (
        "a survivable artwork-updates failure stops being reported as degraded",
        "src/mptvseries_api/updates.py",
        '            degraded.append("artwork_updates")',
        "            pass  # mutated: the degradation is not recorded",
    ),
    (
        "diagnostic header values are no longer sanitised, so upstream text can forge a header line",
        "src/mptvseries_api/app.py",
        '    safe = "".join(character if 0x20 <= ord(character) < 0x7F else "?" for character in raw)',
        "    safe = raw",
    ),
    (
        "search stops counting the records it drops for an unusable id",
        "src/mptvseries_api/search.py",
        "                outcome.dropped_ids += 1",
        "                pass  # mutated: dropped ids are not counted",
    ),
    # --- measured v4 search ids (curl report 2026-10-27, T25) ---------------------------------
    (
        "tvdb_id stops being the field the id is read from (the defect T25 measured)",
        "src/mptvseries_api/search.py",
        '    for key in ("tvdb_id", "id", "objectID"):\n'
        "        value = hit.get(key)\n"
        "        if not _looks_like_a_tvdb_series_id(value):\n",
        '    for key in ("id", "objectID"):  # mutated: back to the spec-shaped reading\n'
        "        value = hit.get(key)\n"
        "        if not _looks_like_a_tvdb_series_id(value):\n",
    ),
    (
        "any int-parsable value is published as a seriesid, not just a bare numeric one",
        "src/mptvseries_api/search.py",
        "        if not _looks_like_a_tvdb_series_id(value):\n            continue\n",
        '        # mutated: shape check removed, so int("-81189")/int("81_189") are published\n',
    ),
    (
        "unusable ids go back to being counted only, with no description of what they looked like",
        "src/mptvseries_api/search.py",
        "                example = _describe_id_fields(hit)\n"
        "                if len(outcome.dropped_id_examples) < _MAX_DROPPED_ID_EXAMPLES:\n"
        "                    outcome.dropped_id_examples.append(example)\n",
        "                example = _describe_id_fields(hit)  # mutated: described, never recorded\n",
    ),
    (
        "the dropped-id echo is uncapped, so upstream can size our response header",
        "src/mptvseries_api/search.py",
        "                if len(outcome.dropped_id_examples) < _MAX_DROPPED_ID_EXAMPLES:\n"
        "                    outcome.dropped_id_examples.append(example)\n",
        "                outcome.dropped_id_examples.append(example)  # mutated: no cap on the count\n",
    ),
    (
        "one echoed id value is uncapped, pushing the other examples out of the header",
        "src/mptvseries_api/search.py",
        "        parts.append(f\"{printable_field_name(key)}={text[:_MAX_ECHOED_ID_CHARS] or '-'}\")",
        "        parts.append(f\"{printable_field_name(key)}={text or '-'}\")  # mutated: no per-value cap",
    ),
    (
        "x-mptvseries-api-key goes back to carrying the raw {language} path segment (uvicorn raises, 0 bytes)",
        "src/mptvseries_api/app.py",
        '    return {"cache-control": "no-cache", "x-mptvseries-api-key": _safe_header_value(cache_key[:80])}',
        '    return {"cache-control": "no-cache", "x-mptvseries-api-key": cache_key[:80]}',
    ),
    (
        "upstream field names are echoed unfiltered, so a JSON key can forge a log record or a header line",
        "src/mptvseries_api/langs.py",
        "            key = printable_field_name(field_name)",
        "            key = str(field_name)  # mutated: no sanitising on the way in",
    ),
    (
        "/debug/* failures answer XML again, so the languages diagnostic is unreadable when upstream is broken",
        "src/mptvseries_api/app.py",
        "    if request.url.path.startswith(_JSON_DIAGNOSTIC_PREFIXES):",
        "    if False:  # mutated: diagnostics failures fall through to the XML branch",
    ),
    (
        "the plugin's failure answers become JSON, so XmlDocument.LoadXml throws on an error",
        "src/mptvseries_api/app.py",
        "    return Response(error_document(reason), media_type=XML_MEDIA_TYPE, status_code=status, headers=headers)",
        '    return JSONResponse({"error": reason, "status": status}, status_code=status, headers=headers)',
    ),
    # --- updates_all window vs upstream's 3-month bound (curl report 2026-10-27, T58/T59) -----
    (
        "updates_all lookback goes back outside upstream's measured window (90 days = guaranteed 400)",
        "src/mptvseries_api/config.py",
        "        default=84,\n        ge=1,\n        le=3650,",
        "        default=90,  # mutated: back outside upstream's 3-month bound\n        ge=1,\n        le=3650,",
    ),
    (
        "the out-of-bounds lookback is no longer clamped before the request is built",
        "src/mptvseries_api/updates.py",
        "        clamped = lookback > ceiling\n",
        "        clamped = False  # mutated: the window is sent as configured\n",
    ),
    (
        "the clamp happens but is not reported, so a shorter feed than configured is invisible",
        "src/mptvseries_api/updates.py",
        "        sets = UpdateSets(stamp=now, since=since, lookback_days=lookback_days, clamped=clamped)\n",
        "        sets = UpdateSets(stamp=now, since=since, lookback_days=lookback_days)  # mutated: no report\n",
    ),
    (
        "the updates header stops naming the window it requested, so a 400 is unattributable",
        "src/mptvseries_api/app.py",
        '        f"since={sets.since} lookback_days={sets.lookback_days} clamped={1 if sets.clamped else 0}"',
        '        f"since=0 lookback_days=0 clamped=0"  # mutated: fixed values, not the window it sent',
    ),
    (
        "the failure header carries a status but no reason again (the string T57 scored as PASS)",
        "src/mptvseries_api/app.py",
        "        headers[_UPSTREAM_STATUS_HEADER] = _safe_header_value("
        'f"endpoint=request failed={status} reason={reason}")\n',
        "        headers[_UPSTREAM_STATUS_HEADER] = _safe_header_value("
        'f"endpoint=request failed={status}")  # mutated\n',
    ),
    (
        "the updates route reports its own counts instead of the ones it served",
        "src/mptvseries_api/app.py",
        "        header = _safe_header_value(_updates_header_value(update_type, sets))",
        '        header = _safe_header_value(f"endpoint=updates type={update_type} '
        'series=? episodes=? banners=? empty=0 degraded=[-]")',
    ),
    # --- Design 1 F1/F2/F3: season artwork (2026-11-01). Targets re-derived from the NEW source text.
    # Design 1 section 4 asked for FOUR mutations. Three are below. The fourth, "URL shape ignored", is
    # deliberately ABSENT: that rule was withdrawn before it was ever written. Measured U = 0 across all
    # 344 artwork records of 81189 means no path contains the literal /v4/seasons/ the rule keyed on —
    # which is NOT the claim that artwork URLs carry no season information. Of the 188 season-bearing
    # records, 170 spell /banners/seasons/81189-<n>.jpg or /banners/seasonswide/81189-<n>.jpg with the
    # season NUMBER (136 + 34) and 18 spell /banners/series/81189/seasons/<id>/posters/... or
    # /banners/v4/season/<id>/posters/... with the seasonId. A guard on the withdrawn literal would
    # still match nothing, and mutating code that does not exist reports a pass for nothing (trap 117).
    (
        "seasonId evidence ignored again, so the id->name collapse decides the bucket (F1)",
        "src/mptvseries_api/mapping.py",
        "    if evidence is not None and evidence.season_id is not None and shape.banner_type == BANNER_POSTER:\n"
        "        landscape = bool(width and height and width > height)\n"
        "        if not landscape:\n"
        "            shape = BannerShape(BANNER_SEASON, STYLE_SEASON, is_season=True)",
        "        # mutated: the seasonId rule is gone. 'Poster' ids 2 and 7 collapse to one name again,\n"
        "        # so every season poster lands in BannerType='poster', where GetBanner.cs:207 never looks.",
    ),
    (
        "an unresolvable seasonId resolves to season 0 instead of nothing (F3's <Season>0 fallback)",
        "src/mptvseries_api/series.py",
        "                if number is not None:\n                    return number\n    return None",
        "                if number is not None:\n                    return number\n"
        "    return 0  # mutated: 0 is a guess; GetBanner.cs:489 skips the row before :494 fetches it",
    ),
    (
        "'seasonwide' derived from aspect ratio again, i.e. the style GetBanner.cs:337-338 deletes (F2)",
        "src/mptvseries_api/mapping.py",
        "        banner_type2 = STYLE_SEASONWIDE if name_says_wide else STYLE_SEASON",
        "        banner_type2 = STYLE_SEASONWIDE if (width and height and width > height) else STYLE_SEASON",
    ),
]


def run_one(label: str, path: str, target: str, replacement: str) -> int:
    """0 caught, 1 missed, 2 could not be applied."""
    file = REPO / path
    original = file.read_text(encoding="utf-8")
    if target not in original:
        print(f"  SKIP-CANNOT-CHECK  {label}")
        print(f"                     target not present in {path}: {target[:70]}...")
        print("                     the source moved; re-derive this target. This is exit 2, not a pass.")
        return 2

    file.write_text(original.replace(target, replacement, 1), encoding="utf-8")
    try:
        result = subprocess.run(SUITE, cwd=REPO, capture_output=True, text=True, timeout=900)
    finally:
        # Restore byte for byte even if pytest timed out or crashed.
        file.write_text(original, encoding="utf-8")

    if result.returncode == 0:
        summary = next((line for line in result.stdout.splitlines() if " passed" in line), "(no summary line)")
        print(f"  MISSED             {label}")
        print(f"                     suite stayed green: {summary}")
        return 1

    failed = [line for line in result.stdout.splitlines() if line.startswith("FAILED")]
    print(f"  caught             {label}")
    for line in failed[:2]:
        print(f"                     {line}")
    return 0


def main(argv: list[str]) -> int:
    if "--list" in argv:
        for label, path, target, _ in MUTATIONS:
            present = (REPO / path).read_text(encoding="utf-8").count(target)
            print(f"{present:>2}x  {path}  {label}")
        return 0

    print(f"Mutation testing {len(MUTATIONS)} reintroduced defects (each must fail the suite):\n")
    outcomes = [run_one(*mutation) for mutation in MUTATIONS]

    results = list(zip(MUTATIONS, outcomes, strict=True))
    missed = [label for (label, _, _, _), code in results if code == 1]
    unchecked = [label for (label, _, _, _), code in results if code == 2]

    final = subprocess.run(
        [sys.executable, "-m", "pytest", "-m", "not live", "--no-header"], cwd=REPO, capture_output=True, text=True
    )
    summary = next((line for line in final.stdout.splitlines() if " passed" in line), "(no summary line)")
    print(f"\nafter restoring every file: exit={final.returncode}  {summary}")

    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=REPO, capture_output=True, text=True).stdout.strip()
    if dirty:
        print(f"working tree afterwards (mutations must all be reverted; anything else is your own work):\n{dirty}")

    if missed:
        print(f"\nUNCAUGHT ({len(missed)}) — these fixes have no working guard: {missed}")
        return 1
    if unchecked:
        print(f"\nINCONCLUSIVE ({len(unchecked)}) — targets not found, so those fixes were never tested: {unchecked}")
        return 2
    if final.returncode != 0:
        print("\nsuite is not green after restoring — the mutations left damage behind")
        return 1
    print(f"\nAll {len(MUTATIONS)} mutations caught; suite green again.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
