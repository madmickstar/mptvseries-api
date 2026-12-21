"""ZIP building that SharpZipLib's ZipInputStream can actually read.

MP-TVSeries decompresses with ICSharpCode `ZipInputStream` (OnlineAPI.cs:560-595):
  * it walks entries with `GetNextEntry()` and copies each into a MemoryStream,
  * sets `ZipConstants.DefaultCodePage = 850`, so entry names must stay ASCII to avoid
    codepage surprises,
  * and looks the requested payload up by name: `{lang}.xml` for series bundles
    (OnlineAPI.cs:457,468-471) or `updates_{type}.xml` for the updates feed.

Practical consequences enforced here:
  * entries are plain files at the archive root — no directory entries, no path prefixes;
  * deflate is fine (ZipInputStream handles deflated and stored entries), but we never use
    data descriptors / zip64 streaming tricks that a strict stream reader can trip over;
  * entry names keep their exact `.xml` suffix because the caller strips only `.zip` (:578).
"""

from __future__ import annotations

import io
import zipfile

# Deterministic timestamp: makes responses byte-stable, which keeps HTTP caches and the
# plugin's file-based cache honest instead of churning on every rebuild.
_FIXED_DATE_TIME = (1980, 1, 1, 0, 0, 0)


def build_zip(entries: dict[str, bytes], *, level: int = 9) -> bytes:
    """Build an in-memory ZIP from {entry_name: content}."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=level) as archive:
        for name, content in entries.items():
            if not name or "/" in name or "\\" in name:
                # The plugin caches entries under Cache/{seriesId}/{lang}/{entry}; a nested
                # name would produce a path it never expects.
                raise ValueError(f"zip entry name must be a bare filename: {name!r}")
            info = zipfile.ZipInfo(filename=name, date_time=_FIXED_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16  # regular file, rw-------
            info.create_system = 0  # DOS/FAT: the most widely compatible header
            archive.writestr(info, content)
    return buffer.getvalue()


def zip_entry_names(payload: bytes) -> list[str]:
    """Diagnostics helper — used by tests and the debug endpoint."""
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return archive.namelist()
