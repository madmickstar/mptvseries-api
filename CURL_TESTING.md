# Curl testing guide — mptvseries_api 0.2.0 (command line, no PowerShell)

Step-by-step manual test of the legacy v1 surface with plain `curl`. Every step shows **what to run**,
**what you should see**, and **why it matters to MP-TVSeries** (the plugin's C# parser is strict; a lenient
client accepts things the plugin would choke on, so each check below mirrors the plugin's own rules).

Shell compatibility: all commands are `bash` + `curl`. On Windows 10/11 use **cmd.exe** with `curl.exe`
(ships with Windows) — the only differences are noted inline: paths (`C:\...`), `findstr` instead of `grep`,
and `tar -xf` for unzipping (ships with Windows 10+). Do **not** use PowerShell cmdlets like
`Invoke-WebRequest`/`Invoke-RestMethod`: they normalise what you see and can mask exactly the defects this
guide hunts for. If your shell *is* PowerShell, force real curl: `curl.exe ...` (the bare word `curl` is an
alias to `Invoke-WebRequest` there).

Conventions used below (adjust to your machine):

```bash
BASE=http://127.0.0.1:8443      # the proxy, as it binds locally
KEY=testkey                     # any non-empty string; the plugin's apikey is accepted and ignored
WORK=/tmp/tvdbtest              # scratch dir for downloads   (Windows: mkdir C:\tvdbtest)
```

**Automated instead of eyeballed:** `scripts/curl_test.sh` (bash/Linux, **77 checks**) and
`scripts/curl_test.ps1` (Windows PowerShell driving real `curl.exe`, **81 checks**) run steps 1–13 in order with
every expectation asserted by the script, and write a markdown report. Exit codes follow the repo convention: **0** green, **1** at least one FAIL,
**2 = nothing checked** (no curl, server unreachable, bad usage) — never read 2 as a pass. Both derive the
version they expect from `src/mptvseries_api/__init__.py` beside them (`--version` / `-Version` overrides).
This guide remains the reference for **what** is asserted; the harnesses are how to assert it in one run.

**Why the counts below are occurrences and not `grep -c`:** this proxy writes one-line XML (`xmlout.to_bytes`
does not pretty-print), so `grep -c` counts *lines* and answers **1** for a full document and **1** for an
empty one — it never answers "how many". Every count here is therefore `grep -o … | wc -l`. If you run the
commands by hand with `grep -c`, the number you get is meaningless: that is the reported "grep -c returns 1
every time", not a defect in the proxy.

---

## 0. Install from the ZIP and start the proxy

```bash
# Extract the source zip (Windows: tar -xf mptvseries_api-src-0.2.0.zip, same command on cmd.exe).
# That zip is built from the tag (README §Versions and releases); if your dist folder still holds only
# an older build, use that name here and expect `--version` to report that version instead.
unzip mptvseries_api-src-0.2.0.zip -d tvdb && cd tvdb

python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -e ".[dev]"              # editable install pulls the test suite too; plain `pip install .` is what a user gets
mptvseries-api --version              # expect: mptvseries_api 0.2.0
```

Configure credentials (the proxy owns v4 credentials; see `.env.example` for every knob):

```bash
cp .env.example .env
# edit .env — minimum needed:
#   TVDB_API_KEY=<your v4 apikey>
#   TVDB_PIN=<your v4 pin>
```

Prove the credentials **before** serving (`check` logs in against real v4 and exits):

```bash
mptvseries-api check                  # exit 0 = config valid + v4 login worked
mptvseries-api serve                  # binds 0.0.0.0:8443 by default; keep this terminal open
```

Windows note: run `serve` in its own cmd window, and every `curl` step from a second window.

> **TLS reality check.** These steps use plain HTTP because curl makes the JSON/XML easy to read. The
> plugin itself force-upgrades mirror URLs to `https://` (`DBOnlineMirrors.cs:136,166–168`) — see README §TLS
> and `docs/route-map.md` TRAP A. For MP-TVSeries testing you must serve with a cert the MediaPortal host
> trusts (mkcert works); for curl-only testing, HTTP is fine.

From here on: every step is `curl` + an expectation. Run them in order; later steps reuse what earlier ones
proved.

---

## 1. `/healthz` — is it alive, and which version answers?

```bash
curl -s $BASE/healthz
```

Expect a JSON object containing `"version": "0.2.0"` (Windows: `curl -s %BASE%/healthz | findstr version`).
This is the one endpoint that is *not* part of the v1 surface — it exists so you can prove which build you
are testing before believing anything else.

Also useful: `curl -s $BASE/debug/routes` lists every route as registered — a fast check that the zip you
extracted has the routes you think it has.

## 2. `mirrors.xml` — the endpoint the plugin calls first (and bails on if empty)

The plugin builds `{mirrorpath}/api/{key}/mirrors.xml`, so call it **in the plugin's shape**, not the bare
route:

```bash
curl -s "$BASE/api/$KEY/mirrors.xml"
```

Expect XML with one `<mirror>` record containing at least:

- `<mirrorpath>…</mirrorpath>` — the only value the plugin uses to build URLs; **no trailing slash**
- `<typemask>7</typemask>` — must parse as int; 7 = XML+Banners+Zip bits, all three needed

Quick assertions (bash):

```bash
curl -s "$BASE/api/$KEY/mirrors.xml" | grep -o "<mirrorpath>" | wc -l   # expect >= 1 (occurrences, not lines)
curl -s "$BASE/api/$KEY/mirrors.xml" | grep -o "<typemask>[0-9]*" # expect <typemask>7
```

If this endpoint returns empty, `Init()` bails ("No mirrors received, nothing will be downloaded!") — every
later plugin step is moot.

## 3. Double slashes — emulate the plugin's sloppiest URL

The zip/banner bases are built as `mirrorpath + "/"` and then `AppendAPI` adds another `/`, so requests
physically arrive as `//api/...`. The middleware must collapse that:

```bash
curl -s "$BASE//api/$KEY/mirrors.xml" | head -c 60
```

Expect the same XML as step 2, starting with `<?xml` — **not** a 404 and not a redirect. (A 307 here breaks
the plugin's plain GET.)

## 4. Key stripping — any apikey is accepted, none is forwarded

```bash
curl -s "$BASE/api/whatever-key-123/mirrors.xml" | grep -o "<mirrorpath>" | wc -l   # expect 1
curl -s "$BASE/api/mirrors.xml" | grep -o "<mirrorpath>" | wc -l                    # keyless form also works
```

The proxy owns its v4 credentials (a locked-in choice; they live in the proxy's own `.env`); the plugin's legacy key is
accepted, **kept out of the log**, and never forwarded. Check it — send a probe with a distinctive key and
search everything written after it:

```bash
curl -s "$BASE/api/whatever-key-123/mirrors.xml?canary=$RANDOM" > /dev/null
grep -c "whatever-key-123" logs/mptvseries_api.log      # expect 0 — the key must not appear at all
```

The rewrite is logged in masked form instead, with the removed segment named as a marker:

```
DEBUG   mptvseries_api.app: path normalised '//api/***masked***/series/81189/all/en.zip' -> '/series/81189/all/en.zip' (apikey segment ***masked***)
```

Two honest caveats, both measured:

* **Before 0.1.5 this promise was only half true.** The proxy's own debug line masked the key, but uvicorn's
  access line printed the whole raw path (`"GET //api/whatever-key-123/series/… HTTP/1.1"`) because the
  middleware mutated a *copy* of the scope while uvicorn logged the original. Fixed in 0.1.5: the scope is now
  rewritten in place. `scripts/curl_test.*` keep asserting it, so a regression shows up as a FAIL.
* **A key arriving as a query parameter is still visible.** `GetRatingsForUser.php?apikey=…` (step 10) puts the
  value in the URL's query string, and uvicorn logs `path + query`. A path rewrite cannot hide it. That
  endpoint answers a deliberate no-op, so simply omit `apikey=` — the proxy ignores it either way.

## 5. `languages.xml` — 2-letter codes only

```bash
curl -s "$BASE/api/$KEY/languages.xml"
```

Expect `<Languages>` root with `<Language>` rows, each having `<id>` (non-zero int) and a **2-letter**
`<abbreviation>` (`en`, `de`, `fr`…). v4's 3-letter codes (`eng`, `deu`) must not leak through — the plugin
feeds the abbreviation to `new CultureInfo(...)` and drops rows whose culture name is empty.

**If it comes back empty, this response tells you why** (see step 14). `/languages.xml` also carries a header:

```bash
curl -s -D - -o /dev/null "$BASE/api/$KEY/languages.xml" | grep -i x-mptvseries-api-languages
```

Expect one header line (wrapped here for reading; the server sends it as a single unfolded line):

```text
x-mptvseries-api-languages: rows=10 records=12 no_code_field=0 null_code_field=0 unmappable=1 duplicate=1 id_dropped=0 not_a_dict=0 code_keys=[shortCode:12] null_code_keys=[-] payload_fields=[id:12,name:12,nativeName:12,shortCode:12] source=v4
```

`rows=` must equal the number of `<Language>` nodes in the body — if those two disagree, the proxy is describing
one thing and serving another. `records=` is what upstream actually sent.

`no_code_field=` and `null_code_field=` are deliberately two numbers, because upstream has been measured doing
both. The live keyless legacy table (measured 2026-10-25) answers `{id, abbreviation, name, englishName}`, so a
filter reading only `shortCode`/`code` sees **no accepted field at all** → `no_code_field=183`. The real
authenticated v4 table (measured 2026-10-27) answers `{id, name, nativeName, shortCode}` with `shortCode` present
on all 185 records and **null on all 185** → `null_code_field=185`. Reporting the second as the first produced a
header that contradicted its own field tally (`no_code_field=185` beside `payload_fields=[… shortCode:185]`), so
the two states are counted apart and each gets its own verdict sentence and `empty_because` token.

`source=` names which table produced the rows: `v4`, `legacy_fallback`, or `v4+legacy_fallback` when v4's table
carried no codes at all and the keyless legacy table supplied them. A fallback that fails leaves `source=v4` and
fills `fallback_error` in `/debug/languages` instead of claiming success.

```bash
curl -s "$BASE/api/$KEY/languages.xml" | grep -o "<abbreviation>en<" | wc -l   # expect >= 1
curl -s "$BASE/api/$KEY/languages.xml" | grep -o "eng\|deu" | wc -l            # expect 0
```

## 6. `GetSeries.php` — search, keyless by design

The plugin calls this **without** the apikey segment (`InterfaceWithoutKey`):

```bash
curl -s "$BASE/api/GetSeries.php?seriesname=breaking&language=en"
```

Expect a `<Series>` root containing records with `<seriesid>` (int-parses — the plugin groups by it and
throws on non-int), `<SeriesName>`, `<language>`. For example, Breaking Bad should appear as
`<seriesid>81189</seriesid>` (TheTVDB ids are stable; if a search is empty, fix the query, not the proxy).

```bash
curl -s "$BASE/api/GetSeries.php?seriesname=breaking%20bad&language=en" | grep -o "<seriesid>" | wc -l   # expect >= 1
```

The response also says **how many records arrived and how many were usable**, so an empty `<Series />` is no
longer ambiguous:

```bash
curl -s -D - -o /dev/null "$BASE/api/GetSeries.php?seriesname=breaking%20bad&language=en" | grep -i x-mptvseries-api-upstream
```

```text
x-mptvseries-api-upstream: endpoint=search hits=3 published=2 dropped_ids=1 translation_failures=0 dropped_id_examples=[id=series-999999|objectID=series-999999]
```

| Reading it | Meaning |
|---|---|
| `hits=0 published=0` | a genuine zero-hit answer. Fix the query (`--search`), not the proxy. |
| `hits>0 published=0` | records arrived but their ids were unusable — `GetSeries.cs:73` groups by `(int)seriesid`, so those rows are dropped **here** rather than crashing **there**. Read `dropped_id_examples=` next. |
| `dropped_id_examples=[…]` | what the unusable id fields actually looked like on the wire, at most three records, each value capped at 48 characters. `id=series-81189\|objectID=series-81189` with no `tvdb_id=` means upstream's numeric id is in a field this build does not read; `id=junk` means the records themselves are junk. Those two have opposite fixes, and `dropped_ids=9` alone cannot tell them apart. |
| no header, status 502 | the upstream fetch failed. It is an XML `<Error>` now, not an empty 200. |

Measured 2026-10-27 on a real authenticated `/search`: every hit carries `id="series-81189"`,
`objectID="series-81189"` **and a separate `tvdb_id="81189"`**, and the field census is `aliases, country,
first_air_time, id, image_url, name, network, objectID, overview, overviews, primary_language, primary_type,
remote_ids, slug, status, thumbnail, translations, tvdb_id, type, year` — no `genres`, no `poster`. Reading
`id`/`objectID` alone (which is what this proxy used to do, because its own fixture said `id: "7880"`) publishes
nothing while HTTP stays 200. So `tvdb_id` is tried first and the prefixed fields are fallbacks.

A failure never arrives as `hits=0` pretending to be "no results": `/search` failures answer 502 (see step 11).

## 7. The core endpoint — series bundle zip

This is what MP-TVSeries downloads per series. Save it, then inspect the **zip entries by exact name** —
the plugin looks them up verbatim:

```bash
mkdir -p $WORK
curl -s -o $WORK/81189-en.zip "$BASE/api/$KEY/series/81189/all/en.zip"
unzip -l $WORK/81189-en.zip          # Windows: tar -tf C:\tvdbtest\81189-en.zip
```

Expect **exactly** these entry names (`.zip` stripped, per back-compat): `en.xml`, `banners.xml`,
`actors.xml`. A zip containing only `en.xml` breaks a `de` request; the language file must match the
language in the URL:

```bash
curl -s -o $WORK/81189-de.zip "$BASE/api/$KEY/series/81189/all/de.zip"
unzip -l $WORK/81189-de.zip          # expect de.xml (translated), banners.xml, actors.xml
```

Now the parser-critical checks on `en.xml`:

```bash
# (a) XML declaration present — without it the plugin's doc.FirstChild.NextSibling is null and
#     every response parses as nothing. This single check catches a whole class of silent failures:
unzip -p $WORK/81189-en.zip en.xml | head -c 40          # expect: <?xml version="1.0" ...

# (b) root <Data>, first child <Series> ("first return item SHOULD ALWAYS be the series"):
unzip -p $WORK/81189-en.zip en.xml | grep -o "<Series>" | wc -l  # expect >= 1

# (c) episodes carry the mandatory fields:
unzip -p $WORK/81189-en.zip en.xml | grep -o "<SeasonNumber>" | wc -l   # expect = episode count
unzip -p $WORK/81189-en.zip en.xml | grep -o "<EpisodeNumber>" | wc -l  # expect = episode count
```

`banners.xml` — the plugin dereferences several nodes **unguarded** (CRASH rows in `docs/route-map.md`
§1.4.2), so these elements must exist even when empty:

```bash
unzip -p $WORK/81189-en.zip banners.xml | grep -o "<BannerPath>" | wc -l   # expect >= 1 per banner row
unzip -p $WORK/81189-en.zip banners.xml | grep -o "<Rating" | wc -l        # node must EXIST (empty is fine)
unzip -p $WORK/81189-en.zip banners.xml | grep -o "<RatingCount" | wc -l   # ditto — missing node = plugin throws
```

`actors.xml`:

```bash
unzip -p $WORK/81189-en.zip actors.xml | grep -o "<Actor>" | wc -l   # expect >= 0; with actors: <id> int, stable
```

(Actors are gated behind `ENABLE_ACTORS` — empty file is a valid default, not a failure.)

## 8. Updates zips — entry name is load-bearing

```bash
curl -s -o $WORK/updates_day.zip "$BASE/api/$KEY/updates/updates_day.zip"
unzip -l $WORK/updates_day.zip
```

Expect **one entry named exactly `updates_day.xml`** (an entry named `updates.xml` returns null in the
plugin, which then falls back to `.xml`). The XML must carry:

```bash
unzip -p $WORK/updates_day.zip updates_day.xml | head -c 80   # expect <Data time="173..." — epoch attr; missing = plugin crash
unzip -p $WORK/updates_day.zip updates_day.xml | grep -o "<Series>" | wc -l   # each has <id> and <time>
```

The XML fallback path must work too (the plugin uses it when the zip path fails):

```bash
curl -s "$BASE/api/$KEY/updates/updates_day.xml" | head -c 60   # expect <?xml ... then <Data time="...
```

Accepted windows: `updates_day|week|month|all.zip` — try all four; they differ only in the `since` epoch.

Each updates response carries the counts **and the window that produced them**:

```bash
curl -s -D - -o /dev/null "$BASE/api/$KEY/updates/updates_all.xml" | grep -i x-mptvseries-api-upstream
```

```text
x-mptvseries-api-upstream: endpoint=updates type=all series=40 episodes=118 banners=0 empty=0 degraded=[-] since=1760000000 lookback_days=84 clamped=0
```

Upstream bounds `since` itself. Measured 2026-10-27 with a real key: a `since` 90 days back answers HTTP 400
`{"status":"failure","message":"InvalidValueType: since greater than 3 months ago"}` for both `type=series` and
`type=episodes`, while the month/week/day windows answer 200. `updates_all` therefore defaults to 84 days (12
weeks, the widest weekly-aligned window inside three months), and a configured lookback above
`UPDATES_MAX_LOOKBACK_DAYS` is clamped before the request with `clamped=1` in this header — a feed
shorter than configured, stated rather than quietly served.

When an updates endpoint fails outright the header says so with a reason, and it is **not** a healthy shape:

```text
x-mptvseries-api-upstream: endpoint=request failed=400 reason=upstream unavailable: updates_all could not be built: v4 /updates (type=series) failed: v4 /updates failed: HTTP 400: InvalidValueType: since greater than 3 months ago
```

Both harnesses assert the healthy *content* (`endpoint=updates type=<window> … degraded=[-] since=…
lookback_days=… clamped=0|1`) rather than merely the presence of a header. Asserting presence scored exactly the
string above as a PASS on the 2026-10-27 run (check "updates_$wtype reports no hidden degradation in x-mptvseries-api-upstream"): a failing endpoint read as a healthy one.

Cited by TITLE, never by id: both harnesses number their checks from a counter that increments only when an arm actually fires (`record()` / `Add-Result`), so an id belongs to a run - which PASS/FAIL/WARN/SKIP arms fired before it - and not to the code. The same check also changes id when checks are inserted, so a bare id in prose is stale by construction (trap 107).

## 9. Banner re-hosting — artwork comes from **us**, not TheTVDB

Take any `<BannerPath>` value from step 7 (e.g. `v4/series/81189/backgrounds/x.jpg`) and fetch it through
the proxy, in the plugin's shape (`{mirrorpath}//banners/` + relative path):

```bash
BANNER=$(unzip -p $WORK/81189-en.zip banners.xml | grep -o "<BannerPath>[^<]*" | head -1 | cut -d'>' -f2)
curl -s -o $WORK/banner.jpg "$BASE//banners/$BANNER"
file $WORK/banner.jpg            # expect: JPEG image data (Windows: `dir` size > 0, or open it)
curl -sI "$BASE//banners/$BANNER" | head -5   # expect HTTP 200 + Content-Type: image/*; HEAD must work
```

Expect **no 3xx redirect to artworks.thetvdb.com** — artwork is re-hosted by design. A
redirect breaks the plugin's plain GET.

## 10. Ratings / favourites — graceful no-ops, not errors

```bash
curl -s "$BASE/api/$KEY/User_Rating.php?accountid=1&itemtype=series&itemid=81189&rating=8"
# expect: <Data><Status>OK</Status></Data>  (200 — result unused by the plugin)

curl -s "$BASE/api/$KEY/GetRatingsForUser.php?apikey=$KEY&accountid=1&seriesid=81189"
# expect: <Data><Error>ratings are not available through this proxy</Error></Data> — HTTP 200, a clean
# no-op, NOT a 404/502 (the plugin reads the Error node, logs one line, and returns cleanly)

curl -s "$BASE/api/$KEY/User_Favorites.php?accountid=1"
# expect: <Data/> (empty list)
```

v4 has no ratings endpoint at all; these stubs exist so the plugin logs nothing alarming and continues.

## 11. Failure translation — errors arrive as XML, with honest status codes

```bash
curl -s -o /dev/null -w "%{http_code}\n" "$BASE/api/$KEY/series/999999999/all/en.zip"   # expect: 404
curl -s "$BASE/api/$KEY/series/999999999/all/en.zip" | head -c 80                        # expect an XML <Error> document
# A 401 here ("v4 /login failed: InvalidAPIKey") is not the proxy failing — it means .env credentials are
# wrong/expired. Fix step 0's `mptvseries-api check` first; with valid credentials this call is a 404.

curl -s -o /dev/null -w "%{http_code}\n" "$BASE/api/$KEY/no-such-endpoint.xml"          # expect: 404
curl -s "$BASE/api/$KEY/no-such-endpoint.xml" | head -c 80                        # expect an XML <Error> document,
#   NOT {"detail":"Not Found"}: the plugin hands every body to XmlDocument.LoadXml (OnlineAPI.cs:482-506) and a
#   JSON body throws inside it. Before 0.1.5 an unmatched path answered 404 with FastAPI's JSON — honest status,
#   wrong language; the router's catch-all now builds XML. /debug/* and /healthz stay JSON on purpose.

# The malformed probe URLs from the original report (missing the `updates_` prefix) are also XML now:
curl -s -o /dev/null -w "%{http_code}\n" "$BASE/api/$KEY/updates/week.xml"                 # expect: 404
curl -s "$BASE/api/$KEY/updates/week.xml" | head -c 80                          # expect XML <Error> naming /updates/week.xml
# The routes are `updates_day|week|month|all.{zip,xml}` — see step 8. A 404 here means the URL is malformed,
# not that a route is missing; `/debug/routes` lists what actually exists.

# One shape is deliberately NOT XML:
curl -s -o /dev/null -w "%{http_code}\n" "$BASE/api/$KEY/series/abc/all/en.zip" # expect: 422
curl -s "$BASE/api/$KEY/series/abc/all/en.zip" | head -c 80                     # FastAPI validation JSON
# That path MATCHES a route (the id must be an int), so it is a request-validation error, not an unmatched
# path. It is documented behaviour and the harness reports it as a WARN, not a FAIL.
```

Upstream/transport failures must surface as **502 with an XML body** — never a 200 carrying an error page.
(That's deliberate: a 200-shaped failure is how curl says "it worked" while the plugin reads garbage.)

## 12. Rate-limit safety (visible in the log, not in one response)

```bash
for i in 1 2 3 4 5; do curl -s -o /dev/null "$BASE/api/$KEY/languages.xml"; done
tail -5 logs/mptvseries_api.log
# expect: normal request lines, no burst of upstream 429s — min_request_interval spaces v4 calls.
```

## 13. Optional — run the shipped test suite against this build

The source zip carries the full suite (mocked upstream; no key, no network):

```bash
pytest                       # from the extracted zip root: expect "281 passed, 4 skipped"
pytest -m "not live"         # expect "281 passed, 4 deselected"
pytest -m live               # opt-in, needs real TVDB_API_KEY in .env
```

Do **not** type `pytest -q`: `addopts` in `pyproject.toml` already supplies `-q`, and a second one suppresses
the summary line entirely — you get no pass count at all. Plain `pytest` is the command that prints one.
(Counts move with the suite; re-run rather than trusting the number quoted here.)

If a result looks wrong, ask **which package you are testing** first (trap 35's family):

```bash
python3 -c "import mptvseries_api as t; print(t.__file__, t.__version__)"
# expect: .../tvdb/src/mptvseries_api/__init__.py 0.2.0
```

---

## 14. Why is it empty? — the diagnostics that need no server log

An empty document and a failed upstream fetch used to look identical from `curl`, and the only thing that told
them apart was a log file. On a Windows box running the plugin, that file may not exist: the 2026-10-25 report
recorded `server log inspected: NOT FOUND - log-based checks were skipped`, and three checks failed with hints
nobody could follow. These two answers are in the response instead.

```bash
curl -s "$BASE/debug/languages" | head -c 400
```

Expect JSON naming the reason (`empty_because`) alongside the counts and the field names upstream really sent:

```text
{"endpoint":"/languages.xml","publishable_rows":10,"abbreviations":["cs","da","de","en",…],
 "verdict":"10 publishable row(s) from 12 record(s) (1 unmappable, 1 duplicate, 0 id-less/zero dropped); code field names seen: shortCode=12",
 "empty_because":"ok", … "null_code_fields":{}, "payload_field_names":{"id":12,"name":12,"nativeName":12,"shortCode":12},
 "source":"v4", "fallback_error":null, "fallback_url":"https://api.thetvdb.com/languages"
```

`empty_because` is the token to branch on:

| Token | What it means | What to do |
|---|---|---|
| `ok` | rows were published | nothing |
| `upstream_returned_nothing` | upstream answered, with no records | check credentials / `/healthz` |
| `code_field_name_not_recognised` | records arrived, none under a key we accept | look at `payload_field_names` — that is the key name to add |
| `code_field_present_but_null` | an accepted key **is** on every record and holds `null` on all of them | nothing to widen: this payload carries no codes. The proxy tries the keyless legacy table (`LANGUAGES_FALLBACK_URL`) and says which table answered, in `source=` / `fallback_error=` |
| `codes_are_labels_not_abbreviations` | the code field holds a *name* (`"Afaraf"`) | upstream shape problem; widening the mapping table cannot help |
| `codes_unmappable_by_our_table` | real codes, our culture table rejects them | this one **is** our filter |
| `all_records_dropped_as_duplicate_or_idless` | everything mapped, then dropped | duplicate abbreviations / `id == 0` (GetLanguages.cs:57,72) |

Two things this route must never do, and the harness checks both:

- **stay JSON when it is broken.** With upstream unreachable, `/debug/languages` answers `502` **with a JSON
  body** (`{"error":…,"status":502,"degraded":true}`), matching `/healthz` and `/debug/routes`. Measured before
  that was fixed: it answered 502 with an **XML** body while every other diagnostic stayed JSON — the one moment
  you actually read this route, `jq` failed on it. The plugin's surface keeps XML; only the diagnostics stay JSON.
- **not leak into the served document.** `/languages.xml`'s body carries no counts, no `verdict`, no attributes.
  MP-TVSeries iterates `<Language>` children and reads only `id`/`name`/`abbreviation` (GetLanguages.cs:52-70).

```bash
# The same counts, three ways — they must agree:
curl -s -D - -o /tmp/l.xml "$BASE/api/$KEY/languages.xml" | grep -i x-mptvseries-api-languages
grep -o '<Language>' /tmp/l.xml | wc -l                      # must equal rows=
curl -s "$BASE/debug/languages" | grep -o '"publishable_rows":[0-9]*'
```

## What a green run proves

| Step | Proves |
|---|---|
| 1–2 | server alive, right version, plugin's first call works with `mirrorpath`/`typemask` |
| 3–4 | the plugin's real URL shapes (`//api/`, key in path) are accepted; apikey accepted, never forwarded, absent from the log |
| 5 | culture-safe 2-letter codes survive the v4→v1 translation |
| 6 | keyless search works; int-parsable `<seriesid>` (plugin LINQ group-by would throw otherwise) |
| 7 | **the core bundle**: exact zip entry names, XML declaration, mandatory episode/banner nodes |
| 8 | updates entry name + `time` attribute — both plugin-crash points if wrong |
| 9 | artwork re-hosted, HEAD supported, no redirects |
| 10 | ratings/favourites degrade gracefully (plugin continues) |
| 11 | failures are XML-visible with honest codes (404/502), including paths that match no route at all |
| 12 | 429 pacing works |
| 13 | the suite in your ZIP agrees with the live behaviour you just saw |
| 14 | an empty answer explains itself without a server log, and stays JSON where it is a diagnostic |

Failures to report: paste the command, the full response (`curl -v` for header-level failures), and the last
lines of `logs/mptvseries_api.log`.
