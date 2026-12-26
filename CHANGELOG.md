# Changelog

One line per change, newest release first. This file exists for **development**: what a release *is*, not what it
weighed. Gate results, byte sizes and pass counts are deliberately NOT recorded here — re-run the gates in
docs/how-it-works.md §Development and read what they print (trap 84: a number written into prose stops being true).

## Versioning

- **Single source:** `src/mptvseries_api/__init__.py` → `__version__`. `pyproject.toml` declares `dynamic = ["version"]`
  and hatchling reads that one line, so manifest and importable attribute cannot drift apart.
- **Tags:** releases are annotated tags `vX.Y.Z`; the tag identifies a release, not a SHA and not "tip of master".
- **Enforcement:** `python3 tools/check_version.py` (no git needed) and `check_version.py --require-tag` at release
  time. CI runs the former on every push and the latter on any `v*.*.*` tag push.
- **Artifacts** are built into `../dist/`, outside the repository root, which holds **nothing else**: src zip and
  bundle from the tip of `master`, sdist + wheel built from the tag (trap 74). Journals, session packets, test reports
  and doc copies do not belong there (trap 28). They are outside the repository entirely, so git cannot track them;
  pass `-o ../dist` to `python -m build`, otherwise it writes a nested `build/dist/` instead (trap 102).
- **Release procedure:** set `__version__` → add a matching `## X.Y.Z - YYYY-MM-DD` section here → commit →
  `check_version.py --require-tag` → `git tag -a vX.Y.Z` → rebuild artifacts from the tagged tree → push branch AND
  tags (`git push origin master && git push origin --tags`; a branch push publishes no tags, trap 37).

## [0.9.2] - 2026-12-26

- **Added:** CI, licence and Python version badges under the README banner.
- **Fixed:** the CI version check failed on tag pushes because the checkout lost the annotated tag.

## [0.9.1] - 2026-12-25

- **Changed:** the README is now a short overview. Install steps moved to `docs/install-windows.md` and
  `docs/install-linux.md`, and the technical detail to `docs/how-it-works.md`.
- **Removed:** the README sections on versions and releases, upgrading from `thetvdb_apiv1`, and naming.

## [0.9.0] - 2026-12-22

- **Changed:** the address and certificate settings moved from Home to a new Server page.
- **Changed:** `LOG_LEVEL` and `LOG_MAX_BYTES` are drop-down lists in the GUI. Sizes are shown in MB.
- **Removed:** the `TMDB_LOGO_PATH` setting. TMDb's logo now ships with the package. An old line in `.env` is ignored.

## [0.8.1] - 2026-12-22

- **Added:** provider logos on the About page: TMDb's logo, and text badges for TheTVDB and fanart.tv.

## [0.8.0] - 2026-12-22

- **Changed:** saving in the GUI now applies the settings straight away. Only `HOST`, `PORT`, `SSL_CERTFILE` and
  `SSL_KEYFILE` still need a restart.
- **Changed:** the metadata provider selector moved to the top of the Home page.
- **Added:** a provider status card on the Home page that tests the API keys, with "Check again" and
  "Reload settings" buttons.
- **Fixed:** the GUI could save an unknown `LOG_LEVEL`, which stopped the next start.

## [0.7.0] - 2026-12-22

- **Changed:** new GUI layout with a left menu, cards, a logo and favicon, and an About page with a project
  banner (also shown at the top of the README).

## [0.6.1] - 2026-12-22

- **Fixed** (Windows): a client dropping its connection logged `ConnectionResetError: [WinError 10054]` from
  asyncio and left the socket unclosed. The server now uses the selector event loop on Windows.
- **Changed:** requires `uvicorn>=0.36`. Run `install.bat` again after updating.

## [0.6.0] - 2026-12-22

- **Changed:** the settings GUI is now the default page at `/` (`/gui` redirects there). The plain credits
  page stays at `/about`.
- **Changed:** the systemd unit moved to `deploy/systemd/mptvseries-api.service`.

## [0.5.0] - 2026-12-22

- **Added** a settings GUI at `/gui` (server, providers, general and about pages), protected by
  `GUI_PASSWORD` or limited to the local machine when no password is set.

## [0.4.0] - 2026-12-22

- **Added** `install.bat` and `start.bat` for Windows. `start.bat /scheduled` is for Task Scheduler.
- **Added** `mptvseries-api.service`, a systemd unit for running on Linux.
- **Changed:** `serve` now uses `certs/cert.pem` and `certs/key.pem` when both exist and no certificate is
  configured. An install with those files that relied on plain HTTP will now serve HTTPS.

## [0.3.0] - 2026-12-22

- **Renamed** from `thetvdb_apiv1` to `mptvseries-api` (package `mptvseries_api`, command `mptvseries-api`,
  diagnostic headers `x-mptvseries-api-*`, default log and cache paths). Entries below use the old names.
- **Added TMDb as a metadata provider**, selected with `METADATA_PROVIDER=tmdb` and `TMDB_TOKEN`.
- **Added fanart.tv series banners** for the TMDb provider (`FANART_API_KEY`, optional `FANART_CLIENT_KEY`).
- **Added** an `/about` page with provider credits and an optional TMDb logo (`TMDB_LOGO_PATH`).
- **Breaking:** settings no longer take the `TVDBAPIV1_` prefix and the old names are ignored. Also
  `PROVIDER` is now `METADATA_PROVIDER`, `V4_BASE_URL` is `TVDB_V4_BASE_URL`, and `ARTWORK_ORIGIN` is
  `TVDB_ARTWORK_ORIGIN`. See README "Upgrading from `thetvdb_apiv1`".
- **Changed:** `.env.example` and the README group settings by provider, metadata and server.
- **Fixed:** startup failed on Python 3.10 (`datetime.UTC` needs 3.11); mypy errors in the TMDb code.

## [0.2.0] - 2026-11-02

- **Cut as a minor, not a patch: what the proxy renders for season artwork changed.** `artwork_shape()` now
  consults the record's own `seasonId` through `ArtworkEvidence`, so poster-shaped season-level artwork reaches the
  plugin's `season` bucket instead of `poster`; `seasonwide` is reachable only from a type name that literally says
  wide; and a resolved `<Season>0</Season>` is accepted when `en.xml` publishes Season 0. Same v1 endpoints, same
  bodies, same status codes - the moved surface is the XML the plugin parses, which is why this is not a patch.
- **Season 0 confirmed against real upstream payloads on two series**, not inferred: both publish `SeasonNumber 0`
  in their English episode lists and both carry extended seasons numbered 0, so the plugin's membership test keeps
  those rows. See `tmp/design-1-season-artwork-fix.md` for the measurements; they are deliberately not restated here.
- **Not done:** publishing (this box has no credentials for `origin`) and `pytest -m live` (no `TVDB_API_KEY`), so
  the en-only landed bucket counts still have to be printed on a machine that can reach TheTVDB.

- **Project layout consolidated under the project directory.** The whole repository — tracked tree and `.git/`
  included — now lives in `/home/user/thetvdb_apiv1/build`, with `dist/`, `tmp/` and `tls/` beside it as siblings that
  are not part of the source tree. Everything one release or one investigation needs sits under a single project
  directory, and the old external `../thetvdb_apiv1_dist/` is gone.
- **Moving `.git` together with the tree is what makes this safe.** Measured in a throwaway repository first: tracked
  paths stayed relative (`src/app.py`, not `build/src/app.py`), tags and history survived, `git status` stayed clean,
  and a *new* file under `src/` was still reported as untracked work rather than swallowed by the `build/` rule in
  `.gitignore` — because that rule now matches only a nested `build/`. Had the tree moved while `.git/` stayed behind,
  every tracked file would have become invisible to git.
- **Runtime paths are resolved from the working directory, so run the server from inside the repository.**
  `config.py` declares `env_file=".env"`, `cache_dir=.cache/thetvdb_apiv1` and the log file as relative paths, so
  `.env`, `.cache/` and `logs/` are found relative to the current directory: start it from `…/thetvdb_apiv1/build`
  (trap 103).
- **Editable-install metadata drift became a real breakage on the move and is now fixed.** The stale
  `_editable_impl_thetvdb_apiv1.pth` hard-coded the old `…/thetvdb_apiv1/src`, so after the move `import
  thetvdb_apiv1` failed at test collection. Reinstalling editable from the new tree repointed it and also corrected
  the long-standing `importlib.metadata` version (0.1.4) disagreeing with `__version__` (0.1.7). A hard-coded install
  path is a second copy of your layout, and it does not move when you do (trap 104).
- **Season-poster investigation measured first; the fix it justified is the next entry.** A census of a real served `banners.xml` showed every
  banner row landing in the `series`, `poster` and `fanart` buckets with **none** in `season`, while the same bundle's
  `en.xml` carried real season numbers — i.e. the plugin's `Banner[BannerType='season']` selector had nothing to read
  because our mapping classifies artwork from the `/artwork/types` name alone and never consults `seasonId`. The
  census and raw-artwork-dump probes live in `tmp/` (see `tmp/season_census.ps1`, `tmp/artwork_dump.ps1`).
- **Diagnostic script bug found and fixed by a live run.** `tmp/artwork_dump.ps1` first sent the login body as
  camelCase `apiKey`, which TheTVDB ignores: it answered `{"Error":"API Key Required"}` against a perfectly valid key
  and looked like an expired credential. `/login` requires the lowercase field `apikey` (v4-swagger.yml:26-29), exactly
  as `v4client.py` already sends it, and optionally `pin` for subscriber keys. Lesson recorded: a failed probe is not
  evidence about the credential until the request shape itself has been verified.

- **Fixed: season artwork now reaches the plugin's `season` bucket.** `mapping.py` gained
  `ArtworkEvidence(season_id)`, passed by `series.py` as the optional fifth argument to `artwork_shape()`. A record's
  own `seasonId` now outranks its type NAME for poster-shaped, non-landscape artwork. That was necessary because v4
  reuses one display name across levels and `artwork_types_to_lookup()` collapses it before our code ever sees the
  record: measured live on series 81189, `Banner` is id 1 (23 records, none with a seasonId) AND id 6 (34, all with
  one), and `Poster` is id 2 (45, none) AND id 7 (154, all). A name-keyed table therefore cannot recover the level at
  all — which is why every banner row used to land in `series`/`poster`/`fanart` and none in `season`, leaving
  GetBanner.cs:207's `Banner[BannerType='season']` selector with nothing to read.
- **Rule 1 is scoped to portrait records, so `W_moved = 0` and the `series` bucket keeps all 43 rows.** The wide
  type-6 season banners (all 758x140) deliberately stay `series`/`graphical`. The plugin's season bucket is a poster
  gallery — GetBanner.cs:491 writes `"seasons/" + filename` and caps it at `ArtworkLimitSeasonPosters` = 2 per season
  (:340-354, DBOptions.cs:519-526) ranked by language + RatingCount (GetBanner.cs:57-79) while we emit
  `<RatingCount />` empty. A landscape strip relocated there could displace a real season poster inside that cap.
  Nothing moves out of a bucket the plugin reads into one it deletes. The `poster` bucket loses rows only to the
  records that genuinely are season posters, so `poster_new = 151 - N_en` must stay >= 1 (GetBanner.cs:312-314 caps
  series posters at 3 and its zero-count rescue :299-308 re-fetches English only, a no-op on an en request).
- **Changed: `seasonwide` is now reachable only from a type name that literally says wide.** The aspect-ratio rule
  (`width > height`) is gone. GetBanner.cs:337-338 — comment "we dont support season widebanners" — runs
  `RemoveAll(p => p.Style == ArtworkStyles.seasonwide)` BEFORE the per-season cap, so every aspect-labelled season
  row was deleted inside `doWork()` (:246-371) — before the separate `DownloadBanners()` (:373, called later from
  `OnlineParse.cs:1408/1412`) could request its image. Nothing was ever downloaded and then discarded: a row that
  fails the filter is never fetched at all. `tests/plugin_contract.py` keeps `seasonwide` in `ARTWORK_STYLES`
  (it really is an enum member, GetBanner.cs:36-44) while a separate `SEASON_BUCKET_REJECTED_STYLES` makes it fatal in
  the season bucket only: that is a bucket rule, not an enum rule, and
  `test_seasonwide_in_the_season_bucket_is_rejected` proves both directions (a relabelled SEASON row raises, a
  relabelled SERIES row does not).
- **Fixed: `<Season>0</Season>` is no longer emitted as a guess.** `series.py` resolves the season number BEFORE
  building the row and omits the row with one WARNING naming the artwork id when it cannot resolve. GetBanner.cs:489
  discards a season poster whose number matches no local `DBSeason` row, so 0 was only ever right by luck on a series
  that genuinely has a Season 0 — which is precisely why the wrong fallback was never observed. Emitting a guessed
  number costs no bytes either — :489's `continue` precedes `DownloadBanner` at :494 — so its cost is artwork that
  silently never appears, plus :236-237 feeding that same guess into the per-season cap list.
- **Cache behaviour measured rather than assumed (this is what an in-place upgrade does to banners.xml).** Only
  `DiskCache` holds rendered bytes: the bundle route (`app.py`) caches the finished zip under key
  `bundle:{series_id}:{language}` with TTL `ttl_series + ttl_episodes` = 6h + 2h = **8 hours**, written to
  `.cache/thetvdb_apiv1/<key>[:180].pkl`. The upstream payloads (`/series/{id}/extended`, `/artworks`,
  `/artwork/types`, episodes) live in the process-local `TTLCache` and are gone when the process is. Consequences,
  measured rather than assumed, and stated instead of migrated:
  **a restart drops the fetched payloads but NOT the rendered bundle.** `DiskCache.get()` expires an entry on the
  file's own mtime (`cache.py:184`) and nothing in `lifespan` clears `settings.cache_dir`, so a fresh process over the
  same directory serves the previously written zip — which is exactly what `cache.py:8` says the disk mirror is for
  ("so a proxy restart does not re-fetch an entire library"). Verified directly against `DiskCache`: a key written by
  one instance was returned by a second instance built over the same root, and only backdating the mtime past the TTL
  made it a miss. **Therefore an in-place upgrade can serve a stale `banners.xml` for up to 8 hours whether or not the
  proxy is restarted**, because the window runs from when the entry was written, not from process start. The remedy is
  operational, not code: delete `.cache/thetvdb_apiv1/` after upgrading (restarting alone is not enough), or namespace
  the disk key per rendering format if this ever needs to be automatic. No migration code was written and none should
  be inferred from this entry — the fix changes rendering, not fetched bytes, so a stale disk entry is the only way the
  old output can outlive it.
- **Fixtures rewritten to describe the population that was actually measured.** `artwork_types.json` is now the live
  type table verbatim, name collision preserved on purpose (ids 1/6 both `Banner`, ids 2/7 both `Poster`) because the
  collision IS the mechanism; the invented `slug`/`width`/`thumbWidth`/`imageFormat` fields were dropped since they
  were never measured. `series_extended.json` artwork records carry real ids, dimensions and `/v4/series/<id>/...`
  URLs, no `score` field (the live dump has none), and the tripwire record is a type-7 `Poster` carrying a seasonId —
  the class our own drop list used to discard. The old fixture was fiction on 11 of 12 ids: it invented a type 5 named
  `Season` and called id 7 `Episode`, so the suite had been certifying that the exact defect being fixed should be
  dropped, and hundreds of tests passed against it (trap 40 at scale). Drift-guard tests now fail if an artwork record
  names a type absent from the table, carries a seasonId belonging to no season of that series, or invents a
  `/v4/seasons/` URL when measured U = 0.
- **Fixture honesty, stated plainly:** unit assertions and both harnesses describe fixture **series 7880**
  (`--series 7880` / `-Series 7880`, overriding `curl_test.sh`'s default), while the pinned type table comes from 81189
  because `/artwork/types` is global rather than per-series — ids and names are series-independent, record URLs and
  seasonIds are 7880's. `series_episodes.json` gained two episodes so `en.xml` publishes a season number for every
  season the artwork claims: GetBanner.cs:489 discards a season poster with no local row, so an extended record whose
  seasons outrank its episode data certifies a defect instead of catching one. Acceptance numbers for real series 81189
  are MEASURED on the en-only census of 81189: 231 records, 136 carrying a seasonId (112 type-7 `Poster`, all
  portrait, + 24 type-6 `Banner`, all 758x140). After F1/F2: `N_en = 112` move `poster` -> `season`, `W_moved = 0`,
  and the buckets become poster 39 / series 43 / fanart 17 / season 112 with 20 dropped (6 Icon + 12 ClearArt + 2
  ClearLogo). The loop closes on itself: en type 2 is exactly 39 rows and 39 + 112 = 151 reproduces the banked
  `poster` bucket. The earlier bounds (`106 <= N_en <= 151`, `20 <= W_en <= 34`) are retired — they came from an
  all-language dump and never meant a per-language figure (trap 109).
- **Harnesses gained three checks that were proven to fail before the fix existed.** In both `scripts/curl_test.sh` and
  `scripts/curl_test.ps1`: every `BannerType` bucket the plugin reads has rows (including `season`); every season
  `<Season>` is a season number `en.xml` actually published; and no season row carries
  `BannerType2='seasonwide'`. They were run against unmodified code first and failed on exactly the two defects
  (`<Season>0` below 1, and one seasonwide season row), then passed after. Checks are cited by TITLE, not number: the
  ids come from a running sequence counter, so an id belongs to a run rather than to the code, and every later id
  shifted when these were inserted. Docs that cite bare check ids are stale by construction.
- **Docs re-cited by title, and the old ids proved unrecoverable:** `CURL_TESTING.md`'s "(check T57)" is now the
  check's title, and `docs/route-map.md`'s `T17/T66/T18/T19` are named by their titles with an explicit note that
  those runs' ids cannot be reconstructed. Renumbering them would have invented a mapping: the harnesses assign
  `T%02d` from a counter that advances only when an arm fires, so an id describes a run (trap 107).
- **Mutation battery extended:** three of Design 1 §4's four mutations are in `tools/mutation_check.py` — seasonId
  evidence ignored, an unresolvable seasonId resolving to season 0, and `seasonwide` derived from aspect ratio again —
  with targets re-derived from the current source text. The fourth (URL shape ignored) is deliberately absent: that
  rule was withdrawn before it was ever written (measured U = 0), and mutating code that does not exist would report a
  pass for nothing. `--list` confirms every target resolves exactly once; executing the battery is a separate,
  opt-in step because it re-runs the suite once per mutation.

- **Accepted a resolved `<Season>0</Season>`; dropped the harness `>= 1` floor (decision 2026-11-02).** Our
  own `en.xml` publishes `<SeasonNumber>0</SeasonNumber>` for episodes (`series.py:320`, which also falls back
  to 0 when `seasonNumber` is None), and the live harness report line prints `en.xml SeasonNumbers {0 1 2 3 }`.
  Forbidding 0 for artwork while publishing it for episodes made one rule live in two places with two answers
  (trap 110). Membership is now the sole criterion in all three enforcers: `scripts/curl_test.sh`'s H2 arm,
  `scripts/curl_test.ps1`'s H2 arm, and `test_season_banners_carry_a_season_number`. The non-numeric arms and
  the 'matches no en.xml `<SeasonNumber>`' arms stay, so an UNRESOLVED number is still the defect F3 prevents.
  Both check titles are renamed `banners.xml: every season <Season> is a local season number` (PASS, FAIL and
  SKIP arms together - a title shared by three call sites drifts if only two move). No `>= 1` filter was added
  to `series.py`: the code already emitted a resolved 0, so the harness was the outlier.
- **Verified before relaxing that 0 is not falsy anywhere on the resolution path** (measured, not read):
  `_int(0)` -> 0 (`_int` guards `value is None or isinstance(value, bool)`, not truthiness);
  `_season_for_artwork` returns 0 for a season numbered 0 and for a `seasonId` of 0; `artwork_shape` relocates
  on `evidence.season_id is not None`, so a 0 seasonId still moves the row; `child(banner, "Season", 0)` emits
  `<Season>0</Season>` (`_clean` tests `text is None`). Had any of these tested truthiness, Season-0 rows would
  have vanished silently and the relaxation would have been moot.
- **New coverage for the relaxed rule** -
  `test_a_resolved_season_zero_artwork_is_kept_and_an_unresolvable_one_is_dropped`.
  No fixture reached Season-0 artwork: `series_extended.json` declares seasons 1/2/3 while
  `series_episodes.json` already carries an episode with `"seasonNumber": 0`, so the passing case did not exist
  to test against (trap 105, fourth sighting). The test injects both halves in one run: seasonId 30450 -> an
  extended season numbered 0 (row KEPT, carries `<Season>0</Season>`, satisfies membership) and seasonId 30998
  -> resolves to nothing (still dropped, WARNING names artwork 100012, nothing logged for the kept row). It is
  load-bearing: adding a hypothetical `number >= 1` filter to `_season_for_artwork` fails exactly this test and
  leaves the other 39 green. `/series/{id}/extended` must be mocked too - it, not `/artworks`, carries
  `seasons[]` (`series.py:587` is the only reader of it).
- **Two latent defects found in the code I was editing, both fixed here.** (a) `curl_test.sh`'s H2 FAIL
  rationale carried UNESCAPED backticks inside a double-quoted string - live command substitution. Executed for
  real it emitted `syntax error near unexpected token \`s\`` and shipped the report line with the whole C#
  snippet deleted (`...GetBanner.cs:489  skips the row BEFORE...`). `bash -n` passes, which only proves parsing;
  the FAIL arm had never run under a healthy harness. A whole-file scan found exactly one such line in 1239,
  and the file's own convention elsewhere (`:1191-1227`) is escaped backtick-backtick.
  (b) `assert len(buckets["season"]) == 2, [b["id"] ...]`
  in the existing F3 test: `parse_banners` records what GetBanner.cs reads for a season row - Language,
  BannerPath, ThumbnailPath, Season, Style, Rating, RatingCount - and never `id`, so that assert's own message
  raised `KeyError` and would have masked the failure it exists to report. Re-keyed on `BannerPath`.

## [0.1.7] - 2026-10-30

- **Search ids are now shape-checked before they are published:** `tvdb_id` is preferred over `id`/`objectID`, and an
  upstream value that `int()` would accept but cannot be a series id (`-81189`, `+7`, `81_189`) is dropped and counted
  instead of cached as the wrong series. The header reports `dropped_ids=N dropped_id_examples=[…]`.
- **Present-but-null language codes got their own diagnostic bucket:** `no_code_field` and `null_code_field` are now
  disjoint counts, so a payload that carries `shortCode: null` on every record can no longer be described as "the field
  was missing". Header adds `null_code_field=N null_code_keys=[…] source=…`; `/debug/languages` adds the same plus
  `fallback_error`.
- **Optional legacy fallback for the language table:** `TVDBAPIV1_LANGUAGES_FALLBACK_URL` (default
  `https://api.thetvdb.com/languages`, keyless, fetched once via the single-flight cache). It fires only for the
  present-but-null state — never for unmappable codes or a missing field, so it cannot hide our own defects. A
  scheme-less value is rejected: a relative URL would re-fetch the v4 endpoint that just failed.
- **`updates_all` lookback is bounded by upstream's real window:** default 90 → **84 days** (12 weeks), ceiling
  `TVDBAPIV1_UPDATES_MAX_LOOKBACK_DAYS=84`. Measured: a 90-day `since` returns HTTP 400 `InvalidValueType: since
  greater than 3 months ago`; month/week/day return 200. The header now says which window was actually asked for:
  `since=<epoch> lookback_days=N clamped=0|1`.
- **A failed upstream request is reported, not merely present:** the header is
  `endpoint=request failed=<status> reason=<upstream text>` and the XML `<Error>` carries the same cause. Both
  harnesses now assert the healthy *content* of an updates header instead of asserting that some header exists — a
  presence-only assertion scores a failing endpoint as PASS (trap 98).
- **Every dependent check reports SKIP when its upstream response is gone,** instead of silently vanishing: without
  those SKIPs the harness totals shrink (77 → 69, 81 → 69), so a green run looked better than it was (trap 99).
- Mutation battery grew to **50 targets** (`tools/mutation_check.py --list`); `--help` is not a flag — any argument
  except `--list` starts the battery (trap 94).
- **Docs/repository hygiene:** CHANGELOG reduced to one line per release plus the append-only trap list (1–100) that
  now resolves every `trap N` citation; every pointer at the deleted journal and the purged dist folder rewritten to a
  live target.
- **Not done:** publishing (this box has no credentials) and `pytest -m live` (no `TVDB_API_KEY`), so which key name the
  authenticated v4 `/languages` uses is still unconfirmed here — which is why `LANGUAGE_CODE_KEYS` accepts all three.

## [0.1.6] - 2026-10-26

- **Fixed:** `languages.xml` published **0 rows** against a payload containing mappable codes, because only
  `shortCode`/`code` were read; the keyless live table answers under `abbreviation`. All three names are now accepted.
- **Added:** self-describing responses — `x-thetvdbapiv1-languages`, `GET /debug/languages`, and
  `x-thetvdbapiv1-upstream` on `GetSeries.php` and every `updates_*`; body shape unchanged, counts travel as headers.
- **Fixed:** an upstream failure answered 200 with an empty document; it now answers 502 with an `<Error>` naming the
  cause, while a genuine zero-hit search stays an empty 200.
- **Fixed:** a header built from the request path could end the connection with no response at all.
- **Fixed:** upstream's own field names could forge a log record or a header line (names filtered to printable form).
- **Docs:** `docs/route-map.md` §1.2 records the measured shape of `/languages`, not the spec's.
- **Tests/harnesses:** `tests/test_empty_but_200.py`; harnesses read the response instead of pointing at a log file.
- **Not done:** publishing (this box has no credentials) and `pytest -m live` (no `TVDB_API_KEY`).

## [0.1.5] - 2026-10-25

- **Fixed:** an unmatched path answered 404 with FastAPI's JSON; it now answers in XML like every other route
  (`/debug/*` and `/healthz` deliberately keep JSON).
- **Fixed:** the plugin's apikey appeared in the server log from two sources, one invisible from any response (an ASGI
  middleware that routed a copy of the scope while the server logged the original). A key arriving as a **query
  parameter** is still visible and is documented as such.
- **Added:** `scripts/curl_test.sh` and `scripts/curl_test.ps1`, tracked under `scripts/` (in the source zip, out of
  sdist/wheel); assertions are occurrence counts, not `grep -c`; neither script hard-codes a version.
- **Docs:** `CURL_TESTING.md` and `README.md` corrected against measurements, including a README that was advertising
  the previous release.

## [0.1.4] - 2026-10-24

- **Changed:** `HANDOFF.md` stopped being repository content — stripped from all history with
  `git filter-repo --invert-paths --path HANDOFF.md` while unpublished, and added to `.gitignore`.
- **Added:** `CURL_TESTING.md`, a command-line walkthrough of the proxy (bash + curl, Windows cmd/PowerShell).
- Note (2026-10-28): the local journal itself has since been **deleted**, together with the dist-folder copies of it.
  Session state now travels as the handoff packet in `../chat_state/`; development gotchas live in §Traps below.

## [0.1.3] - 2026-10-22

- **Closed:** open question #7 — the vendored v4 OpenAPI spec is gone from tree, history and every distribution; the
  spec is cited by `swagger :NNN` against one pinned revision and rebuilt locally with `tools/fetch_upstream_spec.py`.
- **Added:** `tools/upstream_spec.py` (the single home of the pin) and `tools/fetch_upstream_spec.py` (fetch, verify,
  then write).
- **Fixed:** a citation checker matching fewer citations than exist and calling that clean (trap 67).
- **Fixed:** a release-named artifact built from the branch instead of the tag (trap 74).
- **Fixed:** a test inflating a published count through the other audit (trap 68).

## [0.1.2] - 2026-10-21

- **Fixed (packaging):** the sdist now ships `tools/` — 0.1.1 shipped `tests/` without the module its own suite
  imports, so extracting the release and running its tests aborted at collection while every repo gate stayed green.
- **Fixed:** every tool in `tools/` reports a missing input instead of crashing or silently auditing nothing; exit 2
  means "could not check", never "checked and fine".
- **Added:** `tests/test_packaging.py` (guards pinning the declared file set) and
  `tools/packaging_mutation_check.py` (mutates those rules in both a checkout and an extracted-sdist shape).

## [0.1.1] - 2026-10-20

- **Fixed:** `/status` was assumed to be an envelope; upstream answers a bare `"OK"`.
- **Fixed:** a failure reported with a success status code (`502 if not exc.status or exc.status >= 500 else …`).
- **Fixed:** `/healthz` could not report illness; it now answers 200 + JSON and names what is degraded.
- **Fixed:** `languages.xml` read a cache key nothing ever wrote, so the TTL knob in `.env.example` did nothing.
- **Fixed:** the single-flight cache replaced every upstream exception with its own `RuntimeError`, destroying what the
  error handlers branch on.
- **Fixed:** `check` and `languages.xml` disagreed about the row count because the filter was implemented twice.
- **Fixed:** `conftest.py`'s `v4_mock` yielded the `respx` module behind a `respx.MockRouter` annotation.
- **Added:** `probe_status()`/`verify_credentials()`, `V4ShapeError`, one shared
  `langs.publishable_language_rows()`, `tools/mutation_check.py`, `tests/test_upstream_shapes.py`.
- **Changed:** `tests/test_version.py` no longer hard-codes the release number.

## [0.1.0] - 2026-10-20

- **Added:** the proxy itself — TheTVDB legacy v1 flat-file/XML surface over TheTVDB v4, with plugin-shaped XML
  (declaration-safe), artwork re-hosted rather than redirected, v4 credential ownership, TTL cache + 429 backoff,
  language-code aliases, CLI (`serve`/`check`/`probe`), `.env`-driven rotating logs, `/healthz` and `/debug/*`.
- **Added:** `tools/` verification scripts (committed and linted by CI so they survive a reboot) and the pinned
  provenance table in `docs/reference/upstream-csharp.md`.
- **Changed:** renamed from `thetvdb_api`; CI lint scope widened to `src tests tools`.
- **Fixed:** `deu`/`ger` collision in the language map; the plugin-contract model that no test imported; a real CI
  failure where only `ruff check` had been run; ~74 drifted citations.
- **Removed:** vendored upstream C# — from the tree, from every commit and from every distribution (upstream publishes
  no licence). Byte-identity evidence lives in `docs/reference/vendored-blob-attestation.json`.

## Development traps (1–117)

Append-only: never renumber, because tracked code cites these numbers (`trap 40`, `trap 92`, …). One line each; the
reasoning is in the commit that fixed it.

1. `audit_bare_citations_demo.py`'s 8 findings are false positives — do not "fix" them or the citations.
2. A `file.cs:NNN` citation means nothing outside the one pinned upstream commit.
3. Odd line counts in the provenance table are real (no trailing newline) — do not "fix" the table.
4. The artwork proxy must re-add the `banners/` segment the plugin concatenates onto `{mirrorpath}//banners/`.
5. `xmlout.child()` needs `attrib`: `BannerType` is an attribute, matched by an XPath predicate.
6. Build the language map with `setdefault`, never an inverted dict comprehension (`deu`/`ger` collide).
7. v4 reports Dutch as `nla`, absent from the legacy table — add it or Dutch silently vanishes.
8. Always emit `<?xml …?>`, including inside zips: the plugin reads `FirstChild.NextSibling` as the root.
9. `.pytest_cache/…/lastfailed` is stale — run the suite instead of trusting it.
10. A piped command reports the **pipe's** exit code; redirect to a file and read `$?`.
11. No live verification from this box: `api4.thetvdb.com` 401 without a key, `artworks.thetvdb.com` 403 for every shape.
12. TLS is not optional and `mirrors.xml` is load-bearing — the plugin force-upgrades to https and bails with no mirrors.
13. "ruff clean" is two gates (`ruff check` **and** `ruff format --check src tests tools`); CI runs both.
14. `git rm` does not remove blobs from history; count objects, do not look at the tip.
15. A SHA written into a document before its own commit is a guess; re-read HEAD after every commit batch.
16. `git filter-repo` erases the commits `verify_provenance.py` reads — run `attest_vendored_blobs.py` first.
17. After a history rewrite every commit SHA in prose is dead; cite by subject line or section name.
18. `-q` is already in pytest `addopts`, so piping the suite through `tail` can swallow the summary line entirely.
19. `${PIPESTATUS[0]}` is bash-only and this box's shell is `sh`: it fails loudly, not quietly.
20. Provenance row selection must be structural (7 columns, integer line count, hex blob hash), not a backtick prefix match.
21. A verification command that rewrites a tracked file makes "expect a clean tree" unfalsifiable.
22. A configured `origin` is not a published repository; read `git for-each-ref refs/remotes`, not `git remote -v`.
23. A step list that renumbers itself loses items — renumber everything after the item you mark done.
24. Until trap 24 was closed nothing verified `swagger :NNN` citations at all; the audit checks the spec hash first.
25. `v4-swagger.yml` has 4264 lines, not the 4263 `wc -l` reports (no trailing newline) — trap 3 again in another file.
26. Once publishing happens off this box, an empty `refs/remotes` stops meaning "unpublished".
27. A gate table that omits the newest audit is a gate list that no longer matches CI.
28. A zip or wheel of your own project is not a place to keep working state; artifacts live outside the repo.
29. `pip show` can report metadata older than the file it describes — an editable install is a snapshot, not state.
30. `git -C <dir>` relocates the **output** path too, so a build recipe using `-C` writes into the repository.
31. uvicorn's default `log_config` splits logging in two and the broken half is the invisible one; pass `log_config=None`.
32. `Settings.model_copy(update=…)` neither validates nor coerces, and `get_settings()` is `lru_cache`d.
33. `.gitignore`'s `*.log` does not match rotated backups, so every rollover reports phantom "new work".
34. A default log path makes the test suite write runtime files into the repository.
35. `pip install -e .` inside an extracted copy silently re-points the package for the whole box.
36. A relative default log path is relative to the *cwd*; report which cwd won.
37. A branch push publishes no tags; push tags explicitly and confirm with `git ls-remote --tags origin`.
38. `git show --format=%D refs/tags/vX` cannot tell an annotated tag from a lightweight one; use `cat-file -t`.
39. A checker that reports "cannot check" as drift makes a valid artifact look broken (exit 2 ≠ exit 1).
40. A fixture that models what we hoped for can never disagree with the code — pin fixtures to measured bytes.
41. A live test failing is evidence about your assumption first, and about upstream second.
42. Reporting a failure with a success status code is its own defect.
43. A cache that is only ever read is a guard that never engages; a knob nothing reads is worse than absent.
44. A wrapper that substitutes its own exception type destroys what callers branch on.
45. Two implementations of one filter drift, and the diagnostic is the copy people trust.
46. A hand-bounded `grep -A` window on a pinned file produces confidently wrong statements about it.
47. A fixture annotated with a type it does not return looks perfectly typed.
48. `pkill -f` / `pgrep -f` match their own command line; kill by PID read back from `ps`/`ss`.
49. A test helper that mutates by `str.replace` on a hard-coded value goes silently vacuous and stays green.
50. Packaging is behaviour: shipping a tool ships the machine assumptions it was written against.
51. A tool reporting "0 problems" while its ground truth is absent is indistinguishable from a clean audit.
52. `git archive` cannot reveal a packaging defect — it carries everything by construction; check the sdist.
53. An editable install silently redirects an extracted artifact's tests back to the live repository.
54. A guard written to prove other guards skip correctly can pass vacuously while guards in its own file crash.
55. Adding `-q` to a pytest command suppresses the pass count entirely (`addopts` already has one).
56. The published artifacts are not the fixed tree: a packaging fix is unfinished until the artifact is rebuilt.
57. The same artifact reports three different verdicts depending on files that are not inside it.
58. A verification script outside the repository is unguarded by construction — and this one hard-coded a version.
59. The fix for trap 58 was itself wrong on its first run and reported "cannot check" truthfully for a false reason.
60. `git archive` writes directory entries and `git ls-files` does not: strip them before diffing file sets.
61. A document that says an evidence file exists in the artifact folder does not make it exist.
62. A verification command with the wrong scope reports corruption in a correct artifact.
63. A defect in your probe looks exactly like a defect in the artifact (missing env vars are yours, not the wheel's).
64. A scripted edit to a document can report success while deleting most of what it edited; diff afterwards.
65. A bundle built from a tag goes stale the moment a commit lands on the branch; verify heads before publishing.
66. A document cannot quote its own byte size and stay correct.
67. A citation checker can match fewer citations than exist and report that as a clean result.
68. A test file can inflate the measurement it asserts on, in text, with nothing changing on disk.
69. A guard that reads the ambient environment as its baseline measures whatever machine happens to run it.
70. `ast.dump()` does not contain the source text you are searching for.
71. `git-filter-repo` prunes commits your own plan depends on and edits your configuration while doing it.
72. An artifact's skip count stopped being a single number once ground truth moved outside the repository.
73. Removing a large file can make an archive bigger; that is not a failed removal.
74. A release-named artifact can be built from the branch instead of the release, and the recipe cannot catch it.
75. A file no distribution ships can still ride every commit, every tag and the one archive built for upload.
76. A build manifest is stale the moment anything it hashes is rebuilt — and `sha256sum -c` is not how you notice first.
77. A history rewrite reaches into released tags and breaks their own tooling.
78. A hermetic check passes because of a clause in it; retyping that clause from memory creates a false alarm.
79. Cloning a bundle pre-creates an `origin` pointing at the bundle, so the push recipe fails on its own second line.
80. A gate you have never run cannot be assumed to pass; "it was measured elsewhere" is not a result for this box.
81. A bullet count quoted in committed history has been wrong twice and no document noticed.
82. Dead commit SHAs survive as live pointers unless something scans for them; `cat-file -e` proves existence, not currency.
83. An unescaped `|` inside a code span silently breaks a markdown table row.
84. The section written to record count drift committed three more count errors of its own: recount every quoted number.
85. A hand-off can paste one entry's closing paragraphs into the next; near-duplication defeats duplicate detection.
86. A SHA can resolve, be a real commit, carry every number printed beside it — and still be a false pointer.
87. Copying `verify_release.py` to another directory silently drops one of its checks and still exits 0.
88. A retired citation scheme survives in tracked code; four of its pointers named a section with no numbering at all.
89. "Nothing in src/, tests/ or tools/ opens HANDOFF.md" was true and was the wrong question.
90. Retyping a checker out of a document writes a different checker; run the committed one.
91. A handoff packet or changelog line is a *report* of a measurement, not a measurement — quote a number only with the command that produced it.
92. A gate run through a pipe reports the pipe's exit code; capture each tool's own status (`cmd > log 2>&1; echo $?`).
93. Kill stray processes by PID read back from `ps`/`ss`, never `pkill -f PATTERN` where the pattern is in your own command line.
94. A mutation battery starts on **any** argument except `--list`: `--help` means "run every mutation against the live tree".
95. `python3 -m build` takes the tree PATH, not a subshell you stand in; and this box's default shell is `sh`.
96. A `~`-suffixed leftover in `site-packages` means an interrupted uninstall: remove it, then reinstall (verify with `--version` + import path).
97. Fixture-encoded assumption, second sighting: the search fixture's plain numeric `id` was the shape no test could question — pin the fixture's keys.
98. A presence-only header assertion scores a failed request as PASS; assert the healthy content and let the failure FAIL.
99. A failing endpoint must emit explicit SKIPs for its dependents or the check count silently shrinks (77→69, 81→69).
100. Present-but-null needs its own diagnostic bucket: disjoint counting, so `no_code_field` cannot contradict `payload_fields`.
 101. An ignore rule that matches your source directory is invisible for tracked files and lethal for new ones: measured in a throwaway repo, `git mv src build/src` under a `build/` rule kept every path tracked and relative, while a *newly created* `src/new_file.py` was silently swallowed. Moving the tree **with** `.git/` is what makes it safe; moving the tree alone turns every tracked file into an untracked one.
 102. A default `python -m build` writes `./dist` relative to the tree you stand in, so with the repository inside `build/` it produced a nested `build/dist/` beside the real `../dist/` — two artifact directories, one of them empty of intent. Pass `-o ../dist` and check which directory the archive actually landed in.
 103. Runtime paths here are relative to the working directory (`config.py:35 env_file=".env"`, `cache_dir=.cache/thetvdb_apiv1`, the log file), so running the server from the project root instead of the repository root silently starts it with no `.env` and writes stray `.cache/` and `logs/` beside the tree.
 104. An editable install is a second copy of your layout: `_editable_impl_*.pth` hard-codes an absolute `src` path, so moving the tree broke `import thetvdb_apiv1` at test collection while the same file also carried stale metadata (0.1.4 against `__version__` 0.1.7). Reinstall editable from the new location and verify with the import path *and* `importlib.metadata.version`.
 105. Fixture-encoded assumption, third sighting, and the most expensive one yet: every artwork record in `series_extended.json` carried a seasonId that resolved cleanly, so F3's drop-guard had **no end-to-end exercise** anywhere in the suite. The `<Season>0</Season>` mutation would have reported MISSED against 311 green tests. A guard is only testable if some fixture reaches it: prove it by injecting the unresolvable record (and by running the mutation), not by trusting a green suite.
 106. An inherited claim about cache behaviour was false, and the code's own docstring said so. "A restart clears everything" contradicted `cache.py:8` ("so a proxy restart does not re-fetch an entire library"): `DiskCache.get()` expires on the file's **mtime** (`cache.py:184`) and nothing in `lifespan` clears `cache_dir`, so the rendered bundle is served again by the next process. Measured directly against `DiskCache` rather than reasoned about. Trap 91 at one remove: a packet reports what a previous session believed.
 107. A check id quoted in prose is not merely shifted by later edits, it is unrecoverable after the fact. `record()` and `Add-Result` take `T%02d` from a counter that increments only when an arm actually fires, so the same check has different ids in different runs. Attempting to "fix" an old citation by renumbering means guessing which arms fired in a run nobody kept: reading the 2026-10-25 harness statically yields T17 = SKIP "<mirrorpath> has no trailing slash" and T66 = the alt-language bundle check, neither of them log-based, so the sentence's own ids could not have meant what a later reader assumed. Cite checks by title.
 108. A justification can be wrong while the fix is right, and it propagates by copying. The download-then-discard framing sat in 8 tracked files at HEAD — 14 lines matching `bandwidth|thrown away|after download|spends a download`: `CHANGELOG.md` x2 (:78, :87), `scripts/curl_test.sh` x3 (:737, :766, :791), `scripts/curl_test.ps1` x3 (:594, :612, :622), `mapping.py` :185, `series.py` :396, `tests/plugin_contract.py` x2 (:297, :300), `tests/test_plugin_contract_compliance.py` :237, `tools/mutation_check.py` :406 — every one inherited from three sentences in `tmp/design-1-season-artwork-fix.md` (:163, :276, :291) without re-reading `GetBanner.cs`. Measured: `doWork()` (:246-371) parses and filters and ends at `lMap.SeasonPosters` (:356); `DownloadBanners()` is a separate method at :373 called later from `OnlineParse.cs:1408/1412`; the local-season skip at :489 precedes `DownloadBanner` at :494; and `RemoveAll(seasonwide)` (:337-338) deletes inside `doWork()` before any image is requested — a row that fails the filter is never fetched. A wrong *reason* attached to a correct *fix* still misleads the next reader, because it says where the cost is and what to look for. Re-derive a mechanism from the source it is cited against, not from the sentence that introduced it.
 109. An inherited number used as an oracle carried a whole argument, and the argument was wrong. `106 <= N_en <= 151` and `20 <= W_en <= 34` were bounds off an all-language dump that nobody re-derived per language, yet two predictions rested on them: "at least five seasonIds will not resolve, so F3 is load-bearing for 81189" — false, `/series/81189/extended` has 13 seasons and all 12 distinct artwork seasonIds resolve, 0 rows would render `<Season>0` (the inference counted seasonIds against a banked, never-recounted `SeasonNumbers` list); and "`poster_new` could be 0..45 and empty the series-poster gallery" — does not bite, measured 39 > `ArtworkLimitSeriesPosters` 3. F3 remains load-bearing in general: the injected fixture record seasonId 30999 proves the guard fires. Retire a bound the moment the measurement exists (trap 84 again), and check what a bound was actually derived from before reasoning from it. 
 110. Our own XML published season 0 while our harness forbade it - two implementations of one rule drifted, and the drift was invisible because both sides were individually defensible. `series.py:320` emits `<SeasonNumber>0</SeasonNumber>` for episodes (and uses 0 as its explicit fallback), yet three separate enforcers - curl_test.sh's `[ "$season_value" -lt 1 ]` arm, curl_test.ps1's `if ([int]$value -lt 1)` arm and the test's `assert int(value) >= 1` - each rejected `<Season>0` outright (cited by CODE TEXT, not line number: this commit deletes those very lines, so quoting their numbers would repeat trap 107), so a legal specials poster would have failed our own gate while our own document declared its season number valid. Three copies of one filter meant three places to change (trap 45 again). Before relaxing a rule, check whether the same codebase already asserts the opposite elsewhere - and verify the value is not falsy on the path you are opening (`_int(0)` -> 0, `x is not None` guards, `_clean` tests `text is None`), because a relaxation aimed at a bug that never existed only removes a guard.
 111. A procedure that hard-codes the current version stops finding what it exists to find: README's own "find claims about the version" command was `grep -rn "0\.1\.[0-9]"`, so cutting 0.2.0 made it match nothing and the documented release step would report "nothing to update" on exactly the bump where more files quote the number than ever before. Match the shape of a version, never its current value (traps 15/29 again).
 112. A commit message can be silently amputated by a filter meant to tidy it: piping the message through `grep -v '^$'` strips every blank line, and in a commit body the blank line IS the paragraph separator, so several intended paragraphs collapse into one run-on block that git still accepts without complaint. Nothing fails, nothing warns, and `git log --format=%B` shows only the flattened result once the damage is committed. When cleaning a message, delete specific unwanted lines rather than filtering by emptiness, and always read the message back from git (`git log -1 --format=%B`) instead of trusting what was piped in.
 113. The terminal renders command output with CRLF separators, so a file that is strictly LF-only LOOKS like CRLF on screen — and an assert written from what the screen showed is an assert about the renderer, not the bytes. Here that guard fired as `('newline audit', 0, 78)` (0 CR, 78 LF) and correctly refused to write: the edit never landed because the assumption behind it came from displayed output. Never infer newline style from what you can see; count bytes first (`d.count(b'\r')`, `d.count(b'\n')`, `d.endswith(b'\n')`) and assert on those numbers before touching the file (same family as trap 3's odd-line-count lesson, and trap 107's 'no trailing newline' artifact).
 114. A block labelled **MEASURED** can rest on synthetic per-record data and still pass every internal arithmetic self-check: `/tmp/recon_81189.json` summed correctly (344 records, 154 changed buckets, 154 = 14 x 11, totals matching its own dropped counts) yet its artwork ids are the contiguous run 600000..600343 where a genuine dump spans 18484..64580863, and its type-7 rows sit in a perfectly uniform 14-per-seasonId grid where real data is ragged ({..., 439371: 5, 1726855: 3, ...}). Consistency proves only that the arithmetic was done; provenance is a separate check — id ranges and density, distribution shape versus what a generator would emit, and whether the capture intersects an independently obtained dump at all (this one intersected it by ZERO records). Validate both before a number is quoted as measured (trap 91 and trap 109 again).
 115. A guard that compares a platform-rendered path against a hand-written slash literal passes on one OS only: `str(path)`/f-string interpolation of a `pathlib.Path` yields backslashes on Windows, so `'tools\\upstream_spec.py'.startswith('tools/upstream_spec.py')` is False and `describe_absence()` stops containing the very path every citation spells with `/`. Fix BOTH sides of such a comparison — the message builder and the comparator — because repairing one half silently breaks the other half that looked correct, and Linux cannot see either bug because its two spellings coincide. `as_posix()` is the separator-neutral spelling (trap 110's 'two implementations of one rule' again).
 116. A 'fresh' capture can reproduce a known synthetic capture's aggregate counts while differing in per-record shape, so aggregates alone cannot establish provenance: the all-language report for 81189 reprinted {1:23,2:45,3:55,5:7,6:34,7:154,22:17,23:9} = 344 exactly as `/tmp/recon_81189.json` does (trap 114's file) while its season tables and ragged dimensions matched genuine data. Check id contiguity/density against the synthetic run, record-level intersection with an independently obtained genuine dump, language histogram and per-seasonId raggedness before letting numbers into a shipped docstring (traps 91/109 again).
 117. a measured number can be right while the sentence built on it is wrong - 'U = 0' was true, 'every artwork URL is /v4/series/<id>/...' and 'the path carries no level information' were not, and the wrong clause propagated into four tracked files because each reader copied the justification instead of re-opening the dump