"""Where the pinned v4 OpenAPI spec lives, and how to tell whether a copy of it is the pinned one.

WHY THIS MODULE EXISTS
`docs/reference/v4-swagger.yml` used to be a 115 KB verbatim copy of TheTVDB's OpenAPI document, committed in
the repository. §7 open question #7 recorded that `thetvdb/v4-api` reports no licence (`license: None`, no
LICENSE file — re-measured at the time of removal: API 200 for the repo, **404** for `LICENSE`), which is the
same condition §3 used to un-vendor the upstream C#. The owner's decision was **permalink + anchors**: cite by
line number against one pinned upstream commit, and keep no copy in the repository or its history.

That leaves a problem this module solves. Four guards parse the spec (`test_status_is_not_a_documented_v4_path`,
`test_series_extended_record_actually_documents_translations`,
`test_live_smoke_asserts_only_fields_the_mapping_layer_actually_reads`,
`test_shipped_reference_documents_share_no_verbatim_spec_text`) and `audit_swagger_citations.py` resolves every
`swagger :NNN` citation against it. If their only ground truth is a file that no longer exists, they skip
**forever** — trap 31's shape: a check that can never fire looks exactly like a check that passed. So the
ground truth moved to a fetched copy at the pinned permalink, and this module is the single place that knows
where it is and what it must hash to.

THE ARCHITECTURE IS NOT NEW
`fetch_upstream.py` writes `/tmp/upstream/*.cs`, hash-verified against the provenance table, and
`audit_citations.py` reads them. This is the same split for the second pinned upstream source: a fetcher that
writes outside the repository, and readers that report "not checked" rather than crashing when it is absent.

WHAT IS DELIBERATELY NOT HERE
No network access. Importing this module must stay side-effect-free and offline-safe (traps 21/39): tests
import it to *locate* ground truth, never to download it. Fetching lives in `fetch_upstream_spec.py`, because a
test suite that reaches the network is a test suite that fails for reasons outside the code under test.
"""

from __future__ import annotations

import hashlib
import os
import pathlib

# --- the pin, and only one place it is written -----------------------------------------------------------
# Every `swagger :NNN` citation in this repository means "this line of this file at this commit". Change the
# pin and every citation must be re-checked against the opened file; that is what EXPECTED_BLOB_SHA1 exists to
# make loud (trap 24: a single inserted line silently invalidates every citation).
UPSTREAM_REPO = "thetvdb/v4-api"
PIN_COMMIT = "05a6f47819c17bf3f0823388194fc54783f937f0"  # "Add nullable fields", 2024-05-11
UPSTREAM_PATH = "docs/swagger.yml"

# Measured against upstream rather than assumed: a copy fetched from PERMALINK is byte-identical to the blob
# this repository used to vendor, and (at the time of writing) identical to `main`'s copy too.
EXPECTED_BLOB_SHA1 = "7c7ddff4e0124775d09b73abfa53c7f53368e3b3"
EXPECTED_BYTES = 115347

PERMALINK = f"https://github.com/{UPSTREAM_REPO}/blob/{PIN_COMMIT}/{UPSTREAM_PATH}"
RAW_PERMALINK = f"https://raw.githubusercontent.com/{UPSTREAM_REPO}/{PIN_COMMIT}/{UPSTREAM_PATH}"

# Where a fetched copy lands. Outside the repository on purpose (trap 28: nothing here may dirty a tree, and no
# distribution ships it), and outside `/tmp/rewrite`-style scratch space so §0 can rely on rebuilding it.
FETCHED_DIR = pathlib.Path("/tmp/upstream-spec")
FETCHED_SPEC = FETCHED_DIR / "v4-swagger.yml"

# The historical location. Kept as a name, not as a promise that it exists: it is gone from the working tree,
# from every commit and from every distribution. Readers accept either location so a checkout that still has
# it (an older clone) keeps working instead of reporting a phantom defect.
LEGACY_REPO_SPEC = pathlib.Path("docs/reference/v4-swagger.yml")

# Verification-time override, read by `fetched_spec()`. Its only honest use is to SIMULATE ABSENCE — pointing
# it at a path that does not exist lets `packaging_mutation_check.py` reproduce "a machine that has never
# fetched the spec" without deleting anything real. Trap 57's lesson: reproducing an sdist-shaped defect means
# deciding which machine state you simulate, and hiding ground truth is half of that.
#
# It is also a reader-side escape hatch, so it is pinned by a test
# (`test_the_ground_truth_override_actually_changes_resolution`): a knob no test exercises is trap 43's
# "documented setting with no reader", and a knob that silently redirects ground truth is trap 53's.
GROUND_TRUTH_ENV = "MPTVSERIES_API_SPEC_GROUND_TRUTH"


def blob_sha1(raw: bytes) -> str:
    """Git's own blob hash: `sha1("blob <len>\\0" + content)`."""
    return hashlib.sha1(b"blob %d\x00" % len(raw) + raw).hexdigest()


def identity(raw: bytes) -> tuple[str, int]:
    return blob_sha1(raw), len(raw)


def fetched_spec() -> pathlib.Path:
    """Where the fetched copy is, honouring the verification-time override.

    An empty value means "unset", not "the empty path": leaving the variable defined-but-blank in a shell
    profile should not silently relocate ground truth to `.`. Point it at a nonexistent path to simulate
    absence deliberately.
    """
    override = os.environ.get(GROUND_TRUTH_ENV, "").strip()
    return pathlib.Path(override) if override else FETCHED_SPEC


def candidate_paths(repo_root: pathlib.Path | None = None) -> list[pathlib.Path]:
    """Places a spec copy may legitimately be found, in the order a reader should try them.

    The repository copy comes FIRST when it exists — which is only in an older clone, since this file was removed
    from the tree and from history. Preferring it is deliberate: the tree you are standing in is the thing under
    test (trap 53's discipline), and checking a committed copy against the pin is what catches a silent edit to
    that copy (trap 24). A tool that always read /tmp instead would report "clean" while the file a reader can
    actually download had drifted.

    The fetched copy is the fallback, and after the removal it is the only one: it is what
    `fetch_upstream_spec.py` writes and what §0 re-runs.
    """
    repo_spec = LEGACY_REPO_SPEC if repo_root is None else repo_root / LEGACY_REPO_SPEC
    return [repo_spec, fetched_spec()]


def resolve_spec(repo_root: pathlib.Path | None = None) -> pathlib.Path | None:
    """The first candidate that exists, or None when there is no ground truth to check against.

    Returns a path without validating it — `verify()` decides whether that copy is the pinned one. Separating
    "is it there" from "is it the right one" is what lets a reader report MISSING and DRIFT as two different
    answers instead of collapsing both into a failure (trap 39).
    """
    for path in candidate_paths(repo_root):
        if path.is_file():
            return path
    return None


def verify(raw: bytes) -> tuple[bool, str]:
    """Is this the pinned blob? Returns (ok, human-readable reason)."""
    sha1, size = identity(raw)
    if sha1 == EXPECTED_BLOB_SHA1 and size == EXPECTED_BYTES:
        return True, f"blob {sha1[:12]} ({size} bytes)"
    return False, (
        f"blob {sha1} ({size} bytes) but the pin is {EXPECTED_BLOB_SHA1} ({EXPECTED_BYTES} bytes) "
        f"at {UPSTREAM_REPO}@{PIN_COMMIT[:12]}"
    )


def describe_absence() -> str:
    """The message every reader shares, so "cannot check" reads the same way in every tool."""
    return (
        f"no copy of the pinned v4 OpenAPI spec to resolve against. Recreate it with:\n"
        f"  python3 tools/fetch_upstream_spec.py   # writes {FETCHED_SPEC.as_posix()}, hash-verified against the pin\n"
        f"  permalink: {PERMALINK}\n"
        # Both locations are named in POSIX form on purpose: `str(path)` renders with `\` on Windows, and a
        # message that reads `docs\reference\v4-swagger.yml` no longer contains the path every citation,
        # docstring and guard spells with `/`. as_posix() is the same path, written one way everywhere.
        f"It is deliberately not in the repository, its history, or any distribution (§7 #7 resolved: "
        "citations + permalinks, exactly as §3 established for the C# sources). "
        f"Looked for: {', '.join(p.as_posix() for p in candidate_paths())}"
    )
