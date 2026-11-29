#!/usr/bin/env python3
"""Check a downloaded release against its committed record before anyone publishes it.

  python scripts/verify_release_download.py extended-release.zip --record evidence/release/release-903c771.json

The download is the extended-release artifact of the run the record names, as the zip that
GitHub serves or unpacked into an empty directory. The check passes only if the zip has the
recorded SHA-256, the download holds exactly the recorded files, the manifest names the recorded
commit, source tree and artifacts, the decision allows both releases as recorded, and every file
in dist/ has the recorded SHA-256 and size. Files are read as bytes: nothing is unpacked to disk,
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


def check(files: dict[str, bytes], record: dict, zip_sha256: str | None = None) -> list[str]:
    """Every difference from the record, one sentence each; empty when the download is the recorded release."""
    problems = []
    recorded = next(item for item in record["provenance"]["artifacts"] if item["name"] == ARTIFACT)
    if zip_sha256 is not None and zip_sha256 != recorded["zip_sha256"]:
        problems.append(f"the zip's SHA-256 is {zip_sha256}, not the recorded {recorded['zip_sha256']}")
    for name in sorted(set(files) - set(recorded["contents"])):
        problems.append(f"{name} is not in the recorded artifact")
    for name in sorted(set(recorded["contents"]) - set(files)):
        problems.append(f"{name} is missing")
    expected = record["manifest"]
    try:
        manifest = json.loads(files["release-manifest.json"])
        decision = compact(json.loads(files["release-decision.json"]))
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
    for artifact in expected["artifacts"]:
        content = files.get(f"dist/{artifact['name']}")
        if content is not None and (len(content) != artifact["bytes"]
                                    or hashlib.sha256(content).hexdigest() != artifact["sha256"]):
            problems.append(f"dist/{artifact['name']} does not have the recorded SHA-256 and size")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("download", type=Path, help="the extended-release zip, or an empty directory it was unpacked into")
    parser.add_argument("--record", type=Path, required=True, help="evidence/release/release-<commit>.json")
    args = parser.parse_args(argv)
    record = json.loads(args.record.read_text(encoding="utf-8"))
    try:
        files = read_download(args.download)
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        print(f"MISMATCH: cannot read the download: {error}", file=sys.stderr)
        return 1
    zip_sha256 = hashlib.sha256(args.download.read_bytes()).hexdigest() if args.download.is_file() else None
    problems = check(files, record, zip_sha256)
    if problems:
        for problem in problems:
            print(f"MISMATCH: {problem}", file=sys.stderr)
        return 1
    for artifact in record["manifest"]["artifacts"]:
        print(f"{artifact['sha256']}  dist/{artifact['name']}")
    print(f"OK: the recorded release of {record['manifest']['commit']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
