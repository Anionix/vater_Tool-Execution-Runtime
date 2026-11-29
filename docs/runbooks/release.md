# Runbook: release a build (task.operations.006 / 009 / 017)

CI builds every release, decides whether it may be published and publishes it:
nobody tags or uploads by hand. Published releases are on the repository's
Releases page. The 903c771 build, from before publishing was automated, is
recorded in [evidence/release/release-903c771.json](../../evidence/release/release-903c771.json).

## 1. What each push to main does

The `release-artifacts` job of `.github/workflows/python-verification.yml`
starts only after every verification job has passed, including
`optional-prototypes`, which runs the whole test suite. Then:

1. `scripts/release_gate.py` stops it on any failed security check: static
   policy, permission history, secret audit, and the saved and live
   vulnerability scans.
2. `scripts/release_manifest.py` builds the wheel and the sdist three times with
   the hash-locked setuptools and records the SHA-256 of every tracked file,
   both dependency locks and the artifacts, with what differed between the
   builds. Build A is kept as `release-artifacts`.
3. `scripts/release_decision.py` allows the initial release (9 gates) and the
   extended release (5 more) only while every gate's evidence is bound to the
   current files. Only an allowed extended release is kept as
   `extended-release` (`dist/`, `release-manifest.json`, `release-decision.json`).
4. `scripts/publish_release.py --dry-run` shows what publishing would do. On a
   pull request, nothing more happens.

On a push to main whose extended release was allowed, the `publish-release` job
then:

1. downloads that run's `extended-release` artifact;
2. refuses it unless it matches its own manifest and the pushed commit: exactly
   the listed files with their SHA-256 and size, build A, and a decision
   allowing both releases;
3. if the version in the artifact names has no tag yet, creates the tag
   `v<version>` at the pushed commit and a GitHub Release with both artifacts,
   `release-manifest.json` and `release-decision.json`, with the SHA-256 values
   in its notes, then checks the Release's assets;
4. if the tag exists, publishes nothing: a tag is never moved or reused.

It is the only job with write access (`contents: write`, `actions: read`), as
recorded in `docs/permission_history.jsonl`. Workflow artifacts are deleted
after 90 days; the Release keeps the files.

## 2. A new version

Every merge to main builds a release, but only a version without a tag is
published. Every build so far is 0.11.0: `pyproject.toml`, the artifact names
and the version the MCP server reports (`server_mcp.py`). Changing the version
is the owner's decision: `server_mcp.py` is pinned by the approval records
(`config/local_tool.json`, `evidence/formal/SHA256SUMS`), which change only on
the owner's explicit instruction, and every gate bound to `server_mcp.py` or
`pyproject.toml` must be verified again (section 5). After that change merges,
the next run on main publishes the new version.

## 3. Check a download

From a Release, put the two files under `dist/` next to
`release-manifest.json` and `release-decision.json`, then:

```bash
python scripts/verify_release_download.py DIRECTORY --commit COMMIT
```

`COMMIT` is the commit the Release's tag points to. A workflow artifact that
is recorded in the repository is checked against its record, zip or unpacked:

```bash
python scripts/verify_release_download.py extended-release.zip --record evidence/release/release-903c771.json
```

Both read the files only; nothing in the download is installed or run.

## 4. If publishing fails

The `publish-release` job fails, and publishes nothing more, when the download
does not match, the tags cannot be read, or the Release lacks an asset; its log
says which. A Release left incomplete is deleted together with its tag (on the
Releases page), and then the job is rerun.

## 5. After changing a bound file

Gate records bind the files their tests checked, this workflow among them, and
the release decision refuses the release while any gate is stale. After such a
change, rerun and rebind every stale gate in one step:

```bash
python scripts/evidence_freshness.py --refresh-stale-gates
```

A gate bound to another stale gate's record is refreshed after that one. The
scope gate has its own rebuild (`python scripts/rebuild_scope_gate.py`).

Uploading to a package index such as PyPI is outside this repository's gates.
