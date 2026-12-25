#!/usr/bin/env bash
# curl_test.sh — automated walk of the whole legacy v1 surface, mirroring CURL_TESTING.md §1-§13.
#
# WHAT THIS IS
#   Every manual `curl` step in CURL_TESTING.md, run in order, with the expectations asserted by the
#   script instead of by eye, and a report written at the end (console + markdown file).
#
# WHY THE ASSERTIONS ARE NOT `grep -c`
#   The proxy emits one-line XML (xmlout.to_bytes does not pretty-print), so `grep -c` counts LINES and
#   returns 1 for every check — even when the document is empty. `<Languages />` and a full language table
#   both answer "1". Worse, `grep -c "<mirrorpath>"` on a response that contains no such node answers 0 in
#   a pipeline but 1 in some shells... it never answers the real question: HOW MANY OCCURRENCES.
#   So every count here is an occurrence count (count_all / count_re below), not a line count, and empty
#   documents are asserted as "0 occurrences = FAIL", which is what the plugin would actually see.
#
# WHERE THIS LIVES, AND WHY THAT MATTERS
#   scripts/curl_test.sh, tracked in git. It used to sit at the repository root next to an untracked
#   curl_test.ps1; both now live in scripts/ so a TSHOOT session can find them from one obvious place,
#   and `git archive` carries them into the source zip (the thing you extract on the PC). They are NOT
#   in the sdist/wheel: pyproject's include list decides that, and an end-user install has no business
#   carrying a curl harness (tests/test_packaging.py polices the wheel half of that posture).
#
# USAGE (from the repository root, or from inside scripts/ — both work)
#   scripts/curl_test.sh                              # defaults: http://127.0.0.1:8443, key testkey
#   scripts/curl_test.sh --base https://localhost:8443 --insecure   # TLS (mkcert) run
#   scripts/curl_test.sh --series 7880 --search "breaking bad"      # different fixtures
#   scripts/curl_test.sh --work /tmp/tvdbtest --report /tmp/report.md
#   BASE=... KEY=... SERIES_ID=... scripts/curl_test.sh   # env form also works
#
# EXIT CODES (the repo's convention, trap 39's family: "not checked" is NOT "checked and clean")
#   0  every check passed (warnings allowed, and listed in the report)
#   1  at least one FAIL — a real defect in what you are testing
#   2  NOTHING WAS CHECKED: server unreachable, curl missing, or bad usage. Never read this as a pass.
#
# WHICH BUILD YOU ARE TESTING (and why the expected version is not written in this file)
#   The version a run expects comes from, in this order:
#     1. --version / MPTVSERIES_API_EXPECTED_VERSION      explicit wins, always
#     2. src/mptvseries_api/__init__.py next to this script (the same anchored line hatchling reads)
#     3. nothing — the version check then reports WARN and says to pass --version
#   A hard-coded literal here would be a second copy of a fact that has exactly one source (CHANGELOG
#   §Versioning), and it rots on the first release: this script carried "0.1.5" as a literal while the tree
#   still said 0.1.4, which is trap 84's decay reproduced in a test harness.
#
# KNOWN-FAIL HINTS
#   Two checks describe behaviour that CURL_TESTING.md §4/§11 promises. As of 0.1.5 the proxy DOES both:
#   an unmatched path answers 404 as XML, and the plugin's apikey no longer appears in the log. On an older
#   build (a 0.1.4 zip, say) they FAIL or WARN with the affected version named, so a red line reads as
#   "known, here is the cause" rather than as a new mystery. They are not downgraded to PASS: the guide
#   claims something, and a check that cannot fail is not a claim any more.
#   The version stamped in those labels is which build they were last measured against; re-measure before
#   you move the number (trap 15's family: a measurement quoted as a current fact).

set -uo pipefail

# ------------------------------------------------------------------ configuration
BASE="${BASE:-http://127.0.0.1:8443}"
KEY="${KEY:-testkey}"
WORK="${WORK:-/tmp/tvdbtest}"
REPORT="${REPORT:-}"                       # default: $WORK/curl-test-report-<stamp>.md
# Resolved after SCRIPT_DIR/REPO_ROOT are known (see the version block below): an explicit flag or env
# wins, otherwise the __version__ beside this script is read, otherwise nothing is expected.
EXPECTED_VERSION="${MPTVSERIES_API_EXPECTED_VERSION:-}"
VERSION_SOURCE="flag/env"
SERIES_ID="${SERIES_ID:-81189}"           # Breaking Bad; TheTVDB ids are stable
ALT_LANGUAGE="${ALT_LANGUAGE:-de}"
SEARCH_TERM="${SEARCH_TERM:-breaking bad}"
BAD_SERIES_ID="${BAD_SERIES_ID:-999999999}"
TIMEOUT="${TIMEOUT:-45}"                   # seconds per request; bundles fan out upstream
CURL_OPTS_EXTRA=""                         # e.g. --insecure for a self-signed cert
RUN_PYTEST=0
LOG_PATH_ARG=""

# Print the script's own header block rather than a hard-coded line range: a fixed `sed -n '2,40p'` cut the
# help text mid-sentence the moment the header grew past line 40.
usage() {
    awk 'NR == 1 { next }                      # skip shebang
         /^#/   { sub(/^# ?/, ""); print; next }
         { exit }' "$0"
}

while [ $# -gt 0 ]; do
    case "$1" in
        --base) BASE=$2; shift 2 ;;
        --key) KEY=$2; shift 2 ;;
        --work) WORK=$2; shift 2 ;;
        --report) REPORT=$2; shift 2 ;;
        --version) EXPECTED_VERSION=$2; shift 2 ;;
        --series) SERIES_ID=$2; shift 2 ;;
        --language) ALT_LANGUAGE=$2; shift 2 ;;
        --search) SEARCH_TERM=$2; shift 2 ;;
        --timeout) TIMEOUT=$2; shift 2 ;;
        --log) LOG_PATH_ARG=$2; shift 2 ;;
        --insecure) CURL_OPTS_EXTRA="--insecure"; shift ;;
        --pytest) RUN_PYTEST=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "unknown argument: $1" >&2; usage; exit 2 ;;
    esac
done

BASE=${BASE%/}
STAMP=$(date -u +%Y%m%d-%H%M%S)
[ -n "$REPORT" ] || REPORT="$WORK/curl-test-report-$STAMP.md"

# Scratch files live under WORK; bodies are written to disk, never piped through a filter.
BODY="$WORK/.body"
HDRS="$WORK/.headers"
TMP="$WORK/.tmp"

# The suite --pytest runs lives at the REPOSITORY ROOT, not next to this script. Resolved from this file's
# own location rather than assumed: hard-coding "the repo root" is how a moved script silently tests the
# wrong tree (or nothing), which reads as a green run instead of "this script is no longer where it thinks
# it is".
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" 2>/dev/null && pwd)
REPO_ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/.." 2>/dev/null && pwd)
[ -f "$REPO_ROOT/pyproject.toml" ] || REPO_ROOT=""

# Expected version, in the priority order stated in the header. The regex is the same anchored shape
# [tool.hatch.version] uses (pyproject.toml), so this script and the build agree about which line is the
# version — a looser match would happily read a `__version__` inside prose or a comment.
if [ -z "$EXPECTED_VERSION" ] && [ -n "$REPO_ROOT" ]; then
    EXPECTED_VERSION=$(sed -nE 's/^__version__ = "([^"]+)"$/\1/p' \
        "$REPO_ROOT/src/mptvseries_api/__init__.py" 2>/dev/null | head -1)
    [ -n "$EXPECTED_VERSION" ] && VERSION_SOURCE="$REPO_ROOT/src/mptvseries_api/__init__.py"
fi
if [ -z "$EXPECTED_VERSION" ]; then
    VERSION_SOURCE="none (no __version__ readable beside this script)"
fi

# ------------------------------------------------------------------ tiny helpers
have() { command -v "$1" >/dev/null 2>&1; }

CURL_CMD=(curl -sS --max-time "$TIMEOUT" $CURL_OPTS_EXTRA)

# fetch METHOD URL [extra curl args...] -> sets HTTP_CODE, writes body to $BODY, headers to $HDRS
fetch() {
    local method=$1 url=$2; shift 2
    : > "$BODY"; : > "$HDRS"
    HTTP_CODE=$("${CURL_CMD[@]}" -X "$method" -o "$BODY" -D "$HDRS" -w '%{http_code}' "$@" "$url" 2>"$TMP.curlerr")
    local rc=$?
    CURL_ERR=$(cat "$TMP.curlerr" 2>/dev/null)
    return $rc
}

# Occurrence count of a literal substring over the WHOLE file (single-line XML safe). grep -c is not: it
# counts lines, and our documents are one line.
count_all() {
    awk -v pat="$1" '
        { s = $0; while ((i = index(s, pat)) > 0) { n++; s = substr(s, i + length(pat)) } }
        END { print n + 0 }' "$2"
}

# Occurrence count of a regex. grep -oE prints one match per line, so wc -l counts matches, not lines.
count_re() {
    local out
    out=$(grep -oE "$1" "$2" 2>/dev/null | wc -l)
    echo "${out:-0}"
}

first_match() { grep -oE "$1" "$2" 2>/dev/null | head -1; }

# Text between two tags, one per line: used for every "is each value well formed?" sweep.
# The closing-tag variable is `clo`, never `close`: `close` is a gawk builtin and naming a variable after
# it aborts awk (measured — three checks silently read an empty stream until it was renamed).
values_between() { # tag file -> values
    awk -v open="<$1>" -v clo="</$1>" '
        { s = $0
          while ((i = index(s, open)) > 0) {
            s = substr(s, i + length(open))
            j = index(s, clo)
            if (j == 0) break
            print substr(s, 1, j - 1)
            s = substr(s, j + length(clo))
          }
        }' "$2"
}

# One header reader for every header check. The first version of content_type() called sub() with a single
# argument, which is a gawk syntax error: it printed nothing, and two banner checks failed against a server
# that was answering correctly. Headers are read in exactly one place now.
header_value() { # name file
    awk -v h="$1" 'BEGIN { h = tolower(h) }
        { line = $0; sub(/\r$/, "", line)
          n = index(line, ":")
          if (n == 0) next
          name = tolower(substr(line, 1, n - 1))
          if (name == h) { v = substr(line, n + 1); sub(/^[ \t]+/, "", v); print v; exit }
        }' "$2"
}

content_type() { header_value content-type "$HDRS"; }

# The document body with its declaration removed and newlines collapsed, so root-node checks can see real
# structure. xmlout.to_bytes ends the declaration with a newline: reading line 1 of an XML response gives you
# the declaration and nothing else, which is how "<Data><Series> first child" reported an empty string for a
# perfectly correct bundle.
first_content() { sed 's/^<?xml[^>]*?>//' "$1" | tr -d '\r\n' | cut -c1-60; }

starts_with_xml() { head -c 5 "$1" | grep -qF '<?xml'; }

zip_entries() { # file -> entry names, one per line
    local f=$1
    if [ "$HAVE_UNZIP" = 1 ]; then unzip -Z1 "$f" 2>/dev/null; return; fi
    python3 -c 'import sys, zipfile
for n in zipfile.ZipFile(sys.argv[1]).namelist(): print(n)' "$f" 2>/dev/null
}

zip_entry_text() { # file entry -> bytes on stdout
    local f=$1 e=$2
    if [ "$HAVE_UNZIP" = 1 ]; then unzip -p "$f" "$e" 2>/dev/null; return; fi
    python3 -c 'import sys, zipfile
sys.stdout.buffer.write(zipfile.ZipFile(sys.argv[1]).read(sys.argv[2]))' "$f" "$e" 2>/dev/null
}

# ------------------------------------------------------------------ result recording
PASS_N=0; FAIL_N=0; WARN_N=0; SKIP_N=0
# Rows are stored TAB-separated. They must not be stored pipe-separated: a check name legitimately contains
# '|', so the delimiter and the data would collide (measured: the table rendered two rows out of one).
ROWS=""        # "id<TAB>status<TAB>name<TAB>expected<TAB>actual"
DETAILS=""     # multi-line block for FAIL/WARN entries
SEQ=0

# Collapse a value onto one line for display. Body previews contain newlines, which would otherwise split a
# report row in half.
scrub() { tr '\r\n' '  ' <<< "$1" | sed 's/  */ /g; s/^ //; s/ $//' | cut -c1-160; }

# Escape only at the moment a value is written into a markdown table cell, so the console keeps readable text
# like "XML|Banners|Zip" while the table does not break.
cell() { scrub "$1" | sed 's/|/\\|/g'; }

record() { # status name expected actual hint severity
    local status=$1 name=$2 expected=$3 actual=$4 hint=$5 sev=${6:-}
    name=$(scrub "$name"); expected=$(scrub "$expected"); actual=$(scrub "$actual")
    SEQ=$((SEQ + 1))
    local id
    id=$(printf 'T%02d' "$SEQ")
    ROWS="$ROWS$id	$status	$name	$expected	$actual
"
    case $status in
        PASS) PASS_N=$((PASS_N + 1)) ;;
        FAIL) FAIL_N=$((FAIL_N + 1)) ;;
        WARN) WARN_N=$((WARN_N + 1)) ;;
        SKIP) SKIP_N=$((SKIP_N + 1)) ;;
    esac
    if [ "$status" != PASS ]; then
        DETAILS="$DETAILS[$id] $status — $name
    expected: $expected
    actual:   $actual
    hint:     $hint${sev:+
    note:     $sev}
"
    fi
    printf '%-5s %-4s %s\n' "$id" "$status" "$name"
    [ "$status" = PASS ] || printf '        expected %s | got %s\n' "$expected" "$actual"
}

# ------------------------------------------------------------------ preflight
mkdir -p "$WORK" 2>/dev/null || { echo "cannot create work dir $WORK" >&2; exit 2; }
: > "$BODY"; : > "$HDRS"

HAVE_UNZIP=0; have unzip && HAVE_UNZIP=1
if ! have curl; then
    echo "curl is required and was not found — nothing checked (exit 2)." >&2
    exit 2
fi
if [ "$HAVE_UNZIP" = 0 ] && ! have python3; then
    echo "need unzip(1) or python3 to read the .zip endpoints — nothing checked (exit 2)." >&2
    exit 2
fi

echo "mptvseries_api curl test — $(basename "$REPORT")"
echo "base=$BASE key=$KEY series=$SERIES_ID work=$WORK"
echo "----------------------------------------------------------------------"

# Preflight: is the proxy even up? A connection failure is NOT a set of failing tests.
fetch GET "$BASE/healthz" >/dev/null 2>&1
if [ "$HTTP_CODE" = "000" ] || [ -z "$HTTP_CODE" ]; then
    echo
    echo "SERVER NOT REACHABLE at $BASE — nothing was checked (exit 2)."
    echo "Start it first:  mptvseries-api check && mptvseries-api serve   (see CURL_TESTING.md §0)"
    exit 2
fi

# T01/T02 healthz + version. healthz is the only endpoint that says WHICH build answers, so every
# later verdict is worthless if this one disagrees with --version.
if [ "$HTTP_CODE" = 200 ]; then
    record PASS "healthz answers JSON 200" "HTTP 200 + application/json" "HTTP 200 / $(content_type)" ""
else
    record FAIL "healthz answers JSON 200" "HTTP 200 + application/json" "HTTP $HTTP_CODE / $(content_type)" \
        "the proxy is answering something other than the app; check the port and TLS mode (--insecure)"
fi

ACTUAL_VERSION=$(first_match '"version"[[:space:]]*:[[:space:]]*"[^"]+"' "$BODY" | sed 's/.*"\([^"]*\)"$/\1/')
if [ -z "$EXPECTED_VERSION" ]; then
    # Nothing to compare against. WARN, never FAIL: the server has done nothing wrong, this script simply
    # cannot say which build it is. Passing --version (or running from inside a checkout/source zip)
    # turns this into a real check.
    record WARN "build under test is identified" "a version to compare against" \
        "server says $ACTUAL_VERSION; expected unknown ($VERSION_SOURCE)" \
        "pass --version X.Y.Z, or run the copy of this script that ships in the source zip so __version__ is readable beside it"
elif [ -n "$ACTUAL_VERSION" ] && [ "$ACTUAL_VERSION" = "$EXPECTED_VERSION" ]; then
    record PASS "build under test is $EXPECTED_VERSION" "version $EXPECTED_VERSION" "version $ACTUAL_VERSION" "expected read from: $VERSION_SOURCE"
elif [ -n "$ACTUAL_VERSION" ]; then
    record WARN "build under test is $EXPECTED_VERSION" "version $EXPECTED_VERSION" "version $ACTUAL_VERSION" \
        "you are testing a different build than this script expects ($VERSION_SOURCE); results describe whatever is serving $BASE"
else
    record FAIL "build under test is $EXPECTED_VERSION" "version field in /healthz JSON" "no version field" \
        "/healthz must name the build (CURL_TESTING.md §1) or no other result can be attributed"
fi

# T03 route inventory: proves the artifact you extracted has the routes the guide assumes.
fetch GET "$BASE/debug/routes" >/dev/null 2>&1
ROUTES="$BODY"
for want in "/mirrors.xml" "/languages.xml" "/GetSeries.php" "/series/{series_id}/all/{language}" \
            "/updates/updates_{update_type}.zip" "/banners/{path:path}"; do
    if [ "$(count_all "$want" "$ROUTES")" -ge 1 ]; then
        record PASS "route registered: $want" "present in /debug/routes" "present" ""
    else
        record FAIL "route registered: $want" "present in /debug/routes" "absent" \
            "the package being served does not register this route — wrong build, or an older zip than $EXPECTED_VERSION"
    fi
done

# Credentials health: a 401 on a data endpoint is a credential problem, not a proxy bug (guide §11).
fetch GET "$BASE/healthz" >/dev/null 2>&1
if grep -qE '"credentials"[[:space:]]*:[[:space:]]*\{[^}]*"(authenticated|success)"' "$BODY" 2>/dev/null; then
    CRED_OK=1
    record PASS "proxy's own v4 credentials work (/login)" "credentials.authenticated" "authenticated" ""
else
    CRED_OK=0
    record WARN "proxy's own v4 credentials work (/login)" "credentials.authenticated" \
        "$(first_match '"credentials"[[:space:]]*:[[:space:]]*\{[^}]*' "$BODY")" \
        "run 'mptvseries-api check'; with bad/expired .env credentials the 404/502 checks below cannot mean what they claim"
fi

# Which log file is THIS server actually writing? Found by evidence, not by a plausible path.
# A relative LOG_FILE resolves against the directory `serve` was started in (docs/how-it-works.md §Logging), so
# guessing "logs/mptvseries_api.log near this script" can open an older run's log and every log-based check
# then passes while reading a file the server never touches. Instead: send one request carrying a unique
# canary, and accept only a candidate log that contains it.
CANARY="canary-$(date -u +%H%M%S)-$RANDOM"
fetch GET "$BASE/api/$KEY/mirrors.xml?canary=$CANARY" >/dev/null 2>&1
LOG_FILE=""; LOG_MARK=0
for candidate in $LOG_PATH_ARG ${LOG_FILE:-} "$PWD/logs/mptvseries_api.log" ./logs/mptvseries_api.log; do
    [ -n "$candidate" ] && [ -f "$candidate" ] || continue
    if grep -qF "$CANARY" "$candidate" 2>/dev/null; then
        LOG_FILE=$candidate
        LOG_MARK=$(grep -nF "$CANARY" "$candidate" | tail -1 | cut -d: -f1)
        break
    fi
done

# ------------------------------------------------------------------ §2 mirrors.xml
fetch GET "$BASE/api/$KEY/mirrors.xml" >/dev/null 2>&1
MIRROR_CODE=$HTTP_CODE; MIRROR_TYPE=$(content_type)
if [ "$MIRROR_CODE" = 200 ] && [ "$(count_all '<mirrorpath>' "$BODY")" -ge 1 ]; then
    record PASS "mirrors.xml in the plugin's shape (/api/{key}/)" "HTTP 200, XML, >=1 <mirrorpath>" \
        "HTTP $MIRROR_CODE, $(content_type), $(count_all '<mirrorpath>' "$BODY") mirrorpath" ""
    cp "$BODY" "$WORK/mirrors.xml"
else
    record FAIL "mirrors.xml in the plugin's shape (/api/{key}/)" "HTTP 200 with >=1 <mirrorpath>" \
        "HTTP $MIRROR_CODE, $(content_type), $(count_all '<mirrorpath>' "$BODY") mirrorpath" \
        "if mirrors.xml is empty the plugin bails at Init() ('No mirrors received') and nothing else matters"
fi

MIRRORPATH=$(values_between mirrorpath "$WORK/mirrors.xml" 2>/dev/null | head -1)
TYPEMASK=$(values_between typemask "$WORK/mirrors.xml" 2>/dev/null | head -1)

if [ -n "$MIRRORPATH" ]; then
    case "$MIRRORPATH" in
        */) record FAIL "<mirrorpath> has no trailing slash" "no trailing '/' (AppendAPI adds one)" \
                "'$MIRRORPATH'" "double slash becomes triple; the plugin's URL concatenation breaks" ;;
        *)  record PASS "<mirrorpath> has no trailing slash" "no trailing '/'" "'$MIRRORPATH'" "" ;;
    esac
    case "$MIRRORPATH" in
        https://*) record PASS "<mirrorpath> scheme is https (plugin force-upgrades http)" "https://" "$MIRRORPATH" "" ;;
        *) record WARN "<mirrorpath> scheme is https (plugin force-upgrades http)" "https://" "$MIRRORPATH" \
            "MP-TVSeries rewrites http:// to https:// (DBOnlineMirrors.cs:136,166-168), so a plain-HTTP mirror is unreachable from the plugin even though curl likes it" ;;
    esac
else
    record SKIP "<mirrorpath> has no trailing slash" "see mirrors.xml" "no mirrors.xml to read" "mirrors.xml check failed above"
fi

if [ -n "$TYPEMASK" ]; then
    BITS=$(awk -v v="$TYPEMASK" 'BEGIN {
        if (v !~ /^[0-9]+$/) { print "not-an-int"; exit }
        b1 = int(v / 1) % 2; b2 = int(v / 2) % 2; b4 = int(v / 4) % 2
        if (b1 && b2 && b4) print "ok"; else print "missing-bits"
    }')
    if [ "$BITS" = ok ]; then
        record PASS "<typemask> parses as int and carries XML|Banners|Zip" "7 (1|2|4)" "$TYPEMASK" ""
    else
        record FAIL "<typemask> parses as int and carries XML|Banners|Zip" "7 (XML=1|Banners=2|Zip=4)" \
            "$TYPEMASK ($BITS)" "CheckMirrorCapable drops mirrors missing a needed bit -> zero usable mirrors"
    fi
else
    record FAIL "<typemask> parses as int and carries XML|Banners|Zip" "7 (1|2|4)" "no <typemask>" \
        "a null typemask makes DBOnlineMirrors discard the mirror entirely"
fi

# ------------------------------------------------------------------ §3 double slashes
fetch GET "$BASE//api/$KEY/mirrors.xml" >/dev/null 2>&1
if [ "$HTTP_CODE" = 200 ] && starts_with_xml "$BODY" && [ "$(count_all '<mirrorpath>' "$BODY")" -ge 1 ]; then
    record PASS "//api/ (ZipInterface shape) is collapsed, not 404 or redirect" \
        "HTTP 200 + <?xml body" "HTTP $HTTP_CODE + $(head -c 5 "$BODY")" ""
else
    record FAIL "//api/ (ZipInterface shape) is collapsed, not 404 or redirect" \
        "HTTP 200 + <?xml body" "HTTP $HTTP_CODE + $(head -c 20 "$BODY")" \
        "a 307 here breaks the plugin's plain GET; a 404 means CollapseSlashes did not run"
fi

# ------------------------------------------------------------------ §4 key stripping + masking
for probe in "whatever-key-123" ""; do
    if [ -n "$probe" ]; then url="$BASE/api/$probe/mirrors.xml"; label="arbitrary apikey accepted"; else url="$BASE/api/mirrors.xml"; label="keyless /api/ form accepted"; fi
    fetch GET "$url" >/dev/null 2>&1
    n=$(count_all '<mirrorpath>' "$BODY")
    if [ "$HTTP_CODE" = 200 ] && [ "$n" -ge 1 ]; then
        record PASS "$label" "HTTP 200 + >=1 <mirrorpath>" "HTTP $HTTP_CODE, $n mirrorpath" ""
    else
        record FAIL "$label" "HTTP 200 + >=1 <mirrorpath>" "HTTP $HTTP_CODE, $n mirrorpath" \
            "the legacy apikey segment must be accepted and stripped (app.py _split_key)"
    fi
done

# The guide promises the plugin's key is logged MASKED. Read the log after those two probes.
if [ -n "$LOG_FILE" ]; then
    LEAK=$(awk -v start="$LOG_MARK" 'NR > start && /whatever-key-123/ { n++ } END { print n + 0 }' "$LOG_FILE" 2>/dev/null)
    LEAK=${LEAK:-0}
    if [ "$LEAK" = 0 ]; then
        record PASS "plugin apikey never appears raw in the server log" "0 occurrences of 'whatever-key-123'" "0 in $LOG_FILE" \
            "fixed in 0.1.5: CollapseSlashes now rewrites the scope uvicorn logs from, and its own line prints the masked path"
    else
        record FAIL "plugin apikey never appears raw in the server log" "0 occurrences of 'whatever-key-123'" \
            "$LEAK line(s) in $LOG_FILE" \
            "two sources measured in 0.1.4: our DEBUG 'path normalised' line printed the raw incoming path, and uvicorn's access line printed the scope it built (h11_impl.py:205-220 -> :482-487) because the middleware mutated a copy" \
            "MEASURED DEFECT in <=0.1.4, fixed in 0.1.5 — if you see this on >=0.1.5 the fix regressed"
    fi
else
    record SKIP "plugin apikey never appears raw in the server log" "log file readable" "no log at $LOG_FILE" \
        "set LOG_FILE, or run this from the directory where 'serve' writes logs/"
fi

# ------------------------------------------------------------------ §5 languages.xml
fetch GET "$BASE/api/$KEY/languages.xml" >/dev/null 2>&1
LANG_CODE=$HTTP_CODE
cp "$BODY" "$WORK/languages.xml"
# The proxy's own account of this answer, read straight off the response. Until 0.1.6 the only place these
# numbers existed was the server log — and the Windows run of 2026-10-25 reported `log-based checks were
# skipped`, which is why T18/T19 failed with a hint nobody could follow.
LANG_HEADER=$(header_value x-mptvseries-api-languages "$HDRS")
LANG_ROWS=$(count_all '<Language>' "$WORK/languages.xml")
# `rows=` / `records=` from the header, so the body and the proxy's claim about it can be compared.
hdr_int() { sed -nE "s/.*$1=([0-9]+).*/\1/p" <<< "$LANG_HEADER" | head -1; }
LANG_CLAIMED_ROWS=$(hdr_int rows)
LANG_RECORDS=$(hdr_int records)

if [ "$LANG_CODE" = 200 ] && [ "$LANG_ROWS" -ge 1 ]; then
    record PASS "languages.xml returns rows (not an empty <Languages />)" "HTTP 200 + >=1 <Language>" \
        "HTTP $LANG_CODE, $LANG_ROWS Language rows" ""
else
    record FAIL "languages.xml returns rows (not an empty <Languages />)" "HTTP 200 + >=1 <Language>" \
        "HTTP $LANG_CODE, $LANG_ROWS Language rows" \
        "the answer is in the response, not a log file: x-mptvseries-api-languages says '$LANG_HEADER', and GET /debug/languages names the reason as empty_because plus the field names upstream really sent. records=0 means upstream answered nothing (check credentials/healthz); records>0 with rows=0 means our filter dropped them, and payload_fields=[..] shows which key names to look at."
fi

# T-diagnostic: the oracle itself must be present, or an empty table is unexplainable again.
if [ -n "$LANG_HEADER" ]; then
    record PASS "languages.xml carries the x-mptvseries-api-languages diagnostic header" \
        "header present with rows=/records=/code_keys= counts" "$(scrub "$LANG_HEADER")" ""
else
    record FAIL "languages.xml carries the x-mptvseries-api-languages diagnostic header" \
        "header present with rows=/records=/code_keys= counts" "no such header in the response" \
        "without it an empty <Languages /> cannot be told apart from an upstream failure without the server log (the class-1 defect this header exists to close)"
fi

# The header must describe THIS body. A diagnostic that disagrees with what it describes is worse than none:
# it sends the reader to fix the wrong thing.
if [ -z "$LANG_CLAIMED_ROWS" ]; then
    record SKIP "the languages header's counts match the served document" "header rows= == <Language> count" \
        "no rows= to compare" "x-mptvseries-api-languages was absent (above)"
elif [ "$LANG_CLAIMED_ROWS" = "$LANG_ROWS" ]; then
    record PASS "the languages header's counts match the served document" \
        "header rows= == <Language> count ($LANG_ROWS)" \
        "rows=$LANG_CLAIMED_ROWS records=$LANG_RECORDS vs $LANG_ROWS rows in the body" ""
else
    record FAIL "the languages header's counts match the served document" \
        "header rows= == <Language> count ($LANG_ROWS)" \
        "rows=$LANG_CLAIMED_ROWS records=$LANG_RECORDS vs $LANG_ROWS rows in the body" \
        "the header, /debug/languages and the document must be three views of one computation; a disagreement is the defect class this fix exists to remove"
fi

# GET /debug/languages: the words behind the counts. This is what an operator without a server log reads.
fetch GET "$BASE/debug/languages" >/dev/null 2>&1
DBG_CODE=$HTTP_CODE
cp "$BODY" "$WORK/debug_languages.json"
DBG_TOKEN=$(first_match '"empty_because"[[:space:]]*:[[:space:]]*"[^"]+"' "$WORK/debug_languages.json" | sed 's/.*"\([^"]*\)"$/\1/')
if [ "$DBG_CODE" = 200 ] && [ -n "$DBG_TOKEN" ]; then
    record PASS "GET /debug/languages explains the emptiness (empty_because token)" \
        "HTTP 200 JSON with empty_because + payload_field_names" \
        "HTTP $DBG_CODE, empty_because=$DBG_TOKEN; upstream fields: $(first_match '"payload_field_names"[^}]*}' "$WORK/debug_languages.json" | tr -d '\n')" \
        ""
elif [ "$DBG_CODE" = 404 ] || [ "$DBG_CODE" = 405 ]; then
    record FAIL "GET /debug/languages explains the emptiness (empty_because token)" \
        "HTTP 200 JSON with empty_because + payload_field_names" \
        "HTTP $DBG_CODE" \
        "the route is not registered on this build; an empty languages.xml is again only explainable from a server log"
else
    record FAIL "GET /debug/languages explains the emptiness (empty_because token)" \
        "HTTP 200 JSON with empty_because + payload_field_names" \
        "HTTP $DBG_CODE, $(content_type), body: $(head -c 60 "$BODY")" \
        "a diagnostics endpoint that answers XML or errors is lying about what kind of thing it is"
fi

EN=$(count_all '<abbreviation>en<' "$WORK/languages.xml")
if [ "$EN" -ge 1 ]; then
    record PASS "languages.xml contains a 2-letter 'en' abbreviation" ">=1 <abbreviation>en<" "$EN" ""
else
    record FAIL "languages.xml contains a 2-letter 'en' abbreviation" ">=1 <abbreviation>en<" "$EN" \
        "the plugin's language picker is keyed on this; without it there is no culture to select"
fi

THREE=$(count_re '<abbreviation>(eng|deu|fra|nld|ces|ger|fre)[^<]*<' "$WORK/languages.xml")
if [ "$THREE" = 0 ]; then
    record PASS "v4's 3-letter codes do not leak into <abbreviation>" "0 occurrences of eng/deu/fra/..." "0" ""
else
    record FAIL "v4's 3-letter codes do not leak into <abbreviation>" "0 occurrences of eng/deu/fra/..." \
        "$THREE occurrence(s): $(grep -oE '<abbreviation>[^<]*' "$WORK/languages.xml" | head -5 | tr '\n' ' ')" \
        "new CultureInfo('eng') resolves to an empty EnglishName and the plugin drops the row -> blank picker"
fi

BADABB=$(values_between abbreviation "$WORK/languages.xml" | awk '$0 !~ /^[a-z]{2}$/ { print }' | head -6)
if [ "$LANG_ROWS" = 0 ]; then
    # Vacuous by construction: "every one of zero abbreviations is well formed" passes whether or not the
    # endpoint produced anything. Skipped instead, so an empty table cannot contribute a PASS (trap 87/99).
    record SKIP "every <abbreviation> is exactly two letters" "all match ^[a-z]{2}\$" "no rows to check" \
        "languages.xml was empty (above); there is nothing whose abbreviation could be checked"
elif [ -z "$BADABB" ]; then
    record PASS "every <abbreviation> is exactly two letters" "all match ^[a-z]{2}\$ (count $LANG_ROWS)" "count $LANG_ROWS, none malformed" ""
else
    record FAIL "every <abbreviation> is exactly two letters" "all match ^[a-z]{2}\$" "malformed: $(echo "$BADABB" | tr '\n' ' ')" \
        "rows whose culture name is empty are discarded by GetLanguages.cs:68 — publish only codes .NET resolves"
fi

ZEROID=$(values_between id "$WORK/languages.xml" | awk '$0 !~ /^[1-9][0-9]*$/ { print }' | head -5)
if [ "$LANG_ROWS" -ge 1 ] && [ -z "$ZEROID" ]; then
    record PASS "every language <id> is a non-zero int" "all match ^[1-9][0-9]*\$" "none malformed" ""
elif [ "$LANG_ROWS" -ge 1 ]; then
    record FAIL "every language <id> is a non-zero int" "all match ^[1-9][0-9]*\$" "malformed: $(echo "$ZEROID" | tr '\n' ' ')" \
        "id is the primary key the plugin stores; 0 is what C# reports for an absent one"
else
    record SKIP "every language <id> is a non-zero int" "see languages.xml" "no rows to check" "languages.xml empty (above)"
fi

# ------------------------------------------------------------------ §6 GetSeries.php (keyless by design)
SEARCH_Q=$(printf '%s' "$SEARCH_TERM" | sed 's/ /%20/g')
fetch GET "$BASE/api/GetSeries.php?seriesname=$SEARCH_Q&language=en" >/dev/null 2>&1
SER_CODE=$HTTP_CODE
cp "$BODY" "$WORK/getseries.xml"
SID=$(count_all '<seriesid>' "$WORK/getseries.xml")
# Which of "no results", "records arrived but were unusable" or "we could not ask" actually happened:
# x-mptvseries-api-upstream carries hits=/published=/dropped_ids= off the response itself.
SER_HEADER=$(header_value x-mptvseries-api-upstream "$HDRS")
if [ "$SER_CODE" = 200 ] && [ "$SID" -ge 1 ]; then
    record PASS "GetSeries.php (no apikey segment) finds '$SEARCH_TERM'" "HTTP 200 + >=1 <seriesid>" \
        "HTTP $SER_CODE, $SID seriesid" ""
elif [ "$SER_CODE" = 502 ] || [ "$SER_CODE" = 503 ] || [ "$SER_CODE" = 504 ]; then
    record FAIL "GetSeries.php (no apikey segment) finds '$SEARCH_TERM'" "HTTP 200 + >=1 <seriesid>" \
        "HTTP $SER_CODE, $(scrub "$SER_HEADER")" \
        "the proxy is now honest about this: an upstream /search failure answers XML <Error> at a failure status instead of an empty 200. Read the reason in the body; 'mptvseries-api check' confirms the credentials."
else
    record FAIL "GetSeries.php (no apikey segment) finds '$SEARCH_TERM'" "HTTP 200 + >=1 <seriesid>" \
        "HTTP $SER_CODE, $SID seriesid" \
        "x-mptvseries-api-upstream says '$SER_HEADER': hits=0 published=0 is a genuine zero-hit answer (try a different --search term); hits>0 published=0 means the records carried ids that do not int-parse; a 4xx/5xx status means upstream itself refused and the body names why. No log file needed."
fi

if [ "$SID" -ge 1 ]; then
    fetch GET "$BASE/api/GetSeries.php?seriesname=breaking&language=en" >/dev/null 2>&1
    SID2=$(count_all '<seriesid>' "$BODY")
    if [ "$HTTP_CODE" = 200 ] && [ "$SID2" -ge 1 ]; then
        record PASS "prefix search 'breaking' also returns records" "HTTP 200 + >=1 <seriesid>" "HTTP $HTTP_CODE, $SID2 seriesid" ""
    else
        record FAIL "prefix search 'breaking' also returns records" "HTTP 200 + >=1 <seriesid>" \
            "HTTP $HTTP_CODE, $SID2 seriesid" "v4 /search is prefix/fuzzy tolerant; zero hits here usually means upstream auth failed, not the query"
    fi

    BADSID=$(values_between seriesid "$WORK/getseries.xml" | awk '$0 !~ /^[1-9][0-9]*$/ { print }' | head -5)
    if [ -z "$BADSID" ]; then
        record PASS "every <seriesid> int-parses" "all match ^[1-9][0-9]*\$" "$SID ids, none malformed" ""
    else
        record FAIL "every <seriesid> int-parses" "all match ^[1-9][0-9]*\$" "malformed: $(echo "$BADSID" | tr '\n' ' ')" \
            "GetSeries.cs does 'group candidate by (int)candidate.Series[cID]' — one non-int id throws and the whole search dies"
    fi

    NAMES=$(count_all '<SeriesName>' "$WORK/getseries.xml")
    LANGS=$(count_all '<language>' "$WORK/getseries.xml")
    if [ "$NAMES" -ge "$SID" ] && [ "$LANGS" -ge "$SID" ]; then
        record PASS "each search record carries <SeriesName> and <language>" ">= seriesid count ($SID)" \
            "SeriesName $NAMES, language $LANGS" ""
    else
        record FAIL "each search record carries <SeriesName> and <language>" ">= seriesid count ($SID)" \
            "SeriesName $NAMES, language $LANGS" "<language> drives the plugin's user-language weighting; a missing name means no Levenshtein match"
    fi
else
    # Every check that reads this document has to say it was skipped. A dependent that simply does not run
    # makes the total shrink with the failure, so `75 checks` and `77 checks` look like two different harnesses
    # rather than one healthy run and one broken one (trap 99).
    for skipped in "prefix search 'breaking' also returns records|HTTP 200 + >=1 <seriesid>" \
                   "every <seriesid> int-parses|all match ^[1-9][0-9]*\$" \
                   "each search record carries <SeriesName> and <language>|>= seriesid count"; do
        record SKIP "${skipped%%|*}" "${skipped##*|}" "no records to check" \
            "GetSeries.php returned no usable records (above); these checks read that same document"
    done
fi

# ------------------------------------------------------------------ §7 series bundle zip
fetch GET "$BASE/api/$KEY/series/$SERIES_ID/all/en.zip" >/dev/null 2>&1
BUNDLE_CODE=$HTTP_CODE; BUNDLE_TYPE=$(content_type)
BUNDLE="$WORK/$SERIES_ID-en.zip"
if [ "$BUNDLE_CODE" = 200 ]; then cp "$BODY" "$BUNDLE"; fi

if [ "$BUNDLE_CODE" = 200 ] && [ -s "$BUNDLE" ]; then
    record PASS "series bundle downloads ($SERIES_ID en)" "HTTP 200 + application/zip, non-empty body" \
        "HTTP $BUNDLE_CODE, $(content_type), $(wc -c < "$BUNDLE") bytes" ""
else
    record FAIL "series bundle downloads ($SERIES_ID en)" "HTTP 200 + application/zip, non-empty body" \
        "HTTP $BUNDLE_CODE, $(content_type), $(wc -c < "$BUNDLE" 2>/dev/null || echo 0) bytes" \
        "this is the endpoint MP-TVSeries lives on; nothing downstream can work without it. If HTTP 401: .env credentials (see guide §11's note)."
fi

ENTRIES=""
if [ -s "$BUNDLE" ]; then ENTRIES=$(zip_entries "$BUNDLE"); fi
entry_present() { printf '%s\n' "$ENTRIES" | grep -qx "$1"; }

if [ -n "$ENTRIES" ]; then
    for want in "en.xml" "banners.xml" "actors.xml"; do
        if entry_present "$want"; then
            record PASS "zip entry named exactly $want" "present (plugin looks it up verbatim)" "present" ""
        else
            record FAIL "zip entry named exactly $want" "present (plugin looks it up verbatim)" \
                "absent; entries: $(printf '%s ' $ENTRIES)" \
                "OnlineAPI.cs caches and re-reads entries by exact name — a differently-named entry is 'no data' to the plugin"
        fi
    done
    EXTRA=$(printf '%s\n' "$ENTRIES" | grep -vEx 'en\.xml|banners\.xml|actors\.xml' | head -6)
    if [ -n "$EXTRA" ]; then
        record WARN "bundle holds only the three entries the plugin expects" "en.xml banners.xml actors.xml" \
            "extra: $(printf '%s ' $EXTRA)" "extras are tolerated (banners_en.xml/en.xml ship for non-en bundles) but worth knowing about"
    fi

    # en.xml: declaration, root <Data>, first child <Series>, episode field parity
    zip_entry_text "$BUNDLE" "en.xml" > "$WORK/en.xml"
    if starts_with_xml "$WORK/en.xml"; then
        record PASS "en.xml carries the XML declaration" "<?xml version=\"1.0\" ..." "$(head -c 40 "$WORK/en.xml")" ""
    else
        record FAIL "en.xml carries the XML declaration" "<?xml version=\"1.0\" ..." "$(head -c 40 "$WORK/en.xml")" \
            "without it the plugin's doc.FirstChild.NextSibling is null and the whole response parses as nothing — silent, total failure"
    fi

    FIRST=$(first_content "$WORK/en.xml")
    case "$FIRST" in
        "<Data><Series>"*) record PASS "<Data> root with <Series> as first child" "<Data><Series>..." "$FIRST" "" ;;
        *) record FAIL "<Data> root with <Series> as first child" "<Data><Series>..." "$FIRST" \
            "UpdateSeries.cs maps only the FIRST return item into DBOnlineSeries ('first return item SHOULD ALWAYS be the series')" ;;
    esac

    EPISODES=$(count_all '<Episode>' "$WORK/en.xml")
    SEASONS=$(count_all '<SeasonNumber>' "$WORK/en.xml")
    EPNUMS=$(count_all '<EpisodeNumber>' "$WORK/en.xml")
    if [ "$EPISODES" -ge 1 ] && [ "$SEASONS" = "$EPISODES" ] && [ "$EPNUMS" = "$EPISODES" ]; then
        record PASS "every episode carries SeasonNumber + EpisodeNumber" "= episode count ($EPISODES)" \
            "Episode $EPISODES, SeasonNumber $SEASONS, EpisodeNumber $EPNUMS" ""
    else
        record FAIL "every episode carries SeasonNumber + EpisodeNumber" "= episode count" \
            "Episode $EPISODES, SeasonNumber $SEASONS, EpisodeNumber $EPNUMS" \
            "the plugin's dynamic-column path needs both; a missing one becomes an ad-hoc column and the episode is dropped or misfiled"
    fi

    # banners.xml: unguarded dereferences must exist even when empty
    zip_entry_text "$BUNDLE" "banners.xml" > "$WORK/banners.xml"
    BANNERS=$(count_all '<Banner ' "$WORK/banners.xml")
    PATHS=$(count_all '<BannerPath>' "$WORK/banners.xml")
    RATINGS=$(count_re '<Rating[ />]' "$WORK/banners.xml")
    RATINGC=$(count_all '<RatingCount' "$WORK/banners.xml")
    BTYPES=$(count_all 'BannerType=' "$WORK/banners.xml")

    if [ "$BANNERS" -ge 1 ] && [ "$PATHS" -ge "$BANNERS" ]; then
        record PASS "banners.xml: <BannerPath> present on every banner row" ">= banner count ($BANNERS)" \
            "Banner $BANNERS, BannerPath $PATHS" ""
    else
        record FAIL "banners.xml: <BannerPath> present on every banner row" ">= banner count" \
            "Banner $BANNERS, BannerPath $PATHS" \
            "GetBanner.cs reads BannerPath unguarded for series/poster/season banners — a missing node throws, not skips"
    fi
    if [ "$RATINGS" -ge 1 ] && [ "$RATINGC" -ge "$BANNERS" ]; then
        record PASS "banners.xml: Rating and RatingCount nodes exist (empty is fine)" ">= banner count ($BANNERS)" \
            "Rating $RATINGS, RatingCount $RATINGC" ""
    else
        record FAIL "banners.xml: Rating and RatingCount nodes exist (empty is fine)" ">= banner count" \
            "Rating $RATINGS, RatingCount $RATINGC" \
            "SelectSingleNode(\"Rating\").InnerText is called with no null-node check (GetBanner.cs:158-165): empty value OK, missing node throws"
    fi
    if [ "$BTYPES" -ge 1 ]; then
        record PASS "banners.xml: BannerType attribute present" ">=1 BannerType= (XPath filters on it)" "$BTYPES" ""
    else
        record FAIL "banners.xml: BannerType attribute present" ">=1 BannerType=" "0" \
            "GetBanner.cs selects Banner[BannerType='series'] — without the attribute every banner is invisible"
    fi

    # -------------------------------------------------- H1/H2/H3: the season bucket, checked per row
    # Added 2026-11-01. These three are the plugin's own season path (GetBanner.cs:207 select,
    # :214 unguarded <Season>, :337-338 RemoveAll(seasonwide), :489 skip-unmatched-Season) and nothing
    # above exercised it: a banners.xml with ZERO season rows passed every earlier check, which is
    # exactly the production symptom this harness existed to catch.
    # Named by TITLE, never by number: record() takes T%02d from a running $SEQ, so an id belongs to a
    # run (which WARN/FAIL arms fired before it), not to the code. Inserting these shifts every later
    # id by three in both scripts; CURL_TESTING.md and docs/route-map.md cite these checks by title.
    SERIES_ROWS=$(count_all 'BannerType="series"' "$WORK/banners.xml")
    POSTER_ROWS=$(count_all 'BannerType="poster"' "$WORK/banners.xml")
    SEASON_ROWS=$(count_all 'BannerType="season"' "$WORK/banners.xml")
    FANART_ROWS=$(count_all 'BannerType="fanart"' "$WORK/banners.xml")

    # H1. GetBanner.cs selects each bucket by the BannerType ATTRIBUTE: :139 series, :178 poster,
    # :207 season, :523 fanart. A bucket with no rows is not an error response - it is invisible artwork.
    if [ "$SERIES_ROWS" -ge 1 ] && [ "$POSTER_ROWS" -ge 1 ] && [ "$SEASON_ROWS" -ge 1 ] && [ "$FANART_ROWS" -ge 1 ]; then
        record PASS "banners.xml: every BannerType bucket the plugin reads has rows" \
            "series>=1 poster>=1 season>=1 fanart>=1" \
            "series $SERIES_ROWS, poster $POSTER_ROWS, season $SEASON_ROWS, fanart $FANART_ROWS" ""
    else
        record FAIL "banners.xml: every BannerType bucket the plugin reads has rows" \
            "series>=1 poster>=1 season>=1 fanart>=1" \
            "series $SERIES_ROWS, poster $POSTER_ROWS, season $SEASON_ROWS, fanart $FANART_ROWS" \
            "GetBanner.cs selects Banner[BannerType='series'|'poster'|'season'|'fanart'] (:139,:178,:207,:523): an empty bucket is silent missing artwork, not an error. season=0 is the observed production defect - season posters never reach the plugin at all."
    fi

    # H2. <Season> must be a digit AND match a <SeasonNumber> en.xml actually published. Membership is
    # the SOLE criterion (decision 2026-11-02): our own en.xml publishes <SeasonNumber>0</SeasonNumber>
    # for episodes (series.py:320), so forbidding 0 here while publishing it there is one rule living
    # twice with two answers (trap 110). A RESOLVED 0 is legal artwork - specials exist, and the plugin
    # keys its season gallery on whatever number en.xml published.
    # What stays fatal is an UNRESOLVED number: GetBanner.cs:489 skips any season poster whose SeasonIndex
    # matches no local season, and :236-237 builds the per-season cap list from these very values. The skip
    # PRECEDES DownloadBanner at :494, so an unmatched number is artwork that never downloads at all -
    # invisible, not wasted bandwidth. Checked PER ROW, not a total:
    # a run where one season goes blank and another gains three rows can still satisfy a count.
    EN_SEASON_LIST=$(values_between SeasonNumber "$WORK/en.xml" | tr -d ' \r' | grep -v '^$' | sort -u)
    SEASON_VALUES=$(values_between Season "$WORK/banners.xml" | tr -d ' \r' | grep -v '^$' | sort -nu | tr '\n' ' ')
    SEASON_UNUSABLE=""
    SEASON_MATCHED=0
    for season_value in $(values_between Season "$WORK/banners.xml" | tr -d ' \r'); do
        [ -z "$season_value" ] && continue
        case "$season_value" in
            *[!0-9]*) SEASON_UNUSABLE="$SEASON_UNUSABLE '$season_value' non-numeric"; continue ;;
        esac
        if printf '%s\n' "$EN_SEASON_LIST" | grep -qx -- "$season_value"; then
            SEASON_MATCHED=$((SEASON_MATCHED + 1))
        else
            SEASON_UNUSABLE="$SEASON_UNUSABLE '$season_value' matches no en.xml <SeasonNumber>"
        fi
    done
    if [ "$SEASON_ROWS" -ge 1 ] && [ -z "$SEASON_UNUSABLE" ]; then
        record PASS "banners.xml: every season <Season> is a local season number" \
            "all $SEASON_ROWS rows resolve to an en.xml SeasonNumber" \
            "season rows $SEASON_ROWS, matched $SEASON_MATCHED, distinct <Season> {$SEASON_VALUES}, en.xml SeasonNumbers {$(printf '%s ' $EN_SEASON_LIST)}" ""
    else
        record FAIL "banners.xml: every season <Season> is a local season number" \
            "all $SEASON_ROWS rows resolve to an en.xml SeasonNumber" \
            "season rows $SEASON_ROWS, matched $SEASON_MATCHED, distinct <Season> {$SEASON_VALUES}${SEASON_UNUSABLE:+, unusable:$SEASON_UNUSABLE}" \
            "GetBanner.cs:489 \`if (!localSeasons.Any(s => s[DBSeason.cIndex] == seasonPoster.SeasonIndex)) continue;\` skips the row BEFORE DownloadBanner at :494, so an unmatched Season is artwork that never arrives, and :214 reads <Season> with no null check. A RESOLVED 0 is legal (specials - our own en.xml publishes SeasonNumber 0); what this arm catches is an UNRESOLVED number, the defect F3's drop-guard exists to prevent."
    fi

    # H3. BannerType2='seasonwide' inside the season bucket is a guaranteed discard:
    # GetBanner.cs:337-338 `lPosterSeasonList.RemoveAll(p => p.Style == ArtworkStyles.seasonwide)`
    # ("we dont support season widebanners") runs BEFORE the per-season cap at :340-354. Emitting one
    # spends a request and a download on artwork the plugin then throws away.
    SEASONWIDE_ROWS=$(awk '
        { s = $0
          while ((i = index(s, "<Banner BannerType=\"season\">")) > 0) {
            s = substr(s, i)
            j = index(s, "</Banner>")
            if (j == 0) break
            row = substr(s, 1, j)
            if (index(row, ">seasonwide<") > 0) n++
            s = substr(s, j + length("</Banner>"))
          }
        } END { print n + 0 }' "$WORK/banners.xml")
    if [ "$SEASONWIDE_ROWS" -eq 0 ]; then
        record PASS "banners.xml: no season row carries BannerType2='seasonwide'" \
            "0 (the plugin deletes them outright)" "0 of $SEASON_ROWS season rows" ""
    else
        record FAIL "banners.xml: no season row carries BannerType2='seasonwide'" \
            "0 (the plugin deletes them outright)" \
            "$SEASONWIDE_ROWS of $SEASON_ROWS season rows" \
            "GetBanner.cs:337-338 RemoveAll(p => p.Style == ArtworkStyles.seasonwide) - comment 'we dont support season widebanners' - runs inside doWork() (:246-371), before DownloadBanners (:373) can request any image, so such a row is deleted at parse time and never fetched. Deriving the style from aspect ratio alone produces exactly this value for a 758x140 banner."
    fi

    # actors.xml: empty is a valid default (ENABLE_ACTORS), a missing file is not
    zip_entry_text "$BUNDLE" "actors.xml" > "$WORK/actors.xml"
    ACTORS=$(count_all '<Actor>' "$WORK/actors.xml")
    if [ "$(count_all '<Actors' "$WORK/actors.xml")" -ge 1 ]; then
        record PASS "actors.xml has an <Actors> root" "<Actors> root present (rows: $ACTORS)" \
            "root present, $ACTORS Actor rows" ""
    else
        record FAIL "actors.xml has an <Actors> root" "<Actors> root present" "no <Actors> root" \
            "GetActors.cs iterates the root; 0 <Actor> rows is fine (enable_actors), a missing root is not"
    fi
else
    for want in "en.xml" "banners.xml" "actors.xml"; do
        record SKIP "zip entry named exactly $want" "see bundle" "no bundle to open" "series bundle fetch failed above"
    done
    # The season checks read banners.xml and en.xml from the same bundle: skipping them keeps the check
    # count stable instead of silently shrinking it (trap 99).
    for skipped in "banners.xml: every BannerType bucket the plugin reads has rows|series>=1 poster>=1 season>=1 fanart>=1" \
                   "banners.xml: every season <Season> is a local season number|season rows resolve to an en.xml SeasonNumber" \
                   "banners.xml: no season row carries BannerType2='seasonwide'|0 seasonwide rows"; do
        record SKIP "${skipped%%|*}" "${skipped##*|}" "no bundle to open" "series bundle fetch failed above"
    done
fi

# non-English bundle must carry the requested language's file, not just en.xml
fetch GET "$BASE/api/$KEY/series/$SERIES_ID/all/$ALT_LANGUAGE.zip" >/dev/null 2>&1
ALT_BUNDLE="$WORK/$SERIES_ID-$ALT_LANGUAGE.zip"
if [ "$HTTP_CODE" = 200 ]; then cp "$BODY" "$ALT_BUNDLE"; fi
ALT_ENTRIES=""
[ -s "$ALT_BUNDLE" ] && ALT_ENTRIES=$(zip_entries "$ALT_BUNDLE")
if printf '%s\n' "$ALT_ENTRIES" | grep -qx "$ALT_LANGUAGE.xml"; then
    record PASS "$ALT_LANGUAGE bundle carries $ALT_LANGUAGE.xml (not just en.xml)" "HTTP 200 + $ALT_LANGUAGE.xml entry" \
        "entries: $(printf '%s ' $ALT_ENTRIES)" ""
else
    record FAIL "$ALT_LANGUAGE bundle carries $ALT_LANGUAGE.xml (not just en.xml)" "HTTP 200 + $ALT_LANGUAGE.xml entry" \
        "HTTP $HTTP_CODE, entries: $(printf '%s ' ${ALT_ENTRIES:-none})" \
        "the cache path is Cache/{seriesId}/{lang}/{entry}: a zip that only holds en.xml silently serves English as German"
fi

# ------------------------------------------------------------------ §8 updates zips + XML fallback
for wtype in day week month all; do
    fetch GET "$BASE/api/$KEY/updates/updates_$wtype.zip" >/dev/null 2>&1
    UZIP_CODE=$HTTP_CODE
    # series=/episodes=/banners=/empty=/degraded=[..] off the response itself: "this window was quiet" and
    # "we could not ask" are different facts, and only one of them is a defect.
    UHDR=$(header_value x-mptvseries-api-upstream "$HDRS")
    U_EMPTY=$(sed -nE 's/.*empty=([01]).*/\1/p' <<< "$UHDR" | head -1)
    U_DEGRADED=$(sed -nE 's/.*degraded=\[([^]]*)\].*/\1/p' <<< "$UHDR" | head -1)
    UZIP="$WORK/updates_$wtype.zip"
    if [ "$UZIP_CODE" = 200 ]; then cp "$BODY" "$UZIP"; fi
    UENTRIES=""
    [ -s "$UZIP" ] && UENTRIES=$(zip_entries "$UZIP")

    if printf '%s\n' "$UENTRIES" | grep -qx "updates_$wtype.xml"; then
        record PASS "updates_$wtype.zip holds an entry named updates_$wtype.xml" \
            "entry exactly 'updates_$wtype.xml'" "$(printf '%s ' $UENTRIES)" ""
    elif [ "$UZIP_CODE" = 200 ]; then
        record FAIL "updates_$wtype.zip holds an entry named updates_$wtype.xml" \
            "entry exactly 'updates_$wtype.xml'" "HTTP 200 but entries: $(printf '%s ' ${UENTRIES:-none})" \
            "the entry name IS the lookup key (OnlineAPI.cs:457,468-471); 'updates.xml' returns null and the plugin falls back to .xml mid-run"
    else
        record FAIL "updates_$wtype.zip endpoint answers" "HTTP 200 + application/zip" \
            "HTTP $UZIP_CODE body: $(head -c 60 "$BODY")" \
            "all four windows (day|week|month|all) are accepted by OnlineAPI.cs UpdateType; a 404 here means the route only serves one suffix or one window"
    fi

    # XML fallback path — the plugin takes this road whenever the zip path fails
    fetch GET "$BASE/api/$KEY/updates/updates_$wtype.xml" >/dev/null 2>&1
    XCODE=$HTTP_CODE
    if [ "$XCODE" = 200 ] && starts_with_xml "$BODY" && grep -qE '<Data time="[0-9]{9,12}"' "$BODY"; then
        record PASS "updates_$wtype.xml fallback answers XML with a time attribute" \
            "HTTP 200 + <Data time=\"epoch\">" "$(head -c 45 "$BODY")" ""
    else
        record FAIL "updates_$wtype.xml fallback answers XML with a time attribute" \
            "HTTP 200 + <Data time=\"epoch\">" "HTTP $XCODE, $(content_type), body: $(head -c 60 "$BODY")" \
            "the plugin uses this path whenever the zip path fails; a JSON {\"detail\":\"Not Found\"} here means the fallback route is not registered for this window. <Data time=...> is read as updates.Attributes[\"time\"].Value with no null check."
    fi

    # Degradation must stay visible where it happened. A lost artwork-updates half is survivable (the plugin
    # keeps its series/episode feed) but must not be silent: OnlineAPI.cs:499-510 then parses a banners.xml that
    # is simply thinner, and nobody reading the response would know why.
    if [ -n "$U_DEGRADED" ] && [ "$U_DEGRADED" != "-" ]; then
        record WARN "updates_$wtype reports no hidden degradation in x-mptvseries-api-upstream" \
            "degraded=[-] on a healthy run" "degraded=[$U_DEGRADED]" \
            "the proxy lost part of this answer and said so; that is correct behaviour, but it is worth reading (banners_in_updates is opt-in: see --help / docs/how-it-works.md §Configuration)"
    elif printf '%s' "$UHDR" | grep -qE '^endpoint=updates type='"$wtype"' series=[0-9]+ episodes=[0-9]+ banners=[0-9]+ empty=[01] degraded=\[-\]( since=[0-9]+ lookback_days=[0-9]+ clamped=[01])?$'; then
        record PASS "updates_$wtype reports no hidden degradation in x-mptvseries-api-upstream" \
            "degraded=[-] on a healthy run" "$(scrub "$UHDR")" ""
    elif [ -n "$UHDR" ]; then
        # Presence is not health. Measured 2026-10-27: `updates_all` answered HTTP 400 with the header
        # `endpoint=request failed=400`, and this branch scored that string as PASS because it only asked
        # whether *a* header was there. A healthy updates answer has a shape; assert the shape.
        record FAIL "updates_$wtype reports no hidden degradation in x-mptvseries-api-upstream" \
            "degraded=[-] on a healthy run" "$(scrub "$UHDR")" \
            "this is not a healthy updates header: the healthy shape is 'endpoint=updates type=$wtype series=… episodes=… banners=… empty=0|1 degraded=[-] since=… lookback_days=… clamped=0|1'. A header reading 'endpoint=request failed=<status> reason=…' means the endpoint itself failed, and the reason is in the XML body."
    else
        record FAIL "updates_$wtype reports no hidden degradation in x-mptvseries-api-upstream" \
            "header x-mptvseries-api-upstream with series=/episodes=/empty=/degraded=[..]" "no such header" \
            "without it an empty update window is again only explainable from the server log"
    fi

    if [ -s "$UZIP" ]; then
        zip_entry_text "$UZIP" "updates_$wtype.xml" > "$WORK/updates_$wtype.xml" 2>/dev/null
        US=$(count_all '<Series>' "$WORK/updates_$wtype.xml")
        UE=$(count_all '<Episode>' "$WORK/updates_$wtype.xml")
        UID_=$(count_all '<id>' "$WORK/updates_$wtype.xml")
        UTIMES=$(count_all '<time>' "$WORK/updates_$wtype.xml")

        # The header must describe the bytes actually served. A header that recites a fixed template, or counts
        # from a different collection than the one it returned, is the same defect class as a languages header
        # whose `rows=` disagrees with the document: the reader is sent to look in the wrong place.
        HDR_SERIES=$(sed -nE 's/.*series=([0-9]+).*/\1/p' <<< "$UHDR" | head -1)
        HDR_EPISODES=$(sed -nE 's/.*episodes=([0-9]+).*/\1/p' <<< "$UHDR" | head -1)
        if [ -z "$HDR_SERIES" ] || [ -z "$HDR_EPISODES" ]; then
            record FAIL "updates_$wtype header counts match the served document" \
                "header series=/episodes= == <Series>/<Episode> counts" \
                "no numeric series=/episodes= in '$UHDR'" \
                "the counts are what makes 'a quiet window' distinguishable from 'we could not ask'; a header without them cannot make that claim"
        elif [ "$HDR_SERIES" = "$US" ] && [ "$HDR_EPISODES" = "$UE" ]; then
            record PASS "updates_$wtype header counts match the served document" \
                "header series=/episodes= == <Series>/<Episode> counts" \
                "header series=$HDR_SERIES episodes=$HDR_EPISODES vs body Series $US Episode $UE" ""
        else
            record FAIL "updates_$wtype header counts match the served document" \
                "header series=/episodes= == <Series>/<Episode> counts" \
                "header series=$HDR_SERIES episodes=$HDR_EPISODES vs body Series $US Episode $UE" \
                "the header and the zip entry must be two views of one collection; if they disagree, 'empty=0' no longer means this document has records in it"
        fi
        if [ "$US" = 0 ]; then
            record WARN "updates_$wtype records carry <id> and <time>" "each Series row has id + time" \
                "no <Series> rows in this window; header '$UHDR'" \
                "x-mptvseries-api-upstream decides which of the two it is: empty=1 with no failure status is a genuinely quiet window (nothing to do); a 502 XML <Error> instead of this 200 means the v4 /updates fetch failed, which used to hide here as an empty window. degraded=[artwork_updates] means the banner half alone was lost."
        elif [ "$UID_" -ge "$US" ] && [ "$UTIMES" -ge "$US" ]; then
            record PASS "updates_$wtype records carry <id> and <time>" ">= Series rows ($US)" \
                "Series $US, id $UID_, time $UTIMES" ""
        else
            record FAIL "updates_$wtype records carry <id> and <time>" ">= Series rows ($US)" \
                "Series $US, id $UID_, time $UTIMES" \
                "GetUpdates.cs does Dictionary.Add(id, time) with no try/catch: a row missing <id> throws and the whole update pass aborts"
        fi
    else
        # Same rule as §6/§7: both checks below read the zip entry, so when the endpoint failed they must be
        # reported as skipped instead of vanishing. A run where an endpoint is broken then has the SAME number
        # of checks as a healthy run, and the difference between them is visible in the statuses rather than in
        # the totals (trap 99). The 2026-10-27 run showed this: `updates_all` 400'd and the report total fell
        # from 77 to 75, which read as "a different harness" instead of "this endpoint failed".
        for skipped in "updates_$wtype header counts match the served document|header series=/episodes= == <Series>/<Episode> counts" \
                       "updates_$wtype records carry <id> and <time>|each Series row has id + time"; do
            record SKIP "${skipped%%|*}" "${skipped##*|}" "no zip entry to read" \
                "updates_$wtype.zip was not served (above); both checks parse that entry, so they cannot be evaluated"
        done
    fi
done

# ------------------------------------------------------------------ §9 banner re-hosting
BANNER=$(values_between BannerPath "$WORK/banners.xml" 2>/dev/null | grep -v '^$' | head -1)
if [ -z "$BANNER" ]; then
    BANNER=$(grep -oE '<BannerPath>[^<]*' "$WORK/banners.xml" 2>/dev/null | head -1 | cut -d'>' -f2)
fi
if [ -n "$BANNER" ]; then
    fetch GET "$BASE//banners/$BANNER" >/dev/null 2>&1
    BCODE=$HTTP_CODE
    BTYPE=$(content_type)
    BSIZE=$(wc -c < "$BODY")
    if [ "$BCODE" = 200 ] && [ "$BSIZE" -gt 0 ]; then cp "$BODY" "$WORK/banner.bin"; fi

    case "$BCODE" in
        3*) record FAIL "artwork is re-hosted, not redirected to TheTVDB" "HTTP 200 (no 3xx)" \
                "HTTP $BCODE Location: $(header_value location "$HDRS")" \
                "artwork must come from the proxy (re-hosted, never redirected); a redirect breaks the plugin's plain GET and hands it artworks.thetvdb.com" ;;
        200) record PASS "banner fetched through {mirrorpath}//banners/ (double-slash shape)" "HTTP 200, non-empty" \
                "HTTP $BCODE, $BSIZE bytes, $(content_type)" "" ;;
        *) record FAIL "banner fetched through {mirrorpath}//banners/ (double-slash shape)" "HTTP 200, non-empty" \
                "HTTP $BCODE, $BSIZE bytes" "check the proxy log for 'artwork fetch failed' — a 502 means the origin URL built from <BannerPath> is wrong" ;;
    esac

    case "$BTYPE" in
        image/*) record PASS "banner Content-Type is image/*" "image/jpeg, image/png ..." "$BTYPE" "" ;;
        *) record FAIL "banner Content-Type is image/*" "image/..." "$BTYPE" \
            "an HTML/text body here means the proxy served an error page with a success code — the plugin saves it as .jpg and never notices" ;;
    esac

    if [ -s "$WORK/banner.bin" ]; then
        if have file; then
            KIND=$(file "$WORK/banner.bin" 2>/dev/null | cut -d: -f2-)
            case "$KIND" in
                *JPEG*|*JPG*) record PASS "downloaded bytes really are an image (file(1))" "JPEG image data" "$KIND" "" ;;
                *PNG*|*GIF*|*WebP*|*bitmap*) record PASS "downloaded bytes really are an image (file(1))" "image data" "$KIND" "" ;;
                *) record FAIL "downloaded bytes really are an image (file(1))" "image data" "$KIND" \
                    "content-type said $(content_type) but the payload is not an image — a 200-shaped failure" ;;
            esac
        else
            HEADBYTES=$(head -c 3 "$WORK/banner.bin" | od -An -tx1 | tr -d ' ')
            case "$HEADBYTES" in
                ffd8ff*) record PASS "downloaded bytes really are an image (magic bytes)" "JPEG magic ffd8ff" "$HEADBYTES" "" ;;
                89504e) record PASS "downloaded bytes really are an image (magic bytes)" "PNG magic" "$HEADBYTES" "" ;;
                *) record WARN "downloaded bytes really are an image (magic bytes)" "image magic bytes" "$HEADBYTES" "file(1) not installed; magic-byte fallback used" ;;
            esac
        fi
    fi

    # HEAD must work (the plugin's image downloader and every 'is it still there?' probe use it).
    # Do NOT pipe this through head -N: that truncates the header block and hides Content-Type.
    fetch HEAD "$BASE//banners/$BANNER" >/dev/null 2>&1
    HCODE=$HTTP_CODE; HTYPE=$(content_type)
    if [ "$HCODE" = 200 ] && [ -n "$HTYPE" ]; then
        record PASS "HEAD on the banner URL answers 200 + Content-Type" "HTTP 200 + image/*" \
            "HTTP $HCODE, $HTYPE" ""
    else
        record FAIL "HEAD on the banner URL answers 200 + Content-Type" "HTTP 200 + image/*" \
            "HTTP $HCODE, ${HTYPE:-no content-type header}" \
            "/banners/{path} is registered for GET and HEAD; a 405 means HEAD was dropped from api_route(methods=[...])"
    fi

    if grep -qi 'artworks.thetvdb.com' "$HDRS" 2>/dev/null; then
        record FAIL "no upstream artwork host appears in the response headers" "no artworks.thetvdb.com" \
            "found in $HDRS" "artwork is re-hosted by design — leaking the origin host defeats that (and the plugin follows it)"
    else
        record PASS "no upstream artwork host appears in the response headers" "no artworks.thetvdb.com" "clean" ""
    fi
else
    for name in "banner fetched through {mirrorpath}//banners/ (double-slash shape)" \
                "banner Content-Type is image/*" \
                "downloaded bytes really are an image (file(1))" \
                "HEAD on the banner URL answers 200 + Content-Type" \
                "no upstream artwork host appears in the response headers"; do
        record SKIP "$name" "see banners.xml" "no <BannerPath> to fetch" "banners.xml had no usable path (check §7)"
    done
fi

# ------------------------------------------------------------------ §10 ratings / favourites — graceful no-ops
fetch GET "$BASE/api/$KEY/User_Rating.php?accountid=1&itemtype=series&itemid=$SERIES_ID&rating=8" >/dev/null 2>&1
if [ "$HTTP_CODE" = 200 ] && [ "$(count_all '<Status>OK</Status>' "$BODY")" -ge 1 ]; then
    record PASS "User_Rating.php is a graceful no-op" "HTTP 200 + <Data><Status>OK</Status></Data>" \
        "HTTP $HTTP_CODE, $(head -c 60 "$BODY")" ""
else
    record FAIL "User_Rating.php is a graceful no-op" "HTTP 200 + <Status>OK</Status>" \
        "HTTP $HTTP_CODE, $(head -c 60 "$BODY")" "v4 has no ratings endpoint; the stub exists so the plugin logs nothing alarming and continues"
fi

fetch GET "$BASE/api/$KEY/GetRatingsForUser.php?apikey=$KEY&accountid=1&seriesid=$SERIES_ID" >/dev/null 2>&1
if [ "$HTTP_CODE" = 200 ] && [ "$(count_all '<Error>' "$BODY")" -ge 1 ]; then
    record PASS "GetRatingsForUser.php answers 200 with an <Error> node (not 404/502)" \
        "HTTP 200 + <Data><Error>...</Error></Data>" "HTTP $HTTP_CODE, $(head -c 80 "$BODY")" ""
else
    record FAIL "GetRatingsForUser.php answers 200 with an <Error> node (not 404/502)" \
        "HTTP 200 + <Error>" "HTTP $HTTP_CODE, $(head -c 80 "$BODY")" \
        "GetUserRatings.cs:113-117 treats /Data/Error as expected (log one line, return). A 404/502 sends the plugin down its retry/fallback path instead"
fi

fetch GET "$BASE/api/$KEY/User_Favorites.php?accountid=1" >/dev/null 2>&1
if [ "$HTTP_CODE" = 200 ] && grep -qF '<Data' "$BODY"; then
    record PASS "User_Favorites.php returns an empty list document" "HTTP 200 + <Data/>" \
        "HTTP $HTTP_CODE, $(head -c 60 "$BODY")" ""
else
    record FAIL "User_Favorites.php returns an empty list document" "HTTP 200 + <Data/>" \
        "HTTP $HTTP_CODE, $(head -c 60 "$BODY")" "GetUserFavourites.cs iterates <Series> children of the root; a non-<Data> body throws"
fi

# ------------------------------------------------------------------ §11 failure translation (honest codes)
fetch GET "$BASE/api/$KEY/series/$BAD_SERIES_ID/all/en.zip" >/dev/null 2>&1
FAIL_CODE=$HTTP_CODE; FAIL_BODY=$(head -c 80 "$BODY")
if [ "$FAIL_CODE" = 404 ] && starts_with_xml "$BODY"; then
    record PASS "unknown series -> HTTP 404 with an XML <Error> body" "HTTP 404 + XML Error document" \
        "HTTP $FAIL_CODE, $FAIL_BODY" ""
elif [ "$FAIL_CODE" = 401 ]; then
    record WARN "unknown series -> HTTP 404 with an XML <Error> body" "HTTP 404 + XML Error document" \
        "HTTP $FAIL_CODE, $FAIL_BODY" \
        "a 401 here is the proxy's own v4 login failing, not this endpoint being wrong: fix '.env' via 'mptvseries-api check' and re-run (guide §11 says exactly this)" ""
else
    record FAIL "unknown series -> HTTP 404 with an XML <Error> body" "HTTP 404 + XML Error document" \
        "HTTP $FAIL_CODE, $FAIL_BODY" "a failure must never arrive as a 200 carrying an error page — that is how curl says 'it worked' while the plugin reads garbage"
fi

fetch GET "$BASE/api/$KEY/no-such-endpoint.xml" >/dev/null 2>&1
if [ "$HTTP_CODE" != 404 ]; then
    record FAIL "unknown endpoint -> HTTP 404" "HTTP 404" "HTTP $HTTP_CODE, $(head -c 50 "$BODY")" \
        "an unregistered .xml path must not be answered 200"
elif starts_with_xml "$BODY"; then
    record PASS "unknown endpoint -> HTTP 404 with an XML body" "HTTP 404 + XML body" \
        "HTTP $HTTP_CODE, $(head -c 50 "$BODY")" ""
else
    # Status is honest, the body is not in the language the plugin speaks: FastAPI's default
    # {"detail":"Not Found"} reaches an endpoint whose whole contract is XML.
    record FAIL "unknown endpoint -> HTTP 404 with an XML body" "HTTP 404 + XML body (not JSON)" \
        "HTTP $HTTP_CODE, $(head -c 50 "$BODY")" \
        "XmlDocument.Load (OnlineAPI.cs:482-506) throws on a JSON body. Guide §11 promises 'errors arrive as XML'; the router's default handler is what answers an unmatched path, and it must be replaced with an XML one." \
        "MEASURED DEFECT in 0.1.4, fixed in 0.1.5 — if you see this on >=0.1.5 the fix regressed"
fi

# A MALFORMED probe URL is the same class of failure, and it is the one people actually hit:
# `updates/week.xml` (missing the `updates_` prefix) matches no route. In 0.1.4 it answered JSON, which
# reads as "this proxy has no such route" in a language neither the plugin nor the operator can use.
fetch GET "$BASE/api/$KEY/updates/week.xml" >/dev/null 2>&1
if [ "$HTTP_CODE" = 404 ] && starts_with_xml "$BODY"; then
    record PASS "malformed updates URL -> 404 XML naming the routed path" "HTTP 404 + <Error> quoting /updates/week.xml" \
        "HTTP $HTTP_CODE, $(head -c 60 "$BODY")" \
        "the real cause of the reported 'updates/week.xml 404': a probe URL missing the updates_ prefix, not a missing route"
else
    record FAIL "malformed updates URL -> 404 XML naming the routed path" "HTTP 404 + <Error> quoting /updates/week.xml" \
        "HTTP $HTTP_CODE, $(head -c 60 "$BODY")" \
        "check /debug/routes for '/updates/updates_{update_type}.xml' before concluding the route is missing"
fi

# A MATCHED route rejecting a bad path parameter is deliberately FastAPI-shaped (422 JSON), and it is not
# covered by §11's "errors arrive as XML" promise. Pinned as a check so this shape is documented rather
# than discovered: if it ever becomes a 500, or starts answering XML pretending to be the v1 surface, that
# is a change worth noticing.
fetch GET "$BASE/api/$KEY/series/not-an-int/all/en.zip" >/dev/null 2>&1
if [ "$HTTP_CODE" = 422 ] && ! starts_with_xml "$BODY"; then
    record WARN "bad path parameter -> HTTP 422 JSON (matched route, not an unmatched path)" \
        "documented behaviour: FastAPI's validation error" \
        "HTTP $HTTP_CODE, $(head -c 60 "$BODY")" \
        "the plugin would also throw on this body; it only reaches it if a series id is not numeric. Guide §11 covers UNMATCHED paths (XML), not this."
else
    record FAIL "bad path parameter -> HTTP 422 JSON (matched route, not an unmatched path)" \
        "documented behaviour: FastAPI's validation error" \
        "HTTP $HTTP_CODE, $(head -c 60 "$BODY")" \
        "this shape changed from the one measured on 0.1.4/0.1.5 — find out which before trusting §11's XML promise"
fi

# A transport-level failure must show up as 502 + XML, never a 200 error page. Provable only by making
# upstream fail, so it is checked in the mocked suite (step 13), not against live v4.
record SKIP "upstream/transport failure -> HTTP 502 with an XML body" "covered by the shipped suite" \
    "not provable from curl without breaking upstream" "run 'pytest -m \"not live\"' (guide §13) — test_plugin_contract_compliance.py asserts it"

# ------------------------------------------------------------------ §12 rate-limit pacing
START_MARK=$LOG_MARK
T0=$(date +%s 2>/dev/null || echo 0)
PACE_OK=1; PACE_CODES=""
for i in 1 2 3 4 5; do
    fetch GET "$BASE/api/$KEY/languages.xml" >/dev/null 2>&1
    PACE_CODES="$PACE_CODES $HTTP_CODE"
    [ "$HTTP_CODE" = 200 ] || PACE_OK=0
done
T1=$(date +%s 2>/dev/null || echo 0)
if [ "$PACE_OK" = 1 ]; then
    record PASS "five rapid requests all answer 200 (no burst failure)" "5x HTTP 200" "${PACE_CODES} in $((T1 - T0))s" ""
else
    record FAIL "five rapid requests all answer 200 (no burst failure)" "5x HTTP 200" "$PACE_CODES" \
        "languages.xml is TTL-cached after the first call; a non-200 here means upstream is rejecting us or the cache is not engaged"
fi

# Upstream 429s, matched as STATUS shapes rather than the bare digits '429'. A plain /429/ search produced a
# false positive here: it matched the client port in `127.0.0.1:44298 - "GET ... 404"` and reported a rate-limit
# problem that did not exist. Patterns mirror what v4client.py actually writes:
#   httpx:      "HTTP Request: GET https://api4... "HTTP/1.1 429 Too Many Requests"
#   client:     v4 GET /updates -> 429; backing off N.Ns (attempt k/M)
if [ -n "$LOG_FILE" ]; then
    R429=$(awk -v start="$START_MARK" 'NR > start && (/HTTP\/1\.[01] 429/ || /-> 429(;| )/ || /429 Too Many Requests/) { n++ } END { print n + 0 }' "$LOG_FILE" 2>/dev/null)
    R429=${R429:-0}
    if [ "$R429" = 0 ]; then
        record PASS "no upstream 429 responses in the server log for this run" 'no "HTTP/1.1 429" or "-> 429; backing off" lines' "0 such lines in $LOG_FILE" ""
    else
        record WARN "no upstream 429 responses in the server log for this run" 'no "HTTP/1.1 429" or "-> 429; backing off" lines' \
            "$R429 line(s) in $LOG_FILE" "min_request_interval / backoff are load-bearing: raise MIN_REQUEST_INTERVAL or lower your fan-out"
    fi
else
    record SKIP "no upstream 429 responses in the server log for this run" "log file readable" "no confirmed log (canary not found)" "pass --log /path/to/mptvseries_api.log, or run this from the directory where 'serve' writes logs/"
fi

# ------------------------------------------------------------------ §13 optional: the shipped suite
if [ "$RUN_PYTEST" = 1 ] && have pytest; then
    # Do NOT add `-q` here. pyproject's addopts already carries it, and a second -q suppresses the summary
    # line entirely — measured: plain `pytest` prints a summary ("281 passed, 4 skipped" on the tree as of
    # 2026-10-25 evening; it read "254 passed, 4 skipped" at the v0.1.5 tag),
    # `pytest -q tests` prints no count at all. That is traps 18/55, walked into first time blind.
    # The number here is a measurement, not an assertion: this check reads whatever summary the run printed.
    if [ -z "$REPO_ROOT" ]; then
        record FAIL "shipped test suite agrees with what curl just saw" "exit 0, all tests pass" \
            "cannot locate the repository root from $0 (no pyproject.toml one level up)" \
            "this script must live in scripts/ inside the checkout it tests"
    else
        (cd "$REPO_ROOT" && pytest > "$WORK/pytest.out" 2>&1)
        PRC=$?
        SUMMARY=$(grep -E '[0-9]+ passed|[0-9]+ failed|no tests ran|INTERNALERROR' "$WORK/pytest.out" | tail -1)
        if [ $PRC = 0 ]; then
            record PASS "shipped test suite agrees with what curl just saw" "exit 0, all tests pass" "${SUMMARY:-exit 0 (no summary line captured — see $WORK/pytest.out)}" "ran from $REPO_ROOT"
        else
            record FAIL "shipped test suite agrees with what curl just saw" "exit 0, all tests pass" \
                "exit $PRC: ${SUMMARY:-see $WORK/pytest.out}" "which package are you testing? python3 -c 'import mptvseries_api as t; print(t.__file__, t.__version__)'"
        fi
    fi
else
    record SKIP "shipped test suite agrees with what curl just saw" "run with --pytest" \
        "$([ "$RUN_PYTEST" = 1 ] && echo 'pytest not installed' || echo 'not requested')" "guide §13 (mocked upstream, no key, no network). Run plain 'pytest', not 'pytest -q': addopts already supplies -q and a second one hides the pass count (§4(c))"
fi

# ------------------------------------------------------------------ report
TOTAL=$((PASS_N + FAIL_N + WARN_N + SKIP_N))
STATUS_TEXT="ALL GREEN"
[ "$FAIL_N" -gt 0 ] && STATUS_TEXT="$FAIL_N FAILURE(S)"

{
    echo "# mptvseries_api curl test report"
    echo
    echo "- generated: $(date -u '+%Y-%m-%d %H:%M:%SZ')"
    echo "- target: \`$BASE\` (apikey segment used in URLs: \`$KEY\`)"
    echo "- build reported by /healthz: \`${ACTUAL_VERSION:-unknown}\`  (expected \`$EXPECTED_VERSION\`)"
    echo "- fixtures: series \`$SERIES_ID\`, alt language \`$ALT_LANGUAGE\`, search \`$SEARCH_TERM\`"
    echo "- host: $(uname -srm 2>/dev/null || uname -a) | curl: $(curl --version 2>/dev/null | head -1)"
    echo "- work dir: \`$WORK\` (every downloaded body/zip is still there for inspection)"
    echo "- server log inspected: \`${LOG_FILE:-NOT FOUND — log-based checks were skipped}\`"
    echo
    echo "## Result: $STATUS_TEXT — $TOTAL checks ($PASS_N pass, $FAIL_N fail, $WARN_N warn, $SKIP_N skip)"
    echo
    if [ -n "$DETAILS" ]; then
        echo "## Failures and warnings (fix these first)"
        echo
        echo '```'
        printf '%s' "$DETAILS"
        echo '```'
        echo
    fi
    echo "## Every check"
    echo
    echo "| id | result | check | expected | measured |"
    echo "|---|---|---|---|---|"
    printf '%s' "$ROWS" | while IFS=$'\t' read -r rid rstat rname rexpect ractual; do
        [ -n "$rid" ] || continue
        echo "| $rid | $rstat | $(cell "$rname") | $(cell "$rexpect") | $(cell "$ractual") |"
    done
    echo
    echo "## Reading this report"
    echo
    echo "- Counts are **occurrence** counts, not \`grep -c\` line counts: the proxy emits one-line XML, so"
    echo "  \`grep -c\` answers 1 for a full document and 1 for an empty one. That is why '0 occurrences'"
    echo "  appears as a real number here."
    echo "- Exit code 2 means nothing was checked (server down / curl missing), not 'clean' — same convention"
    echo "  as the repo's tools."
    echo "- A WARN is not a defect but is worth reading: expired-looking credentials, an \`http://\` mirrorpath,"
    echo "  extra zip entries, and empty update windows all land here."
    echo "- To report a failure upstream: paste the check id, the command from the 'check' column, the whole"
    echo "  response body saved under \`$WORK\`, and the last lines of \`${LOG_FILE}\`."
} > "$REPORT"

echo "----------------------------------------------------------------------"
if [ "$FAIL_N" -gt 0 ]; then
    echo "$DETAILS"
fi
echo "RESULT: $STATUS_TEXT — $TOTAL checks ($PASS_N pass, $FAIL_N fail, $WARN_N warn, $SKIP_N skip)"
echo "report: $REPORT"
echo "downloads kept in: $WORK"

[ "$FAIL_N" -gt 0 ] && exit 1
exit 0
