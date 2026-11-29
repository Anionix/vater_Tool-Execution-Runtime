#!/usr/bin/env python3
"""Publish an allowed extended release once, as its version's tag and GitHub Release.

  python scripts/publish_release.py DOWNLOAD --commit SHA --repo OWNER/NAME --run-url URL [--dry-run]

The publish-release job of .github/workflows/python-verification.yml runs this on pushes to main,
after release-artifacts allowed the extended release; that job alone holds write access, and
release-artifacts runs it with --dry-run on every pull request. DOWNLOAD is the run's
extended-release artifact, unpacked. Nothing is published unless the download checks out against
its own manifest (scripts/verify_release_download.py: exactly the listed files with their SHA-256
and size, the manifest naming COMMIT and listing build A, the decision allowing both releases). The
version comes from the artifact names. When the tag v<version> exists already, made by an earlier
run or by a person, nothing is published: a tag is never moved and a version is released once.
Otherwise `gh release create v<version> --target COMMIT` makes the tag and the Release with both
artifacts, the manifest and the decision, and the SHA-256 values in its notes; afterwards the
Release must list every asset with its size. --dry-run does everything except the create.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from verify_release_download import SIDE_FILES, check_self, read_download  # noqa: E402

VERSION = r"(\d+\.\d+\.\d+)"
WHEEL = re.compile(rf"verified_execution_prototype-{VERSION}-py3-none-any\.whl")
SDIST = re.compile(rf"verified_execution_prototype-{VERSION}\.tar\.gz")


class PublishError(RuntimeError):
    pass


def run_gh(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=False, timeout=180)


def version_of(artifacts: list[dict]) -> str:
    """The one version both artifact names carry."""
    names = [artifact["name"] for artifact in artifacts]
    wheels = [match.group(1) for name in names if (match := WHEEL.fullmatch(name))]
    sdists = [match.group(1) for name in names if (match := SDIST.fullmatch(name))]
    if len(names) != 2 or len(wheels) != 1 or wheels != sdists:
        raise PublishError(f"expected one wheel and one sdist of the same version, found {names}")
    return wheels[0]


def tag_exists(repo: str, tag: str, gh=run_gh) -> bool:
    done = gh("api", f"repos/{repo}/git/matching-refs/tags/{tag}")
    if done.returncode != 0:  # unsure means no publish
        raise PublishError(f"cannot read the tags of {repo}: {done.stderr.strip()[:300]}")
    return any(ref.get("ref") == f"refs/tags/{tag}" for ref in json.loads(done.stdout or "[]"))


def notes(manifest: dict, commit: str, run_url: str, version: str) -> str:
    rows = "\n".join(f"| `{a['name']}` | `{a['sha256']}` | {a['bytes']} |" for a in manifest["artifacts"])
    return (f"verified-execution-prototype {version}, built from {commit} by {run_url}\n\n"
            "Published automatically: every verification job and the release gate's security checks passed, "
            "and the release decision allowed the initial and the extended release (release-decision.json). "
            "release-manifest.json holds the SHA-256 of every source file, both dependency locks and the "
            "reproducibility trial.\n\n"
            f"| File | SHA-256 | Bytes |\n| --- | --- | --- |\n{rows}\n\n"
            "To check a download, put the two files under dist/ next to the manifest and the decision and run "
            f"`python scripts/verify_release_download.py <directory> --commit {commit}`.\n")


def published_assets(repo: str, tag: str, gh=run_gh) -> dict[str, int]:
    done = gh("release", "view", tag, "--repo", repo, "--json", "assets")
    if done.returncode != 0:
        raise PublishError(f"cannot read the Release {tag}: {done.stderr.strip()[:300]}")
    return {asset["name"]: asset["size"] for asset in json.loads(done.stdout)["assets"]}


def publish(download: Path, commit: str, repo: str, run_url: str, *, dry_run: bool = False, gh=run_gh) -> dict:
    files = read_download(download)
    problems = check_self(files, commit)
    if problems:
        raise PublishError("the download does not check out: " + "; ".join(problems))
    manifest = json.loads(files["release-manifest.json"])
    version = version_of(manifest["artifacts"])
    tag = f"v{version}"
    if tag_exists(repo, tag, gh):
        return {"tag": tag, "published": False, "reason": f"{tag} exists already; a tag is never moved or reused"}
    assets = {f"dist/{a['name']}": a["bytes"] for a in manifest["artifacts"]}
    assets.update({name: len(files[name]) for name in SIDE_FILES})
    with tempfile.TemporaryDirectory() as scratch:
        notes_file = Path(scratch) / "notes.md"
        notes_file.write_text(notes(manifest, commit, run_url, version), encoding="utf-8")
        command = ["release", "create", tag, *(str(download / name) for name in assets), "--repo", repo,
                   "--target", commit, "--title", tag, "--notes-file", str(notes_file)]
        if dry_run:
            return {"tag": tag, "published": False, "reason": "dry run", "would_run": ["gh", *command[:-1], "<notes>"],
                    "notes": notes_file.read_text(encoding="utf-8")}
        done = gh(*command)
    if done.returncode != 0:
        raise PublishError(f"gh release create failed: {done.stderr.strip()[:500]}")
    listed = published_assets(repo, tag, gh)
    expected = {Path(name).name: size for name, size in assets.items()}
    if listed != expected:
        raise PublishError(f"the Release {tag} lists {listed}, not {expected}; delete the Release and the tag, "
                           "then rerun the job")
    return {"tag": tag, "published": True, "commit": commit, "assets": expected}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("download", type=Path, help="the run's extended-release artifact, unpacked")
    parser.add_argument("--commit", required=True)
    parser.add_argument("--repo", required=True, help="OWNER/NAME")
    parser.add_argument("--run-url", required=True)
    parser.add_argument("--dry-run", action="store_true", help="check everything, create nothing")
    args = parser.parse_args(argv)
    try:
        result = publish(args.download, args.commit, args.repo, args.run_url, dry_run=args.dry_run)
    except (PublishError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"NOT PUBLISHED: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
