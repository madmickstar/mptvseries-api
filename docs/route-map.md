# Route Map — legacy v1 surface → TheTVDB v4

> Upstream (v4) mappings here describe the default `tvdb` provider. The v1 responses are the same contract under
> `METADATA_PROVIDER=tmdb`; see README "Metadata providers" for the differences.

Spec derived from ground truth, not memory. Every claim is cited as `file.cs:line` against the
pinned upstream commit — see `docs/reference/upstream-csharp.md` for the pinned SHA, blob hashes and
permalinks — or as `swagger :NNN` / `v4-swagger.yml:NNN` against the pinned v4 OpenAPI spec
(`thetvdb/v4-api@05a6f47819c1`, path `docs/swagger.yml`; permalink and blob hash in `tools/upstream_spec.py`).
Neither upstream source is vendored here; open both through the permalinks, and rebuild the local citation
ground truth with `python3 tools/fetch_upstream.py && python3 tools/fetch_upstream_spec.py`.

Legend for "required": **CRASH** = plugin dereferences the node without a null check
(`SelectSingleNode("x").InnerText`), so the element must exist (empty is fine).
opt = optional/absent tolerated.

---

## 0. How the plugin builds URLs (this dictates our routing table)

From `DB Classes/DBOnlineMirrors.cs`:

```csharp
static string AppendAPI(string path, bool appendKey)          // :222-225
    => $"{path.EndsWith('/') ? path : path + "/"}api/{(appendKey ? key + "/" : "")}";

Interface            = AppendAPI(mirrorpath, true)            // :228  -> {root}/api/{key}/
InterfaceWithoutKey  = AppendAPI(mirrorpath, false)           // :237  -> {root}/api/
ZipInterface         = AppendAPI(mirrorpath + "/", true)      // :255  -> {root}//api/{key}/
Banners              = mirrorpath + "/" + "banners/"          // :246,176 -> {root}//banners/
```

Mirror selection (`Init`, DBOnlineMirrors.cs:120-177):
- seed = `DBOption.cMainMirror`, default hardcoded `https://thetvdb.com` (`DBOptions.cs:95-96`).
  **Editable in the plugin config GUI** (`Configuration/GUIConfiguration.cs:387,4060`) →
  answer: yes, one fixed base URL is enough *if* we also serve mirrors.xml.
- `GetMirrors(AppendAPI(seed,true))` → **GET `{seed}/api/{any-key}/mirrors.xml`** (Format.Xml appends `.xml`, OnlineAPI.cs:437-438).
- Fields parsed from each record (`mOnlineToFieldMap`, :64-67): `id`, `interface`, `banners`, `typemask`;
  any other element becomes a dynamic column. **But the URL actually used is `mirrorpath`** (:172-176),
  not `interface`. → mirrors.xml MUST contain `<mirrorpath>`. (Trap: emitting only `<interface>` yields empty base URLs and silent failure.)
- typemask bits: XML=1, Banners=2, Zip=4 (`TypeMask`, :34-39); `(int)mirror[cTypeMask]` must parse → emit **7**.
- **`Init()` bails if mirrors list is empty** ("No mirrors received, nothing will be downloaded!", :152) → mirrors.xml is NOT optional.

### TRAP A — every mirror URL is force-upgraded to HTTPS
`.Replace("http://", "https://")` is applied both to the seed (:136) **and** to each returned
`mirrorpath` (:166–168). `RetrieveData` also only ever builds from those values. So a proxy on
plain HTTP can never be reached. → **TLS is mandatory in practice.** Ship `--ssl-cert/--ssl-key`
and document mkcert / reverse-proxy; .NET will reject untrusted certs, so the CA must be installed
on the MediaPortal host.

### TRAP B — double slashes
Zip and banner bases are built as `mirrorpath + "/"`, then `AppendAPI` adds another `/`:
`{root}//api/{key}/…` and `{root}//banners/…`. Requests therefore arrive as `//api/...`.
→ middleware must collapse duplicate slashes before routing (Starlette otherwise 404s / redirect-slashes).

### TRAP C — XML declaration is load-bearing
Non-zip: `doc.FirstChild.NextSibling` is returned as the root node (OnlineAPI.cs:503-504).
Zip: `lZip[lang].FirstChild.NextSibling` (OnlineAPI.cs:470) with **no null-coalescing**.
If we emit no `<?xml …?>` declaration, FirstChild *is* the root and NextSibling is null →
every response parses as null. → always emit the declaration, then a single root element.

---

## 1. Endpoint-by-endpoint contract

### 1.1 `GET {root}/api/{key}/mirrors.xml`
- Requested by: `DBOnlineMirrors.LoadMirrorList` (:185-189) via `OnlineAPI.GetMirrors` (OnlineAPI.cs:107-110).
- Root iterated as `node.ChildNodes` → children are mirror records; each record's children mapped by name.

| element | required | notes |
|---|---|---|
| `<mirrors>` root | yes | name irrelevant, but keep legacy name |
| `<mirror>` | ≥1 | one self-referential entry is enough |
| `<id>` | opt | int |
| `<mirrorpath>` | **yes** | the only value used for URLs; no trailing slash (`https://host:8443`) |
| `<interface>` | opt | parsed but unused |
| `<banners>` | opt | parsed but unused (banner base is derived from mirrorpath) |
| `<typemask>` | **yes** | must int-parse; emit `7` (XML+Banners+Zip) |

v4 translation: none — synthesised from our own config (`PUBLIC_BASE_URL`).

### 1.2 `GET {root}/api/{key}/languages.xml`
- OnlineAPI.cs:114 → Format.Xml. Parsed by `GetLanguages.cs:52–70`.

| element | required | notes |
|---|---|---|
| `<Languages>` root | yes | children iterated |
| `<Language><id>` | **yes** | `int.TryParse`; id 0 ⇒ row dropped |
| `<Language><name>` | opt | native name |
| `<Language><abbreviation>` | **yes** | must be a **.NET culture name** — `new CultureInfo(abbrev).EnglishName` (:64); if invalid, `EnglishName` stays empty and the row is filtered out (:72) |

Filter at :72: `Id != 0 && EnglishName.Length > 0 && !EnglishName.StartsWith("Unknown")`.
→ abbreviation must be **2-letter** legacy codes (`en`, `de`, `fr`…), not v4's 3-letter codes.

v4 translation: `GET /languages` (swagger :727–748). **The spec's shape is not what upstream answers**, and
assuming it was is the defect this section now documents: a filter that reads only `shortCode` returned **0
rows for 183 records** while HTTP stayed 200, blanking the plugin's picker (class 1).

| reading | source of that claim | record keys |
|---|---|---|
| documented | pinned spec `Language` (:3087–3102), `shortCode` at :3099 — `id` typed as a *string* | `{id, shortCode(3), name, nativeName}` |
| **measured** | the language table still live keyless at `api.thetvdb.com/languages`; payload kept at `/tmp/langs_v1.json`, re-measured 2026-10-25 | `{id, abbreviation, name, englishName}` ×183 |

Upstream tracks this docs-vs-reality gap itself in thetvdb/v4-api#139 ("Many differences between the OpenAPI
documentation and what is actually returned inside the JSON", opened 2021-11-06), so a key name asserted from
the spec alone is not evidence. Which name the **authenticated** v4 table uses is unconfirmed on this box (no
`TVDB_API_KEY` here, and `pytest -m live` has never run) — that is why the fix accepts all three names instead
of asserting one.

→ `langs.py::LANGUAGE_CODE_KEYS`, in order: **`abbreviation`** (measured live; also what `GetLanguages.cs:59`
reads back), **`shortCode`** (documented, :3099; cf. `Country.shortCode` :2755), **`code`**. A record carrying
an empty/whitespace value under all three counts as "no code field at all", not "unmappable".
→ Measured on that live table with the accepted names: 183 records → **38 publishable rows**, 144 unmappable,
1 duplicate (`ar`), 0 dropped for a missing/zero id. The `shortCode`-only filter on the same payload: **0**.
→ Measured on the **authenticated** v4 table the same day (2026-10-27): 185 records keyed
`{id, name, nativeName, shortCode}` with `shortCode` PRESENT on all 185 and NULL on all 185 — a third state,
distinct from "the field is absent" (`no_code_field`) and from "we cannot map it" (`unmappable`). Counting it
as the first of those produced a header that contradicted its own field tally (`no_code_field=185` beside
`payload_fields=[… shortCode:185]`), so presence-with-null got its own disjoint bucket (trap 100).
→ Two response headers make an empty root interpretable **without a server log** (see §4 rule 11):
`x-mptvseries-api-languages` on every `/languages.xml` answer — `rows= records= no_code_field= null_code_field=
unmappable= duplicate= id_dropped= not_a_dict= code_keys=[…] null_code_keys=[…] payload_fields=[…]
source=v4|v4+legacy_fallback` — and `GET /debug/languages`, the same counts as JSON plus `verdict`, one
`empty_because` token and `fallback_error` when the optional keyless legacy table was tried and failed.
`no_code_field` and `null_code_field` are **disjoint**: a record lands in exactly one bucket, so the two can
never double-report or contradict `payload_fields`. `source=` names which table produced the rows — even when
no fallback was involved — because "where did these numbers come from" must have an answer on every request,
not only the interesting ones.

### 1.3 `GET {root}/api/GetSeries.php?seriesname={name}&language={lang}`
- Format.NoExtension + `InterfaceWithoutKey` (Format.NoExtension OnlineAPI.cs:33; InterfaceWithoutKey DBOnlineMirrors.cs:237-243; the keyless calls are OnlineAPI.cs:130,136,142) → **no api key segment**.
- Parsed by `GetSeries.cs:124–150`; ranking at `GetSeries.cs:49–100`.

| element | required | notes |
|---|---|---|
| `<Series>` root | yes | children = records (name-collides with record tag; legacy uses `<Series>` root + `<Series>` records — tolerated because only ChildNodes are walked) |
| record `<seriesid>` / `<id>` | **yes** | `seriesid` special-cased (:136); `(int)c[DBOnlineSeries.cID]` used in a LINQ group-by (:73) ⇒ must parse as int or the search throws |
| `<SeriesName>` | **yes** | → Pretty_Name; Levenshtein-ranked (:58). Missing/empty ⇒ auto-match breaks |
| `<AliasNames>` | opt | `\|`-separated, participates in fuzzy match (:63–69) |
| `<language>` | **yes** | lowercase element name; compared to `cLanguage` for user-lang vs `en` weighting (:83–84) |
| `<SortName>`,`<Status>`,`<Genre>`,`<Overview>`,`<FirstAired>`,`<Network>`,`<banner>`,`<poster>`,`<IMDB_ID>`,`<zap2it_id>`,`<EpisodeCount>` | opt | mapped or added as dynamic columns (:144–148) |
| `<Genre>` | opt | in `FieldsRequiringSplit` (`DBSeries.cs:52`) ⇒ pipe-separated |

v4 translation: `GET /search?query={name}&type=series&limit=&offset=` (swagger :1350+) for ranking,
then `GET /series/{id}/translations/{lang}` (v4-swagger.yml:2071) + `/series/{id}/extended` for the fields.

### 1.4 `GET {root}//api/{key}/series/{id}/all/{lang}.zip`  ← the core endpoint
- OnlineAPI.cs:21 (`FullSeriesUpdate`), used by `getFromCache` (:383-409) and `GetBannerList` (:272-277).
- Zip entries are cached verbatim under `Cache/{seriesId}/{lang}/{entryName}` (OnlineAPI.cs:463-464); the returned root is entry `{lang}.xml` (:468-471). Entry names have `.zip` stripped for back-compat (:585).

**Required zip entries:** `{lang}.xml`, `banners.xml`, `actors.xml`.
Missing `{lang}.xml` ⇒ `Decompression returned null or not the requested entry` and the caller
recurses into cache-miss → null. (Trap: a zip that only has `en.xml` breaks a `de` request.)

#### 1.4.1 `{lang}.xml` — parsed by `UpdateSeries.cs:116-173`, `GetEpisodes.cs:54–65`
Root `<Data>`. First child should be `<Series>` ("first return item SHOULD ALWAYS be the series", UpdateSeries.cs:124).

`<Series>` children (map at `DBOnlineSeries.cs:145–152`, consts :31-107):

| v1 element | maps to | required |
|---|---|---|
| `<id>` / `<seriesid>` | ID | **CRASH-free but mandatory logically** — PK |
| `<SeriesName>` | Pretty_Name | yes |
| `<SortName>` | SortName | opt |
| `<Status>` | Status | yes (filters use `Status != "Ended"`, GetUpdates.cs:59) |
| `<Genre>` | Genre | opt, pipe-separated |
| `<Overview>` | Summary | opt |
| `<Airs_DayOfWeek>` | AirsDay | opt |
| `<Airs_Time>` | AirsTime | opt |
| `<Language>` | language (lowercased key) | **yes** — special-cased UpdateSeries.cs:128; cache dir is `{seriesId}/{lang}` and lang comes from plugin config, but the value is stored |
| `<FirstAired>`,`<Network>`,`<NetworkID>`,`<IMDB_ID>`,`<zap2it_id>`,`<slug>`,`<TmdbId>`,`<TraktID>`,`<ContentRating>`,`<EpisodeCount>`,`<banner>`,`<poster>`,`<fanart>`,`<added>`,`<lastupdated>`,`<origName>`,`<Rating>`,`<RatingCount>`,`<Actors>` | dynamic/known columns | opt; `<Actors>` pipe-separated (`TVSeriesPlugin.cs:2050`) |
| `<EpisodeOrders>` | EpisodeOrders | opt — recomputed from episode flags below |

Ordering detection (UpdateSeries.cs:143-165): presence of non-empty `DVD_episodenumber`/`DVD_season`
⇒ DVD order available; `absolute_number` ⇒ Absolute order available. v4 exposes `absoluteNumber`
only — **v4 has no DVD numbering**, so DVD ordering will silently be unavailable (documented limitation).

`<Episode>` children (map at `DBOnlineEpisode.cs:108–119`, consts :35–78):

| v1 element | maps to | required |
|---|---|---|
| `<id>` | EpisodeID | **yes** |
| `<seriesid>` | SeriesID | **yes** |
| `<SeasonNumber>` | SeasonIndex | **yes** |
| `<EpisodeNumber>` | EpisodeIndex | **yes** |
| `<EpisodeName>` | EpisodeName | opt (empty tolerated) |
| `<Overview>` | Summary | opt |
| `<FirstAired>` | FirstAired | **yes logically** — date-parsed downstream; use `YYYY-MM-DD`, empty string tolerated |
| `<filename>` | ThumbUrl | opt; **must be relative** (`episodes/…/xxx.jpg`) → appended to `Banners` base (OnlineParse.cs:2385) |
| `<absolute_number>`,`<Combined_episodenumber>`,`<Combined_season>`,`<DVD_chapter>`,`<DVD_discid>`,`<DVD_episodenumber>`,`<DVD_season>`,`<EpImgFlag>`,`<GuestStars>`,`<Director>`,`<Writer>`,`<ProductionCode>`,`<IMDB_ID>`,`<Language>`,`<Rating>`,`<RatingCount>`,`<seasonid>`,`<thumb_added>`,`<thumb_height>`,`<thumb_width>`,`<is_movie>`,`<airsbefore_season>`,`<airsbefore_episode>`,`<airsafter_season>`,`<lastupdated>` | dynamic columns | opt |

`airsbefore_*`/`airsafter_*` and `absolute_number` exist in v4 (`EpisodeBaseRecord`: absoluteNumber,
airsAfterSeason, airsBeforeEpisode, airsBeforeSeason). Directors/writers/guest-stars do **not**
appear on v4 episode records → require `/episodes/{id}/extended` (extra calls; off by default, see §4).

#### 1.4.2 `banners.xml` — parsed by `GetBanner.cs:139–240`, plus the `GetFanart` class at `:514-555`
Root `<Banners>`; selected via `/Banners/Banner[BannerType='series'|'poster'|'season'|'fanart']`.

| element | series | poster | season | fanart |
|---|---|---|---|---|
| `BannerType` attr | **yes** | **yes** | **yes** | **yes** (select predicate) |
| `<Language>` | **CRASH** :143 | **CRASH** :182 | **CRASH** :211 | opt (generic loop, try/catch :530) |
| `<BannerPath>` | **CRASH** :144 | **CRASH** :183 | **CRASH** :212 | opt-but-needed (`DBFanart.cs:39`) |
| `<ThumbnailPath>` | **CRASH** :145 | **CRASH** :184 | **CRASH** :213 | opt-but-needed (`DBFanart.cs:41`) |
| `<Season>` | — | — | **CRASH** :214 | — |
| `<BannerType2>` | try/catch → `unknown` :148–156 | not read | try/catch :219 | maps to resolution (`DBFanart.cs:43`) |
| `<Rating>` | **CRASH** if node absent :158 | **CRASH** :187 | **CRASH** :227 | opt |
| `<RatingCount>` | **CRASH** if absent :164 | **CRASH** :193 | **CRASH** :233 | opt |
| `<SeriesName>`,`<id>`,`<VignettePath>`,`<Colors>`,`<BannerType>` child | opt | opt | opt | `DBFanart.cs:35–49` |

→ Emit `<Rating/>` and `<RatingCount/>` **always** (empty string is safe: guarded by
`!string.IsNullOrEmpty(...)`, but a *missing node* throws). Same for Language/BannerPath/ThumbnailPath.
`BannerType2` must be one of `graphical|text|blank|season|seasonwide` or it degrades to `unknown`
(`GetBanner.cs:36–44`).

#### 1.4.3 `actors.xml` — parsed by `GetActors.cs:30–40`
Root `<Actors>`, nodes `/Actors/Actor`; every child written straight into `DBActor` columns
(`DBActor.cs:21–29`): `id`(int PK), `SeriesId`(set by plugin itself), `Image`, `Name`, `Role`, `SortOrder`(int).

| element | required | notes |
|---|---|---|
| `<id>` | **yes** | int, PK — must be stable & unique per series |
| `<Name>` | yes | exact case matches column |
| `<Role>` | opt | |
| `<SortOrder>` | opt | int-parsed column ⇒ non-numeric throws |
| `<Image>` | opt | relative path under `…//banners/` |

v4 translation: `/series/{id}/extended` → `characters[]` (+ `/people/{id}` for names/images).
Cost is N+1 calls → cache hard, and gate behind `ENABLE_ACTORS`.

### 1.5 `GET {root}//api/{key}/updates/updates_{day|week|month|all}.zip`
- OnlineAPI.cs:22, `Updates()` :250-254 with `Format.Zip`, `aLanguageId="updates_{type}"`, `seriesIDIfZip=-1`.
- **The zip must contain one entry named exactly `updates_{type}.xml`** — that is the key looked up at OnlineAPI.cs:457,468-471. (Trap: an entry named `updates.xml` returns null and the plugin falls back to `.xml`.)
- Fallback `GET …/updates/updates_{type}.xml` (GetUpdates.cs:50).

| node | required | notes |
|---|---|---|
| `<Data time="{epoch}">` | **CRASH** if `time` attr missing — `updates.Attributes["time"].Value` (GetUpdates.cs:95 on the xml path, :138 on the zip path) | epoch seconds |
| `/Data/Series` → `<id>`,`<time>` | **CRASH** (:104,145) | id = tvdb series id as string |
| `/Data/Episode` → `<id>`,`<time>` | **CRASH** (:153) | only read on the zip path |
| `/Data/Banner[type='season'\|'series'\|'poster'\|'fanart']` → `<Series>`,`<time>` | **CRASH** (:164,174,184,195) | `type` is an **attribute**; `<Series>` child holds the series id |

Note comment at GetUpdates.cs:100: on the XML fallback path only `/Data/Series` is consulted, so a
series-only payload is legal there.

v4 translation: `GET /updates?since={epoch}&type=series|episodes|artwork&page=n` (swagger :2152–2203),
paginated via `links.next` (`Links{next,prev,self,page_size,total_items}`). `EntityUpdate` fields:
`entityType, recordId, recordType, seriesId, timeStamp, methodInt(1=create,2=update,3=delete), extraInfo, mergeTo*`.
→ type=series ⇒ `<Series>`; type=episodes ⇒ `<Episode>`; **artwork updates carry no banner subtype**, so
`<Banner>` nodes need per-record `/artwork/{id}` lookups → default OFF (`UPDATES_INCLUDE_BANNERS=false`)
and artwork freshness is instead handled by our cache TTL. Deleted records (`methodInt=3`) must be
**excluded** — the plugin has no delete semantics and would re-download a dead id forever.

### 1.6 User endpoints (stubbed in MVP)
| v1 | parser expectation | our response |
|---|---|---|
| `User_Rating.php?accountid&itemtype&itemid&rating` | result unused (OnlineAPI.cs:246) | `<Data><Status>OK</Status></Data>` no-op, 200 |
| `GetRatingsForUser.php?apikey&accountid&seriesid` | `/Data/Error` present ⇒ log & return cleanly (GetUserRatings.cs:113–117) | `<Data><Error>ratings not available via proxy</Error></Data>` — clean no-op |
| `User_Favorites.php?accountid[&type&seriesid]` | `node.ChildNodes`, `name=="Series"` → InnerText (GetUserFavourites.cs:62–68) | GET: `<Data/>` (empty list); POST-ish add/remove: `<Data><Status>OK</Status></Data>` |

v4 has `/user/favorites` GET+POST (swagger :2255+) but **no ratings endpoint at all** → answers §7 Q4:
ratings must be stubbed or locally persisted; favourites *could* be wired to v4 later.

---

## 2. v4 endpoints we will actually call

| purpose | v4 call (swagger line) | key response fields consumed |
|---|---|---|
| auth | `POST /login` :17–50, body `{apikey*, pin}` | `data.token`; token valid **1 month** (:19) → cache with early refresh |
| languages | `GET /languages` :727 | `id`, `shortCode`, `name`, `nativeName` |
| search | `GET /search?query&type=series&limit&offset` :1350+ | record `id`,`name`,`slug`,`score` |
| series meta | `GET /series/{id}/extended` :1685 region | `name, overview, firstAired, lastAired, nextAired, airsDays, airsTime, status{id}, genres[], originalNetwork, aliases[], remoteIds[], score, artworks[], seasons[], seasonTypes[], slug, averageRuntime, originalLanguage, country` |
| translated name/overview | `GET /series/{id}/translations/{language}` :1953 region | `name`, `overview`, `slug` |
| episodes (translated) | `GET /series/{id}/episodes/{season-type}/{lang}` :1888, **page is required** (:1892) | per episode: `id, number, seasonNumber, name, overview, aired, runtime, absoluteNumber, image, imageType, seasonName, year` + `links.next` |
| episodes (base, faster) | `GET /series/{id}/episodes/{season-type}` :1807 | same minus translation round-trips |
| artwork list | `GET /series/{id}/artworks?lang&type` :2040 region | ArtworkBaseRecord: `id, image(absolute), thumbnail(absolute), type(int), language, score, width, height, includesText` (:2317–2345) |
| artwork type names | `GET /artwork/types` :281 region | `id`, `name` (e.g. Series/Season/Poster/Background/Widebanner) → drives v1 `BannerType`/`BannerType2` |
| people/actors | `GET /series/{id}/extended`→`characters[]`, `GET /people/{id}` :1475 region | character name, personId, image |
| updates feed | `GET /updates?since*&type&action&page` :2152 | EntityUpdate fields (§1.5) |

Auth header: `Authorization: Bearer {token}` (`securitySchemes.bearerAuth`, swagger :2299–2302).
All endpoints return `{status, data, links?}`. `401` ⇒ re-login once and retry; `429` ⇒ backoff.

---

## 3. Language code mapping (v1 2-letter ↔ v4 3-letter)

Required by §1.2 (`abbreviation` must be a .NET culture name) and by every `{lang}` path segment.
Source of truth: v4 `shortCode`. Static fallback table (en↔eng, de↔deu, fr↔fra, es↔spa, it↔ita,
pt↔por, nl↔nld, sv↔swe, da↔dan, fi↔fin, nb↔nob, pl↔pol, ru↔rus, tr↔tur, ja↔jpn, ko↔kor, zh↔zho,
he↔heb, hu↔hun, cs↔ces, sk↔slk, uk↔ukr, el↔ell, ar↔ara, hi↔hin, id↔ind, th↔tha, vi↔vie, bg↔bul,
hr↔hrv, sr↔srp, sl↔slv, fa↔fas, ro↔ron, ca↔cat, af↔afr) + identity fallback when 2==3.
Unknown codes must be **dropped from languages.xml** (else the plugin logs "Unable to get English name").

---

## 4. Cross-cutting implementation rules

1. **Always emit `<?xml version="1.0" encoding="utf-8"?>`** (Trap C) — in files *inside* zips too.
2. **Never omit a node the plugin dereferences unguarded** (tables above). Empty string ≠ missing.
3. Strip NULs: the plugin replaces `'\0'` with spaces (OnlineParse path, OnlineAPI.cs:485) — we must never emit control chars; XML-escape everything.
4. Zip format: raw deflate entries, **no data descriptors**, `ZipConstants.DefaultCodePage = 850` (OnlineAPI.cs:566) → keep entry names ASCII to avoid codepage surprises. Use `ZIP_DEFLATED`, and store no extra directory entries (SharpZipLib `ZipInputStream.GetNextEntry` handles them, but keep it minimal).
5. Banner/episode-thumb paths must be **relative** (`episodes/7880-25/images/…jpg`) because the plugin concatenates `Banners` base + path (OnlineAPI.cs:305, OnlineParse.cs:2385, FanartChooser.cs:157,983). v4 gives absolute `https://artworks.thetvdb.com/banners/...` → strip the `/banners/` prefix and serve `{root}//banners/<rel>` (Trap B) streaming from v4.
6. Collapse `//`→`/` in middleware; keep trailing-slash-tolerant routes.
7. Accept any legacy apikey segment; ignore its value (the proxy owns its own v4 credentials). Log it masked.
8. Token cache: one login per process, refresh at ~50% of lifetime or on 401 (once per request max).
9. Cache keys: `series:{id}:{lang}`, `artwork:{id}`, `search:{q}:{lang}`, `updates:{type}:{window-bucket}`; TTLs in `.env`.
10. Rate-limit guard: single-flight + global min-interval per host, exponential backoff with jitter on 429/5xx honouring `Retry-After`.
11. **A class-1 failure (HTTP 200 with an empty body) must be interpretable from the response alone.** An empty
    `<Languages />`, `<Series />` or update window is indistinguishable from "upstream returned nothing" without an
    oracle, and this proxy's only oracle used to be a line in a server log — which the Windows run of 2026-10-25
    could not read at all (`server log inspected: NOT FOUND - log-based checks were skipped`), so the two
    log-based checks - "plugin apikey never appears raw in the server log" and "no upstream 429 responses in
    the server log for this run" - skipped (both record SKIP when no log file is found), while the emptiness
    checks failed with no way to tell whose emptiness it was). The rule, measured end-to-end 2026-10-25:
    Those two runs' check IDS are unrecoverable and are deliberately not quoted here: `T%02d` comes from a
    counter that increments only when an arm fires, so an id is a property of one run. Reading the 2026-10-25
    harness source statically gives T17 = SKIP "<mirrorpath> has no trailing slash" and T66 = the alt-language
    bundle check - neither log-based - which is exactly why titles, not ids, are citable (trap 107).
      * counts travel as **headers**, never body content — `x-mptvseries-api-languages` (§1.2) and
        `x-mptvseries-api-upstream` (`endpoint=search hits= published= dropped_ids= translation_failures=
        dropped_id_examples=[…]` on `GetSeries.php`; `endpoint=updates type=… series= episodes= banners=
        empty=0|1 degraded=[…] since=<epoch> lookback_days=N clamped=0|1` on `updates_*`).
        `dropped_id_examples` names up to 3 upstream values that `int()` would accept but that cannot be a
        series id (`-81189`, `+7`, `81_189`) — the count alone says "we dropped some", the examples say what
        upstream actually sent. `since=`/`lookback_days=`/`clamped=` name the window that was requested, so a
        400 is attributable to our window or to upstream instead of to neither.
        The plugin's parse path reads only the nodes in the tables above, so a header cannot become a class-2 defect;
        `/languages.xml`'s body is byte-for-byte what it was before this existed.
      * the **words** travel as a diagnostics route: `GET /debug/languages` → counts + `verdict` +
        `empty_because` ∈ {`ok`, `upstream_returned_nothing`, `code_field_name_not_recognised`,
        `code_field_present_but_null`, `codes_are_labels_not_abbreviations`,
        `codes_unmappable_by_our_table`, `all_records_dropped_as_duplicate_or_idless`}. The two code-field
        tokens are deliberately opposite readings of the same payload — "no accepted name appeared" (widen the
        reader) versus "the field is there and empty on every record" (fetch a table that carries codes, i.e.
        the legacy fallback) — which is why they may not be collapsed into one. Header, JSON and log line are
        built from the **same** `LanguageRecordView`, so they cannot disagree about the thing they describe.
      * header values are sanitised (`_safe_header_value`, `_DIAGNOSTIC_DETAIL_LIMIT=160`) and upstream **field names**
        are filtered on the way in (`langs.py::printable_field_name`) rather than at each sink: one CR/LF in a JSON key
        reaches the header, the `/debug/languages` body and the log line at once, where it becomes a forged log record.
        `x-mptvseries-api-key` is the one header built from a request path segment — unfiltered it made uvicorn's
        httptools raise on a hostile `{language}` and close the connection with **zero response bytes**.
      * failure answers keep their language by surface, not by accident (`app.py::_failure_response`): XML `<Error>`
        on the plugin surface (so `XmlDocument.LoadXml` still parses an error), JSON on `_JSON_DIAGNOSTIC_PREFIXES`
        (`/debug*`, `/healthz`) — the rule `_register_starlette_404_as_xml` already applied to 404s. Status codes
        unchanged (502, or upstream's own 4xx). Before this, `/debug/languages` answered **502 + XML** exactly when
        the thing it reports on was broken, so `jq` could not read the diagnosis of a failure.

---

## 5. Known v1 features v4 cannot serve (documented gaps)

| v1 feature | status | why |
|---|---|---|
| DVD ordering (`DVD_episodenumber`, `DVD_season`) | degraded | not modelled in v4 episode records |
| Directors / writers / guest stars per episode | degraded | absent from v4 base/translated episode records; needs `/episodes/{id}/extended` fan-out (opt-in) |
| Episode-level user ratings, series user ratings | stubbed | no ratings endpoint in v4 |
| `updates_*.zip` `<Banner>` nodes | opt-in only | artwork updates lack subtype ⇒ requires per-record lookups |
| `mirrors` multiplicity / failover | single self-referential mirror | we are the mirror |
| Deletion propagation | filtered out | plugin has no delete path; emitting deleted ids causes infinite re-fetch |
