"""Legacy 2-letter <-> v4 3-letter language code mapping.

Why this exists (docs/route-map.md §1.2):
  * v1/v2 TheTVDB used .NET-culture-ish 2-letter codes (`en`, `de`, `fr`…).
  * v4 uses ISO 639-2/3 style 3-letter codes (`eng`, `deu`, `fra`…) in `Language.shortCode`.
  * MP-TVSeries feeds the value we publish in `<abbreviation>` straight into
    `new System.Globalization.CultureInfo(abbreviation)` (GetLanguages.cs:61-64) and then
    drops any row whose EnglishName is empty or starts with "Unknown" (:68). So publishing
    v4's 3-letter codes would silently blank the whole language picker.

The table below is a static fallback; when `/languages` is reachable we prefer whatever
v4 reports under whichever key name it actually uses (`abbreviation`, `shortCode` or `code` — see
`language_code_keys`) and only synthesise a 2-letter code v4 does not expose.

Why the key name matters: the pinned OpenAPI spec documents `Language.shortCode`
(v4-swagger.yml:3087-3102, `id` typed as a *string*), but the TheTVDB language table that is still live
keyless at `api.thetvdb.com/languages` answers 183 records whose keys are exactly
`{id, abbreviation, name, englishName}` — measured 2026-10-25, payload kept at `/tmp/langs_v1.json`.
A filter that reads only `shortCode` returns **zero rows** for that payload while HTTP stays 200, and the
plugin's language picker goes blank. Upstream itself tracks this docs-vs-reality gap in the open issue
thetvdb/v4-api#139 ("Many differences between the OpenAPI documentation and what is actually returned
inside the JSON", opened 2021-11-06), so a key name asserted from the spec alone is not evidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TypeGuard

# Canonical ISO 639-3 -> legacy, curated to codes .NET CultureInfo actually resolves.
# This table holds CANONICAL codes only. Aliases live in _ISO3_ALIASES below.
ISO3_TO_LEGACY: dict[str, str] = {
    "eng": "en",
    "deu": "de",
    "fra": "fr",
    "spa": "es",
    "ita": "it",
    "por": "pt",
    "nld": "nl",
    "swe": "sv",
    "dan": "da",
    "fin": "fi",
    "nob": "nb",
    "pol": "pl",
    "rus": "ru",
    "tur": "tr",
    "jpn": "ja",
    "kor": "ko",
    "zho": "zh",
    "heb": "he",
    "hun": "hu",
    "ces": "cs",
    "slk": "sk",
    "ukr": "uk",
    "ell": "el",
    "ara": "ar",
    "hin": "hi",
    "ind": "id",
    "tha": "th",
    "vie": "vi",
    "bul": "bg",
    "hrv": "hr",
    "srp": "sr",
    "slv": "sl",
    "fas": "fa",
    "ron": "ro",
    "cat": "ca",
    "afr": "af",
    "cym": "cy",
    "mkd": "mk",
}

# TheTVDB's own /languages table mixes ISO 639-2/B terminology codes (fre, ger, dut, cze, cre,
# mac, nor) into the same endpoint as the 639-3 codes, so both spellings have to resolve.
# These are kept SEPARATE from the table above on purpose.
_ISO3_ALIASES: dict[str, str] = {
    "ger": "deu",
    "fre": "fra",
    "dut": "nld",
    "nla": "nld",  # seen on v4's language table alongside dut/nld
    "cze": "ces",
    "cre": "hrv",
    "mac": "mkd",
    "nor": "nob",
    "gre": "ell",
    "per": "fas",
    "wel": "cym",
}

# Do NOT derive this by inverting ISO3_TO_LEGACY. Two spellings share one legacy code
# ("deu" and "ger" are both `de`), so a comprehension keeps whichever pair happens to come last
# and silently picks the wrong spelling for upstream paths — that produced
# iso3_code("de") == "ger" while v4 reports German as "deu".
LEGACY_TO_ISO3: dict[str, str] = {}
for _iso3, _legacy in ISO3_TO_LEGACY.items():
    LEGACY_TO_ISO3.setdefault(_legacy, _iso3)
# Extra legacy spellings the plugin may send us.
LEGACY_TO_ISO3.update({"cn": "zho", "gr": "ell", "cz": "ces", "fa": "fas", "no": "nob"})

# Codes that .NET CultureInfo resolves; anything else is filtered out of languages.xml
# so we never hand the plugin a row it will log as "Unable to get English name".
KNOWN_CULTURE_CODES: frozenset[str] = frozenset(LEGACY_TO_ISO3) | {"en", "zh", "nb"}


def legacy_code(iso3: str, fallback: str | None = None) -> str | None:
    """Map a v4 shortCode to the 2-letter code MP-TVSeries can parse. None => unsupported."""
    key = (iso3 or "").strip().lower()
    if not key:
        return None
    canonical = _ISO3_ALIASES.get(key, key)
    if canonical in ISO3_TO_LEGACY:
        return ISO3_TO_LEGACY[canonical]
    if len(key) == 2 and key in KNOWN_CULTURE_CODES:
        return key
    return fallback


def iso3_code(legacy: str, default: str = "eng") -> str:
    """Map a plugin-supplied language segment (`en`) to v4's expected code (`eng`)."""
    return iso3_candidates(legacy, default=default)[0]


def iso3_candidates(legacy: str, default: str = "eng") -> list[str]:
    """Every 3-letter spelling worth trying upstream for a legacy code, canonical first.

    v4 is inconsistent about which spelling it accepts per endpoint, and its own language table
    reports `deu` while other parts of the ecosystem use `ger`. Callers that hit a translated
    endpoint should walk this list rather than committing to one guess: picking only the canonical
    form loses translations, and picking only an alias 404s.
    """
    key = (legacy or "").strip().lower()
    if not key:
        return [default]
    if len(key) == 3:
        # Already a 3-letter code: normalise aliases to canonical, but keep the original as a
        # fallback in case upstream is the one using the alias.
        canonical = _ISO3_ALIASES.get(key)
        return [canonical, key] if canonical and canonical != key else [key]
    canonical = LEGACY_TO_ISO3.get(key)
    if canonical is None:
        return [default]
    candidates = [canonical]
    for alias, target in _ISO3_ALIASES.items():
        if target == canonical and alias not in candidates:
            candidates.append(alias)
    return candidates


def iso3_variants(iso3: str) -> list[str]:
    """Canonical form first, then every alias that maps to it.

    Used when a translated endpoint misses: v4 reports German as `deu` on /languages but the
    ecosystem also uses `ger`, and we cannot tell from here which one a given endpoint will accept.
    Trying the variants is cheaper than silently serving untranslated metadata.
    """
    key = (iso3 or "").strip().lower()
    if not key:
        return []
    canonical = _ISO3_ALIASES.get(key, key)
    variants = [canonical]
    for alias, target in _ISO3_ALIASES.items():
        if target == canonical and alias not in variants:
            variants.append(alias)
    if key not in variants:
        variants.append(key)
    return variants


def is_publishable(legacy: str | None) -> TypeGuard[str]:
    """True when `legacy` can safely appear as <abbreviation> in languages.xml."""
    return bool(legacy) and legacy in KNOWN_CULTURE_CODES


# What makes a code-field value look like a language CODE rather than some other string. Two letters is the
# shape GetLanguages.cs:61-64 hands to `new CultureInfo(...)`, and it is what every measured live table uses
# (all 183 abbreviations in /tmp/langs_v1.json are 2-letter); three letters is the shape the pinned spec's
# `Language.shortCode` uses (`eng`, `deu`). Four covers the ISO 639-2/B variants upstream mixes in (`nla`).
# A 3-letter value is code-shaped but never publishable as-is -- it must map, because publishing `eng` in
# <abbreviation> is what blanks the picker (GetLanguages.cs:64 then resolves no culture).
_CODE_SHAPE = re.compile(r"^[a-z]{2,4}$")

#: How much of an upstream field *name* we are willing to echo. A name is an identifier, not prose; anything
#: longer than this is either hostile or irrelevant, and every consumer of these names (HTTP header, `/debug/
#: languages` JSON, the log line) has a budget it should not let upstream set.
_MAX_ECHOED_NAME_CHARS = 64


def printable_field_name(value: object) -> str:
    """Reduce one upstream field name to something safe to echo everywhere.

    `payload_field_names` is the diagnostic that answers "what did upstream really send?", and it is echoed
    into three places at once: the `x-mptvseries-api-languages` header, the `/debug/languages` JSON body, and the
    INFO/WARNING log line built from `verdict()`. A JSON object key may legally contain a control character,
    and this app has no say in what upstream keys it uses — so an upstream (or anything able to answer our
    upstream URL) could otherwise write our diagnostics for us:

      * a CR/LF in a header value is a second header line;
      * a CR/LF in a log message is a forged log record, which is how "the server log says which" stops being
        evidence — the exact oracle this whole class-1 fix exists to provide.

    Sanitising here rather than at each sink means `verdict()`'s documented "ASCII-only throughout" is true by
    construction instead of by hope, and the three views of one computation stay identical. Real upstream field
    names ({id, abbreviation, name, englishName}, {id, shortCode, name, nativeName}) pass through unchanged.
    """
    text = str(value)
    safe = "".join(character if 0x20 <= ord(character) < 0x7F else "?" for character in text)
    return safe[:_MAX_ECHOED_NAME_CHARS]


def _looks_like_a_language_code(value: str) -> bool:
    """True when a code-field value has the shape of a language code rather than a label or a sentence."""
    return bool(_CODE_SHAPE.match((value or "").strip().lower()))


#: Every key name a language code has been *measured* under, in the order we trust them.
#   abbreviation — measured on the live keyless table (api.thetvdb.com/languages, 183 records,
#                  keys exactly {id, abbreviation, name, englishName}); it is also what GetLanguages.cs:59
#                  reads out of our own languages.xml, so upstream's v1 spelling and the plugin's expected
#                  output agree on this one.
#   shortCode    — documented for Language (v4-swagger.yml:3099) and Country (:2755), and what the pinned
#                  fixture in tests/fixtures/v4/languages.json carries.
#   code         — the spelling older v1-era tooling used; kept so a payload answering `code` is not
#                  silently treated as "no language data" when we have no measurement of that endpoint.
#: Deliberately NOT here: `englishName`/`name`/`nativeName` are labels, never codes. Accepting a label as
#: a code would hand `new CultureInfo("Afaraf")` a language name (GetLanguages.cs:61-64), which throws and
#: the row is discarded at :72 — i.e. accepting names would produce exactly the empty <Languages /> this
#: fix exists to make visible, while making the counts look healthy.
LANGUAGE_CODE_KEYS: tuple[str, ...] = ("abbreviation", "shortCode", "code")


def language_code_keys(record: object) -> list[tuple[str, str]]:
    """Every code-looking field on one record, as `(key_name, raw_value)` pairs.

    Order is `LANGUAGE_CODE_KEYS` order. Empty/whitespace-only values are skipped so a record carrying
    `"abbreviation": ""` reports "no code field at all" rather than "the code was unmappable" — those two
    states need different fixes and the whole point of this helper is to keep them apart.
    """
    if not isinstance(record, dict):
        return []
    found: list[tuple[str, str]] = []
    for key in LANGUAGE_CODE_KEYS:
        value = record.get(key)
        if value is None or isinstance(value, (dict, list)):
            continue
        text = str(value).strip()
        if text:
            found.append((key, text))
    return found


def publishable_language_rows(records: object) -> list[tuple[int, str, str]]:
    """The publishable rows alone. See `language_record_view` for the diagnosable version.

    Kept as a public name because it is the *minimal* claim: `tests/test_upstream_shapes.py` asserts every
    drop rule against this function case by case, and a test that only ever calls the diagnostic variant
    would pass even if the diagnostic itself went wrong.
    """
    return language_record_view(records).rows


@dataclass(slots=True)
class LanguageRecordView:
    """What our own filter did with one upstream `/languages` payload — and what it saw while doing it.

    This type exists because of a measured class-1 failure (Windows curl report T18/T19, 2026-10-25):
    `languages.xml` answered HTTP 200 with an empty `<Languages />` against the real live table, while the
    log line said "183 filtered as unmappable/duplicate". That sentence was *false* — nothing was filtered
    as unmappable; the code field was never found, because it lives under `abbreviation` and the filter read
    only `shortCode`/`code`. A diagnostic that misdescribes its own cause is worse than none: it sends the
    reader to fix the mapping table when the mapping table was fine (`legacy_code("en") == "en"`).

    The three states an empty `<Languages />` cannot distinguish from outside, separated here:
      * `no_records` — upstream answered nothing;
      * `missing_code_field` — records arrived, none carried a field we recognise as the code;
      * `code_found_but_unmappable` — the code was found and our culture table rejects it.
    """

    rows: list[tuple[int, str, str]] = field(default_factory=list)
    record_count: int = 0
    #: Which table produced these records, surfaced so a reader never has to guess whether the fallback fired:
    #: `v4`, `v4+legacy_fallback` (the fallback supplied the published rows) or `legacy_fallback`.
    #: Set by `app.py::_language_view`; `langs.language_record_view` cannot know it, because the filter is
    #: shared with `mptvseries-api check` and a filter that reports its own provenance would be reporting a
    #: caller's decision as if it were data.
    source: str = "v4"
    #: Set only when a fallback was tried and did not rescue the request: what was tried and why it failed.
    #: Surfaced in header/JSON/log so "the fallback also failed" is reportable instead of looking like
    #: "there are no languages". `None` means no fallback was attempted or one succeeded.
    fallback_error: str | None = None
    #: Every top-level field name upstream actually put on these records, with how often each appeared.
    #: This is the field that answers "what did upstream really send?" without a server log or a probe script:
    #: the live table reports {id, abbreviation, name, englishName} while the pinned fixture reports
    #: {id, shortCode, name, nativeName}, and those two readings need completely different fixes.
    payload_field_names: dict[str, int] = field(default_factory=dict)
    #: `(key_name, raw_value)` pairs seen, first-wins per key name (so a 183-record table reports the key
    #: once with its count rather than 183 lines).
    code_keys_seen: dict[str, int] = field(default_factory=dict)
    records_without_code_field: int = 0
    #: Accepted code field names that ARE on the record but hold `null`, counted per key name.
    #:
    #   Measured 2026-10-27 against a real authenticated v4 `/languages`: 185 records keyed
    #   {id, name, nativeName, shortCode}, with `shortCode` present on all 185 and null on all 185
    #   (`abbreviation`/`code` absent). The pre-fix header said `no_code_field=185` next to
    #   `payload_fields=[… shortCode:185]`, i.e. "the field is not there" and "the field is on every record"
    #   in the same line — a diagnostic that contradicts itself. And the two states have opposite fixes:
    #   absent means "widen the field names we read", present-but-null means "upstream's table has no codes in
    #   this payload; go and fetch one that does" (see app.py::_language_view's legacy-table fallback).
    null_code_fields: dict[str, int] = field(default_factory=dict)
    unmappable_codes: list[str] = field(default_factory=list)
    duplicate_codes: list[str] = field(default_factory=list)
    zero_or_invalid_ids: int = 0
    not_a_dict_records: int = 0

    @property
    def no_records(self) -> bool:
        return self.record_count == 0

    @property
    def code_field_present_but_null(self) -> bool:
        """Records arrived, an accepted code field was ON them, and it held `null` on every one of them.

        Distinct from `missing_code_field`, which now means the stricter thing: not one accepted name appeared
        at all. Collapsing the two is what made the 2026-10-27 header read `no_code_field=185` while
        `payload_fields` listed `shortCode:185`.
        """
        return self.record_count > 0 and not self.code_keys_seen and bool(self.null_code_fields)

    @property
    def fallback_worthy(self) -> bool:
        """The one emptiness another table can actually rescue, and the only one `app.py` may try to rescue.

        Present-but-null is the state where upstream's *table* carries no codes: fetching a table that does
        carry them (the keyless legacy one) produces real rows. The neighbouring states must NOT be rescued:
          * `missing_code_field` — the names are wrong, so the fix is in our reader, and a second table would
            hide a shape change we need to see;
          * `code_found_but_unmappable` — codes exist and OUR culture table rejects them; answering from a
            different table would make our own defect invisible.
        """
        return self.code_field_present_but_null and not self.rows

    @property
    def missing_code_field(self) -> bool:
        """Records arrived, but none of them carried an accepted code field name at all (null excluded)."""
        return self.record_count > 0 and not self.code_keys_seen and not self.null_code_fields

    @property
    def unmappable_abbreviation_codes(self) -> list[str]:
        """Codes we found that `legacy_code` could not turn into a culture code.

        Code-shaped means `_looks_like_a_language_code`: `epo` and `xxx` are codes our table simply does not
        know, and naming them is the point of this list.
        """
        return [code for code in self.unmappable_codes if _looks_like_a_language_code(code)]

    @property
    def label_valued_code_fields(self) -> list[str]:
        """Codes rejected because they are not code-shaped at all (e.g. a language *name*: "Afaraf").

        Split from `unmappable_abbreviation_codes` because the two have opposite fixes and the reader must not
        be sent to widen a mapping table for a payload that never contained a code. Calling these "unmappable
        shortCodes" is precisely the misleading sentence this filter was rewritten to stop producing.
        """
        return [code for code in self.unmappable_codes if not _looks_like_a_language_code(code)]

    @property
    def code_found_but_unmappable(self) -> bool:
        """We found code-shaped values and our culture table rejected every one of them."""
        return bool(self.code_keys_seen) and not self.rows and bool(self.unmappable_abbreviation_codes)

    @property
    def verdict(self) -> str:
        """One line naming the actual cause, safe to print where nobody can read a server log.

        Two rules this method is built to satisfy, both learned from the 2026-10-25 investigation:

          * Every branch opens with the same `%d publishable row(s) from %d record(s)` prefix, so the line is
            greppable whichever way the filter went, and the two numbers are always the ones `counts()` and the
            response header carry. A diagnostic whose counts depend on which sentence was chosen is the bug class
            this type exists to remove.
          * "unmappable" may only be said when a code-shaped value was actually found and rejected. The old log
            line said "filtered as unmappable/duplicate" for every gap between records and rows, which is how a
            missing code field came to be reported as a mapping failure.

        ASCII-only throughout: `verdict()` is echoed into an HTTP response header by `app.py`, and a non-latin-1
        character in a header value raises inside the framework -- which would make the diagnostic for an empty
        `<Languages />` crash the very request it exists to explain. Upstream's own labels (`name`, `nativeName`)
        are routinely non-ASCII, so they are summarised as field *names* here rather than quoted by value.
        """
        counts = self.counts()
        head = f"{counts['rows']} publishable row(s) from {counts['records']} record(s)"
        fields = "/".join(sorted(self.payload_field_names)) or "(none)"

        if counts["records"] == 0:
            return f"{head} -- upstream returned no language records at all; this is not our filter"
        if self.missing_code_field:
            return (
                f"{head} -- the records carry none of the code field names we accept "
                f"({'/'.join(LANGUAGE_CODE_KEYS)}); upstream sent fields [{fields}], a table shape the pinned "
                "spec does not document, so no abbreviation could be produced. Widening the culture table "
                "cannot help: no code was ever read"
            )
        if self.code_field_present_but_null:
            nulls = ", ".join(f"{key}={count}" for key, count in sorted(self.null_code_fields.items()))
            return (
                f"{head} -- the code field(s) {'/'.join(sorted(self.null_code_fields))} are PRESENT on every "
                f"record and null on all of them ({nulls}); upstream answered a table that carries no language "
                "codes at all. This is NOT a missing-field-name problem (that would read as no_code_field) and "
                "NOT our mapping table: there is nothing to map. The keyless legacy table "
                "(api.thetvdb.com/languages, measured 183 records with `abbreviation`) is the table that does "
                "carry codes; see the `source=` field for whether it was used"
            )
        if counts["label_valued_code_fields"]:
            return (
                f"{head} -- the code fields found under {'/'.join(self.code_keys_seen)} hold "
                f"{counts['label_valued_code_fields']} value(s) that are not language codes; upstream is putting "
                "a label where a culture code belongs, so this is NOT our mapping table and widening it cannot "
                "help"
            )
        if counts["rows"] == 0 and counts["unmappable"]:
            return (
                f"{head} -- codes found under {'/'.join(self.code_keys_seen)} but our culture table maps none "
                f"of them ({counts['unmappable']} unmappable, first: "
                f"{', '.join(self.unmappable_abbreviation_codes[:5])}); upstream sent fields [" + fields + "]; "
                "this IS our filter, and the mapping table is what to fix"
            )
        if counts["rows"] == 0:
            return (
                f"{head} -- every code mapped but nothing survived: {counts['duplicate']} duplicate "
                f"abbreviation(s), {counts['id_dropped']} missing/zero id(s); the plugin keys its picker on the "
                "abbreviation and drops id == default(int) (GetLanguages.cs:72)"
            )
        return (
            f"{head} ({counts['unmappable']} unmappable, {counts['duplicate']} duplicate, "
            f"{counts['id_dropped']} id-less/zero dropped); code field names seen: "
            + ", ".join(f"{key}={count}" for key, count in sorted(self.code_keys_seen.items()))
        )

    def counts(self) -> dict[str, int]:
        """The numbers, as data -- for `/debug/languages` and the response header."""
        return {
            "records": self.record_count,
            "rows": len(self.rows),
            "records_without_code_field": self.records_without_code_field,
            "code_present_but_null": sum(self.null_code_fields.values()),
            "unmappable": len(self.unmappable_abbreviation_codes),
            "label_valued_code_fields": len(self.label_valued_code_fields),
            "duplicate": len(self.duplicate_codes),
            "id_dropped": self.zero_or_invalid_ids,
            "not_a_dict": self.not_a_dict_records,
        }

    def key_names(self) -> dict[str, int]:
        """Which code field names were seen, and how often."""
        return dict(self.code_keys_seen)

    def header_value(self) -> str:
        """The whole diagnosis in one compact ASCII line, for `_LANGUAGES_HEADER`.

        Deliberately `key=value` pairs rather than JSON: a curl operator reads this off `curl -D -` with no
        JSON parser, and the harness can grep it. Fixed field order so two runs are diffable, and every value
        ASCII-only (see `verdict`) because this string is returned inside an HTTP header.

        The fields are chosen so the class-1 states are readable straight off them, and so that no two fields
        can contradict each other:
          * `rows=0 records=183 no_code_field=183 null_code_field=0` -- upstream answered a table we cannot read;
          * `rows=0 records=185 no_code_field=0 null_code_field=185` -- the field is there and empty on every
            record (the 2026-10-27 v4 shape). Pre-fix this line said `no_code_field=185` beside
            `payload_fields=[… shortCode:185]`, which is why the count was split in two (trap 100);
          * `rows=0 records=183 unmappable=183` -- our mapping table is the problem;
          * `rows=0 records=0` -- upstream answered nothing.
        """
        counts = self.counts()
        keys = ",".join(f"{key}:{count}" for key, count in sorted(self.code_keys_seen.items())) or "-"
        nulls = ",".join(f"{key}:{count}" for key, count in sorted(self.null_code_fields.items())) or "-"
        fields = ",".join(f"{key}:{count}" for key, count in sorted(self.payload_field_names.items())) or "-"
        return (
            f"rows={counts['rows']} records={counts['records']} "
            f"no_code_field={counts['records_without_code_field']} "
            f"null_code_field={counts['code_present_but_null']} "
            f"unmappable={counts['unmappable']} duplicate={counts['duplicate']} "
            f"id_dropped={counts['id_dropped']} not_a_dict={counts['not_a_dict']} "
            f"code_keys=[{keys}] null_code_keys=[{nulls}] payload_fields=[{fields}] "
            f"source={self.source}"
        )


def language_record_view(records: object) -> LanguageRecordView:
    """Turn v4 `/languages` records into publishable rows AND describe what happened to the rest.

    One implementation on purpose. The endpoint and `mptvseries-api check` used to filter separately, and
    they disagreed: `check` counted a row for every mappable shortCode and so reported 11 publishable rows
    while `languages.xml` actually emitted 10 — it dropped the fixture's `id: 0` row, which `check` never
    looked at. A diagnostic that disagrees with the thing it describes is worse than no diagnostic, because
    it sends the reader to look for the difference in the wrong place.

    Drop rules, each one earned by how MP-TVSeries consumes the row (GetLanguages.cs:57-72):
      * unmappable code — <abbreviation> goes straight into `new CultureInfo(...)` (:61-64), and an unknown
        one leaves EnglishName empty so the row is discarded at :72;
      * duplicate abbreviation — the plugin keys its table on it, so two rows for one language are a
        collision, not a choice;
      * missing/zero id — `int.TryParse` at :57 leaves `Id` at `default(int)`, and :72 drops exactly that.
    """
    view = LanguageRecordView()
    seen: set[str] = set()
    records = records if isinstance(records, list) else []

    for record in records:
        if not isinstance(record, dict):
            view.not_a_dict_records += 1
            continue
        view.record_count += 1
        for field_name in record:
            # Sanitised on the way IN, not on the way out: see `printable_field_name`.
            key = printable_field_name(field_name)
            view.payload_field_names[key] = view.payload_field_names.get(key, 0) + 1

        candidates = language_code_keys(record)
        if not candidates:
            # The class-1 case: a 200 response full of records, none of them yielding a code. Counted
            # separately from "unmappable" so the two can never be confused again.
            #
            # And split once more, because the two halves of "no code" need opposite fixes and must not both
            # be counted for one record (that is how `no_code_field=185` came to sit beside
            # `payload_fields=[… shortCode:185]` on 2026-10-27): an accepted name that is ABSENT from the
            # record goes in `records_without_code_field`, one that is PRESENT and holds null goes in
            # `null_code_fields`. A record therefore lands in exactly one bucket, and the two counts can never
            # contradict the field tally next to them.
            present_and_null = [key for key in LANGUAGE_CODE_KEYS if key in record and record.get(key) is None]
            if present_and_null:
                for key in present_and_null:
                    name = printable_field_name(key)
                    view.null_code_fields[name] = view.null_code_fields.get(name, 0) + 1
            else:
                view.records_without_code_field += 1
            continue

        key_name, raw_code = candidates[0]
        view.code_keys_seen[key_name] = view.code_keys_seen.get(key_name, 0) + 1
        code = legacy_code(raw_code)

        if not is_publishable(code):
            view.unmappable_codes.append(raw_code)
            continue
        if code in seen:
            view.duplicate_codes.append(code)
            continue
        try:
            language_id = int(record["id"])
        except (KeyError, TypeError, ValueError):
            view.zero_or_invalid_ids += 1
            continue
        if language_id == 0:
            view.zero_or_invalid_ids += 1
            continue
        name = str(record.get("nativeName") or record.get("name") or record.get("englishName") or code)
        seen.add(code)
        view.rows.append((language_id, name, code))

    return view
