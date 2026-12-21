"""Verify every row of docs/reference/upstream-csharp.md against the pinned upstream clone.

Checks three things per provenance row:
  * the claimed blob sha1 matches the blob at the pinned commit;
  * the claimed line count matches upstream exactly;
  * for rows marked "vendored, now removed", that our copy of the file was BYTE-IDENTICAL to the
    upstream blob (CRLF preserved).

Byte-identity has two evidence tiers, tried in order:
  1. THIS repository's git history -- compare our last vendored copy against upstream, byte for byte.
     Available while the commits that held the files still exist.
  2. docs/reference/vendored-blob-attestation.json -- blob SHA-1s captured by tools/attest_vendored_blobs.py
     before the §3b history rewrite. Blob hashes are content-addressed, so they survive rewriting;
     commit SHAs do not. Hash equality over the full git blob hash is an equivalent proof of byte
     identity.

Why tier 2 is needed: `git filter-repo --invert-paths` erases the very commits tier 1 reads, and the
script would otherwise report 10/23 after a rewrite -- not a defect in the provenance table but a loss
of evidence. Left unhandled, that phantom "regression" invites someone to "fix" a correct table.
See traps 14/15/16 in CHANGELOG's trap list.

Requires /tmp/mptv (pinned clone). Recreate it with the two-command recipe at the bottom of
docs/reference/upstream-csharp.md.

Expected output today: PROVENANCE ROWS VERIFIED: 23/23, exit 0 -- and still 23/23 after the §3b rewrite,
provided tools/attest_vendored_blobs.py was run first.
"""

import json
import pathlib
import subprocess
import sys

# Sibling import works because running `python3 tools/verify_provenance.py` puts tools/ at sys.path[0].
from provenance_table import provenance_rows, read_row

PIN = "3964667b2072b037de7fc40bdb6034d500263f25"
DOC = pathlib.Path("docs/reference/upstream-csharp.md")
ATTESTATION = pathlib.Path("docs/reference/vendored-blob-attestation.json")


def git(*args, binary=False):
    return subprocess.run(["git", *args], capture_output=True, text=not binary).stdout


def last_with_blob(rel_path):
    """Newest commit in this repo whose tree still contains rel_path.

    Filtering `git log -- <dir>` is NOT enough: the commit that deleted the files also "touches"
    the path, and its tree no longer holds them. Each candidate must be probed with cat-file.
    """
    top = rel_path.split("/")[0]
    for sha in git("log", "--all", "--format=%H", "--", top).split():
        probe = subprocess.run(["git", "cat-file", "-e", f"{sha}:{rel_path}"], capture_output=True)
        if probe.returncode == 0:
            return sha
    return ""


def load_attestation():
    """Blob hashes recorded before the history rewrite, keyed by filename. {} if absent."""
    if not ATTESTATION.exists():
        return {}
    try:
        payload = json.loads(ATTESTATION.read_text())
    except json.JSONDecodeError:
        print(f"UNREADABLE {ATTESTATION}")
        return {}
    if payload.get("pinned_upstream_commit") != PIN:
        print(f"{ATTESTATION} is pinned to a different commit -- ignoring it")
        return {}
    return {row["file"]: row for row in payload.get("rows", [])}


def main():
    # Order matters. Checking the clone first meant a tree that has no provenance document died with a raw
    # FileNotFoundError from provenance_rows() before any check could report anything -- which is what the
    # 0.1.1 sdist did once tools/ started shipping without docs/reference/. Report the missing input;
    # do not let it surface as an unhandled exception.
    if not DOC.exists():
        print(
            f"MISSING {DOC} -- the provenance table this tool reads is not in this tree.\n"
            "  Exit 2 = not checked, NOT 'checked and clean'."
        )
        return 2
    if not pathlib.Path("/tmp/mptv").exists():
        print(
            "MISSING /tmp/mptv -- recreate per docs/reference/upstream-csharp.md\n"
            "  Exit 2 = not checked, NOT 'checked and clean'."
        )
        return 2

    attestation = load_attestation()

    rows = [read_row(c) for c in provenance_rows(DOC)]
    tree = git(
        "-C",
        "/tmp/mptv",
        "ls-tree",
        "-r",
        PIN,
        "--format=%(objectname) %(path)",
        "MP-TVSeries",
    )
    cs = {}
    for item in tree.splitlines():
        blob, _, path = item.partition(" ")
        if path.endswith(".cs"):
            cs[path] = blob

    sample = last_with_blob("docs/reference/mp-tvseries/OnlineAPI.cs")
    print(
        f"upstream .cs blobs at pin: {len(cs)}   newest commit still holding vendored copies: "
        f"{sample[:9] if sample else 'NONE'}"
    )

    ok = 0
    for name, status, path, lines, blob in rows:
        upstream_blob = cs.get(f"MP-TVSeries/{path}")
        if upstream_blob is None:
            print(f"{name:22} BAD  no such path at the pinned commit")
            continue

        hash_ok = upstream_blob == blob or upstream_blob.startswith(blob)
        shown = git("-C", "/tmp/mptv", "show", f"{PIN}:MP-TVSeries/{path}", binary=True)
        nlines = len(shown.decode("utf-8", "replace").splitlines())
        lines_ok = nlines == lines

        evidence = "-"
        byte_ok = None
        if status == "vendored, now removed":
            commit = last_with_blob(f"docs/reference/mp-tvseries/{name}")
            if commit:
                # Tier 1: our copy is still in history -- compare bytes directly.
                ours = git("show", f"{commit}:docs/reference/mp-tvseries/{name}", binary=True)
                byte_ok = ours == shown
                evidence = "history"
            elif name in attestation and attestation[name]["upstream_blob_sha1"] == upstream_blob:
                # Tier 2: history was rewritten away. The attestation recorded our blob hash while the
                # commits still existed; equality with the upstream blob hash proves byte identity.
                byte_ok = attestation[name]["our_blob_sha1"] == upstream_blob
                evidence = "attestation"
            else:
                local = pathlib.Path("docs/reference/mp-tvseries") / name
                ours = local.read_bytes() if local.exists() else b""
                byte_ok = ours == shown
                evidence = "working tree (no history, no attestation)"

        good = hash_ok and lines_ok and byte_ok is not False
        ok += good
        print(
            f"{name:22} {'OK ' if good else 'BAD'} hash={hash_ok} "
            f"lines(doc={lines},upstream={nlines})={lines_ok} byte_identical={byte_ok} via={evidence}"
        )

    print(f"\nPROVENANCE ROWS VERIFIED: {ok}/{len(rows)}")
    return 0 if ok == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
