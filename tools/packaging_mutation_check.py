#!/usr/bin/env python3
"""Mutation battery for the packaging guards, run against a COPY of the repository.

Same discipline as `tools/mutation_check.py`: reintroduce the defect a guard exists to catch, run the suite,
require a failure. A packaging guard that stays green while its defect is present is decorative (trap 31).

Why this is a second battery rather than more rows in `mutation_check.py`: half these mutations only mean
something in a tree shaped like an **extracted sdist** — with `docs/reference/v4-swagger.yml` absent, because
no distribution ships it. Applied to a normal checkout, removing a skip changes nothing (the file is there
either way) and the battery would report a false MISSED. So each mutation declares which tree shape it needs,
and the copy is rebuilt per mutation.

Why it lives in `tools/` and not `/tmp`: §3b deleted a set of rollback copies with a reboot, which is exactly
why `tools/` exists. A verification battery that only survives until the next reboot cannot be re-run before
the next release.

Deliberately **not** in CI and **not** in §0's gate list: it runs the whole suite once per mutation, so its
cost scales with the table. Run it when a packaging rule or a spec-dependent guard changes, or before
publishing. Exit codes follow `mutation_check.py` (trap 39's convention): 0 all caught, 1 a guard is
decorative, 2 a target could not be resolved (inconclusive — NOT a pass).

Nothing here writes to /home/user/mptvseries_api; every edit happens under the scratch copy.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# Sibling import works because `python3 tools/packaging_mutation_check.py` puts tools/ at sys.path[0]. This
# battery needs the same ground truth the guards use, so it must resolve through the same module rather than
# re-deriving a path: two ways of locating the spec drift (trap 45), and the drifted one is invisible.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import upstream_spec as us

# Resolved from this file, not hard-coded: `tools/` ships in the sdist, so a literal /home/user/... path would
# name a directory that does not exist on the machine holding the artifact (the same defect §14 fixed in
# audit_bare_citations_demo.py). Scratch space stays outside REPO so nothing here can dirty a tree (§9/trap 28).
REPO = Path(__file__).resolve().parent.parent
WORK = Path("/tmp/packaging_mutation_check/tree")

# Copied byte-for-byte out of docs/reference/v4-swagger.yml (its lines 4, 6 and 7). They must be verbatim or the
# overlap guard cannot see them and mutation 11 silently tests nothing — trap 39's "target not found is exit 2,
# never a pass" applied to a mutation battery's own inputs. verify_paste_lines_are_verbatim() enforces this
# before a single mutation runs.
SPEC_PASTE_LINES: tuple[str, ...] = (
    "    Documentation of [TheTVDB](https://thetvdb.com/) API V4. All related information is linked from our "
    "[Github repo](https://github.com/thetvdb/v4-api). You might also want to use our [Postman collection] "
    "(https://www.getpostman.com/collections/7a9397ce69ff246f74d0)",
    '    1. Use the /login endpoint and provide your API key as "apikey". If you have a user-supported key, '
    'also provide your subscriber PIN as "pin". Otherwise completely remove "pin" from your call.',
    "    2. Executing this call will provide you with a bearer token, which is valid for 1 month.",
)

# (label, tree shape required, relative file, exact text to find, replacement that reintroduces the defect)
# Tree shapes, as of §7 #7: "checkout" = this repository plus whatever ground truth this box has fetched;
# "sdist" = the same copy with NO spec ground truth at all, simulated by pointing upstream_spec's override at a
# path that does not exist. Before the removal the difference was a file in `docs/reference/`; now it is a
# machine state, because there is no committed copy to remove from either tree.
MUTATIONS: list[tuple[str, str, str, str, str]] = [
    # 1. The original 0.1.1 hole: ship tests/ but not tools/, so the shipped suite aborts at collection.
    (
        "sdist ships tests/ but not tools/ (the 0.1.1 defect)",
        "checkout",
        "pyproject.toml",
        '    "tests",\n    "tools",',
        '    "tests",',
    ),
    # 2. The licensing posture drifts: a spec copy gets pulled into the artifact for convenience. Still worth
    #    mutating after §7 #7 — the file is gone from the tree, so this mutation models the session that re-adds
    #    it and ships it in the same breath.
    (
        "v4-swagger.yml added to the sdist include list",
        "checkout",
        "pyproject.toml",
        '    "docs/reference/upstream-csharp.md",',
        '    "docs/reference/v4-swagger.yml",\n    "docs/reference/upstream-csharp.md",',
    ),
    # 3. The explicit exclusion is deleted, so the omission becomes an accident rather than an assertion. This
    #    row matters MORE after §7 #7: with nothing committed there is no file to catch it, so the build config
    #    is the only place the posture is still written down at all.
    (
        "the explicit exclude for the pinned spec is removed",
        "checkout",
        "pyproject.toml",
        'exclude = ["docs/reference/v4-swagger.yml"]',
        "exclude = []",
    ),
    # 4. tools/ leaks into the wheel, shipping audit scripts into every installed copy.
    (
        "tools/ added to the wheel target",
        "checkout",
        "pyproject.toml",
        'packages = ["src/mptvseries_api"]',
        'packages = ["src/mptvseries_api", "tools"]',
    ),
    # 5. An include entry names a file that does not exist; hatchling silently ships less.
    (
        "include entry points at a nonexistent file",
        "checkout",
        "pyproject.toml",
        '"docs/reference/upstream-csharp.md"',
        '"docs/reference/upstream-csharp MISSING.md"',
    ),
    # 6. A shipped test imports a repo-local module the sdist does not ship (the general form of defect 1).
    (
        "a test imports a repo-local module that is not shipped",
        "checkout",
        "tests/test_packaging.py",
        "import check_version as cv  # noqa: E402",
        "import check_version as cv  # noqa: E402\nimport provenance_table as _pt  # noqa: E402,F401",
    ),
    # 7. A spec-parsing guard loses its skip and raises FileNotFoundError inside a shipped suite.
    (
        "@requires_spec removed from a spec-parsing guard in test_upstream_shapes.py",
        "sdist",
        "tests/test_upstream_shapes.py",
        "@requires_spec\ndef test_status_is_not_a_documented_v4_path",
        "def test_status_is_not_a_documented_v4_path",
    ),
    # 8. Same defect, in the packaging file itself — the shape the first version of this battery could not see.
    (
        "@requires_spec removed from a spec-parsing guard in test_packaging.py",
        "sdist",
        "tests/test_packaging.py",
        "@requires_spec\ndef test_shipped_reference_documents_share_no_verbatim_spec_text",
        "def test_shipped_reference_documents_share_no_verbatim_spec_text",
    ),
    # 9. The skip reason stops explaining that the omission is deliberate, so a skipped test looks accidental.
    (
        "skipif reason no longer states the exclusion is deliberate",
        "sdist",
        "tests/test_upstream_shapes.py",
        '"docs/reference/v4-swagger.yml is no longer committed, and has always been excluded from distributions "',
        '"spec not present in this tree."',
    ),
    # 10. Upstream's own title lands in a file this repository ships under MIT.
    (
        "a shipped reference doc starts carrying the vendored spec's title",
        "checkout",
        "docs/reference/upstream-csharp.md",
        "# Upstream C# reference — pinned provenance",
        "# TVDB API V4\n\n# Upstream C# reference — pinned provenance",
    ),
    # 11. Verbatim spec text is pasted into a shipped doc, so the authorship claim stops being true.
    #     Three lines, not one: the guard's threshold is `overlap <= 2`, so a single borrowed line is allowed
    #     by design and would leave this mutation measuring nothing.
    (
        "verbatim spec text copied into a shipped reference doc",
        "checkout",
        "docs/reference/upstream-csharp.md",
        "# Upstream C# reference — pinned provenance",
        "# Upstream C# reference — pinned provenance\n\n" + "\n".join(SPEC_PASTE_LINES),
    ),
    # 12. An exclude entry names a path that exists nowhere and whose directory ships nothing either: an
    #     unauthored path dressed up as the deliberate omission §7 #7 describes.
    (
        "exclude names an unauthored path in a tree that ships nothing from its directory",
        "sdist",
        "pyproject.toml",
        'exclude = ["docs/reference/v4-swagger.yml"]',
        'exclude = ["docs/never-authored/v4-swagger.yml"]',
    ),
]

# Defect 6 needs two edits at once: the import only becomes unshipped if tools/ is also dropped.
EXTRA: dict[str, list[tuple[str, str, str]]] = {
    "a test imports a repo-local module that is not shipped": [
        ("pyproject.toml", '    "tests",\n    "tools",', '    "tests",'),
    ],
}


def prepare(shape: str) -> None:
    """Rebuild the scratch copy in one of the two tree shapes, and say which machine state each one means.

    "checkout" used to mean "the spec is here" and "sdist" used to mean "unlink it". §7 #7 removed the file
    from the tree, so unlinking would raise FileNotFoundError — a battery that crashes on its own baseline
    reports nothing at all (trap 54's shape). The absence is now simulated the way the code models it: point
    `MPTVSERIES_API_SPEC_GROUND_TRUTH` at a path that does not exist, which is exactly "a machine that has never
    fetched the pin" (trap 57: reproducing an artifact-shaped defect means choosing which machine state to hide).
    The copy's own `docs/reference/` is left as-is so the packaging guards still see the real file set.
    """
    if WORK.exists():
        shutil.rmtree(WORK)
    shutil.copytree(
        REPO,
        WORK,
        ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"),
    )
    if shape == "sdist":
        # Belt and braces: an older clone that still has a committed copy must also read as absent here, or the
        # "sdist" baseline would silently run with ground truth present.
        stale = WORK / us.LEGACY_REPO_SPEC
        if stale.exists():
            stale.unlink()


def suite_env(shape: str) -> dict[str, str]:
    """The environment the suite runs under for a given tree shape.

    The override is passed to the subprocess rather than exported in this process, so the battery's own reads of
    ground truth (mutation 11's verbatim check) always see the real machine and never the simulated one.
    """
    env = dict(os.environ)
    if shape == "sdist":
        env[us.GROUND_TRUTH_ENV] = str(WORK / ".never-fetched" / "v4-swagger.yml")
    else:
        env.pop(us.GROUND_TRUTH_ENV, None)
    return env


def _skip_count(detail: list[str]) -> int:
    """The pass-line's skip count, or -1 when the summary line is missing entirely.

    -1 rather than 0 on purpose: trap 54 measured that a pytest run can exit 0 with no pass-count line at all.
    Reading that as "zero skipped" would make two broken baselines look identical and correct.
    """
    for line in detail:
        if " passed" in line or " skipped" in line:
            found = re.search(r"(\d+) skipped", line)
            return int(found.group(1)) if found else 0
    return -1


def run_suite(shape: str) -> tuple[int, list[str]]:
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-m", "not live", "--no-header", "-p", "no:cacheprovider"],
        cwd=WORK,
        capture_output=True,
        text=True,
        env=suite_env(shape),
    )
    failed = [ln for ln in result.stdout.splitlines() if ln.startswith("FAILED")]
    summary = next((ln.strip() for ln in result.stdout.splitlines() if " passed" in ln), "(no summary line)")
    return result.returncode, [f"{summary} | {ln}" for ln in failed[:2]] or [summary]


def apply(label: str, rel: str, find: str, replace: str) -> bool:
    path = WORK / rel
    original = path.read_text(encoding="utf-8")
    if original.count(find) != 1:
        print(f"   TARGET NOT FOUND ({original.count(find)} matches): {rel}: {find[:60]!r}")
        return False
    for extra_rel, extra_find, extra_replace in EXTRA.get(label, []):
        ep = WORK / extra_rel
        etext = ep.read_text(encoding="utf-8")
        if etext.count(extra_find) != 1:
            print(f"   EXTRA TARGET NOT FOUND ({etext.count(extra_find)} matches): {extra_rel}")
            return False
        ep.write_text(etext.replace(extra_find, extra_replace, 1), encoding="utf-8")
    path.write_text(original.replace(find, replace, 1), encoding="utf-8")
    return True


def verify_paste_lines_are_verbatim() -> tuple[bool, list[str]]:
    """Refuse to run on invented ground truth.

    Mutation 11 only means something if its injected lines really are the pinned spec's own text. If upstream
    moved and this battery keeps pasting the old strings, the overlap guard would fire for the wrong reason — a
    green CAUGHT measuring a coincidence.

    Since §7 #7 the pinned text lives outside the repository, so this gate resolves it through upstream_spec and
    reports INCONCLUSIVE when nothing has been fetched. That is not a regression in strictness: before, a missing
    file raised FileNotFoundError and the battery died; now it refuses to run and says which command to run first.
    """
    spec_path = us.resolve_spec(REPO)
    if spec_path is None:
        raise FileNotFoundError(us.describe_absence())
    spec = spec_path.read_text(encoding="utf-8", errors="replace")
    spec_lines = {ln for ln in spec.splitlines() if len(ln.strip()) > 12}
    missing = [ln for ln in SPEC_PASTE_LINES if ln not in spec_lines]
    return (not missing), missing


def main(argv: list[str]) -> int:
    if "--list" in argv:
        for label, shape, rel, find, _ in MUTATIONS:
            present = (REPO / rel).read_text(encoding="utf-8").count(find) if (REPO / rel).exists() else -1
            print(f"{present:>2}x  [{shape:<8}] {rel}  {label}")
        return 0

    try:
        ok, absent = verify_paste_lines_are_verbatim()
    except FileNotFoundError as exc:
        # Mutation 11 and the overlap guard both need the pinned text. Without it those two rows cannot be
        # evaluated at all, and "could not check" must not print as a pass (trap 39 / trap 51).
        print("INCONCLUSIVE — no ground-truth copy of the pinned spec to derive mutation 11's lines from:")
        print(f"   {exc}")
        return 2
    if not ok:
        print("INCONCLUSIVE — the lines mutation 11 pastes are no longer verbatim in the pinned spec:")
        for ln in absent:
            print(f"   {ln[:90]}")
        print("Re-derive SPEC_PASTE_LINES from the current spec. Exit 2, not a pass (trap 39).")
        return 2

    print(f"Mutation testing {len(MUTATIONS)} reintroduced packaging defects (each must fail the suite):\n")
    missed: list[str] = []
    inconclusive: list[str] = []

    for label, shape, rel, find, replace in MUTATIONS:
        prepare(shape)
        if not apply(label, rel, find, replace):
            inconclusive.append(label)
            print(f"  SKIP-CANNOT-CHECK  {label}")
            continue
        code, detail = run_suite(shape)
        verdict = "caught" if code != 0 else "MISSED"
        print(f"  {verdict:<16} {label}")
        for line in detail:
            print(f"                   {line}")
        if code == 0:
            missed.append(label)

    # Both baselines must be green, or the battery is measuring a broken tree rather than a reintroduced defect.
    prepare("checkout")
    checkout_code, checkout_detail = run_suite("checkout")
    prepare("sdist")
    sdist_code, sdist_detail = run_suite("sdist")
    print(f"\nrestored copy (checkout shape, ground truth resolvable): exit={checkout_code}  {checkout_detail[0]}")
    print(f"restored copy (sdist shape, no ground truth):            exit={sdist_code}  {sdist_detail[0]}")

    # Both baselines must differ in the way the shapes are supposed to differ, or "sdist" is not simulating
    # absence at all. After §7 #7 the only observable difference between the two trees is whether the four
    # spec-dependent guards run; a battery whose two baselines are indistinguishable has stopped modelling the
    # artifact it exists to police (trap 31's shape applied to a control rather than to a guard).
    checkout_skips = _skip_count(checkout_detail)
    sdist_skips = _skip_count(sdist_detail)
    print(f"skipped guards: checkout={checkout_skips}  sdist={sdist_skips}")
    if checkout_skips == sdist_skips and sdist_skips > 0:
        # Equal non-zero skip counts are the fingerprint of a simulated absence that did not take effect.
        print(
            "\nINCONCLUSIVE — both tree shapes skipped the same number of spec guards, so the two baselines "
            "are indistinguishable and the sdist shape is not hiding ground truth. Either this box has never "
            "fetched the pin (`python3 tools/fetch_upstream_spec.py`) or suite_env()/prepare() stopped "
            "simulating absence. The spec-dependent rows cannot be evaluated on a machine with no ground "
            "truth, and could-not-check is exit 2 rather than a pass (trap 39)."
        )
        return 2

    if inconclusive:
        print(f"\nINCONCLUSIVE ({len(inconclusive)}) — targets not found, so those guards were never tested:")
        for label in inconclusive:
            print(f"   {label}")
        return 2
    if missed:
        print(f"\nUNCAUGHT ({len(missed)}) — these packaging guards are decorative: {missed}")
        return 1
    if checkout_code != 0 or sdist_code != 0:
        print("\na restored copy is not green — the battery cannot tell a defect from a broken baseline")
        return 1
    print(f"\nAll {len(MUTATIONS)} packaging mutations caught; both tree shapes green again.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
