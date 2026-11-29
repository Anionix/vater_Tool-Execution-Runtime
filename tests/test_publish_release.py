"""Release automation: an allowed build is published once, as its version's tag and GitHub Release.

scripts/publish_release.py publishes only a download that checks out against its own manifest and
commit, only while the version's tag does not exist, and checks the Release's assets afterwards.
These tests drive it with a fake GitHub CLI and synthetic downloads, and check that the workflow
gives write access to the publish-release job alone, which runs only for a push to main whose
extended release was allowed, while every pull request runs the same script as a dry run.
"""
from __future__ import annotations

import hashlib
from importlib import util
import json
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def load(name: str):
    spec = util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


publish = load("publish_release")
verify = load("verify_release_download")
history = load("permission_history")
WORKFLOW = (ROOT / ".github" / "workflows" / "python-verification.yml").read_text(encoding="utf-8")
COMMIT, REPO, RUN = "c" * 40, "owner/repo", "https://github.com/owner/repo/actions/runs/1"
NAMES = ["verified_execution_prototype-1.2.3-py3-none-any.whl", "verified_execution_prototype-1.2.3.tar.gz"]


def download(tmp_path: Path, *, commit: str = COMMIT, allowed: bool = True) -> Path:
    directory = tmp_path / "extended-release"
    (directory / "dist").mkdir(parents=True)
    artifacts = []
    for name, data in zip(NAMES, (b"wheel bytes", b"sdist bytes")):
        (directory / "dist" / name).write_bytes(data)
        artifacts.append({"name": name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)})
    manifest = {"commit": commit, "artifacts": artifacts, "reproducibility": {"variants": {"A": {"artifacts": artifacts}}}}
    decision = {"initial_release": {"allowed": True, "gates": {}},
                "extended_release": {"allowed": allowed, "added_gates": {},
                                     "blocked_by": [] if allowed else ["gate.operations.completed"]}}
    (directory / "release-manifest.json").write_text(json.dumps(manifest))
    (directory / "release-decision.json").write_text(json.dumps(decision))
    return directory


class FakeGh:
    """Stands in for the GitHub CLI: answers the tag lookup, keeps what a create uploads, lists it back."""

    def __init__(self, tags=(), failing=None, listed=None):
        self.calls, self.tags, self.failing, self.listed = [], list(tags), failing, listed
        self.created, self.notes = {}, ""

    def __call__(self, *args):
        self.calls.append(args)
        if self.failing and args[0] == self.failing:
            return subprocess.CompletedProcess(args, 1, "", "HTTP 502")
        if args[0] == "api":
            prefix = args[1].rsplit("/", 1)[1]
            refs = [{"ref": f"refs/tags/{tag}"} for tag in self.tags if tag.startswith(prefix)]
            return subprocess.CompletedProcess(args, 0, json.dumps(refs), "")
        if args[:2] == ("release", "create"):
            self.created = {Path(name).name: Path(name).stat().st_size for name in args[3:args.index("--repo")]}
            self.notes = Path(args[args.index("--notes-file") + 1]).read_text(encoding="utf-8")
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[:2] == ("release", "view"):
            assets = self.created if self.listed is None else self.listed
            return subprocess.CompletedProcess(args, 0, json.dumps(
                {"assets": [{"name": name, "size": size} for name, size in assets.items()]}), "")
        raise AssertionError(f"unexpected gh call {args}")


def creates(gh: FakeGh) -> list[tuple]:
    return [call for call in gh.calls if call[:2] == ("release", "create")]


def test_an_allowed_download_is_published_as_its_version_tag_at_its_commit(tmp_path):
    gh = FakeGh(tags=["v1.2.30"])  # another version that merely shares the prefix
    result = publish.publish(download(tmp_path), COMMIT, REPO, RUN, gh=gh)
    expected = {name: 11 for name in NAMES}
    expected.update({name: len((tmp_path / "extended-release" / name).read_bytes())
                     for name in ("release-manifest.json", "release-decision.json")})
    assert result == {"tag": "v1.2.3", "published": True, "commit": COMMIT, "assets": expected}
    [create] = creates(gh)
    assert create[2] == "v1.2.3" and create[create.index("--target") + 1] == COMMIT
    assert create[create.index("--repo") + 1] == REPO and gh.created == expected
    for name in NAMES:
        assert hashlib.sha256((tmp_path / "extended-release/dist" / name).read_bytes()).hexdigest() in gh.notes
    assert COMMIT in gh.notes and RUN in gh.notes and f"--commit {COMMIT}" in gh.notes


def test_an_existing_tag_is_never_moved_or_reused(tmp_path):
    gh = FakeGh(tags=["v1.2.3"])
    result = publish.publish(download(tmp_path), COMMIT, REPO, RUN, gh=gh)
    assert result["published"] is False and "exists already" in result["reason"]
    assert creates(gh) == []


def test_a_dry_run_creates_nothing_and_shows_the_command_and_the_notes(tmp_path):
    gh = FakeGh()
    result = publish.publish(download(tmp_path), COMMIT, REPO, RUN, dry_run=True, gh=gh)
    assert result["would_run"][:4] == ["gh", "release", "create", "v1.2.3"] and "--target" in result["would_run"]
    assert [call[0] for call in gh.calls] == ["api"] and COMMIT in result["notes"]


def tampered(tmp_path: Path) -> Path:
    directory = download(tmp_path)
    (directory / "dist" / NAMES[0]).write_bytes(b"other wheel")
    return directory


def with_extra_file(tmp_path: Path) -> Path:
    directory = download(tmp_path)
    (directory / "dist" / "extra.txt").write_text("x")
    return directory


@pytest.mark.parametrize("make, expected", [
    (lambda tmp: download(tmp, commit="d" * 40), "the manifest names commit " + "d" * 40),
    (lambda tmp: download(tmp, allowed=False), "not an allowed initial and extended release"),
    (tampered, "SHA-256 and size its manifest lists"),
    (with_extra_file, "dist/extra.txt is not in the manifest"),
])
def test_a_download_that_does_not_check_out_is_refused_before_any_call(tmp_path, make, expected):
    gh = FakeGh()
    with pytest.raises(publish.PublishError, match=re.escape(expected)):
        publish.publish(make(tmp_path), COMMIT, REPO, RUN, gh=gh)
    assert gh.calls == []


def test_an_unreadable_tag_list_or_an_incomplete_release_fails_loudly(tmp_path):
    gh = FakeGh(failing="api")
    with pytest.raises(publish.PublishError, match="cannot read the tags"):
        publish.publish(download(tmp_path), COMMIT, REPO, RUN, gh=gh)
    assert creates(gh) == []  # unsure means no publish
    gh = FakeGh(listed={NAMES[0]: 11})
    with pytest.raises(publish.PublishError, match="delete the Release and the tag"):
        publish.publish(tmp_path / "extended-release", COMMIT, REPO, RUN, gh=gh)


def test_the_version_is_the_one_both_artifact_names_carry():
    assert publish.version_of([{"name": name} for name in NAMES]) == "1.2.3"
    with pytest.raises(publish.PublishError, match="same version"):
        publish.version_of([{"name": NAMES[0]}, {"name": "verified_execution_prototype-1.2.4.tar.gz"}])


def test_the_command_line_refuses_without_calling_github_and_the_check_accepts_by_commit(tmp_path, capsys):
    directory = download(tmp_path)
    assert publish.main([str(directory), "--commit", "d" * 40, "--repo", REPO, "--run-url", RUN]) == 1
    assert "NOT PUBLISHED" in capsys.readouterr().err
    assert verify.main([str(directory), "--commit", COMMIT]) == 0
    assert f"OK: the release of {COMMIT}" in capsys.readouterr().out
    assert verify.main([str(directory), "--commit", "d" * 40]) == 1


def job(name: str) -> str:
    return re.split(r"\n  (?=[A-Za-z0-9_-]+:\n)", WORKFLOW.split(f"\n  {name}:\n", 1)[1], maxsplit=1)[0]


def test_only_the_publish_job_can_write_and_only_for_an_allowed_push_to_main():
    assert history.workflow_permissions(WORKFLOW) == {"workflow": {"contents": "read"},
                                                     "jobs.publish-release": {"contents": "write", "actions": "read"}}
    publishing = job("publish-release")
    assert "    needs: release-artifacts\n" in publishing
    condition = re.search(r"\n    if: (.+)\n", publishing).group(1)
    assert condition == ("github.event_name == 'push' && github.ref == 'refs/heads/main' "
                         "&& needs.release-artifacts.outputs.extended == 'true'")
    assert "cancel-in-progress: false" in publishing and "persist-credentials: false" in publishing
    assert 'gh run download "$GITHUB_RUN_ID"' in publishing and "--name extended-release" in publishing
    assert "python scripts/publish_release.py" in publishing and "--dry-run" not in publishing


def test_the_release_job_stays_read_only_exposes_its_decision_and_dry_runs_the_publish():
    release = job("release-artifacts")
    assert "permissions:" not in release
    assert "    outputs:\n      extended: ${{ steps.decision.outputs.extended }}\n" in release
    dry_run = release.split("- name: Check what publishing this release would do", 1)[1].split("- name:", 1)[0]
    assert "if: steps.decision.outputs.extended == 'true'" in dry_run
    assert "python scripts/publish_release.py" in dry_run and "--dry-run" in dry_run


def test_every_test_runs_in_ci_and_must_all_pass():
    prototypes = job("optional-prototypes")
    assert "run: python -m pytest -q -o addopts= -p no:cacheprovider --junitxml=full-suite.xml tests\n" in prototypes
    minimum = int(re.search(r"check_test_report\.py full-suite\.xml --minimum (\d+)", prototypes).group(1))
    assert minimum >= 1800  # a floor against a run that silently collects less
