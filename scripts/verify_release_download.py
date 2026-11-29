#!/usr/bin/env python3
"""Check a downloaded release before anyone publishes or installs it.

  python scripts/verify_release_download.py extended-release.zip --record evidence/release/release-903c771.json
  python scripts/verify_release_download.py DIRECTORY --commit SHA

The download is an extended-release artifact, as the zip that GitHub serves or unpacked into an
empty directory (dist/, release-manifest.json, release-decision.json). With --record it must be
the recorded release: the zip's SHA-256, exactly the recorded files, the recorded commit, source
tree, artifacts and decision. With --commit it is checked against its own manifest, as the
publish-release job does before it publishes: exactly the manifest's files, the manifest naming
that commit and listing build A, and the decision allowing both releases. Either way every file in
dist/ must have its SHA-256 and size. Files are read as bytes: nothing is unpacked to disk,
imported, installed or run.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import zipfile

MAX_BYTES = 64 * 1024 * 1024  # far above the artifacts; refuses a runaway member before reading it
ARTIFACT = "extended-release"
SIDE_FILES = ["release-manifest.json", "release-decision.json"]
ALLOWED = {"initial_release": True, "extended_release": True, "blocked_by": []}


def read_download(path: Path) -> dict[str, bytes]:
    """Every file of the download by its path inside the artifact, from the zip or its unpacked copy."""
    files: dict[str, bytes] = {}
    if path.is_file():
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                if info.file_size > MAX_BYTES:
                    raise ValueError(f"{info.filename} is larger than {MAX_BYTES} bytes")
                files[info.filename] = archive.read(info)
        return files
    for item in sorted(path.rglob("*")):
        name = item.relative_to(path).as_posix()
        if item.is_symlink():
            raise ValueError(f"{name} is a symbolic link")
        if item.is_file():
            if item.stat().st_size > MAX_BYTES:
                raise ValueError(f"{name} is larger than {MAX_BYTES} bytes")
            files[name] = item.read_bytes()
    return files


def compact(decision: dict) -> dict | None:
    """The decision file in the form the job printed (and the record keeps)."""
    try:
        return {"initial_release": decision["initial_release"]["allowed"],
                "extended_release": decision["extended_release"]["allowed"],
                "blocked_by": decision["extended_release"]["blocked_by"]}
    except (KeyError, TypeError):
        return None


def parts(files: dict[str, bytes]) -> tuple[dict, dict | None]:
    """The manifest and the compact decision; KeyError or ValueError when either cannot be read."""
    manifest = json.loads(files["release-manifest.json"])
    if not isinstance(manifest, dict):
        raise ValueError("the manifest is not an object")
    return manifest, compact(json.loads(files["release-decision.json"]))


def file_problems(files: dict[str, bytes], artifacts: list[dict], contents: list[str], *, recorded: bool) -> list[str]:
    """Exactly the expected files, and each artifact with its SHA-256 and size."""
    listing = "the recorded artifact" if recorded else "the manifest"
    problems = [f"{name} is not in {listing}" for name in sorted(set(files) - set(contents))]
    problems += [f"{name} is missing" for name in sorted(set(contents) - set(files))]
    for artifact in artifacts:
        content = files.get(f"dist/{artifact['name']}")
        if content is not None and (len(content) != artifact["bytes"]
                                    or hashlib.sha256(content).hexdigest() != artifact["sha256"]):
            problems.append(f"dist/{artifact['name']} does not have the "
                            f"{'recorded SHA-256 and size' if recorded else 'SHA-256 and size its manifest lists'}")
    return problems


def check(files: dict[str, bytes], record: dict, zip_sha256: str | None = None) -> list[str]:
    """Every difference from the record, one sentence each; empty when the download is the recorded release."""
    problems = []
    recorded = next(item for item in record["provenance"]["artifacts"] if item["name"] == ARTIFACT)
    if zip_sha256 is not None and zip_sha256 != recorded["zip_sha256"]:
        problems.append(f"the zip's SHA-256 is {zip_sha256}, not the recorded {recorded['zip_sha256']}")
    expected = record["manifest"]
    problems += file_problems(files, expected["artifacts"], recorded["contents"], recorded=True)
    try:
        manifest, decision = parts(files)
    except (KeyError, ValueError):
        return problems + ["the manifest or the decision cannot be read"]
    if manifest.get("commit") != expected["commit"]:
        problems.append(f"the manifest names commit {manifest.get('commit')}, not {expected['commit']}")
    if (manifest.get("source") or {}).get("tree_sha256") != expected["source"]["tree_sha256"]:
        problems.append("the manifest names another source tree than the record")
    if manifest.get("artifacts") != expected["artifacts"]:
        problems.append("the manifest lists other artifacts than the record")
    if decision is None or decision != record["decision"] or decision["extended_release"] is not True:
        problems.append(f"the decision is {decision}, not the recorded {record['decision']}")
    return problems


def check_self(files: dict[str, bytes], commit: str) -> list[str]:
    """Every problem of a download checked against its own manifest; empty when it may be published."""
    try:
        manifest, decision = parts(files)
        artifacts = list(manifest["artifacts"])
        names = [artifact["name"] for artifact in artifacts]
    except (KeyError, TypeError, ValueError):
        return ["the manifest or the decision cannot be read"]
    problems = file_problems(files, artifacts, [f"dist/{name}" for name in names] + SIDE_FILES, recorded=False)
    if manifest.get("commit") != commit:
        problems.append(f"the manifest names commit {manifest.get('commit')}, not {commit}")
    built = (((manifest.get("reproducibility") or {}).get("variants") or {}).get("A") or {}).get("artifacts")
    if built != artifacts:
        problems.append("the manifest's artifacts are not those of its build A")
    wheels = [name for name in names if name.endswith(".whl")]
    sdists = [name for name in names if name.endswith(".tar.gz")]
    if (len(names), len(wheels), len(sdists)) != (2, 1, 1):
        problems.append(f"the manifest lists {names}, not one wheel and one sdist")
    if decision != ALLOWED:
        problems.append(f"the decision is {decision}, not an allowed initial and extended release")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("download", type=Path, help="the extended-release zip, or an empty directory it was unpacked into")
    against = parser.add_mutually_exclusive_group(required=True)
    against.add_argument("--record", type=Path, help="evidence/release/release-<commit>.json")
    against.add_argument("--commit", help="the commit the download's own manifest must name")
    args = parser.parse_args(argv)
    try:
        files = read_download(args.download)
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        print(f"MISMATCH: cannot read the download: {error}", file=sys.stderr)
        return 1
    if args.record:
        record = json.loads(args.record.read_text(encoding="utf-8"))
        zip_sha256 = hashlib.sha256(args.download.read_bytes()).hexdigest() if args.download.is_file() else None
        problems, commit = check(files, record, zip_sha256), record["manifest"]["commit"]
        artifacts = record["manifest"]["artifacts"]
    else:
        problems, commit = check_self(files, args.commit), args.commit
        artifacts = [] if problems else parts(files)[0]["artifacts"]
    if problems:
        for problem in problems:
            print(f"MISMATCH: {problem}", file=sys.stderr)
        return 1
    for artifact in artifacts:
        print(f"{artifact['sha256']}  dist/{artifact['name']}")
    print(f"OK: the {'recorded ' if args.record else ''}release of {commit}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
