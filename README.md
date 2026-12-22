# mptvseries-api

![MPTVSeries-API](src/mptvseries_api/static/banner.svg)

A Python proxy that lets MediaPortal's **MP-TVSeries** plugin keep fetching TV metadata. It answers in
**TheTVDB's retired v1 XML API**, which is all the plugin speaks, and fills the answers from a modern
metadata provider:

| Provider | Used for | Needs | Cost |
| --- | --- | --- | --- |
| [TheTVDB v4](https://thetvdb.com) (default) | all metadata and artwork | `TVDB_API_KEY` | paid / subscription |
| [TMDb](https://www.themoviedb.org) | all metadata and artwork except series banners | `TMDB_TOKEN` | free for non-commercial use |
| [fanart.tv](https://fanart.tv) | series banners, alongside TMDb | `FANART_API_KEY` | free key |

The plugin builds URLs like `{server}/api/{key}/series/7880/all/en.zip`, which TheTVDB no longer serves.
Rather than rewrite a .NET plugin, this proxy reproduces those responses.

> **Not affiliated with TheTVDB, TMDb or fanart.tv.** You need your own keys and must follow each
> provider's terms of use.
>
> This product uses TMDB and the TMDB APIs but is not endorsed, certified, or otherwise approved by TMDB.

---

## Metadata providers

Pick one with `METADATA_PROVIDER=tvdb` (default) or `METADATA_PROVIDER=tmdb`. fanart.tv is an add-on to
TMDb, not a provider of its own.

```ini
# TheTVDB
METADATA_PROVIDER=tvdb
TVDB_API_KEY=...

# TMDb, with fanart.tv banners
METADATA_PROVIDER=tmdb
TMDB_TOKEN=...            # the "API Read Access Token"
FANART_API_KEY=...        # optional; FANART_CLIENT_KEY too if you have a personal key
```

What differs under TMDb:

| Area | `tvdb` | `tmdb` |
| --- | --- | --- |
| Series banners | from TheTVDB | only with `FANART_API_KEY` |
| Season ordering | `SEASON_TYPE` | default order only |
| Updates feed | series and episodes (banners optional) | series only, and only series this proxy has already looked up |
| Languages list | from v4 | built-in table |
| Director / writer / guest stars | left empty | with `EPISODE_DETAILS=true` |
| `mptvseries-api check` and `probe` | supported | not supported (they test TheTVDB only) |
| `/healthz` | probes upstream and credentials | reports status only, probes nothing |

**IDs.** The plugin only knows TheTVDB series ids, so the proxy translates them through TMDb. A show TMDb
cannot link to TheTVDB is published as `900000000 + TMDb id`. Episode ids are always of that synthetic
form. The mapping is kept in `tmdb_ids.json` under `CACHE_DIR`, so keep that directory when upgrading.

Test a fanart.tv key with `python -m mptvseries_api.fanart <tvdb_series_id>`. To show the TMDb logo on
`/about`, download an approved one and point `TMDB_LOGO_PATH` at it.

---

## Settings GUI

Open `https://localhost:8443/` to edit settings in a browser. It saves to `.env` and applies the change
straight away; only `HOST`, `PORT`, `SSL_CERTFILE` and `SSL_KEYFILE` need a restart.

The Home page picks the metadata provider and shows whether its API keys work. "Reload settings" picks up
edits made to `.env` by hand. From another machine, set `GUI_PASSWORD` in `.env` first (any username works). API keys are never
sent back to the browser.

**Logos:** the About page shows the files in `src/mptvseries_api/static/logos/`. `tvdb.svg` and `fanart.svg` are
this project's own text badges. `tmdb.svg` is TMDb's logo, which belongs to TMDB and is not covered by the MIT
licence.

## Windows

Needs [Python 3.10 or newer](https://www.python.org/downloads/).

1. Double-click `install.bat`. It creates `.venv`, installs the app and creates `.env`.
2. Edit `.env` and set your provider and API key.
3. Put `cert.pem` and `key.pem` in `certs\` (see "Making a certificate").
4. Double-click `start.bat`.

Run `install.bat` again after updating. Allow inbound TCP 8443 in Windows Firewall if MediaPortal is on
another machine.

### Start automatically with Task Scheduler

Create a task (not a "basic task") with:

- **General:** "Run whether user is logged on or not", using an account that can write to the app folder.
- **Triggers:** At startup.
- **Actions:** Start a program. Program: the full path to `start.bat`. Arguments: `/scheduled`.
- **Settings:** untick "Stop the task if it runs longer than", which otherwise ends the proxy after 3 days.
  Optionally set it to restart on failure.
- **Conditions:** on a laptop, untick "Start the task only if the computer is on AC power".

Logs are in `logs\mptvseries_api.log`. If it never gets that far, look in `logs\startup-error.log`.

## Run as a Linux service

```bash
sudo git clone https://github.com/madmickstar/mptvseries-api.git /opt/mptvseries-api
cd /opt/mptvseries-api
sudo python3 -m venv .venv                  # Debian/Ubuntu: apt install python3-venv first
sudo .venv/bin/pip install -e .
sudo cp .env.example .env                   # then edit it
# put cert.pem and key.pem in ./certs
sudo useradd --system --home-dir /opt/mptvseries-api --shell /usr/sbin/nologin mptvseries
sudo chown -R mptvseries:mptvseries /opt/mptvseries-api
sudo chmod 600 .env certs/key.pem
sudo cp deploy/systemd/mptvseries-api.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now mptvseries-api
systemctl status mptvseries-api             # logs: journalctl -u mptvseries-api -f
```

## Making a certificate

For a self-signed certificate, replace `tvdb.local` with the name MediaPortal will use:

```bash
openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -keyout certs/key.pem -out certs/cert.pem \
  -subj "/CN=tvdb.local" -addext "subjectAltName=DNS:tvdb.local"
```

On Windows, `openssl` comes with Git for Windows (run it from Git Bash). Then import `cert.pem` into
"Trusted Root Certification Authorities" (Local Computer) on the MediaPortal machine.

## Quick start

```bash
# Not published on PyPI; install from GitHub
pip install git+https://github.com/madmickstar/mptvseries-api.git
# or: clone, then `pip install -e ".[dev]"` for a development setup

cp .env.example .env          # choose a provider and add its key
mptvseries-api check          # tvdb provider only: validates config and proves the key works

# TLS is effectively mandatory, see "TLS" below
mptvseries-api serve          # uses certs/cert.pem and certs/key.pem if present

curl -k https://localhost:8443/healthz
```

Then in MediaPortal → MP-TVSeries → **Online settings → Mirror** (`txtMainMirror`,
`GUIConfiguration.cs:387`) set the base URL of this proxy, e.g. `https://tvdb.local:8443`.

Install the CA used for the certificate on the MediaPortal host, otherwise .NET rejects the
connection and the plugin reports nothing useful.

---

## What it serves

| Legacy v1 endpoint | Status | Notes |
| --- | --- | --- |
| `mirrors.xml` | ✅ | one self-referential mirror, `typemask 7` (XML+Banners+Zip) |
| `languages.xml` | ✅ | v4 3-letter codes mapped back to 2-letter culture names |
| `GetSeries.php?seriesname=&language=` | ✅ | `/search?type=series` + per-hit translations |
| `series/{id}/all/{lang}.zip` | ✅ | zip contains `{lang}.xml`, `banners.xml`, `actors.xml` (+ `en.xml`) |
| `updates/updates_{day,week,month,all}.zip` | ✅ | also serves the `.xml` fallback the plugin retries with |
| `/banners/{path}` | ✅ | re-hosts v4 artwork so image paths stay relative |
| `User_Rating.php` | ⚠️ no-op | v4 has **no ratings endpoint** |
| `GetRatingsForUser.php` | ⚠️ `<Data><Error>` | clean "not available" — the plugin logs and moves on |
| `User_Favorites.php` | ⚠️ empty list | v4 `/user/favorites` exists but needs a user token; not wired yet |

Diagnostics: `/healthz` (version, upstream + credential probes, cache stats, effective settings),
`/debug/routes`, `/debug/languages`, `/debug/docs`, `/debug/openapi.json`. All answer JSON at 200 even when the
proxy is degraded.

**An empty document says why it is empty.** `HTTP 200` with no records used to be indistinguishable from "we
could not ask upstream", and the only thing that told them apart was a server log — which an operator running the
plugin on a Windows box does not have. So the answer travels in the response:

| Where | What it says |
| --- | --- |
| `x-mptvseries-api-languages` (on `/languages.xml`) | `rows= records= no_code_field= null_code_field= unmappable= duplicate= id_dropped= not_a_dict= code_keys=[…] null_code_keys=[…] payload_fields=[…] source=v4\|legacy_fallback\|v4+legacy_fallback` |
| `GET /debug/languages` | the same counts as JSON, plus `verdict`, the field names upstream really sent, `source`/`fallback_error`, and one `empty_because` token: `ok` · `upstream_returned_nothing` · `code_field_name_not_recognised` · `code_field_present_but_null` · `codes_are_labels_not_abbreviations` · `codes_unmappable_by_our_table` · `all_records_dropped_as_duplicate_or_idless` |
| `x-mptvseries-api-upstream` (on `GetSeries.php`, `updates_*`) | search: `hits= published= dropped_ids= translation_failures= dropped_id_examples=[…]`; updates: `series= episodes= banners= empty=0\|1 degraded=[…] since= lookback_days= clamped=0\|1`; a failed request: `endpoint=request failed=<status> reason=…` |

A failed upstream fetch is no longer an empty 200: it answers an XML `<Error>` at **502**, or at upstream's own
status when that status is 4xx, so a dead proxy key stays a 401. Degradation that is survivable (the banner half
of an updates feed) stays survivable but is reported as `degraded=[artwork_updates]` instead of being silent.
None of this touches the plugin's parse path: it lives in headers and in `/debug/*`, never in the body.

Full contract, including which XML nodes the plugin reads **without a null check**, is in
[`docs/route-map.md`](docs/route-map.md). That document is the spec; the code cites it.

---

## Two gotchas that will bite you

### 1. TLS is not optional

`DBOnlineMirrors.cs` rewrites `http://` → `https://` on both the configured seed (line 136) and
every `<mirrorpath>` it receives (lines 172-176). A proxy on plain HTTP is unreachable: the plugin
silently upgrades the URL and fails. Serve TLS, or terminate TLS in a reverse proxy in front of it.

### 2. `mirrors.xml` is load-bearing

If mirror loading fails, `Init()` logs *"No mirrors received, nothing will be downloaded!"* and
disables every online feature — it is not a discovery nicety. Two details matter:

* the plugin builds all base URLs from **`<mirrorpath>`**, not `<interface>`;
* `<typemask>` must parse as an int and carry the bits XML=1 / Banners=2 / Zip=4, or the mirror is
  filtered out of the pool it selects from.

Also note the plugin requests `//api/{key}/…` and `//banners/…` with a **doubled slash** (the zip
and banner bases are built as `mirrorpath + "/"` and then `AppendAPI` adds another). The proxy's
first middleware collapses that before routing.

---

## Configuration

Everything is environment driven. [`.env.example`](.env.example) is the full annotated list, grouped the
same way as the tables below. A real environment variable wins over `.env`, and the names are generic
(`HOST`, `PORT`, `LOG_LEVEL`), so check your shell or service environment if a setting seems ignored.

### Metadata provider API tokens

| Variable | Default | Purpose |
| --- | --- | --- |
| `METADATA_PROVIDER` | `tvdb` | `tvdb` or `tmdb` |
| `TVDB_API_KEY` | – | v4 key; required for `tvdb` |
| `TVDB_PIN` | – | optional v4 PIN |
| `TMDB_TOKEN` | – | TMDb API Read Access Token; required for `tmdb` |
| `FANART_API_KEY` | – | fanart.tv project key; adds banners under `tmdb` |
| `FANART_CLIENT_KEY` | – | optional fanart.tv personal key |

### TMDb settings

| Variable | Default | Purpose |
| --- | --- | --- |
| `TMDB_BASE_URL` | `https://api.themoviedb.org/3` | TMDb API address |
| `TMDB_IMAGE_ORIGIN` | `https://image.tmdb.org/t/p` | TMDb image host |
| `FANART_BASE_URL` | `https://webservice.fanart.tv/v3.2` | fanart.tv API address |
| `TMDB_LOGO_PATH` | – | logo file shown on `/about` |

### TVDB settings

Ignored under `tmdb`.

| Variable | Default | Purpose |
| --- | --- | --- |
| `TVDB_V4_BASE_URL` | `https://api4.thetvdb.com/v4` | v4 API address |
| `TVDB_ARTWORK_ORIGIN` | `https://artworks.thetvdb.com` | artwork host |
| `SEASON_TYPE` | `default` | default/official/dvd/absolute/alternate/regional |
| `ENABLE_ACTORS` | `true` | look up actor names that v4 characters lack |
| `ACTORS_MAX_PERSON_LOOKUPS` | `25` | cap on those lookups per series |
| `UPDATES_INCLUDE_BANNERS` | `false` | emit `<Banner>` nodes in updates (one lookup per artwork) |
| `MAX_EPISODE_PAGES` | `60` | pagination cap for episode lists |
| `UPDATES_MAX_LOOKBACK_DAYS` | `84` | hard ceiling on any `since` sent to v4 |
| `LANGUAGES_FALLBACK_URL` | `https://api.thetvdb.com/languages` | used when v4 returns no language codes; empty disables |
| `TTL_LANGUAGES` | `604800` | language list cache, seconds |
| `TOKEN_TTL_SECONDS` | `2160000` | login token lifetime |
| `MIN_REQUEST_INTERVAL` | `0.12` | spacing between TheTVDB calls |

### Metadata settings (both providers)

| Variable | Default | Purpose |
| --- | --- | --- |
| `SEARCH_LIMIT` | `40` | most search results returned |
| `SEARCH_ENRICH_LIMIT` | `12` | results looked up in detail; `tmdb` returns no more than this |
| `EPISODE_DETAILS` | `false` | director/writer/guest stars; currently only takes effect with `tmdb` |
| `UPDATES_ALL_LOOKBACK_DAYS` | `84` | bound on `updates_all` |
| `MAX_UPDATE_PAGES` | `20` | pagination cap for update feeds |
| `TTL_SEARCH`, `TTL_SERIES`, `TTL_EPISODES`, `TTL_ARTWORK`, `TTL_UPDATES` | 4h, 6h, 2h, 24h, 30m | cache lifetimes, seconds |
| `REQUEST_TIMEOUT`, `RETRY_MAX_ATTEMPTS` | `30`, `4` | upstream timeout and retries |
| `BACKOFF_INITIAL`, `BACKOFF_MAX` | `1.0`, `60.0` | retry delay, seconds |

### Server settings

| Variable | Default | Purpose |
| --- | --- | --- |
| `HOST`, `PORT` | `0.0.0.0`, `8443` | bind address |
| `SSL_CERTFILE`, `SSL_KEYFILE` | `certs/cert.pem`, `certs/key.pem` if both exist | TLS certificate and key |
| `PUBLIC_BASE_URL` | derived | what `mirrors.xml` advertises; must be `https://` for MP-TVSeries |
| `CACHE_DIR` | `.cache/mptvseries_api` | disk cache and TMDb id map |
| `LOG_LEVEL` | `INFO` | `CRITICAL`/`ERROR`/`WARNING`/`INFO`/`DEBUG`; anything else is a startup error |
| `LOG_FILE` | `logs/mptvseries_api.log` | rotating log file; empty = console only |
| `LOG_MAX_BYTES` | `10485760` | rotate above this size |
| `LOG_BACKUP_COUNT` | `5` | rotated files kept |
| `LOG_TO_CONSOLE` | `true` | also log to stderr |

### Upgrading from `thetvdb_apiv1`

The old `TVDBAPIV1_` names are **not** read any more, and are ignored without an error. To convert an
existing `.env` (a backup is written to `.env.bak`):

```bash
sed -i.bak -E 's/TVDBAPIV1_PROVIDER/METADATA_PROVIDER/; s/TVDBAPIV1_V4_BASE_URL/TVDB_V4_BASE_URL/; s/TVDBAPIV1_ARTWORK_ORIGIN/TVDB_ARTWORK_ORIGIN/; s/TVDBAPIV1_//; s/thetvdb_apiv1/mptvseries_api/g' .env
pip uninstall thetvdb_apiv1
mv .cache/thetvdb_apiv1 .cache/mptvseries_api    # keeps the TMDb id map
```

Also update any `TVDBAPIV1_` variables set in systemd units, scripts or your shell, and replace the
`thetvdb-apiv1` command with `mptvseries-api`.

The plugin's own apikey in the URL path is accepted, ignored, and never forwarded upstream — the
proxy authenticates with its own credentials. It is also kept **out of the log**: `app.py`'s normalisation
middleware rewrites the scope uvicorn logs from (so the access line no longer carries the key segment) and
its own debug line prints the masked form (`***masked***`). Measured on 0.1.4 that was only half true —
uvicorn's access line printed the whole raw path for every `//api/...` request; see CHANGELOG [0.1.5].
One shape is still visible in the log and cannot be masked by a path rewrite: an apikey arriving as a
**query parameter** (`GetRatingsForUser.php?apikey=…`) appears verbatim in the access line, because uvicorn
logs `path + query string`. That endpoint's answer is a deliberate no-op, so drop `apikey=` from the URL if
you need it out of the log.

---

## Logging

Everything above the config table is consumed by `src/mptvseries_api/logsetup.py`. Logs go to a
**rotating file** and, unless you turn it off, to stderr as well.

| | |
| --- | --- |
| Live file | `LOG_FILE`, default `logs/mptvseries_api.log` (relative paths resolve against the directory `serve` starts in) |
| Startup line | the first record names the **absolute** file it opened and the cwd that resolved it — see **Which directory** below |
| Rotated files | `.log.1` (most recent) … `.log.N` where `N = LOG_BACKUP_COUNT` |
| Disk ceiling | `LOG_MAX_BYTES × (LOG_BACKUP_COUNT + 1)` → **60 MiB** with the defaults |
| Restarts | append; they do not truncate the previous run's log |
| Contents | startup line, one line per request (`uvicorn.access`), every upstream retry/backoff, cache failures, artwork failures |

Set `LOG_FILE=` (empty) when a supervisor already captures stdout/stderr and you want no
file at all. A directory works too — `logs` becomes `logs/mptvseries_api.log`.

### Which directory a relative path lands in

`logs/mptvseries_api.log` is relative, and a relative path means *relative to the directory the process
starts in* — not to the repository, and not to wherever the package was installed. That is deliberate:
anchoring it to the package would make a wheel-installed proxy write into `site-packages`, and it would
silently override an operator who genuinely meant "relative to where I run this".

The consequence is that *where* it landed has to be reported by the process, because the config file
cannot answer it. Every run writes its own resolved path as the first record:

```
2026-10-19 21:23:55 INFO root: logging to /tmp/e2e/logs/mptvseries_api.log (cwd=/tmp/e2e; rotate at 4096 bytes, keep 5 backup(s))
```

So a systemd unit with its own `WorkingDirectory`, a cron job, or a shell alias that `cd`s elsewhere leaves
evidence in the log instead of a mystery — and if you cannot find the log, the answer is one `grep` away:

```bash
grep -m1 'logging to' logs/mptvseries_api.log
```

To pin the location to one directory regardless of where the process is started, put an **absolute** path
in `.env` (`LOG_FILE=/var/log/mptvseries_api/mptvseries_api.log`). Console-only runs report the
cwd too, and the unwritable-path warning reports the absolute path it actually tried.

Two things worth knowing:

* **Handlers sit on the root logger, and `serve` passes uvicorn `log_config=None`.** Both are required
  for uvicorn's own records — startup, and one access line per request — to land in the file. With
  uvicorn's default `log_config`, its loggers get their own console handlers and `propagate=False`, so
  the terminal looks fully logged while the file quietly contains only this project's lines.
* **`DEBUG` is genuinely verbose**: one line per upstream call plus httpx transport traces. It rotates
  much faster than `INFO`; raise `LOG_MAX_BYTES` or lower `LOG_BACKUP_COUNT` if you leave it on.

Rotation is per-process — `RotatingFileHandler` does not coordinate between processes — so run one
worker per log file, or give each worker its own `LOG_FILE`.

---

## Rate limits and caching

v4 tokens are valid for a month; the proxy logs in once, reads the JWT `exp`, and refreshes at 80%
of remaining lifetime (or once on a 401). Upstream calls are spaced by `MIN_REQUEST_INTERVAL`, retried
with jittered exponential backoff on 429/5xx honouring `Retry-After`, and served from a single-flight
TTL cache. Series bundles are additionally mirrored to disk so a proxy restart does not re-fetch an
entire library.

`languages.xml` is cached under `TTL_LANGUAGES` (7 days by default) in two layers: the raw v4
payload and the derived publishable rows. Measured on this box, five `languages.xml` requests now produce
**one** upstream `/languages` call; before this they produced five, because the route read a cache key nothing
ever wrote — so `TTL_LANGUAGES` appeared in `.env.example` while being referenced nowhere in `src/`,
which is worse than absent: it advertises a knob that does nothing.

The single-flight wrapper re-raises upstream's own exception rather than substituting its own. That matters
because the error handlers below branch on the exception *type*.

`updates_all` is deliberately bounded (`UPDATES_ALL_LOOKBACK_DAYS`, default **84 days = 12 weeks**).
v1's "all" means literally every change ever recorded, and the plugin reacts by invalidating any cache file
older than a reported timestamp — serving the full history would wipe its local database on every run.

The bound is not a guess: measured against a real key on 2026-10-27, a `since` 90 days back answers
**HTTP 400 `{"status":"failure","message":"InvalidValueType: since greater than 3 months ago"}`** for both
`type=series` and `type=episodes`, while the month/week/day windows answer 200. The previous default of 90
days therefore sat *outside* the window upstream accepts, which made `updates_all` a guaranteed 400 — an error
document for the plugin and a failing endpoint for both harnesses. 84 days is the widest weekly-aligned window
inside three months. Any larger value is still accepted at startup (a stale `.env` should not be a startup
error) but clamped to `UPDATES_MAX_LOOKBACK_DAYS` before the request is built, and the clamp is
**reported**, not silent: every `updates_*` header carries `since=<epoch> lookback_days=N clamped=0|1`, so
`clamped=1` says "the feed you got is shorter than the one you configured" instead of leaving that to be
guessed. The same header is what makes an upstream 400 attributable — without `since=`/`lookback_days=`,
"our window is out of bounds" and "upstream refuses everything" look identical.

---

## Known gaps (v4 simply does not have this data)

| v1 feature | status |
| --- | --- |
| DVD ordering (`DVD_episodenumber`, `DVD_season`) | unavailable — not modelled in v4 episode records |
| Episode directors / writers / guest stars | absent from v4 base records; opt-in via `EPISODE_DETAILS` at N+1 request cost |
| User & community ratings | no v4 endpoint exists; endpoints return a clean "not available" |
| Artwork subtypes in the updates feed | v4 artwork updates carry no subtype and usually no seriesId |
| Deletion propagation | filtered out — MP-TVSeries has no delete path, so publishing deleted ids causes infinite re-fetching |

---

## Development

```bash
pip install -e ".[dev]"
pytest                 # mocked upstream; no network, no key needed
pytest -m live         # opt-in: real v4 calls, requires TVDB_API_KEY
ruff check src tests tools
ruff format --check src tests tools   # CI runs this too — run it, not just `ruff check`
mypy src
python3 tools/fetch_upstream.py       # rebuild /tmp/upstream: the upstream blobs every citation cites
python3 tools/audit_citations.py      # check every file.cs:NNN citation against those blobs
python3 tools/audit_swagger_citations.py  # check the vendored v4 OpenAPI spec is still the pinned revision,
                                        # then every swagger :NNN citation and documented anchor
python3 tools/verify_provenance.py    # check the provenance table: hashes, line counts, byte-identity
python3 tools/attest_vendored_blobs.py  # re-verify the recorded vendored-blob hashes; run it BEFORE any
                                        # history filtering, since filtering erases the commits these checks read
python3 tools/check_version.py          # __version__, pyproject, CHANGELOG.md and the release tag must agree
python3 tools/mutation_check.py         # revert each fixed defect one line at a time; the suite MUST fail
                                        # for each one. Exit 0 all caught / 1 a fix has no working guard /
                                        # 2 a target no longer exists (inconclusive, never a pass)
python3 tools/packaging_mutation_check.py  # same idea for the packaging rules, on a scratch copy, in both
                                        # tree shapes: a checkout and one shaped like an extracted sdist
mptvseries-api probe 7880 --language en   # build a real bundle and list the zip entries
scripts/curl_test.sh                      # CURL_TESTING.md 1-13 automated against a running proxy: 77 checks,
                                        # occurrence counts not line counts, report written to disk
scripts/curl_test.ps1                     # Windows counterpart (PowerShell driving real curl.exe), 81 checks
```

Both mutation tools are deliberately **not** in CI: each runs the whole suite once per mutation, so their cost
scales with the number of guards. Run them when you add a guard, when a fix gets reverted, and before publishing.
A fix whose removal leaves the suite green has no working guard — that is the only way to know.

`tools/packaging_mutation_check.py` exists because "the suite passes" and "the release runs its own suite" are
different claims. Half of its mutations are meaningless in a full checkout — they need a tree shaped like an
extracted sdist, with the vendored spec absent — so each mutation declares which shape it needs and both shapes
are re-verified green afterwards.

The test suite includes `tests/plugin_contract.py`, an executable model of MP-TVSeries' parsing
rules. It raises where the C# plugin would raise — unguarded `SelectSingleNode(...).InnerText`,
`Dictionary.Add` on duplicate update ids, `doc.FirstChild.NextSibling` requiring an XML declaration,
zip entries looked up by exact name. A response that a lenient parser accepts but the plugin would
choke on fails CI.

Layout:

```
src/mptvseries_api/
  app.py        FastAPI routes + ASGI path-normalisation middleware
  errors.py     UpstreamUnavailable: the upstream fetch failed, and emptiness would lie
  v4client.py   token cache, 429 backoff, pagination
  series.py     series/{id}/all/{lang}.zip builder
  search.py     GetSeries.php
  updates.py    updates_{type}.zip
  mapping.py    artwork types, language/status/date normalisation
  langs.py      v1 2-letter <-> v4 3-letter codes + the diagnosable record view
  xmlout.py     declaration-safe XML writing
  zipout.py     ZIP output compatible with SharpZipLib ZipInputStream
  cache.py      TTL + single-flight, disk mirror
  config.py     pydantic-settings
  tmdb.py       TMDb provider
  fanart.py     fanart.tv series banners
  logsetup.py   rotating log setup
  gui.py        settings GUI (page in static/)
  cli.py        serve / check / probe
```

## Versions and releases

**Current release: `0.7.0`.** The number lives in exactly one place, `src/mptvseries_api/__init__.py`
(`__version__`), and everything else about a release is derived from it — which is why bumping it is a one-line
change here rather than a hunt through files that quoted the old number:

```bash
grep -rnE "[0-9]+\.[0-9]+\.[0-9]+" README.md CHANGELOG.md | grep -v swagger
```

That command finds *claims about* the version, never the version itself. Any line it reports as describing
current state must be updated with a bump; lines recording what an earlier build measured stay as they were.


- `pyproject.toml` declares `dynamic = ["version"]` and `[tool.hatch.version]` reads that line, so the built
  wheel/sdist name and metadata come from the same string the package reports at runtime. There is no static
  `version = "…"` in `[project]`, because two copies of one number drift the first time someone bumps only one.
- `mptvseries-api --version`, the FastAPI/OpenAPI metadata behind `/debug/docs`, and `/healthz`'s `version`
  field all read `__version__`. A running proxy tells you which release it is:

  ```bash
  mptvseries-api --version          # mptvseries_api 0.7.0
  curl -sk https://localhost:8443/debug/openapi.json | python3 -c "import sys,json;print(json.load(sys.stdin)['info']['version'])"
  ```

  `/healthz` also reports `version`. It always answers **200 with JSON**, even when upstream is down or the
  key is rejected: it reports which part is ill in `.status` (`ok` / `degraded`), `.degraded`, `.upstream`
  and `.credentials` rather than turning a health check into an error page. A diagnostics endpoint that
  cannot report illness is not one.

- Releases are **annotated tags** named `vX.Y.Z`. The tag identifies a release; the tip of `master` does not.
- A branch push publishes **no tags**. Push both: `git push -u origin master && git push origin "vX.Y.Z"`, then
  confirm with `git ls-remote --tags origin` — a tag that silently did not travel means the tag-triggered version
  job never runs, which looks identical to a job that passed.
- [`CHANGELOG.md`](CHANGELOG.md) records what each released version contains.
- **A release is not finished until its artifacts are rebuilt from the tagged tree.** `v0.1.1` demonstrated why:
  its sdist omitted `tools/`, so extracting the release and running its own test suite aborted at collection,
  while every gate in the repository stayed green. `0.1.2` is that packaging fix, cut as a patch — no behaviour
  and no public surface moved. Building an artifact from the tag is part of releasing, not a follow-up to it.

`python3 tools/check_version.py` asserts the whole chain agrees, and CI runs it on every push plus
`--require-tag` on any `v*.*.*` tag push. Exit 0 = consistent, 1 = drift, 2 = cannot check (no git). The tool is
stdlib-only and writes nothing.

To release:

```bash
python3 tools/check_version.py                       # green before you touch anything
# set __version__ in src/mptvseries_api/__init__.py, add a matching CHANGELOG.md section
git commit -am "Release v0.7.0"
python3 tools/check_version.py --require-tag         # tells you the tag is missing
git tag -a v0.7.0 -m "mptvseries-api v0.7.0"
git push origin master && git push origin v0.7.0     # tags do not travel with a normal branch push
```

## Naming

The distribution and command are `mptvseries-api`; the Python package is `mptvseries_api`. Releases up to
0.2.0 were named `thetvdb_apiv1`.

## License

MIT — see [LICENSE](LICENSE) for the TheTVDB affiliation disclaimer.

The MP-TVSeries C# sources this project was reverse-engineered from are **not** vendored here:
upstream publishes no licence file, so they are referenced only as `file.cs:line` citations with
permalinks to a pinned commit. They were also removed from this repository's **history** before its
first push, so no copy is reachable from any commit; the reasoning and the measurements behind that are
in [docs/reference/upstream-csharp.md](docs/reference/upstream-csharp.md).

The v4 OpenAPI spec this project cites is **not vendored either**. It used to be a verbatim 115 KB copy at
`docs/reference/v4-swagger.yml`; `thetvdb/v4-api` publishes no licence file (`license: None`, `LICENSE` → 404) and
asserts a commercial access model, which is the same condition that made the C# sources indefensible above. It is
now referenced only as `swagger :NNN` / `v4-swagger.yml:NNN` against one pinned revision —
`thetvdb/v4-api@05a6f47819c1`, path `docs/swagger.yml`, blob sha1 `7c7ddff4e012…`, 115347 bytes — and that copy
was removed from the working tree, from **every commit**, and from every distribution. Rebuild it locally with
`python3 tools/fetch_upstream_spec.py`; `tools/upstream_spec.py` is the single place the pin is written, and
citation anchors are verified against the fetched copy by `tools/audit_swagger_citations.py`.

The two files that remain in `docs/reference/` are this project's own writing — the provenance table and the
recorded vendored-blob attestations — so they ship in the sdist. The distinction is by authorship rather than by
directory, and it is asserted by tests
(`tests/test_packaging.py`) rather than left as an absence: an omission you have to remember is an omission that
eventually isn't made. `tools/` ships for the same reason `tests/` does — the shipped test suite imports a module
from it, and shipping a test suite that cannot be collected reads as a broken release.
