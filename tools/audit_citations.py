"""Audit explicit `file.cs:NNN` citations in src/, tests/ and docs/ against the pinned upstream.

This is the trustworthy citation checker. It only resolves citations that name their own file
(e.g. `OnlineAPI.cs:463-464`), so it never mis-attributes a bare `:NNN` the way
audit_bare_citations_demo.py does.

Ground truth requires /tmp/upstream/ to exist (23 extracted .cs blobs). Recreate it with the
two-command recipe at the bottom of docs/reference/upstream-csharp.md, or just run
`python3 tools/fetch_upstream.py`.

Exit 0 means no defects. Exit 1 means a defect was found. Exit 2 means NOTHING WAS CHECKED -- the ground
truth is absent. Those three must not be conflated (trap 39's convention): with `up` left empty, every
citation resolves to "NO SUCH FILE", which reports ~161 problems and exit 1 on a perfectly correct tree.
Reading that as "the release has 161 broken citations" is the trap; reading it as "I have no ground truth
here" is the point of exit 2.

Expected output today:
    single-line citations: 83   range citations: 78
    REAL problems: 0

Note on ranges: only the ENDPOINTS of a cited range are checked. Interior lines of a correctly
cited C# region are routinely blank or brace-only, so flagging them is not a defect (that variant
reports ~103 bogus "blanks" -- see trap 1).
"""

import pathlib
import re

UPSTREAM_DIR = pathlib.Path("/tmp/upstream")

up = {
    p.name: UPSTREAM_DIR.joinpath(p.name).read_bytes().decode("utf-8", "replace").splitlines()
    for p in UPSTREAM_DIR.glob("*.cs")
}

# Citations use either a hyphen or an EN DASH between range endpoints. Written as an escape on
# purpose: a bare en dash trips RUF001 and is easy to mistype into a hyphen, which would silently
# change which citations the regex matches.
pat = re.compile(r"([A-Za-z0-9_]+\.cs):(\d{1,4})(?:\s*[-\u2013]\s*(\d{1,4}))?")

files = [
    p
    for p in (
        list(pathlib.Path("src").rglob("*"))
        + list(pathlib.Path("tests").rglob("*"))
        + list(pathlib.Path("docs").rglob("*"))
    )
    if p.is_file() and p.suffix in (".py", ".md") and "fixtures" not in str(p)
]

if not up:
    print(
        f"MISSING {UPSTREAM_DIR} -- no .cs blobs, so nothing could be resolved.\n"
        "  Rebuild it: python3 tools/fetch_upstream.py   (needs /tmp/mptv)\n"
        "  Exit 2 = not checked, NOT 'checked and clean'."
    )
    raise SystemExit(2)

single = 0
ranges = 0
bad = []

for f in files:
    for idx, line in enumerate(f.read_text().splitlines(), 1):
        for m in pat.finditer(line):
            name, first, second = m.group(1), int(m.group(2)), m.group(3)
            src = up.get(name)
            snippet = line.strip()[:60]
            if src is None:
                bad.append((f, idx, name, "NO SUCH FILE", snippet))
                continue
            if second:
                ranges += 1
                if int(second) > len(src):
                    bad.append((f, idx, name, f"RANGE OOR (file {len(src)} lines)", snippet))
            else:
                single += 1
                if first > len(src):
                    bad.append((f, idx, name, f"SINGLE OOR (file {len(src)} lines)", snippet))
                elif not src[first - 1].strip():
                    bad.append((f, idx, name, f":{first} BLANK -> {src[first - 1]!r}", snippet))

print(f"single-line citations: {single}   range citations: {ranges}")
print("REAL problems:", len(bad))
for f, idx, name, why, snippet in bad:
    print(f"  !! {f}:{idx}  {name}  {why}\n       {snippet}")

raise SystemExit(0 if not bad else 1)
