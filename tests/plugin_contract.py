"""A faithful mini-model of MP-TVSeries' XML parsing, used as an executable contract.

Why this exists: the plugin reads XML with `System.Xml.XmlDocument` and calls

    node.SelectSingleNode("Rating").InnerText

in a number of places **without a null check**. In C# that is a NullReferenceException, which in
GetBanner.cs aborts artwork loading for the whole series. A response can look perfectly valid to
a lenient Python parser and still be fatal to the plugin. The rules below encode exactly which
accesses are guarded and which are not, with the source line they came from:

  GetBanner.cs
    :139  SelectNodes("/Banners/Banner[BannerType='series']")     -> BannerType ATTRIBUTE
    :143-145  Language / BannerPath / ThumbnailPath               -> UNGUARDED (series)
    :148-156  BannerType2 via Enum.Parse                          -> try/catch, tolerated
    :158-165  Rating / RatingCount                                -> UNGUARDED node access,
                                                                  empty text tolerated
    :178-194  poster variant: Language/BannerPath/ThumbnailPath/Rating/RatingCount UNGUARDED
    :207-233  season variant: + Season                            -> UNGUARDED
    :523-540  fanart variant: generic ChildNodes loop in try/catch -> tolerated

  UpdateSeries.cs
    :116  SelectNodes("/Data")                                    -> must exist
    :124  first child must be the <Series> record                 -> ordering contract
    :128  <Language> remapped to the lowercase `language` column

  GetEpisodes.cs:54  SelectNodes("Episode") relative to the root

  GetActors.cs:30    SelectNodes("/Actors/Actor"), children written into DBActor columns
                     (id int PK, SortOrder int) -> non-numeric values throw on commit

  OnlineAPI.cs
    :521-523 / :508   `doc.FirstChild.NextSibling` is how the root is obtained, so an XML
                      declaration MUST be present or the root silently becomes null.
    :578              zip entry names have ".zip" stripped before being used as cache keys

Everything here raises ContractViolation instead of returning None, mirroring C# semantics.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET

XML_DECLARATION_RE = re.compile(rb"^\s*<\?xml", re.IGNORECASE)


class ContractViolation(Exception):
    """The plugin would crash or silently lose data on this document."""


@dataclass(slots=True)
class XmlNode:
    """XmlDocument-like wrapper: unguarded access raises, guarded access returns ''."""

    element: ET.Element
    path: str = ""

    # ---------------------------------------------------------------- C#-like access
    def select_single_node(self, name: str, *, line: int, guarded: bool = False) -> XmlNode | None:
        for child in self.element:
            if child.tag == name:
                return XmlNode(child, f"{self.path}/{name}")
        if not guarded:
            raise ContractViolation(
                f"SelectSingleNode({name!r}) returned null at {line} (NullReferenceException) "
                f"while parsing {self.path or 'root'}"
            )
        return None

    def inner_text(self, name: str, *, line: int, guarded: bool = False) -> str:
        node = self.select_single_node(name, line=line, guarded=guarded)
        return "" if node is None else (node.element.text or "")

    def select_nodes(self, path: str) -> list[XmlNode]:
        """Support the two forms the plugin actually uses: '/A/B' (document-rooted) and 'B'.

        XPath predicates (`Banner[@BannerType='season']`) are handled separately by
        `banners_with_type`, because ElementTree cannot express them on older Python builds.

        An absolute path is relative to the *document*, not to this node. The plugin calls these on
        an XmlDocument, so `/Banners/Banner` matches when `<Banners>` IS the document element —
        ET.fromstring returns that element as our root, so the first segment has to be allowed to
        match the root itself. Without that, every absolute lookup silently returns nothing and a
        valid document is reported as empty.
        """
        parts = [part for part in path.split("/") if part]
        if not parts:
            return []

        if not path.startswith("/"):
            return [XmlNode(item, path) for item in self.element.findall(path)]

        found: list[ET.Element] = []

        def walk(element: ET.Element, index: int) -> None:
            for child in element:
                if child.tag != parts[index]:
                    continue
                if index == len(parts) - 1:
                    found.append(child)
                else:
                    walk(child, index + 1)

        if self.element.tag == parts[0]:
            # `/Data` on a document whose root is <Data> selects the root itself (C# XPath semantics).
            if len(parts) == 1:
                return [self]
            walk(self.element, 1)
            return [XmlNode(item, path) for item in found]

        walk(self.element, 0)
        return [XmlNode(item, path) for item in found]

    def banners_with_type(self, banner_type: str) -> list[XmlNode]:
        """Emulate SelectNodes("/Banners/Banner[BannerType='...']") — an ATTRIBUTE predicate."""
        out: list[XmlNode] = []
        for banner in self.select_nodes("/Banners/Banner"):
            if banner.element.get("BannerType") == banner_type:
                out.append(banner)
        return out

    def attribute(self, name: str, *, line: int) -> str:
        value = self.element.get(name)
        if value is None:
            raise ContractViolation(f"attribute {name!r} missing at {line} on {self.path}")
        return value

    @property
    def child_nodes(self) -> list[XmlNode]:
        return [XmlNode(child, f"{self.path}/{child.tag}") for child in self.element]

    @property
    def name(self) -> str:
        return self.element.tag


def load_root(payload: bytes, *, source: str) -> XmlNode:
    """Mirror OnlineAPI.cs:503-504 — FirstChild.NextSibling requires a declaration."""
    if not XML_DECLARATION_RE.match(payload):
        raise ContractViolation(
            f"{source}: no XML declaration. OnlineAPI.cs returns doc.FirstChild.NextSibling as the "
            "root, so without a declaration the root is null and the response parses as empty."
        )
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:  # OnlineAPI.cs catches XmlException and logs "Xml parsing failed"
        raise ContractViolation(f"{source}: malformed XML: {exc}") from exc
    return XmlNode(root)


# --------------------------------------------------------------------- mirrors.xml
def parse_mirrors(payload: bytes) -> list[dict[str, str]]:
    """DBOnlineMirrors.cs:136-176 — mirrorpath is the only value used to build URLs."""
    root = load_root(payload, source="mirrors.xml")
    mirrors: list[dict[str, str]] = []
    for record in root.child_nodes:
        entry: dict[str, str] = {}
        for property_node in record.child_nodes:
            entry[property_node.name] = property_node.element.text or ""
        if "mirrorpath" not in entry:
            raise ContractViolation(
                "mirrors.xml record has no <mirrorpath>. DBOnlineMirrors.cs:172-176 builds every "
                "base URL (xml/zip/banners) from mirrorpath alone; without it all requests fail."
            )
        typemask_text = entry.get("typemask")
        if typemask_text is None:
            raise ContractViolation(
                "mirrors.xml record has no <typemask>. CheckMirrorCapable (DBOnlineMirrors.cs:106-113) "
                "drops mirrors whose typemask is null, leaving zero usable mirrors."
            )
        try:
            mask = int(typemask_text)
        except ValueError as exc:
            raise ContractViolation(f"typemask {typemask_text!r} is not an int (DBOnlineMirrors.cs:110)") from exc
        for bit, label in ((1, "XML"), (2, "Banners"), (4, "Zip")):
            if not mask & bit:
                raise ContractViolation(f"typemask {mask} lacks {label}; the plugin will find no mirror for it")
        mirrors.append(entry)

    if not mirrors:
        raise ContractViolation(
            "mirrors.xml produced zero mirrors. DBOnlineMirrors.cs:152 logs 'No mirrors received, "
            "nothing will be downloaded!' and disables all online features."
        )
    return mirrors


# ------------------------------------------------------------------- languages.xml
def parse_languages(payload: bytes) -> list[dict[str, object]]:
    """GetLanguages.cs:52-70 — id must parse and abbreviation must resolve as a CultureInfo."""
    root = load_root(payload, source="languages.xml")
    rows: list[dict[str, object]] = []
    for record in root.child_nodes:
        language_id = 0
        name = ""
        abbreviation = ""
        for node in record.child_nodes:
            if node.name == "id":
                text = (node.element.text or "").strip()
                try:
                    language_id = int(text)
                except ValueError:
                    language_id = 0
            elif node.name == "name":
                name = node.element.text or ""
            elif node.name == "abbreviation":
                abbreviation = (node.element.text or "").strip()

        if language_id == 0:
            continue  # :68 `lang.Id != default(int)`
        if not abbreviation:
            continue  # CultureInfo("") throws -> EnglishName stays empty -> row dropped
        rows.append({"id": language_id, "name": name, "abbreviation": abbreviation})

    if not rows:
        raise ContractViolation(
            "languages.xml yields zero usable languages; the plugin's language picker would be empty."
        )
    return rows


# ----------------------------------------------------------------- series {lang}.xml
@dataclass(slots=True)
class ParsedSeries:
    fields: dict[str, str] = field(default_factory=dict)
    episodes: list[dict[str, str]] = field(default_factory=list)
    has_absolute_ordering: bool = False
    has_dvd_ordering: bool = False


def parse_series_document(payload: bytes) -> ParsedSeries:
    """UpdateSeries.cs:116-173 + GetEpisodes.cs:54-65."""
    root = load_root(payload, source="series xml")

    data_nodes = root.select_nodes("/Data")
    if not data_nodes:
        raise ContractViolation('no /Data node (UpdateSeries.cs:116 SelectNodes("/Data") finds nothing)')

    result = ParsedSeries()
    for data in data_nodes:
        children = data.child_nodes
        if not children:
            continue

        first = children[0]
        if first.name.lower() != "series":
            raise ContractViolation(
                f"first child of <Data> is <{first.name}>, not <Series>. UpdateSeries.cs:124 only maps "
                "the first record into DBOnlineSeries, so every other field would be lost."
            )

        for property_node in first.child_nodes:
            result.fields[property_node.name] = property_node.element.text or ""

        if "Language" not in result.fields:
            raise ContractViolation(
                "<Series> has no <Language>. UpdateSeries.cs:128-131 writes the `language` column from it, "
                "and the plugin's cache path is Cache/{seriesId}/{lang}."
            )

        for record in children[1:]:
            if record.name.lower() != "episode":
                continue
            episode: dict[str, str] = {}
            for property_node in record.child_nodes:
                episode[property_node.name] = property_node.element.text or ""

            # GetEpisodes.cs maps these seven; missing ones silently become empty columns, but a
            # non-numeric Season/Episode index breaks downstream season grouping.
            for key in ("id", "SeasonNumber", "EpisodeNumber"):
                text = episode.get(key)
                if text is None:
                    raise ContractViolation(f"episode record is missing <{key}> (DBOnlineEpisode.cs:108-114)")
                if not text.strip().lstrip("-").isdigit():
                    raise ContractViolation(f"episode <{key}>={text!r} is not numeric")

            if episode.get("DVD_episodenumber") or episode.get("DVD_season"):
                result.has_dvd_ordering = True
            if (episode.get("absolute_number") or "").strip():
                result.has_absolute_ordering = True

            result.episodes.append(episode)

    return result


# ---------------------------------------------------------------------- banners.xml
# The ArtworkStyles enum members, verbatim (GetBanner.cs:36-44). 'seasonwide' belongs in this set even
# though the plugin deletes that value on arrival: this set models Enum.Parse(typeof(ArtworkStyles),
# BannerType2) at :147-155/:217-225, and a name outside the enum degrades to `unknown` rather than
# failing. Removing 'seasonwide' from here would misrepresent the enum; rejecting it where it is actually
# discarded is SEASON_BUCKET_REJECTED_STYLES below.
ARTWORK_STYLES = {"graphical", "text", "blank", "season", "seasonwide"}

# Bucket rule, not an enum rule: a value can parse into the enum and still be thrown away. The season
# bucket is where 'seasonwide' goes to die — GetBanner.cs:337-338 (comment "we dont support season
# widebanners") runs RemoveAll(p => p.Style == ArtworkStyles.seasonwide) before the per-season cap at
# :340-354, both inside doWork() (:246-371), so the row is deleted before DownloadBanners can fetch it.
SEASON_BUCKET_REJECTED_STYLES = {"seasonwide"}


def parse_banners(payload: bytes) -> dict[str, list[dict[str, str]]]:
    """GetBanner.cs:139-240 and :523-552."""
    root = load_root(payload, source="banners.xml")
    buckets: dict[str, list[dict[str, str]]] = {"series": [], "poster": [], "season": [], "fanart": []}

    # GetBanner.cs reads the same three children in each of the three blocks; the line numbers
    # below are where the unguarded SelectSingleNode(...).InnerText happens.
    _BANNER_LINES = {"series": (143, 144, 145), "poster": (182, 183, 184), "season": (211, 212, 213)}

    for banner_type in ("series", "poster", "season"):
        line_language, line_banner_path, line_thumbnail_path = _BANNER_LINES[banner_type]
        for banner in root.banners_with_type(banner_type):
            record: dict[str, str] = {}
            # Unguarded accesses, in the order the plugin performs them.
            record["Language"] = banner.inner_text("Language", line=line_language)
            record["BannerPath"] = banner.inner_text("BannerPath", line=line_banner_path)
            record["ThumbnailPath"] = banner.inner_text("ThumbnailPath", line=line_thumbnail_path)
            if banner_type == "season":
                record["Season"] = banner.inner_text("Season", line=214)

            style = banner.inner_text("BannerType2", line=150, guarded=True)
            if style and style.lower() not in ARTWORK_STYLES:
                # GetBanner.cs:148-156 catches the Enum.Parse failure -> ArtworkStyles.unknown.
                record["Style"] = "unknown"
            else:
                record["Style"] = style or "unknown"

            if banner_type == "season" and record["Style"].lower() in SEASON_BUCKET_REJECTED_STYLES:
                raise ContractViolation(
                    f"BannerType2={record['Style']!r} on a BannerType='season' row: it parses into the enum, "
                    f"but GetBanner.cs:337-338 RemoveAll(p => p.Style == ArtworkStyles.seasonwide) deletes it "
                    f"before the per-season cap at :340-354. Emitting one costs a download for artwork "
                    f"that is discarded."
                )

            # :158 / :164 — IsNullOrEmpty guards the *text*, not the node lookup.
            record["Rating"] = banner.inner_text("Rating", line=158)
            record["RatingCount"] = banner.inner_text("RatingCount", line=164)

            if record["RatingCount"]:
                try:
                    int(record["RatingCount"])
                except ValueError as exc:
                    raise ContractViolation(
                        f"RatingCount {record['RatingCount']!r} is not an int (GetBanner.cs:165)"
                    ) from exc

            if record["Rating"]:
                float(record["Rating"].replace(",", "."))  # InvariantCulture double.Parse

            buckets[banner_type].append(record)

    for banner in root.banners_with_type("fanart"):
        record = {}
        for property_node in banner.child_nodes:  # :527-540 generic loop, tolerated
            record[property_node.name] = property_node.element.text or ""
        buckets["fanart"].append(record)

    return buckets


# ----------------------------------------------------------------------- actors.xml
def parse_actors(payload: bytes) -> list[dict[str, str]]:
    """GetActors.cs:30-40 writing into DBActor columns (DBActor.cs:21-29)."""
    root = load_root(payload, source="actors.xml")
    actors: list[dict[str, str]] = []
    for actor in root.select_nodes("/Actors/Actor"):
        record: dict[str, str] = {}
        for property_node in actor.child_nodes:
            record[property_node.name] = property_node.element.text or ""

        if "id" not in record:
            raise ContractViolation("actor has no <id>; DBActor.cIndex is an int primary key")
        try:
            int(record["id"])
        except ValueError as exc:
            raise ContractViolation(f"actor id {record['id']!r} is not numeric") from exc

        sort_order = record.get("SortOrder", "")
        if sort_order:
            try:
                int(sort_order)
            except ValueError as exc:
                raise ContractViolation(f"SortOrder {sort_order!r} is not numeric (DBActor.cs:25)") from exc

        actors.append(record)
    return actors


# --------------------------------------------------------------------- updates feed
def parse_updates(payload: bytes, *, expect_episodes_and_banners: bool = True) -> dict[str, object]:
    """GetUpdates.cs:141-197 (zip path). `Dictionary.Add` semantics are the important part."""
    root = load_root(payload, source="updates xml")

    stamp_text = root.element.get("time")
    if stamp_text is None:
        raise ContractViolation(
            '<Data> has no time attribute. GetUpdates.cs:138 does updates.Attributes["time"].Value '
            "and throws on a null attribute."
        )
    try:
        stamp = int(stamp_text)
    except ValueError as exc:
        raise ContractViolation(f"Data/@time={stamp_text!r} is not epoch seconds") from exc

    series: dict[str, str] = {}
    episodes: dict[str, str] = {}
    banners: dict[str, dict[str, str]] = {"season": {}, "series": {}, "poster": {}, "fanart": {}}

    for record in root.select_nodes("/Data/Series"):
        series_id = record.inner_text("id", line=145)
        when = record.inner_text("time", line=144)
        if series_id in series:
            raise ContractViolation(
                f"duplicate <Series><id>{series_id}</id>. GetUpdates.cs:145 uses Dictionary.Add, which "
                "throws on a duplicate key and aborts the entire update pass."
            )
        _epoch(when, "Series time")
        series[series_id] = when

    for record in root.select_nodes("/Data/Episode"):
        episode_id = record.inner_text("id", line=153)
        when = record.inner_text("time", line=152)
        if episode_id in episodes:
            raise ContractViolation(f"duplicate <Episode><id>{episode_id}</id> (Dictionary.Add at GetUpdates.cs:153)")
        _epoch(when, "Episode time")
        episodes[episode_id] = when

    for banner_type in banners:
        for banner in root.banners_with_type(banner_type):
            series_id = banner.inner_text("Series", line=164)
            when = banner.inner_text("time", line=163)
            _epoch(when, "Banner time")
            # Banners/fanart use TryGetValue (:165-167), duplicates are tolerated there.
            banners[banner_type].setdefault(series_id, when)

    if expect_episodes_and_banners and not episodes:
        # Legal on the .xml fallback path (GetUpdates.cs:100 comment) but a red flag for zip delivery.
        pass

    return {"stamp": stamp, "series": series, "episodes": episodes, "banners": banners}


def _epoch(text: str, label: str) -> None:
    text = (text or "").strip()
    if not text.lstrip("-").isdigit():
        raise ContractViolation(
            f"{label}={text!r} is not epoch seconds (long.TryParse tolerates it, "
            "but the plugin then treats 0 as 'never updated')"
        )


# ------------------------------------------------------------------- zip structure
def assert_zip_contract(
    entries: dict[str, bytes],
    *,
    language_entry: str,
    required_entries: tuple[str, ...] = ("banners.xml", "actors.xml"),
) -> None:
    """OnlineAPI.cs:456-471 — entries are cached by name and looked up by exact key.

    `required_entries` defaults to the series-bundle companions. The updates feed is a different
    archive shape (a single `updates_{type}.xml`), so callers pass an empty tuple there rather than
    pretending it carries artwork.
    """
    names = list(entries)
    if language_entry not in names:
        raise ContractViolation(
            f"zip has no entry named {language_entry!r}. OnlineAPI.cs:468-471 looks that key up "
            "directly; a miss logs 'Decompression returned null or not the requested entry' and the "
            "caller returns null."
        )
    for required in required_entries:
        if required not in names:
            raise ContractViolation(f"zip is missing {required!r}; GetBanner/GetActors read it from the same archive")
    for name in names:
        if "/" in name or "\\" in name:
            raise ContractViolation(
                f"zip entry {name!r} is nested; the plugin caches entries flat under Cache/{{seriesId}}/{{lang}}/"
            )
        content = entries[name]
        if not XML_DECLARATION_RE.match(content):
            raise ContractViolation(
                f"zip entry {name!r} lacks an XML declaration. OnlineAPI.cs:470 takes "
                "lZip[lang].FirstChild.NextSibling with no null-coalescing, so the root would be null."
            )
        # Each entry must parse on its own; doc.Load(stream) at :569 throws otherwise.
        ET.fromstring(content)
