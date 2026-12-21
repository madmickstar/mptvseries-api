"""XML writing primitives hardened for MP-TVSeries' parser quirks.

Two non-obvious rules encoded here (docs/route-map.md Trap C / §4-1):

1. The XML declaration is load-bearing. The plugin does
   `doc.FirstChild.NextSibling` to obtain the root (OnlineAPI.cs:503-504, and :470 for zip
   entries with no null-coalescing). Without a declaration FirstChild *is* the root and
   NextSibling is null, so every response would parse as "no data".

2. An empty element is safe; a *missing* element throws. The plugin calls
   `SelectSingleNode("Rating").InnerText` unguarded in several places (GetBanner.cs:158,164,...),
   so serializers must emit the node even when we have no value for it.

We build with ElementTree but hand-emit the declaration, and scrub characters that .NET's
XmlDocument rejects outright.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable

DECLARATION = b'<?xml version="1.0" encoding="utf-8"?>\n'

# Control chars are illegal in XML 1.0 and .NET throws on them. The plugin itself replaces
# NUL with a space when reading non-zip bodies (OnlineAPI.cs:485), so we normalise instead of
# hoping upstream never emits one.
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _clean(text: object) -> str:
    value = "" if text is None else str(text)
    value = _ILLEGAL.sub(" ", value)
    return value


def element(
    parent: ET.Element | None,
    tag: str,
    text: object = None,
    attrib: dict[str, object] | None = None,
) -> ET.Element:
    """Create <tag>text</tag>, always attaching even when text is empty."""
    node = ET.Element(tag) if parent is None else ET.SubElement(parent, tag)
    if attrib:
        for key, value in attrib.items():
            node.set(key, "" if value is None else str(value))
    if text is not None:
        cleaned = _clean(text)
        if cleaned != "":
            node.text = cleaned
    return node


def child(
    parent: ET.Element,
    tag: str,
    text: object = None,
    attrib: dict[str, object] | None = None,
) -> ET.Element:
    """Attach `<tag>text</tag>` to `parent`.

    `attrib` is forwarded to `element`: some legacy attributes are load-bearing for the plugin's
    XPath filters — notably `BannerType`, which GetBanner.cs:139,178,207 matches literally through
    `SelectNodes("/Banners/Banner[BannerType='series']")`. Dropping it makes every banner invisible
    rather than producing an error.
    """
    return element(parent, tag, text, attrib)


def children(parent: ET.Element, tag: str, values: Iterable[object]) -> None:
    for value in values:
        child(parent, tag, value)


def to_bytes(root: ET.Element) -> bytes:
    """Declaration + document, UTF-8.

    ElementTree already escapes text and attributes correctly, so the body is used as-is;
    mutating it afterwards would corrupt legitimate entities.
    """
    return DECLARATION + ET.tostring(root, encoding="utf-8")


def error_document(message: str, root_tag: str = "Data") -> bytes:
    """Legacy-shaped error payload.

    GetUserRatings.cs:113-117 treats `/Data/Error` as a clean, expected outcome (log + return),
    so this is the graceful way to tell the plugin "nothing here" without triggering its
    retry/fallback paths.
    """
    root = element(None, root_tag)
    child(root, "Error", message)
    return to_bytes(root)


def status_document(message: str = "OK", root_tag: str = "Data") -> bytes:
    root = element(None, root_tag)
    child(root, "Status", message)
    return to_bytes(root)
