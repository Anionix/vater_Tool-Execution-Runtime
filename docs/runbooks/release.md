# Runbook: release a build (task.operations.006 / 009 / 017)

CI builds every release and decides whether it may be published; tagging and
publishing are left to a person, because the workflow token is read-only.
Recorded releases: [903c771](../../evidence/release/release-903c771.json).

## 1. What each push to main does

The `release-artifacts` job of `.github/workflows/python-verification.yml`
starts only after every verification job has passed, and then:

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

Workflow artifacts are deleted after 90 days.

## 2. Record the release

Choose a push run on main whose jobs all passed and whose decision allowed the
release. Record it as `evidence/release/release-<short commit>.json`, as for
903c771: the JSON that the gate, manifest and decision steps printed (from the
job log), the run, job and artifact identifiers, the SHA-256 of each artifact
zip (printed by its upload step) and the expiry date.
`tests/test_release_record.py` checks the 903c771 record; adapt it for a new
one. The hashes stay in the repository after the artifacts expire.

## 3. Download and check

Download `extended-release` from the run's summary page (Artifacts), then:

```bash
python scripts/verify_release_download.py extended-release.zip --record evidence/release/release-903c771.json
```

It passes only if the zip has the recorded SHA-256, the manifest names the
recorded commit, source tree and artifacts, the decision allows both releases,
and every file in `dist/` has the recorded SHA-256 and size. It reads the files
only; nothing in the download is installed or run. Do not publish a download it
rejects.

## 4. The version

Every build so far is 0.11.0: `pyproject.toml`, the artifact names and the
version the MCP server reports (`server_mcp.py`). Builds of different commits
therefore share file names, and a release is identified by its commit and the
recorded SHA-256 values. Changing the version is the owner's decision:
`server_mcp.py` is pinned by the approval records (`config/local_tool.json`,
`evidence/formal/SHA256SUMS`), which change only on the owner's explicit
instruction, and every gate record bound to `server_mcp.py` or `pyproject.toml`
must be verified again (`python scripts/evidence_freshness.py` lists the stale
ones) before a run can allow the release.

## 5. Tag and publish (a person)

With push rights, tag the recorded commit, for example:

```bash
git tag -a v0.11.0 903c77146fd68a58e107bb2fb2135755eef65cf2 -m "verified-execution-prototype 0.11.0"
```

```bash
git push origin v0.11.0
```

Then create a GitHub Release from the tag (Releases → Draft a new release) and
attach the two files of `dist/` and `release-manifest.json` from the checked
download, with their SHA-256 values in the notes. With the GitHub CLI, from the
unpacked download:

```bash
gh release create v0.11.0 dist/*.whl dist/*.tar.gz release-manifest.json --verify-tag --title "0.11.0 (903c771)" --notes "SHA-256 values: evidence/release/release-903c771.json"
```

Uploading to a package index such as PyPI is outside this repository's gates.
