"""Packaging guards: what an sdist is allowed to contain, and why.

These exist because the 0.1.1 sdist shipped `tests/` but not `tools/`, while `tests/test_version.py` imports
`check_version` out of `tools/`. The result was a release whose own test suite aborted at collection with
ModuleNotFoundError -- an artifact that reads as "this release is broken" when the true statement is "this
artifact omitted one file." It survived every §9 extraction check because those checks were run against the
src.zip (a full `git archive`, which carries `tools/` by construction) and never against the sdist, the only
artifact that is actually installable.

Two rules are pinned here:

1. **Everything the shipped test suite imports must ship with it.** A test file that imports a module is a
   packaging requirement on that module, and nothing else in the build enforces that link.
2. **`docs/reference/` is split by authorship, not by directory.** `upstream-csharp.md` and
   `vendored-blob-attestation.json` are written by this repository; `v4-swagger.yml` is a verbatim copy of
   TheTVDB's spec, which publishes no licence file and asserts a commercial access model (§7 open question
   #7). The first two ship because shipping them costs nothing and lets the shipped tools answer "cannot
   check" instead of crashing. The third does not ship, and that is asserted here rather than left as an
   absence -- an omission you have to remember is an omission that eventually isn't made (trap 15's discipline
   applied to a build configuration).

Both rules are checked against `pyproject.toml`, which is what the build actually reads.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import check_version as cv  # noqa: E402
import upstream_spec as us  # noqa: E402

PYPROJECT = REPO / "pyproject.toml"
SDIST_INCLUDE = cv.sdist_lists(PYPROJECT.read_text(encoding="utf-8"))["include"]
SDIST_EXCLUDE = cv.sdist_lists(PYPROJECT.read_text(encoding="utf-8"))["exclude"]

# Same shape as tests/test_upstream_shapes.py's `requires_spec`. This file polices the artifact, but an sdist IS
# that artifact, so a guard here that opens the unshipped spec fails exactly the way §14 set out to stop:
# a raw FileNotFoundError inside a shipped test suite reads as "the release is broken".
#
# Ground truth comes from tools/upstream_spec.py rather than a repository path: §7 #7 was resolved to citations +
# permalinks, so the spec is committed nowhere and no distribution ships it. A box that has run
# `tools/fetch_upstream_spec.py` can compare; an extracted sdist cannot, and says so.
SPEC_PATH = us.resolve_spec(REPO)
HAS_SPEC = SPEC_PATH is not None
requires_spec = pytest.mark.skipif(
    not HAS_SPEC,
    reason=(
        "docs/reference/v4-swagger.yml is committed nowhere and excluded from distributions by design "
        "(§7 #7 resolved to citations + permalinks; §14); this guard needs it to compare against. Fetch the "
        "pinned copy with `python3 tools/fetch_upstream_spec.py`."
    ),
)

# Vendored upstream content that must never reach a distribution, whichever directory it lives in.
UNSHIPPABLE = (
    "docs/reference/v4-swagger.yml",
    "docs/reference/mp-tvseries",
)


def _covered_by(entry: str, rel: str) -> bool:
    """Does an `include` entry carry `rel`? Directory entries cover their subtree; file entries do not."""
    return rel == entry or rel.startswith(entry.rstrip("/") + "/")


# ------------------------------------------------- the shipped suite must be runnable from the artifact
def test_sdist_ships_the_modules_its_own_tests_import() -> None:
    """Every module `tests/*.py` imports from outside the package has to be inside the sdist.

    This is the general rule behind the 0.1.1 hole, not a regression test for that one import. It reads each
    test file's AST so an added dependency shows up as a packaging failure at the point it is introduced,
    rather than as a collection abort on someone else's machine.
    """
    missing: list[str] = []
    for path in sorted((REPO / "tests").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                # Only local modules resolve to a repository path; anything installed comes with the deps.
                candidate = REPO / f"{top}.py"
                package_dir = REPO / top
                if candidate.exists():
                    rel = f"{top}.py"
                elif package_dir.is_dir() and (package_dir / "__init__.py").exists():
                    rel = top
                else:
                    continue  # a third-party import; not this build's problem
                if not any(_covered_by(entry, rel) for entry in SDIST_INCLUDE):
                    missing.append(f"{path.name} imports {top!r} but the sdist does not ship {rel!r}")
    assert not missing, "sdist cannot run its own test suite: " + "; ".join(missing)


def test_sdist_ships_tools_and_tests_together() -> None:
    """`tests` without `tools` is the specific 0.1.1 defect; assert the pairing, not just the count."""
    assert any(_covered_by(e, "tests") for e in SDIST_INCLUDE), "the sdist ships no test suite at all"
    assert any(_covered_by(e, "tools") for e in SDIST_INCLUDE), (
        "the sdist ships tests/ but not tools/; tests/test_version.py imports check_version out of tools/ "
        "and the suite aborts at collection"
    )


def test_check_version_is_importable_from_an_extracted_sdist_layout() -> None:
    """Prove the fix by import, not by reading the config.

    A list entry that names `tools` is only evidence of intent; what matters is that a tree shaped like an
    extracted sdist can actually perform the import the shipped suite performs.
    """
    src = (REPO / "tests" / "test_version.py").read_text(encoding="utf-8")
    match = re.search(r"sys\.path\.insert\(0, str\(REPO\s*/\s*[\"'](\w+)[\"']\)\)", src)
    assert match, "test_version.py no longer inserts a repository directory onto sys.path; re-check this guard"
    shipped_dir = match.group(1)
    assert any(_covered_by(e, shipped_dir) for e in SDIST_INCLUDE), (
        f"tests/test_version.py puts {shipped_dir!r} on sys.path but the sdist does not ship it"
    )


# ------------------------------------------------- licensing posture, asserted rather than remembered
def test_the_vendored_spec_is_excluded_from_every_distribution() -> None:
    """`v4-swagger.yml` is upstream's document, not ours. It stays out of the artifact.

    Asserted in both directions so the posture cannot drift silently: it must be named in `exclude`, and it
    must not be reachable through any `include` entry. An `exclude` alone would still let a future `include =
    [..., "docs"]` pull the whole directory in.

    The exclude stays asserted even though §7 #7's answer removed the file from the tree entirely. That is the
    difference between an omission and an absence: if a later session re-adds a spec copy for convenience, this
    guard is what stops it reaching an artifact on the way back in.
    """
    assert UNSHIPPABLE[0] in SDIST_EXCLUDE, (
        f"{UNSHIPPABLE[0]} is not named in [tool.hatch.build.targets.sdist].exclude; §7 #7 records that it "
        "has no licence grant and has never shipped"
    )
    leaked = [entry for entry in SDIST_INCLUDE if _covered_by(entry, UNSHIPPABLE[0])]
    assert not leaked, f"{UNSHIPPABLE[0]} is reachable through include entries {leaked} despite the exclude"


def test_no_upstream_csharp_content_is_shippable() -> None:
    """§3/§3b removed the upstream C# from history; a build `include` must not reintroduce it.

    No audit in this repository inspects a built archive for `.cs` content (§9 says so explicitly), so the
    only thing standing between a convenience edit and re-publishing 23 unlicensed files through the back door
    is this assertion on the build configuration.
    """
    assert not any(_covered_by(entry, UNSHIPPABLE[1]) for entry in SDIST_INCLUDE), (
        "the sdist would ship docs/reference/mp-tvseries/, which §3b erased from history"
    )
    offending = [entry for entry in SDIST_INCLUDE if entry.endswith(".cs") or entry.rstrip("/") == "*.cs"]
    assert not offending, f"raw .cs entries in the sdist include list: {offending}"


def _shipped_reference_docs() -> list[str]:
    return sorted(e for e in SDIST_INCLUDE if e.startswith("docs/reference/"))


def test_shipped_reference_documents_are_named_explicitly_and_carry_no_spec_title() -> None:
    """Exactly which `docs/reference/` files ship, and none of them is the spec under a different name.

    This half needs no ground truth, so it runs in a checkout AND in an extracted sdist -- which is where it
    matters, because the sdist is the tree whose file set this asserts on.
    """
    shipped = _shipped_reference_docs()
    assert shipped == [
        "docs/reference/upstream-csharp.md",
        "docs/reference/vendored-blob-attestation.json",
    ], f"unexpected docs/reference entries shipped: {shipped}"
    for rel in shipped:
        text = (REPO / rel).read_text(encoding="utf-8", errors="replace")
        assert "TVDB API V4" not in text, (
            f"{rel} now carries the vendored spec's own title; it is no longer purely this repository's "
            "writing and cannot be shipped under MIT on the strength of that claim"
        )


@requires_spec
def test_shipped_reference_documents_share_no_verbatim_spec_text() -> None:
    """The two files that ship are authored here rather than copied, so the MIT grant covers them.

    Checked by content rather than by trust: a provenance table of permalinks and blob hashes is this project's
    own analysis, while a verbatim OpenAPI document is not. If someone pastes upstream text into one of these
    two files, the distinction stops being true -- so it is measured against the spec itself.

    Split from the assertion above because *this* half needs `v4-swagger.yml`, which no distribution ships:
    comparing against an absent file is a crash, not a verdict (§14).
    """
    # A set of lines, on purpose: `line in swagger_text` is a substring test, so short generic lines like
    # "" or "openapi:" would match and inflate the count into a false failure.
    spec_lines = {
        line for line in SPEC_PATH.read_text(encoding="utf-8", errors="replace").splitlines() if len(line.strip()) > 12
    }
    for rel in _shipped_reference_docs():
        text = (REPO / rel).read_text(encoding="utf-8", errors="replace")
        overlap = sum(1 for line in text.splitlines() if line in spec_lines)
        assert overlap <= 2, (
            f"{rel} shares {overlap} long lines verbatim with the vendored spec; it is no longer purely "
            "this repository's own writing, so shipping it under MIT would misrepresent its provenance"
        )


# ------------------------------------------------- the guards that need the unshipped spec must skip, not fail
# Every file that reads the unshipped spec through a module-level constant. A guard is only proven safe if
# the scan covers the file it lives in: this meta-guard once inspected test_upstream_shapes.py alone and passed
# while two guards in its own file failed inside an sdist (trap 31's shape, applied to a test about tests).
SPEC_READER_FILES = ("tests/test_upstream_shapes.py", "tests/test_packaging.py")


def test_spec_dependent_guards_skip_rather_than_raise_without_the_spec() -> None:
    """Every guard that opens `docs/reference/v4-swagger.yml` must skip with a reason when it is absent.

    A FileNotFoundError inside a shipped test suite is indistinguishable from a defect in the release, which is
    the same reporting failure as trap 39's exit-code conflation. So the requirement is not "these tests pass"
    but "these tests cannot fail when the file is absent" -- checked by inspecting how they are decorated.

    The scan walks every test file that names the spec path, so a new spec-reading guard in any file has to
    carry the skip rather than quietly widen the hole.
    """
    trees = {rel: ast.parse((REPO / rel).read_text(encoding="utf-8"), filename=rel) for rel in SPEC_READER_FILES}

    # The spec is opened through the module-level SPEC_PATH constant rather than a literal repeated in each
    # body, so "which functions touch the spec" has to be answered structurally: which functions name the
    # constant, transitively through helpers.
    def names_spec(node: ast.AST) -> bool:
        return any(isinstance(n, ast.Name) and n.id == "SPEC_PATH" for n in ast.walk(node))

    unguarded: list[str] = []
    total_guarded = 0

    for rel, tree in trees.items():
        functions = {
            node.name: node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        direct = {name for name, node in functions.items() if names_spec(node)}
        assert direct, f"no function in {rel} references SPEC_PATH any more; this guard and its skipif are stale"

        # A test that reads the spec only by calling a helper (test_series_extended_record… calls
        # _series_extended_record) must be caught too, or the guard would pass while that test raises.
        readers = set(direct)
        for _ in range(4):
            newly = {
                name
                for name, node in functions.items()
                if name not in readers
                and any(
                    isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id in readers
                    for call in ast.walk(node)
                )
            }
            if not newly:
                break
            readers |= newly

        # Only test functions need the skip. Helpers are free to assume their caller checked.
        tests = {name for name in readers if name.startswith("test_")}
        assert tests, f"SPEC_PATH is referenced only by helpers in {rel} ({sorted(readers)}); no guard depends on it"

        def has_requires_spec(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
            # `@requires_spec` is a bare Name decorator; `@requires_spec()` would be a Call. Accept either so
            # the guard does not break on a stylistic change that keeps the behaviour.
            for dec in node.decorator_list:
                if isinstance(dec, ast.Name) and dec.id == "requires_spec":
                    return True
                if isinstance(dec, ast.Call):
                    fn = dec.func
                    if (isinstance(fn, ast.Name) and fn.id == "requires_spec") or (
                        isinstance(fn, ast.Attribute) and fn.attr == "requires_spec"
                    ):
                        return True
            return False

        found = sorted(name for name in tests if not has_requires_spec(functions[name]))
        unguarded.extend(f"{rel}::{name}" for name in found)
        total_guarded += len(tests) - len(found)

    assert not unguarded, (
        f"these guards reach the spec but carry no `@requires_spec`, so they raise inside an sdist: {unguarded}"
    )
    # A scan that finds nothing to check is not a pass. If the guarded set ever empties, this guard is vacuous.
    assert total_guarded >= 3, (
        f"only {total_guarded} spec-dependent guards are decorated across {list(trees)}; the scan found almost "
        "nothing to check, which is trap 31's shape rather than a clean result"
    )

    # The skip must be explicit about why. A bare skip is how a permanently broken test hides.
    for rel in trees:
        src = (REPO / rel).read_text(encoding="utf-8")
        assert "v4-swagger.yml" in src and "excluded from distributions" in src, (
            f"the skipif reason in {rel} no longer states that the spec is excluded on purpose; a reader of a "
            "skipped test cannot tell an intentional omission from an accident"
        )


# ------------------------------------------------- the wheel carries no test or tool content at all
def test_wheel_target_is_source_only() -> None:
    """`tools/` in the sdist must not leak into the wheel.

    Adding `tools` to the sdist include list is a change to one target's file set. If it ever reached the
    wheel, every installed copy would carry audit scripts that read `/tmp/upstream` and can be invoked by
    accident from an end user's machine.
    """
    text = PYPROJECT.read_text(encoding="utf-8")
    wheel_body = cv.section_body(text, "[tool.hatch.build.targets.wheel]")
    code = [ln for ln in wheel_body if not ln.strip().startswith("#")]
    joined = " ".join(ln.strip() for ln in code)
    assert re.search(r"\bpackages\s*=\s*\[\s*\"src/mptvseries_api\"\s*\]", joined), (
        f"[tool.hatch.build.targets.wheel] no longer declares exactly the package; wheel body: {joined!r}"
    )
    assert "tools" not in joined, "tools/ leaked into the wheel target"


def test_sdist_shape_is_reproducible_from_the_declared_configuration() -> None:
    """The declared file set describes the tree it is read from, in either direction.

    Hatchling does not complain about an `include` entry that matches nothing on disk; it simply ships less.
    That is trap 31's shape in a build configuration -- a rule that looks enforced and is not. So every
    `include` entry must resolve to something real here, or the artifact silently ships without it.

    The two directions are asserted against each other rather than against one tree: this guard runs inside an
    extracted sdist too, where an excluded file is *supposed* to be absent. Asserting its presence there made
    the guard fail on the very artifact it exists to police.
    """
    for entry in SDIST_INCLUDE:
        assert (REPO / entry).exists(), f"pyproject include entry {entry!r} matches no file or directory"
    for entry in SDIST_EXCLUDE:
        if (REPO / entry).exists():
            continue  # a checkout: the exclude is what keeps this file out of the build
        # An absent excluded path is only correct if it was excluded rather than never authored. The licensing
        # posture §7 #7 rests on that distinction, so prove it from the siblings that DO ship.
        shipped_siblings = [e for e in SDIST_INCLUDE if e.startswith(entry.rsplit("/", 1)[0] + "/")]
        assert shipped_siblings, (
            f"pyproject exclude entry {entry!r} names a path that exists nowhere, and nothing ships from its "
            "directory either: this is an unauthored path, not the deliberate omission §7 #7 describes"
        )


@pytest.mark.parametrize("artifact", ["README.md", "CHANGELOG.md", "LICENSE"])
def test_release_identity_files_ship(artifact: str) -> None:
    """A person holding only the sdist must be able to tell which release they have (§11's purpose)."""
    assert any(_covered_by(e, artifact) for e in SDIST_INCLUDE), f"{artifact} is not shipped"
