"""Rebuild /tmp/upstream (the 23 upstream .cs blobs every citation depends on) from a pinned clone.

Ground truth for this whole project lives in /tmp, which is wiped by a reboot. Rather than trusting
memory or retyping commands, run this: it reads the file list and expected blob sha1s straight out of
docs/reference/upstream-csharp.md, extracts exactly those blobs from /tmp/mptv, and verifies each one
against the table before declaring success.

Usage:
    git clone --branch master https://github.com/damienhaynes/mptvseries /tmp/mptv   # if missing
    python3 tools/fetch_upstream.py [target_dir]

Exit 0 = all 23 blobs present and hash-verified. Exit 1 = a blob did not match the provenance table.
"""

import hashlib
import pathlib
import subprocess
import sys

# Sibling import works because running `python3 tools/fetch_upstream.py` puts tools/ at sys.path[0].
from provenance_table import provenance_rows, read_row

PIN = "3964667b2072b037de7fc40bdb6034d500263f25"
DOC = pathlib.Path("docs/reference/upstream-csharp.md")
CLONE = pathlib.Path("/tmp/mptv")


def main() -> int:
    target = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/upstream")

    if not DOC.exists():
        # The file list and the expected blob hashes both come out of this document. Without it there is
        # nothing to fetch and nothing to verify against -- say so instead of raising from provenance_rows().
        print(
            f"MISSING {DOC} -- the provenance table that names the blobs is not in this tree.\n"
            "  Exit 2 = not checked, NOT 'checked and clean'."
        )
        return 2
    if not CLONE.exists():
        print(
            f"MISSING {CLONE} -- run:\n"
            "  git clone --branch master https://github.com/damienhaynes/mptvseries /tmp/mptv\n"
            "  Exit 2 = not checked, NOT 'checked and clean'."
        )
        return 2

    rows = [read_row(c) for c in provenance_rows(DOC)]
    target.mkdir(parents=True, exist_ok=True)

    ok = 0
    for name, _status, path, _lines, blob in rows:
        shown = subprocess.run(
            ["git", "-C", str(CLONE), "show", f"{PIN}:MP-TVSeries/{path}"],
            capture_output=True,
        )
        if shown.returncode != 0:
            print(f"{name:22} FAILED to read {path} at the pinned commit")
            continue
        data = shown.stdout
        # git blob hash = SHA1 of "blob <byte length>\0" followed by the raw bytes. Computed here so
        # the comparison is byte-exact and needs no second subprocess / text decoding round-trip.
        actual = hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()
        if not (actual == blob or actual.startswith(blob)):
            print(f"{name:22} HASH MISMATCH expected {blob[:12]} got {actual[:12]}")
            continue
        out = target / name
        out.write_bytes(data)  # verbatim bytes: CRLF and missing trailing newline preserved
        ok += 1

    print(f"\nwrote {ok}/{len(rows)} blobs to {target} (all hash-verified against the provenance table)")
    return 0 if ok == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
