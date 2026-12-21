# Upstream C# reference — pinned provenance

This project's design notes, docstrings and test names cite the **MP-TVSeries** plugin's
C# sources by `file.cs:line`. Those line numbers are only meaningful against one commit,
so everything is pinned:

* repository: <https://github.com/damienhaynes/mptvseries>
* commit: `3964667b2072b037de7fc40bdb6034d500263f25` — *Optimize online update processing to only process series of interest.* (2020-03-22)
* that commit is still the tip of `master` today, and every permalink below is addressed by commit SHA, so it cannot drift.

The C# files themselves are **not** vendored here: upstream publishes no LICENSE file on any branch, so there is no grant we could redistribute under. Read them through the permalinks.

| file | status | path at pinned commit | lines | blob sha1 | licence header in file | source |
| --- | --- | --- | --- | --- | --- | --- |
| `APIKey.Designer.cs` | vendored, now removed | `Online Parsing Classes/APIKey.Designer.cs` | 72 | `ad123b5e2d3b` | *none* | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/Online%20Parsing%20Classes/APIKey.Designer.cs) |
| `GetActors.cs` | vendored, now removed | `Online Parsing Classes/GetActors.cs` | 47 | `ca834fd217c9` | *none* | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/Online%20Parsing%20Classes/GetActors.cs) |
| `GetBanner.cs` | vendored, now removed | `Online Parsing Classes/GetBanner.cs` | 581 | `18173fc50c9c` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/Online%20Parsing%20Classes/GetBanner.cs) |
| `GetEpisodes.cs` | vendored, now removed | `Online Parsing Classes/GetEpisodes.cs` | 73 | `86d70a8fa836` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/Online%20Parsing%20Classes/GetEpisodes.cs) |
| `GetLanguages.cs` | vendored, now removed | `Online Parsing Classes/GetLanguages.cs` | 78 | `bb63bd73e84a` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/Online%20Parsing%20Classes/GetLanguages.cs) |
| `GetSeries.cs` | vendored, now removed | `Online Parsing Classes/GetSeries.cs` | 157 | `e4c7713c2c7e` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/Online%20Parsing%20Classes/GetSeries.cs) |
| `GetUpdates.cs` | vendored, now removed | `Online Parsing Classes/GetUpdates.cs` | 202 | `2f84bdd22f84` | *none* | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/Online%20Parsing%20Classes/GetUpdates.cs) |
| `GetUserFavourites.cs` | vendored, now removed | `Online Parsing Classes/GetUserFavourites.cs` | 74 | `459acf32f04a` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/Online%20Parsing%20Classes/GetUserFavourites.cs) |
| `GetUserRatings.cs` | vendored, now removed | `Online Parsing Classes/GetUserRatings.cs` | 176 | `48ec39f41ee5` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/Online%20Parsing%20Classes/GetUserRatings.cs) |
| `OnlineAPI.cs` | vendored, now removed | `Online Parsing Classes/OnlineAPI.cs` | 600 | `74feb8c4d525` | *none* | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/Online%20Parsing%20Classes/OnlineAPI.cs) |
| `OnlineParse.cs` | vendored, now removed | `Online Parsing Classes/OnlineParse.cs` | 3301 | `c57c84fe86ec` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/Online%20Parsing%20Classes/OnlineParse.cs) |
| `UpdateSeries.cs` | vendored, now removed | `Online Parsing Classes/UpdateSeries.cs` | 174 | `baa46f8f36d5` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/Online%20Parsing%20Classes/UpdateSeries.cs) |
| `UserInputResult.cs` | vendored, now removed | `Online Parsing Classes/UserInputResult.cs` | 38 | `c20e23b73ad6` | *none* | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/Online%20Parsing%20Classes/UserInputResult.cs) |
| `DBActor.cs` | cited only | `DB Classes/DBActor.cs` | 226 | `47432dd19cd2` | *none* | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/DB%20Classes/DBActor.cs) |
| `DBFanart.cs` | cited only | `DB Classes/DBFanart.cs` | 386 | `fc062e261911` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/DB%20Classes/DBFanart.cs) |
| `DBOnlineEpisode.cs` | cited only | `DB Classes/DBOnlineEpisode.cs` | 310 | `a9a9cfd4a39a` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/DB%20Classes/DBOnlineEpisode.cs) |
| `DBOnlineMirrors.cs` | cited only | `DB Classes/DBOnlineMirrors.cs` | 269 | `4485d60196a6` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/DB%20Classes/DBOnlineMirrors.cs) |
| `DBOnlineSeries.cs` | cited only | `DB Classes/DBOnlineSeries.cs` | 330 | `aa2efffd814e` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/DB%20Classes/DBOnlineSeries.cs) |
| `DBOptions.cs` | cited only | `DB Classes/DBOptions.cs` | 692 | `170a75b65a54` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/DB%20Classes/DBOptions.cs) |
| `DBSeries.cs` | cited only | `DB Classes/DBSeries.cs` | 1049 | `39ffe57f6490` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/DB%20Classes/DBSeries.cs) |
| `FanartChooser.cs` | cited only | `FanartChooser.cs` | 1085 | `6bc00ae98d35` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/FanartChooser.cs) |
| `GUIConfiguration.cs` | cited only | `Configuration/GUIConfiguration.cs` | 5119 | `d798f40cfc8d` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/Configuration/GUIConfiguration.cs) |
| `TVSeriesPlugin.cs` | cited only | `TVSeriesPlugin.cs` | 6857 | `e4d514f0e791` | LGPL-2.1+ header | [permalink](https://github.com/damienhaynes/mptvseries/blob/3964667b2072b037de7fc40bdb6034d500263f25/MP-TVSeries/TVSeriesPlugin.cs) |

## Why the header column matters

Seventeen of the twenty-three files listed above open with an explicit *GNU Lesser General Public License v2.1 or later* header (8 of the 13 formerly-vendored ones, 9 of the 10 cited-only ones). Six carry no licence text at all: `APIKey.Designer.cs`, `GetActors.cs`, `GetUpdates.cs`, `OnlineAPI.cs`, `UserInputResult.cs` and `DBActor.cs`. That asymmetry is exactly why nothing is copied into this repo: with no upstream licence file and no `license` field, we cannot assert a redistribution grant for any of them, so citations-and-permalinks is the only defensible model.

## How to reproduce the verification

```bash
git clone --branch master https://github.com/damienhaynes/mptvseries /tmp/mptv
git -C /tmp/mptv ls-tree -r 3964667b2072b037de7fc40bdb6034d500263f25 -- MP-TVSeries | grep '\.cs$'
```

The vendored copies that used to live in `docs/reference/mp-tvseries/` were **byte-identical** to the blobs listed above — compared with `git show <commit>:<path>`, not after normalisation. Twelve are CRLF and `APIKey.Designer.cs` is LF, matching upstream exactly; they were removed in the commit that added this file.

That byte-identity claim no longer has a live reproduction path inside this repository: the commits that
held those copies were rewritten away (see below). It survives as a *recorded* fact,
[vendored-blob-attestation.json](vendored-blob-attestation.json), which pairs our blob SHA-1 with the
upstream one for all 13 files. `tools/verify_provenance.py` reads that file when history no longer
carries the copies.

### Resolved: history was rewritten before the first push

Deleting the files changed the tip but not the object store — their blobs stayed reachable through every
commit that had ever held them, so publishing as-is would still have published all of them. That was
measured rather than assumed: **104 blob instances** across 8 commit trees.

The decision taken was to **rewrite history before any push**, since there was no remote and no
collaborators to disrupt. It was carried out in a throwaway clone, never against the working tree,
because `git filter-repo` refuses to rewrite anything that does not look like a fresh clone unless you
pass `--force`, and describes rewriting as irreversible ("including immediate pruning of reflogs and old
objects"):

```bash
git clone --no-local . /tmp/mptvseries_api-rewrite      # --no-local is required for a local clone
cd /tmp/mptvseries_api-rewrite
git filter-repo --path docs/reference/mp-tvseries/ --invert-paths   # note: -paths, plural
```

Measured outcome, verified against a `git bundle` backup of the pre-rewrite repository. These numbers were
taken **at the moment of the swap**; do not expect to recompute them today, because commits made afterwards
legitimately moved HEAD's tree on:

| check | before | after |
| --- | --- | --- |
| blob instances in history | 104 | **0** |
| commit count | unchanged | unchanged |
| tracked file set | — | identical |
| tip tree hash *at the swap* | `7d01a7fd…` | **`7d01a7fd…` (same)** |
| vendored blobs still present as objects | 13 | **0** |
| `.git` size | 1.8 MB | 368 KB |
| `git fsck --full` | clean | clean |

The equal tip tree hash at the swap is the load-bearing check: every tracked file was byte-identical before
and after, so the rewrite removed only the vendored blobs and their commit objects. The invariant that
still holds today is a different one: **0** `mp-tvseries/*.cs` blob instances reachable from any commit,
and none of the attested blob hashes present in the object store.

Two things to know if you are reading this repository later:

* **Every commit SHA quoted in any older document or note is now invalid.** Rewriting changes commit
  hashes. Cite work by subject line or by section name, never by a SHA copied out of prose.
* The rewrite was only safe for the provenance claim because blob hashes are content-addressed: they
  survive rewriting, commit SHAs do not. Run `tools/attest_vendored_blobs.py` *before* any future
  filtering, or the byte-identity evidence is destroyed with the commits that carried it.

The alternative, kept here for completeness, was to accept it: verbatim copies of already-public
upstream files whose permalinks are published above, never distributed — the sdist `include` list has
always been `[src, docs/route-map.md, README.md, LICENSE, tests]`, so no wheel or sdist ever contained
them.
