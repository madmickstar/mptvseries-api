r"""Shared, strict parser for the provenance table in docs/reference/upstream-csharp.md.

WHY THIS IS SHARED AND WHY IT IS STRICT
Three tools (fetch_upstream.py, verify_provenance.py, attest_vendored_blobs.py) all read the same table.
An early version of each picked rows out with `line.startswith("| \`")`, which is not a table: it matches
ANY markdown table row that happens to begin with a backticked word. A prose table documenting the §3b
rewrite (`` | \`.git\` size | 1.8 MB | 368 KB | ``) was parsed as provenance data and both tools died on
`IndexError: cells[4]`.

So row selection here is structural, not cosmetic: a provenance row must have the right number of columns,
an integer line count, and a hex blob hash in the blob column. A malformed or missing row then fails loudly
where it should, instead of a documentation table being mistaken for evidence.

If you add columns to the table, update EXPECT_COLUMNS here and let the tools tell you about it.
"""

from __future__ import annotations

import pathlib

DOC = pathlib.Path("docs/reference/upstream-csharp.md")
EXPECT_COLUMNS = 7


def is_hex_hash(value: str) -> bool:
    return len(value) >= 7 and all(c in "0123456789abcdef" for c in value.lower())


def provenance_rows(doc: pathlib.Path = DOC) -> list[list[str]]:
    """Return the provenance table rows as lists of stripped cells.

    Rows are recognised by shape, not by punctuation: correct column count, an integer line-count cell, and
    a hex blob-hash cell. Header and separator lines are excluded by construction.
    """
    rows: list[list[str]] = []
    for line in doc.read_text().splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip().strip("`") for c in line.strip("|").split("|")]
        if len(cells) != EXPECT_COLUMNS:
            continue
        if not cells[3].isdigit():
            continue
        if not is_hex_hash(cells[4]):
            continue
        rows.append(cells)
    return rows


def read_row(cells: list[str]) -> tuple[str, str, str, int, str]:
    """(name, status, path_at_pinned_commit, line_count, blob_sha1) from a parsed row."""
    return cells[0], cells[1], cells[2], int(cells[3]), cells[4]
