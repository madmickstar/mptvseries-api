"""Capture a durable attestation that the formerly-vendored C# files were byte-identical to upstream.

WHY THIS EXISTS
`verify_provenance.py` proves the 13 "vendored, now removed" rows are byte-identical by reading those
files out of THIS repository's git history. A `git filter-repo --invert-paths` rewrite (CHANGELOG [0.1.4])
erases exactly those commits, so after a rewrite there is nothing left to compare against and the tool
degrades to 10/23 -- it has not found a defect, it has lost its evidence.

Git blob hashes are content-addressed, so they survive a rewrite untouched, while commit SHAs do not.
That makes hash equality a portable proof: run this script BEFORE any rewrite, and the byte-identity
claim becomes verifiable afterwards without the erased commits.

WHAT IT RECORDS
For each formerly-vendored file: the blob SHA-1 of our last copy in history, the blob SHA-1 of the same
file at the pinned upstream commit, and whether they match. It only writes the attestation when all 13
match -- a mismatch means the claim was already false, and that must not be papered over.

IT IS IDEMPOTENT, AND THAT MATTERS AFTER THE REWRITE
Our copies are no longer in this repository's history, so their hashes can only come from an existing
attestation. When one exists, re-running this tool re-verifies each recorded hash against the pinned
upstream blob and rewrites the file. When neither history nor an attestation carries a file, there is no
evidence left to verify and it exits 1 rather than inventing any.

WHAT THE POST-REWRITE CHECK CAN AND CANNOT PROVE -- read this before trusting an exit 0
  * Before the rewrite (evidence = history): our bytes are hashed from the commit that held them. That is
    a real, reproducible byte-identity proof.
  * After the rewrite (evidence = prior attestation): "our" hash is read back out of the JSON, so it cannot
    be re-derived from source bytes any more. What gets checked afresh is whether the recorded hashes still
    match the upstream blob at the pin -- which catches upstream drift and a one-sided edit of the record,
    but not a record edited on both sides.
  In other words, byte-identity after the rewrite is a *recorded* claim that stays consistent with
    upstream, not a claim re-proved from bytes. The proof from bytes exists only in the pre-rewrite bundle
    (CHANGELOG [0.1.4]) and in the attestation's provenance. Do not present exit 0 as fresh byte evidence.

Usage:
    python3 tools/attest_vendored_blobs.py            # writes docs/reference/vendored-blob-attestation.json
Exit 0 = every formerly-vendored blob hash matches upstream at the pin (attestation written).
Exit 1 = a hash mismatched, or no evidence exists for some file (attestation NOT written).
"""

import hashlib
import json
import pathlib
import subprocess
import sys
from datetime import datetime, timezone

# Sibling import works because running `python3 tools/attest_vendored_blobs.py` puts tools/ at sys.path[0].
from provenance_table import provenance_rows, read_row

PIN = "3964667b2072b037de7fc40bdb6034d500263f25"
DOC = pathlib.Path("docs/reference/upstream-csharp.md")
ATTESTATION = pathlib.Path("docs/reference/vendored-blob-attestation.json")
VENDORED_PATH = "docs/reference/mp-tvseries"


def git(*args, binary=False):
    return subprocess.run(["git", *args], capture_output=True, text=not binary).stdout


def blob_sha_of(path_at_commit: str) -> str:
    """Blob SHA-1 of path_at_commit (e.g. 'abc123:docs/reference/x.cs'). Empty if absent."""
    return git("rev-parse", path_at_commit).strip()


def last_commit_holding(rel_path: str) -> str:
    """Newest commit in this repo whose tree still contains rel_path.

    Same subtlety as verify_provenance.py: `git log -- <dir>` also lists the commit that DELETED the
    files, and its tree no longer holds them, so each candidate has to be probed with cat-file.
    """
    for sha in git("log", "--all", "--format=%H", "--", rel_path.split("/")[0]).split():
        if subprocess.run(["git", "cat-file", "-e", f"{sha}:{rel_path}"], capture_output=True).returncode == 0:
            return sha
    return ""


def blob_sha(data: bytes) -> str:
    """Git's own blob hash: SHA-1 over 'blob <len>\\0' + raw bytes. Byte-exact, no text round-trip."""
    return hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()


def payload_without_timestamp(payload: dict) -> dict:
    """Copy of `payload` with volatile bookkeeping removed, for substantive-change comparison."""
    volatile = {"last_reverified_at_utc", "last_reverified_against_head", "last_reverified_from_evidence"}
    return {k: v for k, v in payload.items() if k not in volatile}


def load_prior_attestation() -> tuple[dict, dict]:
    """Return (payload_metadata, rows_by_filename) from an existing attestation.

    Both parts matter and they are not interchangeable: the rows give the hashes to re-verify, while the
    payload carries creation provenance that a re-run must NOT overwrite. {} / {} if absent, unreadable,
    or pinned to a different commit.
    """
    if not ATTESTATION.exists():
        return {}, {}
    try:
        payload = json.loads(ATTESTATION.read_text())
    except json.JSONDecodeError:
        print(f"UNREADABLE {ATTESTATION} -- ignoring it")
        return {}, {}
    if payload.get("pinned_upstream_commit") != PIN:
        print(f"{ATTESTATION} is pinned to a different commit -- ignoring it")
        return {}, {}
    return payload, {row["file"]: row for row in payload.get("rows", [])}


def main() -> int:
    if not DOC.exists():
        print(f"MISSING {DOC}")
        return 2
    if not pathlib.Path("/tmp/mptv").exists():
        print("MISSING /tmp/mptv -- recreate per docs/reference/upstream-csharp.md")
        return 2

    rows = [read_row(c) for c in provenance_rows(DOC)]
    upstream_blobs = {}
    for name, status, path, _lines, _blob in rows:
        if status != "vendored, now removed":
            continue
        shown = subprocess.run(
            ["git", "-C", "/tmp/mptv", "show", f"{PIN}:MP-TVSeries/{path}"],
            capture_output=True,
        )
        if shown.returncode != 0:
            print(f"{name:22} FAILED to read {path} at the pinned commit")
            return 1
        data = shown.stdout
        upstream_blobs[name] = (blob_sha(data), path, len(data), len(data.decode("utf-8", "replace").splitlines()))

    prior_meta, prior = load_prior_attestation()

    records = []
    failures = 0
    for name, (up_sha, up_path, nbytes, nlines) in sorted(upstream_blobs.items()):
        commit = last_commit_holding(f"{VENDORED_PATH}/{name}")
        if commit:
            # Evidence tier 1: our copy is still in history -- hash it directly.
            ours_sha = blob_sha_of(f"{commit}:{VENDORED_PATH}/{name}")
            source = "history"
        elif name in prior:
            # Evidence tier 2: history was rewritten away, so trust the hash recorded while it existed and
            # re-check it against the pinned upstream blob. This is why the attestation must be created
            # BEFORE filtering, and why re-running this tool after a rewrite is a real check, not a no-op.
            ours_sha = prior[name]["our_blob_sha1"]
            commit = prior[name].get("attested_from_commit", "")
            source = "prior attestation"
        else:
            print(f"{name:22} NO EVIDENCE -- not in history and not in the existing attestation")
            failures += 1
            continue
        match = ours_sha == up_sha and ours_sha != ""
        if not match:
            # Full hashes here on purpose. Truncating to 12 hides a difference in the last digits and makes
            # the failure read like a formatting glitch: "MISMATCH aaaa == aaaa".
            print(f"{name:22} HASH MISMATCH ours={ours_sha} upstream={up_sha}")
            failures += 1
        records.append(
            {
                "file": name,
                "path_at_pinned_commit": up_path,
                "our_blob_sha1": ours_sha,
                "upstream_blob_sha1": up_sha,
                "bytes": nbytes,
                "lines": nlines,
                "match": match,
                "attested_from_commit": commit,
                "evidence": source,
            }
        )
        verdict = "MATCH" if match else "MISMATCH"
        shown = f"{ours_sha[:12]} == {up_sha[:12]}" if match else f"{ours_sha} != {up_sha}"
        print(f"{name:22} {verdict} {shown}  ({nbytes} bytes, via {source})")

    if failures or len(records) != 13:
        print(f"\nNOT WRITTEN: {failures} problem(s), {len(records)} rows read (expected 13).")
        print("The byte-identity claim is not currently true, so no attestation was created.")
        return 1

    # Creation metadata must survive re-runs. Stampeding it with the current HEAD would imply the hashes
    # were derived from a commit that never held the files -- after the rewrite, HEAD holds none of them.
    created_head = prior_meta.get("created_against_head") or prior_meta.get("attested_against_head") or ""
    created_from = prior_meta.get("created_from_evidence") or ""
    first_run = not created_head
    if first_run:
        created_head = git("rev-parse", "HEAD").strip()
        created_from = "git history"

    tiers = sorted({r["evidence"] for r in records})
    payload = {
        "_comment": (
            "Evidence for the 'byte-identical' claim in upstream-csharp.md. Produced by "
            "tools/attest_vendored_blobs.py from this repository's git history BEFORE the §3b history "
            "rewrite, because the rewrite erases the commits verify_provenance.py would otherwise read. "
            "Blob SHA-1s are content-addressed and therefore survive rewriting; commit SHAs do not. "
            "created_against_head names a pre-rewrite commit that no longer exists in this repository -- "
            "that is expected, not corruption. After the rewrite each row's hashes can only be re-checked "
            "against upstream at the pin; our side is recorded, not re-derived. See CHANGELOG [0.1.4]."
        ),
        "pinned_upstream_commit": PIN,
        "created_against_head": created_head,
        "created_from_evidence": created_from,
        "last_reverified_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "last_reverified_against_head": git("rev-parse", "HEAD").strip(),
        "last_reverified_from_evidence": ", ".join(tiers),
        "vendored_files": len(records),
        "all_hashes_match": True,
        "rows": records,
    }
    # Do not rewrite a tracked file just to stamp a new timestamp. §0 tells people to run this tool and
    # also promises "expect a clean tree" -- a verification step that dirties the tree on every run makes
    # that promise unfalsifiable, so it would eventually be read as a phantom "unfinished work" signal.
    # Write only when something substantive changed; otherwise leave the file (and the tree) alone.
    # prior_meta is the previous payload; `prior` is its rows keyed by filename -- comparing against the
    # wrong one would silently treat every run as a change.
    if prior_meta and payload_without_timestamp(prior_meta) == payload_without_timestamp(payload):
        print(f"\n{ATTESTATION} unchanged: {len(records)}/13 blobs still hash-attested against the pin")
        print("Nothing substantive changed, so the file was not rewritten (keeps `git status` clean after §0).")
        return 0

    ATTESTATION.write_text(json.dumps(payload, indent=2) + "\n")
    verb = "wrote" if not prior_meta else "updated"
    print(f"\n{verb} {ATTESTATION}: {len(records)}/13 formerly-vendored blobs hash-attested against the pinned commit")
    return 0


if __name__ == "__main__":
    sys.exit(main())
