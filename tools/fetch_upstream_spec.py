"""Fetch the pinned v4 OpenAPI spec from upstream and hash-verify it before writing anything.

Replaces the 115 KB copy this repository used to commit at `docs/reference/v4-swagger.yml`. §7 open question #7
was resolved as **citations + permalinks**, the same model §3 adopted for the upstream C#: line-number citations
are meaningful only against one pinned revision, and a verbatim copy of a document whose owner publishes no
licence is not something to redistribute.

WHAT THIS DOES
  1. GETs `docs/swagger.yml` at the pinned commit (`upstream_spec.RAW_PERMALINK`).
  2. Computes git's blob hash over the exact bytes received.
  3. Writes it ONLY if the hash equals the pin. A mismatch is reported and nothing is written, so a drifted
     upstream can never quietly become this repository's ground truth (trap 24).

Writes to /tmp/upstream-spec/, outside the repository: nothing here can dirty a tree (trap 21/28), and no
distribution ships it. Bytes are written verbatim — including the missing trailing newline that makes the file
4264 lines rather than the 4263 `wc -l` reports (trap 3 / trap 25). Adding a newline would change the blob and
destroy the identity check.

IDEMPOTENT ON PURPOSE
If the copy already exists and matches the pin, it is left untouched and no request is made (`--verify-only`,
and by default when the file is already correct). `attest_vendored_blobs.py` established this rule: a §0 command
that rewrites a tracked-adjacent file on every run makes "expect a clean tree" unfalsifiable.

EXIT CODES (trap 39's convention, reused rather than reinvented)
  0  the pinned copy is present and hash-verified
  1  something was fetched but does not match the pin — real drift, not an inconclusive result
  2  nothing could be checked: no network, blocked host, or a fetch failure that says nothing about the spec

Stdlib only (urllib), so `pyproject.toml`'s dependency set is unchanged and CI installs the same packages as
before.
"""

from __future__ import annotations

import argparse
import pathlib
import sys
import urllib.error
import urllib.request

# Sibling import works because `python3 tools/fetch_upstream_spec.py` puts tools/ at sys.path[0].
import upstream_spec as us

USER_AGENT = "mptvseries_api-citation-audit (+https://github.com/madmickstar/mptvseries-api)"


def fetch(url: str, timeout: int) -> bytes | None:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        print(f"HTTP {exc.code} fetching {url}")
        return None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"could not fetch {url}: {exc}")
        return None


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="check the copy already on disk against the pin and make no request at all",
    )
    parser.add_argument("--timeout", type=int, default=30, help="seconds to wait for upstream (default 30)")
    parser.add_argument(
        "--out",
        type=pathlib.Path,
        default=us.FETCHED_SPEC,
        help=f"where to write the verified copy (default {us.FETCHED_SPEC})",
    )
    args = parser.parse_args(argv)

    out: pathlib.Path = args.out

    # Already correct? Then do nothing. Re-downloading a file that is already byte-identical to the pin buys
    # nothing and makes this command depend on the network for no reason (trap 21).
    if out.is_file():
        existing = out.read_bytes()
        ok, detail = us.verify(existing)
        if ok:
            print(f"{out} already matches the pin: {detail}")
            print(f"  permalink: {us.PERMALINK}")
            print("Nothing changed, so no request was made and the file was left untouched.")
            return 0
        if args.verify_only:
            print(f"SPEC DRIFT in {out}: {detail}")
            return 1

    if args.verify_only:
        print(us.describe_absence())
        return 2

    print(f"fetching {us.RAW_PERMALINK}")
    raw = fetch(us.RAW_PERMALINK, args.timeout)
    if raw is None:
        # A failed request is not evidence about the spec or about our citations. Report it as "not checked"
        # rather than as drift (trap 39), and never write a partial or unverified body.
        print("Fetch failed. Nothing was written, so no unverified copy can become ground truth.")
        print("Exit 2 = not checked, NOT 'checked and clean'.")
        return 2

    ok, detail = us.verify(raw)
    if not ok:
        # This is the interesting failure, and it must outrank "inconclusive": upstream moved under the pin's
        # citations, or the URL stopped serving what we think it serves. Every `swagger :NNN` citation needs a
        # human to re-open the file (trap 24). Nothing is written.
        print(f"SPEC DRIFT: {detail}")
        print(
            "Not written. Re-check every `swagger :NNN` citation and documented anchor against the opened "
            "file before trusting any of them."
        )
        return 1

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(raw)  # verbatim bytes: no trailing newline added, no CRLF translation
    lines = raw.decode("utf-8", "replace").splitlines()
    print(f"wrote {out}: {detail}, {len(lines)} lines")
    print(f"  pinned at {us.UPSTREAM_REPO}@{us.PIN_COMMIT} path {us.UPSTREAM_PATH}")
    print(f"  permalink: {us.PERMALINK}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
