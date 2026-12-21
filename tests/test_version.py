"""Version-chain tests: the number, its four homes, and the guard that keeps them agreeing.

Every "bad tree" here is a **copy** of the real one mutated in exactly one way (the same technique §10's
logging tests use), so each negative case proves the guard catches that specific break rather than proving it
can spot an empty directory. Nothing writes into the repository: mutants live under `tmp_path`, which also
keeps these tests out of the trap 34 shape where a test writes into the tree it is supposed to be checking.

The positive cases assert against the real repository, because that is the invariant CI has to hold on every
push. The `--require-tag` cases run against the real repository too, and deliberately do NOT assume the tag
exists: whether the release tag has been cut yet is a fact about the tree at the time you run this, so the test
asserts the guard's *behaviour* for whichever state it finds (trap 15 — a claim about HEAD that a later commit
invalidates).
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import check_version as cv  # noqa: E402

INIT_REL = cv.INIT_REL

# The version under test, read out of the single source of truth instead of being written out here.
#
# Hard-coding it made 18 of these tests a snapshot of one particular release: bumping `__version__` broke them
# even though every invariant they exist to protect still held. That is trap 15's shape — a value that was true
# once, asserted as though it were true always. Deriving it means a version bump stays a one-line change in
# `src/`, and these tests keep asserting the same invariants against whatever number is there.
VERSION = cv.dunder_versions((REPO / INIT_REL).read_text(encoding="utf-8"))[0]
TAG = f"v{VERSION}"

# A syntactically valid version that is deliberately NOT this one, for cases that need a wrong number.
OTHER_VERSION = "9.9.9"
OTHER_TAG = f"v{OTHER_VERSION}"


def test_the_derived_constants_are_not_themselves_drift() -> None:
    """Guard the guards.

    Several negative tests below pass by showing that `OTHER_VERSION` is absent where it should be absent. If it
    ever equals the real version, or turns up in CHANGELOG.md, those tests start passing for the wrong reason and
    nothing reports it. So the assumptions they rest on are asserted here rather than left as comments.
    """
    assert cv.is_release_version(VERSION), f"{VERSION!r} is not a PEP 440 release version"
    assert OTHER_VERSION != VERSION, "OTHER_VERSION must differ from the real version"
    listed = cv.changelog_versions((REPO / "CHANGELOG.md").read_text(encoding="utf-8"))
    assert OTHER_VERSION not in listed, (
        f"{OTHER_VERSION} appears in CHANGELOG.md ({listed}); the drift tests below would go vacuous"
    )


# ------------------------------------------------------------------ the real repository (positive)


def test_single_source_of_truth_exists_and_is_a_release_version() -> None:
    versions = cv.dunder_versions((REPO / INIT_REL).read_text(encoding="utf-8"))
    # The invariant is "exactly one, in release form" — not "it equals some number this file knows about".
    assert len(versions) == 1, f"exactly one __version__ assignment expected, found {versions}"
    assert cv.is_release_version(versions[0]), f"{versions[0]!r} is not a PEP 440 release version"


def test_pyproject_declares_dynamic_version_and_no_static_copy() -> None:
    text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    has_dynamic, static = cv.project_version_keys(text)
    assert has_dynamic, '[project] must declare dynamic = ["version"]'
    assert static == [], f"[project] carries a static version key alongside __version__: {static}"


def test_hatch_version_wiring_resolves_to_the_same_number() -> None:
    """The wiring that lets `python3 -m build` name the artifact must agree with what the package imports."""
    text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    cfg = cv.hatch_version_config(text)
    assert cv.unquote(cfg["path"]) == INIT_REL
    # Hatchling's pattern and this tool's must be the same regex, or one of them can drift into matching
    # nothing while a build still appears to succeed.
    hatch_pattern = cv.unquote(cfg["pattern"])
    init_text = (REPO / INIT_REL).read_text(encoding="utf-8")
    assert cv.dunder_versions_from(init_text, hatch_pattern) == cv.dunder_versions(init_text)
    assert re.compile(hatch_pattern).pattern == cv.VERSION_LINE.pattern


def test_version_chain_is_consistent_in_the_repository() -> None:
    assert cv.check_tree(REPO) == []


def test_check_version_script_exits_zero_on_the_repository() -> None:
    out = subprocess.run(
        [sys.executable, str(REPO / "tools/check_version.py")], capture_output=True, text=True, cwd=REPO
    )
    assert out.returncode == 0, out.stdout + out.stderr
    assert "consistent" in out.stdout


def test_every_public_surface_reports_the_same_version(settings) -> None:
    """CLI, FastAPI metadata and the OpenAPI document must all report __version__.

    These are the strings an operator uses to work out which release is running, so a surface that hard-codes
    its own number (or reads installed pip metadata — trap 29) would disagree with `import` while everything
    still looks fine.
    """
    import mptvseries_api
    from mptvseries_api.app import create_app

    version = cv.dunder_versions((REPO / INIT_REL).read_text(encoding="utf-8"))[0]
    assert mptvseries_api.__version__ == version

    app = create_app(settings)
    assert app.version == version
    assert app.openapi()["info"]["version"] == version

    # `--version` prints and exits; argparse writes it to stdout.
    out = subprocess.run(
        [sys.executable, "-m", "mptvseries_api.cli", "--version"], capture_output=True, text=True, cwd=REPO
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == f"mptvseries_api {version}"


def test_changelog_documents_the_current_version() -> None:
    version = cv.dunder_versions((REPO / INIT_REL).read_text(encoding="utf-8"))[0]
    listed = cv.changelog_versions((REPO / "CHANGELOG.md").read_text(encoding="utf-8"))
    assert version in listed


def test_require_tag_reports_whatever_the_real_tag_state_is() -> None:
    """Asserts the guard's behaviour for whichever state this tree is actually in.

    Two independent facts are being kept out of the assertion: whether this release has been tagged yet (a fact about
    HEAD that a later commit can invalidate — trap 15), and whether the tree under test has a `.git` at all
    (§9's extracted zip deliberately does not). What is asserted is the mapping from state to exit code, so the
    same test passes in the repository and inside an unpacked artifact.
    """
    code, message = cv.git_tag_state(REPO, VERSION)
    if not (REPO / ".git").exists():
        # No git here: the honest answer is "cannot check", which must NOT be reported as release drift.
        assert code == 2, message
        assert "git failed" in message
        return

    assert code in (0, 1), message
    if code == 0:
        assert "annotated" in message and VERSION in message
    else:
        assert "does not exist yet" in message or "lightweight" in message


def test_cli_returns_two_not_one_when_git_is_absent(tmp_path: Path) -> None:
    """A .git-less artifact is a consistent tree with an unrunnable tag check, not a broken release.

    This was the bug: `--require-tag` on the extracted §9 zip returned 1 ("inconsistent"), which reads as
    "this artifact is a defective release" when the true statement is "the tag half cannot run here".
    """
    tree = _mutate(tmp_path)  # no tag= -> deliberately no `git init`
    out = cv.main(["--root", str(tree), "--require-tag"])
    assert out == 2, "exit 1 would claim drift where there is only an unrunnable check"
    # Drift still outranks "cannot check": a real inconsistency must not be downgraded to 2.
    (tree / "CHANGELOG.md").write_text("# Changelog\n\n## [9.9.9] - x\n", encoding="utf-8")
    assert cv.main(["--root", str(tree), "--require-tag"]) == 1


# ------------------------------------------------------------------ mutants of the real tree (negative)


def _mutate(tmp_path: Path, *, version: str | None = None, tag: str | None = None) -> Path:
    """Copy the repository's *relevant* tracked files into tmp_path and apply one mutation.

    A copy rather than a fixture: the point is to break the real wiring in one place and see whether the guard
    notices, which requires the real wiring to be present first. `git` is deliberately absent unless asked for,
    so tag behaviour is testable without touching this repository's refs.
    """
    dest = tmp_path / "tree"
    dest.mkdir()
    for rel in ("pyproject.toml", "CHANGELOG.md", INIT_REL):
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, target)

    if version is not None:
        init = dest / INIT_REL
        text = init.read_text(encoding="utf-8")
        mutated, applied = re.compile(cv.VERSION_LINE.pattern, re.MULTILINE).subn(
            f'__version__ = "{version}"', text, count=1
        )
        # Assert the mutation actually landed. The previous form was a literal `str.replace` on the old number:
        # once the real version is something else it silently no-ops, the "mutant" keeps carrying the correct
        # version, the guard correctly finds no drift, and every negative test below passes while testing nothing.
        assert applied == 1, f"mutation target missing: no `__version__` line to rewrite in {INIT_REL}"
        if version != VERSION:
            assert mutated != text, "the version mutation was a no-op; this test would pass vacuously"
        init.write_text(mutated, encoding="utf-8")

    if tag is not None:
        subprocess.run(["git", "init", "-q", str(dest)], check=True)
        subprocess.run(["git", "-C", str(dest), "add", "-A"], check=True)
        subprocess.run(
            ["git", "-C", str(dest), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "mutant"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(dest), "-c", "user.email=t@t", "-c", "user.name=t", "tag", "-a", tag, "-m", tag],
            check=True,
        )
    return dest


# Malformed *relative to whatever the real version is*, so a bump cannot quietly turn one of these cases into a
# well-formed version: each entry keeps testing the same class of mistake (local label, `v` prefix, trailing
# space, empty value, leading zero, wrong component count).
@pytest.mark.parametrize("bad", ["1.0", f"{VERSION}+local", f"v{VERSION}", f"{VERSION} ", "", "01.1.0"])
def test_non_release_version_strings_are_rejected(tmp_path: Path, bad: str) -> None:
    tree = _mutate(tmp_path, version=bad)
    problems = cv.check_tree(tree)
    assert problems, f"{bad!r} should not pass as a release version"
    # An empty value never reaches the PEP 440 check; it fails earlier, at "no assignment matching
    # hatchling's pattern", because [^"]+ requires at least one character.
    assert any("PEP 440" in p or "matching hatchling" in p for p in problems), problems


def test_static_version_in_pyproject_is_drift(tmp_path: Path) -> None:
    tree = _mutate(tmp_path)
    py = tree / "pyproject.toml"
    text = py.read_text(encoding="utf-8").replace('dynamic = ["version"]', 'version = "9.9.9"')
    py.write_text(text, encoding="utf-8")
    problems = cv.check_tree(tree)
    assert any("two copies of one fact" in p for p in problems), problems


def test_missing_dynamic_declaration_is_drift(tmp_path: Path) -> None:
    tree = _mutate(tmp_path)
    py = tree / "pyproject.toml"
    py.write_text(py.read_text(encoding="utf-8").replace('dynamic = ["version"]', ""), encoding="utf-8")
    assert any("does not declare dynamic" in p for p in cv.check_tree(tree))


def test_wrong_hatch_path_is_drift(tmp_path: Path) -> None:
    tree = _mutate(tmp_path)
    py = tree / "pyproject.toml"
    py.write_text(
        py.read_text(encoding="utf-8").replace(f'path = "{INIT_REL}"', 'path = "src/nope/__init__.py"'),
        encoding="utf-8",
    )
    problems = cv.check_tree(tree)
    assert any("expected" in p for p in problems), problems


def test_broken_hatch_pattern_is_drift_even_though_the_line_exists(tmp_path: Path) -> None:
    """The dangerous one: __version__ is fine, the pattern silently matches nothing."""
    tree = _mutate(tmp_path)
    py = tree / "pyproject.toml"
    py.write_text(
        py.read_text(encoding="utf-8").replace(
            'pattern = \'^__version__ = "(?P<version>[^"]+)"$\'', "pattern = '^VERSION = \"(?P<version>.+)\"$'"
        ),
        encoding="utf-8",
    )
    problems = cv.check_tree(tree)
    assert any("resolves to []" in p for p in problems), problems


def test_changelog_without_a_section_for_the_version_is_drift(tmp_path: Path) -> None:
    tree = _mutate(tmp_path, version=OTHER_VERSION)
    problems = cv.check_tree(tree)
    assert any(f"no section for {OTHER_VERSION}" in p for p in problems), problems


def test_duplicate_version_assignments_are_ambiguous(tmp_path: Path) -> None:
    tree = _mutate(tmp_path)
    init = tree / INIT_REL
    init.write_text(init.read_text(encoding="utf-8") + f'\n__version__ = "{OTHER_VERSION}"\n', encoding="utf-8")
    assert any("2 `__version__` assignments" in p for p in cv.check_tree(tree))


def test_mutated_tree_without_drift_is_clean(tmp_path: Path) -> None:
    """Negative control: an unmutated copy must pass, or every failure above is just 'it broke the copy'."""
    assert cv.check_tree(_mutate(tmp_path)) == []


# ------------------------------------------------------------------ tag semantics (negative + positive)


def test_require_tag_fails_when_the_tag_is_absent(tmp_path: Path) -> None:
    tree = _mutate(tmp_path, tag=OTHER_TAG)  # a git repo, but not the tag we are asking about
    code, message = cv.git_tag_state(tree, VERSION)
    assert code == 1
    assert "does not exist yet" in message


def test_lightweight_tag_is_rejected(tmp_path: Path) -> None:
    tree = _mutate(tmp_path)
    subprocess.run(["git", "init", "-q", str(tree)], check=True)
    subprocess.run(["git", "-C", str(tree), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(tree), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "mutant"],
        check=True,
    )
    subprocess.run(["git", "-C", str(tree), "tag", TAG], check=True)  # no -a: lightweight
    code, message = cv.git_tag_state(tree, VERSION)
    assert code == 1
    assert "lightweight" in message


def test_annotated_tag_on_the_matching_commit_passes(tmp_path: Path) -> None:
    tree = _mutate(tmp_path, tag=TAG)
    code, message = cv.git_tag_state(tree, VERSION)
    assert code == 0, message


def test_tag_named_for_one_version_on_code_at_another_is_drift(tmp_path: Path) -> None:
    """A tag named for a version the tree does not carry: the tag lies about what it tags."""
    tree = _mutate(tmp_path, tag=OTHER_TAG)
    code, message = cv.git_tag_state(tree, OTHER_VERSION)
    assert code == 1
    # Derived from the real version rather than written out, so this keeps asserting "the tag disagrees with the
    # code it points at" after a bump instead of silently asserting about a release that no longer exists.
    assert f"__version__ is ['{VERSION}']" in message, message


def test_annotated_tag_created_after_a_version_bump_is_drift(tmp_path: Path) -> None:
    """Tag matches by name only; the commit it points at must carry the same number."""
    tree = _mutate(tmp_path, tag=TAG)
    init = tree / INIT_REL
    text = init.read_text(encoding="utf-8")
    mutated, applied = re.compile(cv.VERSION_LINE.pattern, re.MULTILINE).subn(
        f'__version__ = "{OTHER_VERSION}"', text, count=1
    )
    assert applied == 1 and mutated != text, "bump mutation was a no-op; this test would pass vacuously"
    init.write_text(mutated, encoding="utf-8")
    subprocess.run(["git", "-C", str(tree), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(tree), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "bumped"],
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(tree),
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "tag",
            "-a",
            "-f",
            TAG,
            "-m",
            "re-tag",
        ],
        check=True,
    )
    code, message = cv.git_tag_state(tree, VERSION)
    assert code == 1
    assert "disagree" in message


def test_require_tag_exits_two_when_there_is_no_git(tmp_path: Path) -> None:
    """Exit 2 is 'cannot check', not 'drift' — a .git-less artifact copy must not look like a broken release."""
    tree = _mutate(tmp_path)  # no tag= -> no git init
    code, message = cv.git_tag_state(tree, VERSION)
    assert code == 2
    assert "git failed" in message


def test_cli_exit_codes_distinguish_clean_drift_and_uncheckable(tmp_path: Path) -> None:
    good = _mutate(tmp_path)
    assert cv.main(["--root", str(good)]) == 0

    (good / "CHANGELOG.md").write_text("# Changelog\n\n## [9.9.9] - x\n", encoding="utf-8")
    assert cv.main(["--root", str(good)]) == 1

    assert cv.main(["--root", str(tmp_path / "does-not-exist")]) == 2


def test_check_version_is_read_only_on_the_repository() -> None:
    """Trap 21: a verification step must not dirty the tree whose cleanliness it asks you to trust."""
    tracked = ["pyproject.toml", "CHANGELOG.md", INIT_REL]
    before = {(REPO / rel).read_bytes() for rel in tracked}
    mtimes = [(REPO / rel).stat().st_mtime_ns for rel in tracked]
    subprocess.run([sys.executable, str(REPO / "tools/check_version.py"), "--require-tag"], capture_output=True)
    assert {p.read_bytes() for p in (REPO / rel for rel in tracked)} == before
    assert [(REPO / rel).stat().st_mtime_ns for rel in tracked] == mtimes
