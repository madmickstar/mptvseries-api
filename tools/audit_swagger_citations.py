"""Audit `swagger :NNN` citations in src/, tests/, docs/ and README against the pinned OpenAPI spec.

WHY THIS EXISTS
The project cites two kinds of upstream line number: C# plugin lines (`file.cs:NNN`, checked by
audit_citations.py) and v4 OpenAPI lines (`swagger :727`). Until §12's predecessor added this tool, **nothing
verified the second kind** — the only tool that even mentioned swagger was audit_bare_citations_demo.py, and it
does so precisely to demonstrate a bug. So the citations in docs/route-map.md plus the anchors listed in this
file's own table were unverified assertions about a file anyone could edit.

That gap is load-bearing: trap 1 exists because a checker confused swagger citations with `.cs` citations, and
the whole point of pinning is that line numbers mean nothing unless they are checked against one specific
revision of a specific file.

WHAT IT CHECKS
  * the ground-truth copy of the spec is still the pinned revision (blob sha1 + byte size), so a silent edit or
    a drifted fetch cannot leave every citation quietly pointing somewhere new;
  * every `swagger :NNN` (or `:NNN-NNN`) **and** every `v4-swagger.yml:NNN` found in prose resolves to a
    non-blank line in bounds — the two forms mean the same pinned document and are checked identically;
  * the documented anchor table below still lands on the endpoint/schema it claims — this catches drift in
    anchors that are never cited inline, which is most of them.

Only range ENDPOINTS are checked, exactly like audit_citations.py: interiors of a correctly cited YAML block
are routinely blank, comment-only, or continuation lines (`- Languages`, `scheme: bearer`), and flagging those
is not a defect.

WHERE THE SPEC COMES FROM — this changed, and the reason matters
Prose cites the pinned spec two ways — `swagger :NNN` and `v4-swagger.yml:NNN` — and after §7 #7 neither names a
file that exists in this repository any more; both name the pinned upstream document resolved below.

This tool used to read `docs/reference/v4-swagger.yml`, a 115 KB verbatim copy committed in the repository. §7
open question #7 was resolved as **citations + permalinks**: `thetvdb/v4-api` publishes no licence (re-measured:
API reports `license: None`, and `LICENSE` returns 404), which is the same condition §3 used to un-vendor the C#
sources. The copy is gone from the tree, from every commit, and from every distribution.

Ground truth is now whatever `tools/upstream_spec.py` resolves — normally `/tmp/upstream-spec/v4-swagger.yml`,
written by `tools/fetch_upstream_spec.py` only if it hashes to the pin. Same split as `fetch_upstream.py` /
`audit_citations.py` for the C# blobs: a fetcher outside the repo, and readers that report rather than crash.

EXIT CODES (trap 39's convention, deliberately reused rather than reinvented)
  0  checked, and clean
  1  checked, and found real problems (drift, moved anchors, bad citations)
  2  NOT CHECKED — no ground-truth copy present. This is the expected answer inside an sdist or wheel, where
     nothing ships the spec. It must never be reported as "clean" (trap 51: exit 0 with a zero count is the most
     convincing wrong answer a checker can give).

Expected output from a checkout on a box that has fetched the pin: `spec identity OK …`, `15 citations / 7
anchors`, `REAL problems: 0`.

The citation count went 5 -> 15 in this session, and it is a recount rather than a regression: the extra ten are
`v4-swagger.yml:NNN` citations that were always there and never matched the pattern (see CITATION below). A tool
whose numbers change is only suspicious if nobody can say which files changed; `tests/test_spec_ground_truth.py`
now pins both forms so a narrowing of this pattern fails a test instead of quietly lowering the count.
"""

from __future__ import annotations

import pathlib
import re
import sys

# Sibling import works because `python3 tools/audit_swagger_citations.py` puts tools/ at sys.path[0]. The pin,
# the permalink and the resolution order all live in upstream_spec so no second copy of the identity constants
# can drift (trap 45's "two implementations of one filter drift", applied to a constant).
import upstream_spec as us

REPO = pathlib.Path(__file__).resolve().parent.parent

# Anchors documented here and in docs/route-map.md. Each must still resolve to a line containing this
# token, or the documentation is lying about where that endpoint lives.
DOCUMENTED_ANCHORS = {
    727: "/languages:",
    1222: "'/people/{id}':",
    1350: "/search:",
    2071: "'/series/{id}/translations/{language}':",
    2152: "/updates:",
    2255: "/user/favorites:",
    3087: "Language:",
}

# Two citation forms exist in this repository's prose, and until now only one was matched:
#   * `swagger :727` / `swagger :2152-2203`  - 5 occurrences, all in docs/route-map.md;
#   * `v4-swagger.yml:19` / `v4-swagger.yml:17-50` — 10 occurrences across src/ and tests/.
# The old pattern could not match the second form: after "swagger" it expects optional whitespace and an
# optional colon, but the text continues ".yml:19", so nothing matched and ten line-number citations were
# audited by nobody. That is trap 31's shape applied to a checker's own pattern — a guard that reports
# "0 problems" while never looking at two thirds of the things it exists to check.
#
# Both forms now resolve against the same pinned blob. A citation is counted once per range ENDPOINT, which
# is why a `:17-50` range contributes two checks but one citation problem if either endpoint moves.
# Hyphen or EN DASH between range endpoints; escaped on purpose, as in audit_citations.py. A bare en dash
# trips RUF001 and is easy to mistype into a hyphen, which would silently change what gets matched.
CITATION = re.compile(r"(?:swagger\s*:?\s*|v4-swagger\.yml:)(\d{1,4})(?:\s*[-\u2013]\s*(\d{1,4}))?")


def prose_files() -> list[pathlib.Path]:
    roots = [pathlib.Path("src"), pathlib.Path("tests"), pathlib.Path("docs")]
    files = [p for root in roots for p in root.rglob("*") if p.is_file() and p.suffix in {".py", ".md"}]
    if pathlib.Path("README.md").exists():
        files.append(pathlib.Path("README.md"))
    return files


def main() -> int:
    spec_path = us.resolve_spec(REPO)
    if spec_path is None:
        # Expected, not accidental: no distribution ships the spec, and it is no longer committed at all. In an
        # extracted sdist this is the correct answer, and "cannot check" must stay distinguishable from "checked
        # and clean" (trap 39) -- which is why it is exit 2 and not a traceback or a silent 0.
        print(f"MISSING spec ground truth -- {us.describe_absence()}")
        print("  Exit 2 = not checked, NOT 'checked and clean'.")
        return 2

    raw = spec_path.read_bytes()
    ok, detail = us.verify(raw)
    if not ok:
        # Checked, and wrong: this is exit 1, not 2. A drifted copy cannot be downgraded to "inconclusive".
        print(f"SPEC DRIFT in {spec_path}: {detail}")
        print(
            f"  Expected {us.UPSTREAM_REPO}@{us.PIN_COMMIT[:12]} path {us.UPSTREAM_PATH}\n"
            f"  Permalink: {us.PERMALINK}\n"
            "  Every `swagger :NNN` citation and documented anchor must be re-checked against the opened file\n"
            "  before trusting any of them. If upstream genuinely moved, re-pin deliberately rather than\n"
            "  quietly editing EXPECTED_BLOB_SHA1 to match what you got (trap 24)."
        )
        return 1

    lines = raw.decode("utf-8", "replace").splitlines()
    # `wc -l` reports one fewer than this because the file ends mid-line with no trailing newline (traps 3 and
    # 25). The line count here is the one every citation is measured against; do not "fix" the file by adding a
    # newline -- that changes the blob and destroys the identity proof.
    print(f"spec identity OK: {detail}, {len(lines)} lines")
    print(f"  ground truth: {spec_path}")
    print(f"  pinned at {us.UPSTREAM_REPO}@{us.PIN_COMMIT} path {us.UPSTREAM_PATH}")
    print(f"  permalink:  {us.PERMALINK}")

    problems = 0

    def check_line(n: int, why: str) -> bool:
        if not 1 <= n <= len(lines):
            print(f"  OUT OF RANGE {why}: :{n} but the spec has {len(lines)} lines")
            return False
        if not lines[n - 1].strip():
            print(f"  BLANK {why}: :{n} is an empty line")
            return False
        return True

    # 1. Documented anchors, including ones never cited inline.
    anchor_problems = 0
    for n, token in sorted(DOCUMENTED_ANCHORS.items()):
        if not check_line(n, f"documented anchor {n}"):
            anchor_problems += 1
            continue
        actual = lines[n - 1].strip()
        if token not in actual:
            anchor_problems += 1
            print(f"  ANCHOR MOVED :{n} expected {token!r}, found {actual!r}")
    problems += anchor_problems
    print(f"documented anchors: {len(DOCUMENTED_ANCHORS)} checked, {anchor_problems} problem(s)")

    # 2. Citations that actually appear in prose.
    found = 0
    citation_problems = 0
    for path in prose_files():
        for i, line in enumerate(path.read_text().splitlines(), 1):
            for m in CITATION.finditer(line):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else None
                found += 1
                ok_line = check_line(start, f"{path}:{i} -> swagger :{start}")
                if end is not None:
                    ok_line = check_line(end, f"{path}:{i} -> swagger :{end}") and ok_line
                if not ok_line:
                    citation_problems += 1
    problems += citation_problems
    print(f"swagger citations in prose: {found}, {citation_problems} problem(s)")

    print(f"\nREAL problems: {problems}")
    return 0 if problems == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
