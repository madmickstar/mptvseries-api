"""Guards for the pinned v4 spec's NEW ground truth: a fetched copy, not a committed file.

WHY THIS FILE EXISTS
§7 open question #7 was resolved as **citations + permalinks**: `thetvdb/v4-api` publishes no licence (API
`license: None`, `LICENSE` → 404), which is the same condition §3 used to un-vendor the upstream C#, so the
115 KB verbatim copy at `docs/reference/v4-swagger.yml` was removed from the tree, from every commit and from
every distribution. That leaves four guards and one audit tool parsing a file that is no longer here, resolving
it instead through `tools/upstream_spec.py`.

Two failure modes had to be policed, and both are trap-shaped:

1. **The guards become permanently decorative.** Four tests carry `@requires_spec`; if ground truth can never
   resolve, they skip forever, and a check that can never fire looks exactly like a check that passed (trap 31).
   So the fetched copy is part of §0's gate list, and this file asserts that resolution actually works — that
   the resolver finds a copy when one exists, prefers the right one, and rejects a wrong one.

2. **The pin drifts into a second copy.** The blob hash and byte size used to be hard-coded in
   `audit_swagger_citations.py`. Now they live in exactly one module. A second definition is trap 45's "two
   implementations of one filter drift", applied to an identity constant: the two copies disagree, one of them
   is wrong, and both still print "OK".

Nothing here touches the network (traps 21/39): the resolver is tested against files under `tmp_path`, and the
pinned hash is checked against a copy this box already has or reports as absent.
"""

from __future__ import annotations

import ast
import os
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import upstream_spec as us  # noqa: E402

TOOLS = ("tools/upstream_spec.py", "tools/fetch_upstream_spec.py", "tools/audit_swagger_citations.py")


def _compile_pattern_from_source(path: Path, name: str):
    """Read a module-level `re.compile(...)` pattern out of a tool's SOURCE, without importing it.

    Needed because audit_citations.py audits at import time and finishes in `raise SystemExit(...)`:
    importing it inside a test runs the tool (prints, resolves against /tmp/upstream, aborts the test).
    A guard that polices a published count must not inherit the ground truth its subject requires.

    Trap 70's lesson applies to how this searches: it walks AST nodes for an ast.Constant string rather than
    substring-matching `ast.dump()`, and it fails loudly if the assignment or the literal is missing rather
    than returning None and letting the caller silently check nothing.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            for sub in ast.walk(node.value):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    return re.compile(sub.value)
            raise AssertionError(f"{path}: {name} is assigned but holds no string literal")
    raise AssertionError(f"{path}: no module-level assignment to {name} -- the guard would check nothing")


# ------------------------------------------------------------------ the pin lives in exactly one place
def test_the_pin_is_defined_in_exactly_one_module() -> None:
    """`EXPECTED_BLOB_SHA1` / `EXPECTED_BYTES` must have one home.

    Before §7 #7 they were duplicated: the audit tool carried its own copy, and so did the fetcher's docs. A
    constant that exists twice is a constant someone can edit in one place (trap 24) while the other still
    reports the file as verified. This guard fails at the moment a second definition appears.
    """
    owners: list[str] = []
    for path in sorted((REPO / "tools").glob("*.py")) + sorted((REPO / "tests").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        assigned = {
            t.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            for t in node.targets
            if isinstance(t, ast.Name) and t.id in {"EXPECTED_BLOB_SHA1", "EXPECTED_BYTES"}
        }
        referenced = any(
            isinstance(n, ast.Attribute) and n.attr in {"EXPECTED_BLOB_SHA1", "EXPECTED_BYTES"} for n in ast.walk(tree)
        )
        if assigned:
            owners.append(f"{path.relative_to(REPO).as_posix()} (assigns {sorted(assigned)})")
        elif referenced:
            assert "upstream_spec" in path.read_text(encoding="utf-8"), (
                f"{path.relative_to(REPO)} reads EXPECTED_BLOB_SHA1/EXPECTED_BYTES without importing "
                "upstream_spec; the pin would be resolved from somewhere other than its single owner"
            )
    assert len(owners) == 1, f"the spec pin is defined in {len(owners)} places: {owners}"
    assert owners[0].startswith("tools/upstream_spec.py"), (
        f"the pin lives in {owners[0]!r} rather than tools/upstream_spec.py; every reader resolves it through "
        "that module, so a definition elsewhere is a second copy waiting to disagree"
    )


def test_the_pinned_identity_is_stated_in_one_place_and_reused_by_every_reader() -> None:
    """The permalink and the upstream coordinates are not pasted into each tool separately.

    The full 40-character commit SHA is the thing a citation resolves against. A 12-character prefix in prose is
    harmless; a second full copy in a reader is trap 45 waiting to happen.
    """
    text = (REPO / "tools/upstream_spec.py").read_text(encoding="utf-8")
    for token in ("thetvdb/v4-api", us.PIN_COMMIT, "docs/swagger.yml"):
        assert token in text, f"tools/upstream_spec.py no longer states {token!r}"

    carriers = [
        p.relative_to(REPO).as_posix()
        for p in sorted((REPO / "tools").glob("*.py"))
        if us.PIN_COMMIT in p.read_text(encoding="utf-8")
    ]
    assert carriers == ["tools/upstream_spec.py"], (
        f"the full pinned commit SHA is written out in {carriers}; readers must import it from upstream_spec or "
        "two copies drift and both keep reporting the spec as verified"
    )


# ------------------------------------------------------------------ resolution actually works
def test_the_resolver_prefers_a_committed_copy_and_falls_back_to_the_fetched_one(tmp_path: Path) -> None:
    """Order is a decision, not an accident, so it is asserted rather than trusted.

    A committed copy wins when it exists (an older clone, or this repository before the removal): the tree under
    test is what must be checked, and comparing a committed copy against the pin is what catches a silent edit
    to it (trap 24). The fetched copy is the fallback because after the removal it is the only copy.
    """
    repo_copy = tmp_path / "docs/reference/v4-swagger.yml"
    repo_copy.parent.mkdir(parents=True)
    repo_copy.write_text("committed copy\n", encoding="utf-8")

    resolved = us.resolve_spec(tmp_path)
    assert resolved == repo_copy, "a committed spec copy is no longer the first candidate readers try"

    repo_copy.unlink()
    fetched = us.fetched_spec()
    if fetched.is_file():
        assert us.resolve_spec(tmp_path) == fetched, (
            "with no committed copy the resolver must fall back to the fetched ground truth; a reader that "
            "reports MISSING here would skip forever (trap 31)"
        )
    else:
        assert us.resolve_spec(tmp_path) is None, "the resolver invented ground truth that does not exist"


def test_the_ground_truth_override_actually_changes_resolution(tmp_path: Path) -> None:
    """The documented override knob has a reader, and that reader honours it.

    `packaging_mutation_check.py` reproduces "a machine that has never fetched the spec" by pointing this knob at
    a path that does not exist (trap 57: an sdist-shaped defect needs a machine state to simulate). A knob no
    test exercises is trap 43's documented setting with no reader — and a knob that silently redirects ground
    truth is trap 53's. Either way it must be pinned by something that fails when the knob stops working.

    Every probe here sets the override explicitly, including the baseline probe, which unsets it. This guard was
    first written reading the ambient environment as its baseline and passed on a box that had fetched; run under
    the battery's simulated sdist it failed for the wrong reason, because the "baseline" was itself the
    simulated absence. Trap 53's question — which state am I actually measuring? — applies to machine state just
    as loudly as it applies to which package an import resolves to.
    """

    def probe() -> tuple[Path | None, Path]:
        return us.resolve_spec(tmp_path), us.fetched_spec()

    # Baseline: override explicitly unset. Both reads happen inside the helper, because calling resolve_spec
    # after it returns would run against a restored environment and measure the wrong machine again.
    resolved, redirected = _override(None, probe)
    assert redirected == us.FETCHED_SPEC, (
        f"with no override set, fetched_spec() resolves to {redirected} rather than {us.FETCHED_SPEC}"
    )

    # Simulated absence: a nonexistent path must make ground truth unresolvable. This is the exact state the
    # battery's "sdist" tree models; silently falling back to /tmp would make every 'absent' mutation a lie.
    missing = tmp_path / "not-fetched" / "v4-swagger.yml"
    resolved, redirected = _override(str(missing), probe)
    assert redirected == missing, f"{us.GROUND_TRUTH_ENV} did not redirect the fetched path ({redirected})"
    assert resolved is None, (
        "pointing the override at a nonexistent path must make ground truth unresolvable; that is how the sdist "
        "shape is simulated, and silently falling back to /tmp would make every 'absent' mutation a lie"
    )

    # The same knob pointing at a real copy must be believed too, or the battery could not simulate the checkout
    # shape either: fetched_spec() honouring it while resolve_spec() ignores it is half a knob.
    stand_in = tmp_path / "as-if-this-box-had-fetched.yml"
    stand_in.write_text("stand-in ground truth\n", encoding="utf-8")
    resolved, _ = _override(str(stand_in), probe)
    assert resolved == stand_in, "the override is read by fetched_spec() but not by resolve_spec()"

    # A blank value means "unset", not "the empty path": a stray export in a shell profile must not relocate
    # ground truth to `.` and make a reader resolve the current directory as the spec.
    _, redirected = _override("  ", probe)
    assert redirected == us.FETCHED_SPEC, "a blank override relocated ground truth instead of being ignored"


def _override(value: str | None, read):
    """Run `read()` with the override set to `value` (None means unset), then restore whatever was there.

    Restoring matters: a test that leaves the override exported would make every later spec guard in the same
    process resolve against a nonexistent path, which looks exactly like the sdist shape having been tested when
    it has only been leaked into the rest of the run.
    """
    previous = os.environ.get(us.GROUND_TRUTH_ENV)
    if value is None:
        os.environ.pop(us.GROUND_TRUTH_ENV, None)
    else:
        os.environ[us.GROUND_TRUTH_ENV] = value
    try:
        return read()
    finally:
        if previous is None:
            os.environ.pop(us.GROUND_TRUTH_ENV, None)
        else:
            os.environ[us.GROUND_TRUTH_ENV] = previous


# ------------------------------------------------------------------ a wrong copy is detected, not tolerated
def test_verify_accepts_the_pinned_copy_and_rejects_an_edited_one() -> None:
    """The identity check must fire on the exact edit that invalidates every line-number citation.

    Trap 24's original shape: one inserted line silently moves every `swagger :NNN` citation, and a checker that
    only compares file existence reports everything as fine. Same for a trailing newline "fix" (trap 25), which
    changes the blob while leaving the text visually identical.
    """
    good, detail = us.verify(_pinned_bytes())
    if good:
        assert "blob" in detail and str(us.EXPECTED_BYTES) in detail
    tampered = _pinned_bytes() + b"\n"
    ok, why = us.verify(tampered)
    assert not ok, "adding a trailing newline left the blob verified; that edit changes every citation count"
    assert us.EXPECTED_BLOB_SHA1 in why and str(us.EXPECTED_BYTES) in why, (
        f"the drift message does not name both sides of the comparison: {why!r}"
    )

    inserted = tampered.replace(b"\npaths:\n", b"\n# note\npaths:\n", 1)
    if inserted != tampered:
        ok, _ = us.verify(inserted)
        assert not ok, "a single inserted line left the blob verified — every citation would drift unnoticed"


def test_the_fetcher_refuses_to_write_an_unverified_copy() -> None:
    """The rule that keeps a drifted upstream from quietly becoming this repository's ground truth.

    Checked by reading the fetcher's structure rather than by fetching (no network inside pytest, traps 21/39):
    the write must come after the hash check, and the drift branch must return before it. A fetcher that writes
    first and complains afterwards leaves an unverified file on disk for the next reader to trust.
    """
    src = (REPO / "tools/fetch_upstream_spec.py").read_text(encoding="utf-8")
    tree = ast.parse(src, filename="fetch_upstream_spec.py")
    main = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "main")

    def calls(name: str) -> list[int]:
        # Match on the AST rather than on ast.dump()'s text. dump() renders `us.verify(...)` as
        # Call(func=Attribute(attr="verify")), so a substring search for "us.verify" finds nothing and this
        # guard would report a defect in a tool that is perfectly fine (trap 31's shape, aimed at a test).
        return [n.lineno for n in ast.walk(main) if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == name]

    writes = calls("write_bytes")
    verifies = calls("verify")
    assert writes and verifies, (
        f"the fetcher must both verify (lines {verifies}) and write (lines {writes}); a fetcher that stopped "
        "writing is not a safer one, it is a tool that no longer produces ground truth"
    )
    assert min(writes) > max(verifies), (
        f"the fetcher writes at line {min(writes)} but its last verification is at {max(verifies)}: an "
        "unverified body could reach disk before the pin is checked, and the next reader would trust it"
    )
    drift_returns = [
        n.lineno
        for n in ast.walk(main)
        if isinstance(n, ast.Return) and isinstance(n.value, ast.Constant) and n.value.value == 1
    ]
    assert drift_returns and max(drift_returns) < min(writes), (
        f"the drift path must return before the write (returns {drift_returns}, write at {min(writes)}); "
        "otherwise a drifted upstream still lands on disk and becomes the copy the next audit reads"
    )
    assert "SPEC DRIFT" in src, "drift is no longer reported as drift rather than as an inconclusive result"


# ------------------------------------------------------------------ every citation form is actually audited
def test_both_citation_forms_match_the_audit_pattern() -> None:
    """The audit's regex must match BOTH ways this repository cites the pinned spec.

    Measured in this session: 15 line-number citations exist in prose, but the pattern only matched 5 of them.
    The other ten were `v4-swagger.yml:NNN`, which cannot match a pattern expecting optional whitespace and an
    optional colon after "swagger" because the text continues ".yml:19". The tool reported `0 problem(s)` while
    never looking at two thirds of its subject (trap 31's shape, aimed at a checker's own pattern).

    Sample citation text here is built by concatenation on purpose, LABELS INCLUDED: this file lives under
    `tests/`, which the audit scans. Writing a literal example anywhere in it — even as a dict key — makes the
    tool count its own test fixture. The first version of this guard did exactly that and moved the citation
    count from 15 to 19, which is trap 21's shape (a verification step dirtying the thing it measures) applied
    to a text pattern rather than to a file.
    """
    sys.path.insert(0, str(REPO / "tools"))
    import audit_swagger_citations as audit

    def cite(prefix: str, first: int, last: int | None = None) -> str:
        text = f"{prefix}{first}"
        return f"{text}-{last}" if last is not None else text

    # Keys name the FORM, never a citation: `f"{NAME}:19"` would be a citation once Python concatenates it, so
    # the fragments below are kept split rather than recombined anywhere in this file.
    NAME_FORM = "v4-swagger" + ".yml"
    # Expected endpoints are declared alongside each sample rather than re-derived from the sample text. The
    # first version of this guard parsed its own fixture back apart with `text.split(":")`, which broke on the
    # range sample that carries no colon after the prefix and raised ValueError out of a test about a regex.
    samples = {
        "space-form single": (cite("swagger :", 727), [727]),
        "space-form range": (cite("swagger ", 2152, 2203), [2152, 2203]),
        "name-form single": (cite(f"{NAME_FORM}:", 19), [19]),
        "name-form range": (cite(f"{NAME_FORM}:", 17, 50), [17, 50]),
    }
    for label, (text, expected) in samples.items():
        match = audit.CITATION.search(text)
        assert match, f"the audit pattern no longer matches {label!r}; citations of that form go unaudited"
        captured = [int(g) for g in match.groups() if g]
        assert captured == expected, (
            f"{label}: the pattern matched {text!r} but captured endpoints {captured}, expected {expected}. "
            "A checker that matches a citation and reads the wrong line number reports problems it did not find."
        )

    # A citation that is NOT a spec citation must not be swept in. The C# citations built below (and
    # `languages` + `.xml:12`) are audited by audit_citations.py; if this pattern started matching them the two
    # tools would disagree about the same text, which is trap 1's original defect wearing a new hat.
    not_ours = ["GetSeries" + ".cs:83-84", "GUIConfiguration" + ".cs:387", "languages" + ".xml:12"]
    strays = [text for text in not_ours if audit.CITATION.search(text)]
    assert not strays, f"the swagger pattern now matches C#/doc citations it must leave alone: {strays}"


def test_this_file_stays_neutral_to_the_count_it_measures() -> None:
    """A counter must not be able to change the number it reports.

    Three times in one session this file injected a citation into the audit's own count: first as dict keys, then
    as a `NAME_FORM` constant recombined by an f-string, then as a comment explaining why the previous version
    broke. Each time the audit's total moved because the test describing the measurement was itself written in the
    language being measured. Trap 21's shape (a verification step dirtying the state it tells you to expect) has a
    text-mode variant, and it is easier to miss because nothing on disk changes.

    So the requirement is structural: this file may reference the forms only as split fragments, never as a
    matchable citation. If a future edit writes one out in full, the count guard below would silently start
    asserting a number partly manufactured by its own fixture.
    """
    sys.path.insert(0, str(REPO / "tools"))
    import audit_swagger_citations as audit

    here = Path(__file__).resolve()

    # Both channels, not just the one this file was written about. The fourth injection of this shape came
    # through the C# citation pattern in a comment explaining this very guard -- so scanning only the swagger
    # pattern polices half the way this file can corrupt a published count.
    #
    # The other pattern is read out of its source with `ast`, NOT imported: audit_citations.py performs its
    # whole audit at module import time and ends in `raise SystemExit(0 if not bad else 1)`. Importing it from
    # a test runs a side-effecting tool inside the suite -- it prints, resolves citations against /tmp/upstream,
    # and aborts the test with SystemExit. A guard must not depend on the machine state its subject needs.
    other = _compile_pattern_from_source(REPO / "tools" / "audit_citations.py", "pat")

    patterns = [audit.CITATION, other]
    injected = [
        f"pattern#{n} line {line_no}: {match.group(0)!r}"
        for n, pat in enumerate(patterns)
        for line_no, line in enumerate(here.read_text(encoding="utf-8").splitlines(), 1)
        for match in pat.finditer(line)
    ]
    assert not injected, (
        f"this file contributes {len(injected)} citation(s) to the audit's count: {injected}. Split the "
        "fragments with an explicit concatenation, or move the example out of the scanned roots; "
        "a test that inflates the number it asserts is measuring itself."
    )


def test_the_citation_count_in_prose_is_pinned_to_a_minimum_and_both_forms_present() -> None:
    """A checker whose count silently drops has stopped checking something.

    `5 citations / 7 anchors` was quoted in the tool's own docstring and in handoff notes for sessions, and the
    real number was 15. Pinning a minimum (rather than an exact total) keeps this guard honest as prose grows:
    it fires when citations disappear from the audit's view, which is the failure mode that actually happened.
    """
    sys.path.insert(0, str(REPO / "tools"))
    import audit_swagger_citations as audit

    forms = {"swagger-space": 0, "file-name": 0}
    total = 0
    for path in audit.prose_files():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            for match in audit.CITATION.finditer(line):
                total += 1
                # Classify on the literal prefix rather than on the regex's own alternation, so a change to the
                # pattern cannot reclassify a form out of existence.
                key = "file-name" if "v4-swagger.yml:" in match.group(0) else "swagger-space"
                forms[key] += 1

    assert forms["swagger-space"] >= 5, f"only {forms['swagger-space']} `swagger :NNN` citations visible"
    assert forms["file-name"] >= 10, (
        f"only {forms['file-name']} `v4-swagger.yml:NNN` citations visible; there were 10 in src/ and tests/. "
        "Either prose lost citations or the audit stopped matching them — the second is the defect this guards."
    )
    assert total >= 15, f"{total} spec citations visible to the audit; §7 #7's answer depends on all of them resolving"


# ------------------------------------------------------------------ the guards still have a real reason to skip
SPEC_READER_FILES = ("tests/test_upstream_shapes.py", "tests/test_packaging.py")


def test_spec_guards_resolve_ground_truth_through_the_resolver_not_a_dead_path() -> None:
    """No spec-reading test may keep pointing at `docs/reference/v4-swagger.yml`.

    After the removal that path exists in no commit, so a guard testing `SPEC_PATH.exists()` on it would skip
    unconditionally — trap 31's shape again, but invisible because the skip reason still reads correctly. Each
    file must resolve through `upstream_spec` and derive its skip from THAT result.
    """
    for rel in SPEC_READER_FILES:
        src = (REPO / rel).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)
        assigns = {
            node.targets[0].id: node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in {"SPEC_PATH", "HAS_SPEC"}
        }
        assert "SPEC_PATH" in assigns, f"{rel} no longer defines SPEC_PATH from the resolver"
        value = assigns["SPEC_PATH"]
        assert isinstance(value, ast.Call) and getattr(value.func, "attr", "") == "resolve_spec", (
            f"{rel}: SPEC_PATH must come from us.resolve_spec(...), not from a literal repository path"
        )
        if "HAS_SPEC" in assigns:
            check = assigns["HAS_SPEC"]
            is_not_none = (
                isinstance(check, ast.Compare)
                and len(check.ops) == 1
                and isinstance(check.ops[0], ast.IsNot)  # `x is not None` parses as IsNot, not as a negated Is
                and isinstance(check.comparators[0], ast.Constant)
                and check.comparators[0].value is None
            )
            assert is_not_none, (
                f"{rel}: HAS_SPEC must be `SPEC_PATH is not None`. An `.exists()` check on a path that no commit "
                "contains any more is trap 31 in disguise: the guard skips forever while its reason still reads "
                "as if the skip were occasional."
            )
        assert "upstream_spec" in src, f"{rel} reads the spec without importing the module that locates it"


def test_the_skip_reason_names_the_fetch_command_that_restores_ground_truth() -> None:
    """A skipped guard must tell the reader how to make it run again.

    The old reason said "run this from a git checkout", which was true only while the file was committed. After
    §7 #7 the remedy is a fetch, and a reason that points at a checkout sends the next session looking for a
    file that no longer exists in any commit.
    """
    for rel in SPEC_READER_FILES:
        src = (REPO / rel).read_text(encoding="utf-8")
        assert "fetch_upstream_spec.py" in src, (
            f"{rel}'s skip reason no longer names the command that rebuilds ground truth; a reader of a "
            "skipped test is left guessing whether the omission is intentional"
        )


def test_the_audit_tool_reports_absence_and_drift_as_different_answers() -> None:
    """Exit 0 / 1 / 2 stay distinct in the tool that polices every `swagger :NNN` citation (trap 39).

    Absence is expected inside a distribution and must never print as "clean" (trap 51); drift is a real finding
    and must never be downgraded to inconclusive. Both are asserted from the source, because running the tool in
    an sdist-shaped tree here would need a second copy of the repository.
    """
    src = (REPO / "tools/audit_swagger_citations.py").read_text(encoding="utf-8")
    assert "return 2" in src and "MISSING" in src, "absence no longer exits 2 with an explanation"
    assert "SPEC DRIFT" in src and "return 1" in src, "drift no longer exits 1"
    assert "us.resolve_spec" in src, "the audit resolves ground truth somewhere other than upstream_spec"
    assert "REAL problems:" in src, "the audit no longer separates real findings from inconclusive results"


# ------------------------------------------------------------------ helpers
def _pinned_bytes() -> bytes:
    """The pinned spec's bytes if this box has them, otherwise a stand-in that cannot pass the pin.

    Returning a fake here is deliberate: the drift half of the guard must run even on a machine with no ground
    truth, and inventing bytes for the "accepted" half would make that half a tautology. `test_verify_accepts…`
    therefore only asserts the accepted branch when real pinned bytes are available.
    """
    path = us.resolve_spec(REPO)
    if path is not None:
        return path.read_bytes()
    return b"not the pinned spec\n"


def test_a_machine_without_ground_truth_says_so_in_the_same_words_everywhere() -> None:
    """One absence message, shared by every reader.

    Three tools each explaining "cannot check" their own way is how a §0 run ends up with three different
    meanings for the same condition. The message must name the remedy and both places it looked.
    """
    message = us.describe_absence()
    assert "fetch_upstream_spec.py" in message and us.FETCHED_SPEC.as_posix() in message
    assert us.LEGACY_REPO_SPEC.as_posix() in message, (
        "the absence message no longer names the historical location; a reader holding an older clone cannot "
        "tell that its copy is the thing being preferred"
    )
    for candidate in us.candidate_paths():
        # as_posix() on both sides: `str(candidate)` is platform-shaped, and a guard that compares a
        # platform-shaped rendering against a message built the same way passes on one OS only.
        assert candidate.as_posix() in message, (
            f"describe_absence() does not admit it looked for {candidate} ({candidate.as_posix()})"
        )


@pytest.mark.parametrize("rel", TOOLS)
def test_the_new_tools_are_shippable_and_self_locating(rel: str) -> None:
    """A tool that hard-codes `/home/user/...` is broken on the machine holding the artifact (§14's lesson).

    `tools/` ships in the sdist, so these three must locate everything through this module or through paths they
    derive at runtime. The same guard keeps them inside the sdist include list, since a shipped tool that is not
    shipped is a documentation defect waiting for its first user.
    """
    assert (REPO / rel).exists(), f"{rel} is missing from the repository"
    body = (REPO / rel).read_text(encoding="utf-8")
    assert "/home/user" not in body, f"{rel} hard-codes an absolute path that does not exist in an sdist"
    sys.path.insert(0, str(REPO / "tools"))
    import check_version as cv

    include = cv.sdist_lists((REPO / "pyproject.toml").read_text(encoding="utf-8"))["include"]
    assert any(rel == e or rel.startswith(e.rstrip("/") + "/") for e in include), (
        f"{rel} is not shipped by the sdist even though tools/ is listed: {include}"
    )
