"""Audit *bare* `:NNN` continuation citations (the ones that inherit a filename from earlier text).

My earlier audit only matched `Name.cs:NNN`. In docs/route-map.md many citations are written as
`:203`, `:166-168`, `:35-39` etc, inheriting the file named earlier in the same section. Those were
never checked and several are wrong.

Resolution rule used here: walk backwards from the citation to the most recent explicit
`Name.cs[:...]` mention in the same markdown block/paragraph chain, or an explicit heading like
"From `DB Classes/DBOnlineMirrors.cs`:". Report the inherited file + what the cited lines contain.

>>> DEMO ONLY -- DO NOT ACT ON ITS OUTPUT. <<<
That inheritance rule is exactly the bug: it assigns swagger citations (written `swagger :727`, not
`SomeFile.cs:727`) and cross-file table cells to the wrong file. On the current tree it prints
"bare citations found: 54 / problematic: 8", and ALL EIGHT are false positives (trap 1). A previous
session nearly "fixed" them, which would have corrupted correct citations.
Use tools/audit_citations.py to look for real defects (it reports 0). This file is kept verbatim
only so the failure mode stays reproducible rather than folklore.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
UP = Path("/tmp/upstream")
NAMES = sorted(p.stem for p in UP.glob("*.cs"))
ALT = "|".join(re.escape(n) for n in sorted(NAMES, key=len, reverse=True))
EXPLICIT = re.compile(rf"\b({ALT})\.cs")
BARE = re.compile(r"(?<![\w.]):(\d{2,4})(?:\s*[\u2013\u2014\u2011-]\s*(\d{2,4}))?")

CACHE: dict[str, list[str]] = {}


def lines_of(name: str) -> list[str]:
    if name not in CACHE:
        CACHE[name] = (UP / f"{name}.cs").read_bytes().decode("utf-8-sig").replace("\r\n", "\n").splitlines()
    return CACHE[name]


def main() -> int:
    # Was a hard-coded absolute path to this box, so the tool crashed with FileNotFoundError everywhere else
    # -- including inside any extracted artifact. Resolve it from the repository root instead.
    doc = REPO / "docs" / "route-map.md"
    if not doc.exists():
        print(f"MISSING {doc} -- nothing to audit. Exit 2 = not checked, NOT 'checked and clean'.")
        return 2
    if not NAMES:
        # The trap this file exists to demonstrate is a WRONG ATTRIBUTION, not an absence. If /tmp/upstream
        # is missing, NAMES is empty, EXPLICIT matches nothing, every bare citation is skipped, and the tool
        # prints "found: 0 / problematic: 0" -- strictly more reassuring than the 54/8 it is supposed to
        # reproduce. A demo that silently reports a clean result when it audited nothing is trap 31's shape.
        print(
            f"MISSING {UP} -- no .cs names, so no citation could be attributed and nothing was audited.\n"
            "  Rebuild it: python3 tools/fetch_upstream.py\n"
            "  Exit 2 = not checked, NOT 'checked and clean'."
        )
        return 2
    text = doc.read_text(encoding="utf-8").splitlines()

    current: str | None = None
    findings: list[tuple[int, str, int, int, str, str]] = []

    for ln, raw in enumerate(text, 1):
        # A section boundary resets the inherited file.
        if raw.startswith("#"):
            current = None
        m = EXPLICIT.search(raw)
        if m:
            current = m.group(1)
        if not current or "```" in raw:
            continue
        n_lines = len(lines_of(current))
        for bm in BARE.finditer(raw):
            a = int(bm.group(1))
            b = int(bm.group(2)) if bm.group(2) else a
            src = lines_of(current)
            if a <= n_lines:
                content = " / ".join(x.strip() for x in src[a - 1 : min(n_lines, b)])[:110]
            else:
                content = "(out of range)"
            blank = a <= n_lines and not "".join(src[a - 1 : b]).strip()
            oor = a > n_lines or b > n_lines
            findings.append((ln, current, a, b, "OOR" if oor else ("BLANK" if blank else "ok"), content))

    print(f"bare citations found: {len(findings)}")
    bad = [f for f in findings if f[4] != "ok"]
    print(f"problematic: {len(bad)}\n")
    for ln, name, a, b, flag, content in findings:
        mark = "!!" if flag != "ok" else "  "
        rng = f":{a}-{b}" if a != b else f":{a}"
        print(f"{mark} route-map.md:{ln}  inherits {name}.cs{rng:<12} [{flag:<5}] {content}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
