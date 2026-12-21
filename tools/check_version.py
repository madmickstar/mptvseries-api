"""The version drift guard: one number, four places that must agree about it.

`src/mptvseries_api/__init__.py::__version__` is the single source of truth. Everything else about a release
is derived from it, and every one of those derivations can silently break on its own:

    __version__  ->  pyproject `dynamic = ["version"]` + [tool.hatch.version]   (the built manifest)
                 ->  CHANGELOG.md section heading                                (what the release claims)
                 ->  git tag vX.Y.Z                                             (what identifies the release)

A static `version = "0.1.0"` in `[project]` alongside `__version__` is two copies of one fact, and they drift
the first time someone bumps only one of them — the wheel then advertises a version the imported package
disagrees with. Trap 29's shape (a snapshot read as current state) with no cached install involved.

So this tool checks the chain rather than the number:

  1. `__version__` exists, on exactly one line, in the shape hatchling's pattern expects, and is a valid
     PEP 440 release version.
  2. `[project]` declares `dynamic = ["version"]` and carries **no** static `version = ...` key.
  3. `[tool.hatch.version]` points at a file that exists and whose pattern actually matches the real line.
     A wiring typo here builds a wheel with a version hatchling guessed from somewhere else.
  4. CHANGELOG.md has a section for this exact version, and no section for a version that does not exist.
  5. With `--require-tag`: an annotated tag `vX.Y.Z` exists and points at a commit whose `__version__` is
     X.Y.Z. Run it *before* tagging to be told the tag is missing, and after to prove the tag landed on the
     right commit.

Exit codes: 0 = chain consistent, 1 = drift found, 2 = cannot check (missing file, no git). Exit 2 is a
deliberate signal, not a crash — see traps 10/19 about reading exit codes on purpose.

Read-only by design (trap 21): this tool never writes a tracked file, so §0 can run it without dirtying the
"expect a clean tree" check it just asked you to trust. `--root` points it at an extracted artifact instead of
the repository, which is how a build's version gets verified without installing anything (trap 35).
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

# The same pattern hatchling uses (pyproject.toml [tool.hatch.version]). Kept here so a mismatch between the
# two is itself detectable: if this regex stops matching, hatchling's does too, and the build silently loses
# its version.
VERSION_LINE = re.compile(r'^__version__ = "(?P<version>[^"]+)"$')

# PEP 440 release form, restricted: no local version labels and no pre/post/dev suffixes. A release tag must
# be comparable by `packaging.version`; "1.0.0-poc" or "1.0.0+local" is not a release version.
RELEASE_VERSION = re.compile(
    r"""^
    (?P<major>0|[1-9]\d*)
    \.(?P<minor>0|[1-9]\d*)
    \.(?P<patch>0|[1-9]\d*)
    (?:
        (?P<pre_l>\.?(?:a|b|rc))\.?(?P<pre_n>0|[1-9]\d*)
      | (?P<post_l>-(?:post|\.r|-r))(?P<post_n>0|[1-9]\d*)
    )?$
    """,
    re.VERBOSE,
)

ROOT = Path(__file__).resolve().parent.parent
INIT_REL = "src/mptvseries_api/__init__.py"


def dunder_versions(init_text: str) -> list[str]:
    """Every `__version__ = "..."` assignment found in the module source."""
    return [m.group("version") for line in init_text.splitlines() if (m := VERSION_LINE.match(line))]


def is_release_version(value: str) -> bool:
    return RELEASE_VERSION.match(value) is not None


def section_body(pyproject_text: str, header: str) -> list[str]:
    """Lines belonging to one TOML table, stopping at the next table header.

    Deliberately not a TOML parser: what we need to detect is *where a key physically lives*, which a parsed
    dict flattens away. `[project]` having a `version` key and `[tool.hatch.metadata]` having one mean very
    different things here.
    """
    lines: list[str] = []
    inside = False
    for raw in pyproject_text.splitlines():
        stripped = raw.strip()
        if stripped.startswith("["):
            inside = stripped == header
            continue
        if inside:
            lines.append(raw)
    return lines


def unquote(value: str) -> str:
    """Strip the TOML string quotes, single or double.

    `[tool.hatch.version]`'s pattern is written with **single** quotes because it contains `"`. Stripping only
    `"` leaves a leading `'` glued to the regex, which compiles fine and matches nothing — a checker that
    reports "pattern resolves to []" about wiring that demonstrably builds the right wheel.
    """
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def project_version_keys(pyproject_text: str) -> tuple[bool, list[str]]:
    """(declares dynamic version, static `version = ...` keys found in [project])."""
    body = section_body(pyproject_text, "[project]")
    # A comment line inside the table can contain the word `version` — pyproject.toml's own comment about why this key
    # is absent mentions `version = "…"`. Skip comments before looking for keys or a commented-out key reads as
    # a static declaration.
    code = [ln for ln in body if not ln.strip().startswith("#")]
    static = [ln.strip() for ln in code if re.match(r"^\s*version\s*=", ln)]
    # `dynamic` can be written on one line or wrapped across several, so join the table's lines before looking,
    # and do not anchor: after joining there is only one "line" left to anchor against.
    joined = " ".join(ln.strip() for ln in code)
    has_dynamic = bool(re.search(r"\bdynamic\s*=\s*\[[^\]]*\"version\"[^\]]*\]", joined))
    return has_dynamic, static


def hatch_version_config(pyproject_text: str) -> dict[str, str]:
    body = section_body(pyproject_text, "[tool.hatch.version]")
    out: dict[str, str] = {}
    for ln in body:
        m = re.match(r"^\s*(path|pattern)\s*=\s*(.*)$", ln)
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out


def sdist_lists(pyproject_text: str) -> dict[str, list[str]]:
    """`include` / `exclude` entries declared for the sdist target.

    Same reason this file does not use a TOML parser elsewhere: the fact worth checking is *what the build
    declares*, and it has to stay readable on Python 3.10 (CI's oldest matrix entry), where `tomllib` does
    not exist. Lists are read across wrapped lines because a long `include` wraps.
    """
    body = section_body(pyproject_text, "[tool.hatch.build.targets.sdist]")
    code = [ln for ln in body if not ln.strip().startswith("#")]
    joined = " ".join(ln.strip() for ln in code)
    out: dict[str, list[str]] = {}
    for key in ("include", "exclude"):
        m = re.search(rf"\b{key}\s*=\s*\[([^\]]*)\]", joined)
        if not m:
            out[key] = []
            continue
        out[key] = [unquote(item) for item in m.group(1).split(",") if item.strip()]
    return out


def changelog_versions(changelog_text: str) -> list[str]:
    """Versions named by `## [X.Y.Z]` / `## X.Y.Z` headings (Unreleased excluded)."""
    found = []
    for raw in changelog_text.splitlines():
        m = re.match(r"^##\s+\[?(?P<v>[0-9][^\]\s]*)\]?", raw)
        if m and m.group("v").lower() != "unreleased":
            found.append(m.group("v"))
    return found


def check_tree(root: Path) -> list[str]:
    """Every inconsistency between the version's four homes. Empty list means the chain is consistent."""
    problems: list[str] = []

    init_path = root / INIT_REL
    if not init_path.is_file():
        return [f"missing {INIT_REL} — cannot establish the single source of truth"]

    versions = dunder_versions(init_path.read_text(encoding="utf-8"))
    if not versions:
        return [f'{INIT_REL}: no `__version__ = "..."` line matching hatchling\'s pattern']
    if len(versions) > 1:
        return [f"{INIT_REL}: {len(versions)} `__version__` assignments: {versions} — which one is the release?"]

    version = versions[0]
    if not is_release_version(version):
        problems.append(f"{INIT_REL}: __version__ = {version!r} is not a PEP 440 release version")

    pyproject_path = root / "pyproject.toml"
    if not pyproject_path.is_file():
        problems.append("missing pyproject.toml")
    else:
        text = pyproject_path.read_text(encoding="utf-8")
        has_dynamic, static = project_version_keys(text)
        if static:
            problems.append(
                "pyproject [project] declares a static version while __version__ also exists — two copies of "
                f"one fact ({static[0]!r} vs __version__ = {version!r}). Drop the static one."
            )
        if not has_dynamic:
            problems.append('pyproject [project] does not declare dynamic = ["version"]')

        cfg = hatch_version_config(text)
        if not cfg:
            problems.append("pyproject has no [tool.hatch.version] section, so the version is not wired")
        else:
            raw_path = unquote(cfg.get("path", ""))
            if raw_path != INIT_REL:
                problems.append(f"[tool.hatch.version] path = {raw_path!r}, expected {INIT_REL!r}")
            elif not (root / raw_path).is_file():
                problems.append(f"[tool.hatch.version] path {raw_path!r} does not exist")
            raw_pattern = unquote(cfg.get("pattern", ""))
            if not raw_pattern:
                problems.append("[tool.hatch.version] has no pattern")
            else:
                try:
                    matches = dunder_versions_from(init_path.read_text(encoding="utf-8"), raw_pattern)
                except re.error as exc:
                    problems.append(f"[tool.hatch.version] pattern is not valid regex: {exc}")
                else:
                    if matches != [version]:
                        problems.append(
                            f"[tool.hatch.version] pattern resolves to {matches}, but __version__ is {version!r} "
                            "— hatchling would build a different version than the package reports"
                        )

    changelog_path = root / "CHANGELOG.md"
    if not changelog_path.is_file():
        problems.append("missing CHANGELOG.md — a release with no record of what it contains")
    else:
        listed = changelog_versions(changelog_path.read_text(encoding="utf-8"))
        if version not in listed:
            problems.append(f"CHANGELOG.md has no section for {version} (sections found: {listed or 'none'})")

    return problems


def dunder_versions_from(text: str, pattern: str) -> list[str]:
    compiled = re.compile(pattern, re.MULTILINE)
    return [m.group("version") for m in compiled.finditer(text) if "version" in (m.groupdict() or {})]


def git_tag_state(root: Path, version: str) -> tuple[int, str]:
    """(code, message) for the tag check. code: 0 ok, 1 drift, 2 cannot check."""
    tag = f"v{version}"
    try:
        listed = subprocess.run(["git", "-C", str(root), "tag", "-l", tag], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return 2, f"--require-tag: git unavailable ({exc})"
    if listed.returncode != 0:
        return 2, f"--require-tag: git failed: {listed.stderr.strip() or 'is this a git repository?'}"
    if tag not in listed.stdout.split():
        return 1, f"--require-tag: tag {tag} does not exist yet — `git tag -a {tag} -m ...`"

    # Annotated vs lightweight is decided by the object type behind the ref, measured on this box: `git show
    # --format=%D refs/tags/vX` prints `tag: vX` for BOTH kinds (a lightweight tag's %D decoration list includes
    # its own name), so looking for "tag: vX" reports a lightweight tag as annotated. `cat-file -t` is the
    # discriminator: an annotated tag is its own object (`tag`), a lightweight tag is just another name for the
    # commit (`commit`).
    kind = subprocess.run(
        ["git", "-C", str(root), "cat-file", "-t", f"refs/tags/{tag}"], capture_output=True, text=True, timeout=30
    )
    if kind.returncode != 0:
        return 2, f"--require-tag: cannot read {tag}: {kind.stderr.strip()}"
    if kind.stdout.strip() != "tag":
        return 1, f"--require-tag: {tag} is a lightweight tag; releases are annotated (`git tag -a`)"

    # ^{commit} dereferences the tag object to the commit it labels. Without it, a tag pointing at another tag
    # would be read as whatever that one carried.
    at_tag = dunder_versions(init_at_ref(root, f"refs/tags/{tag}^{{commit}}"))
    if at_tag != [version]:
        return 1, (
            f"--require-tag: {tag} points at a commit whose __version__ is {at_tag}, not {version!r} "
            "— the tag and the code it tags disagree"
        )
    return 0, f"tag {tag} exists (annotated) and its commit carries __version__ = {version!r}"


def init_at_ref(root: Path, ref: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(root), "show", f"{ref}:{INIT_REL}"], capture_output=True, text=True, timeout=30
    )
    if out.returncode != 0:
        return ""
    return out.stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="check_version.py",
        description="Assert that __version__, pyproject, CHANGELOG.md and the release tag agree.",
    )
    parser.add_argument("--root", default=str(ROOT), help="tree to check (default: this repository)")
    parser.add_argument(
        "--require-tag",
        action="store_true",
        help="also assert an annotated vX.Y.Z tag exists and points at the matching commit",
    )
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"check_version: {root} is not a directory", file=sys.stderr)
        return 2

    problems = check_tree(root)
    for problem in problems:
        print(f"DRIFT: {problem}")

    tag_code = 0
    if args.require_tag:
        versions = dunder_versions((root / INIT_REL).read_text(encoding="utf-8")) if not problems else []
        if len(versions) != 1:
            print("DRIFT: --require-tag needs exactly one __version__ to compare against", file=sys.stderr)
            return 1
        tag_code, message = git_tag_state(root, versions[0])
        if tag_code != 0:
            print(f"{'DRIFT' if tag_code == 1 else 'ERROR'}: {message}", file=sys.stderr)

    shown = (dunder_versions((root / INIT_REL).read_text(encoding="utf-8")) or ["?"])[0]

    # Drift outranks "cannot check": a definite inconsistency is a failure even if the tag could not be read.
    if problems or tag_code == 1:
        print(f"VERSION CHAIN: inconsistent (checked __version__={shown}, pyproject, CHANGELOG.md)")
        return 1

    # But "the tree is consistent and git simply is not here" is exit 2, not 1. §9's extracted zip has no .git,
    # and reporting that as release drift would read as "this artifact is a broken release" when the honest
    # answer is "the tag half of the check cannot run in a .git-less copy".
    if tag_code == 2:
        print(
            f"VERSION CHAIN: consistent for {shown} across __version__, pyproject, CHANGELOG.md — "
            "tag check not performed"
        )
        return 2

    extra = " + tag" if args.require_tag else ""
    print(f"VERSION CHAIN: consistent — {shown} across __version__, pyproject, CHANGELOG.md{extra}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
