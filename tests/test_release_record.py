"""The recorded release of 903c771, and the check of a downloaded copy against it.

evidence/release/release-903c771.json keeps what the main run's release-artifacts job printed
(gate, manifest, decision) with the run, job and artifact identifiers, after the workflow
artifacts expire. These tests check that the record holds together and that
scripts/verify_release_download.py accepts exactly the recorded files. The record is history:
nothing here compares it with the files of later commits.
"""
from __future__ import annotations

from datetime import date, timedelta
import hashlib
from importlib import util
import json
from pathlib import Path
import re
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
RECORD = json.loads((ROOT / "evidence" / "release" / "release-903c771.json").read_text(encoding="utf-8"))
HEX40, HEX64 = re.compile(r"[0-9a-f]{40}"), re.compile(r"[0-9a-f]{64}")


def load(name: str):
    spec = util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


verify = load("verify_release_download")


def test_every_job_of_the_run_passed_and_the_release_job_needed_them_all():
    provenance = RECORD["provenance"]
    assert (provenance["event"], provenance["branch"]) == ("push", "main")
    assert HEX40.fullmatch(provenance["head_sha"]) and provenance["head_sha"] == RECORD["manifest"]["commit"]
    jobs = {job["name"]: job for job in provenance["jobs"]}
    assert all(job["conclusion"] == "success" and job["url"] == f"{provenance['run_url']}/job/{job['id']}"
               for job in jobs.values())
    release = provenance["release_job"]
    assert jobs[release["name"]]["id"] == release["id"]
    assert set(release["needs"]) | {release["name"]} == set(jobs)


def test_the_gate_passed_and_the_decision_allowed_both_releases():
    gate = RECORD["gate"]
    assert gate["release_allowed"] is True and gate["failed"] == []
    assert set(gate["checks"]) == {"static_policy", "permission_history", "secret_audit",
                                   "saved_vulnerability_scan", "live_vulnerability_scan"}
    assert all(check == {"returncode": 0, "passed": True} for check in gate["checks"].values())
    assert RECORD["decision"] == {"initial_release": True, "extended_release": True, "blocked_by": []}


def test_the_published_files_are_the_controlled_build_with_its_differences_listed():
    manifest = RECORD["manifest"]
    trial = manifest["reproducibility"]
    assert manifest["artifacts"] == trial["variants"]["A"]["artifacts"]  # the job publishes build A
    assert sorted(re.sub(r"-\d+\.\d+\.\d+", "", a["name"]) for a in manifest["artifacts"]) == [
        "verified_execution_prototype-py3-none-any.whl", "verified_execution_prototype.tar.gz"]
    assert all(HEX64.fullmatch(a["sha256"]) and a["bytes"] > 0 for a in manifest["artifacts"])
    assert manifest["source"]["files"] > 100 and HEX64.fullmatch(manifest["source"]["tree_sha256"])
    assert trial["controlled_identical"] is (trial["controlled_differences"] == [])
    hashes = {name: {x["name"]: x["sha256"] for x in trial["variants"][name]["artifacts"]} for name in "AB"}
    differing = {group["artifact"] for group in trial["controlled_differences"]}
    assert {name for name in hashes["A"] if hashes["A"][name] != hashes["B"].get(name)} == differing


def test_the_artifacts_are_identified_without_a_signed_link_and_expire_after_the_retention():
    provenance = RECORD["provenance"]
    artifacts = {artifact["name"]: artifact for artifact in provenance["artifacts"]}
    assert set(artifacts) == {"extended-release", "release-artifacts", "release-gate"}
    for artifact in artifacts.values():
        assert HEX64.fullmatch(artifact["zip_sha256"]) and artifact["bytes"] > 0
        assert artifact["url"] == f"{provenance['run_url']}/artifacts/{artifact['id']}"  # not a download link
    dist = [f"dist/{a['name']}" for a in RECORD["manifest"]["artifacts"]]
    assert artifacts["extended-release"]["contents"] == [*dist, "release-manifest.json", "release-decision.json"]
    assert artifacts["release-artifacts"]["contents"] == [*dist, "release-manifest.json"]
    completed = date.fromisoformat(provenance["completed_at"][:10])
    assert provenance["artifacts_expire"] == (completed + timedelta(days=provenance["retention_days"])).isoformat()
    assert "sig=" not in json.dumps(RECORD)


def test_the_second_environment_rerun_is_bound_to_its_report():
    second = RECORD["second_environment"]
    report = ROOT / second["report_path"]
    assert hashlib.sha256(report.read_bytes()).hexdigest() == second["report_sha256"]
    totals = load("check_test_report").check_report(report, minimum=23)  # no failure, error or skip
    assert (totals["passed"], second["failed"], second["skipped"]) == (second["passed"], 0, 0)
    assert second["commit"] == RECORD["manifest"]["commit"]
    checks = second["checks"]
    assert checks["tracked_files"] == RECORD["manifest"]["source"]["files"]
    assert all(checks[name] is True for name in ("source_tree_sha256_equal", "dependency_lock_equal",
                                                 "build_lock_equal", "gate_records_fresh"))
    assert checks["release_decision"] == RECORD["decision"]
    assert checks["staging_trial"]["passed"] is True and all(checks["staging_trial"]["checks"].values())


def synthetic(tmp_path: Path) -> tuple[dict, dict[str, bytes], Path]:
    """A small record and the download that matches it, as files and as the zip GitHub serves."""
    dist = {"pkg-1.0.0-py3-none-any.whl": b"wheel bytes", "pkg-1.0.0.tar.gz": b"sdist bytes"}
    artifacts = [{"name": name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
                 for name, data in dist.items()]
    manifest = {"commit": "a" * 40, "source": {"files": 1, "tree_sha256": "b" * 64}, "artifacts": artifacts}
    decision = {"initial_release": {"allowed": True, "gates": {}},
                "extended_release": {"allowed": True, "added_gates": {}, "blocked_by": []}}
    files = {**{f"dist/{name}": data for name, data in dist.items()},
             "release-manifest.json": json.dumps(manifest).encode(),
             "release-decision.json": json.dumps(decision).encode()}
    archive = tmp_path / "extended-release.zip"
    with zipfile.ZipFile(archive, "w") as output:
        for name, data in files.items():
            output.writestr(name, data)
    record = {"manifest": manifest, "decision": {"initial_release": True, "extended_release": True, "blocked_by": []},
              "provenance": {"artifacts": [{"name": "extended-release", "contents": list(files),
                                            "zip_sha256": hashlib.sha256(archive.read_bytes()).hexdigest()}]}}
    return record, files, archive


def unpack(files: dict[str, bytes], directory: Path) -> Path:
    for name, data in files.items():
        (directory / name).parent.mkdir(parents=True, exist_ok=True)
        (directory / name).write_bytes(data)
    return directory


def test_the_recorded_download_passes_as_the_zip_and_unpacked(tmp_path, capsys):
    record, files, archive = synthetic(tmp_path)
    (tmp_path / "record.json").write_text(json.dumps(record), encoding="utf-8")
    assert verify.main([str(archive), "--record", str(tmp_path / "record.json")]) == 0
    printed = capsys.readouterr().out
    assert f"{record['manifest']['artifacts'][0]['sha256']}  dist/pkg-1.0.0-py3-none-any.whl" in printed
    assert printed.rstrip().endswith(f"OK: the recorded release of {'a' * 40}")
    unpacked = unpack(files, tmp_path / "unpacked")
    assert verify.main([str(unpacked), "--record", str(tmp_path / "record.json")]) == 0


def manifest_with(**changes):
    def change(files):
        manifest = json.loads(files["release-manifest.json"])
        manifest.update(changes)
        files["release-manifest.json"] = json.dumps(manifest).encode()
    return change


def blocked(files):
    decision = json.loads(files["release-decision.json"])
    decision["extended_release"].update(allowed=False, blocked_by=["gate.operations.completed"])
    files["release-decision.json"] = json.dumps(decision).encode()


@pytest.mark.parametrize("change, expected", [
    (lambda files: files.update({"dist/pkg-1.0.0.tar.gz": b"sdist bytes, rebuilt"}), "does not have the recorded"),
    (lambda files: files.update({"dist/other.whl": b"x"}), "dist/other.whl is not in the recorded artifact"),
    (lambda files: files.pop("dist/pkg-1.0.0-py3-none-any.whl"), "dist/pkg-1.0.0-py3-none-any.whl is missing"),
    (manifest_with(commit="c" * 40), "the manifest names commit " + "c" * 40),
    (manifest_with(source={"files": 1, "tree_sha256": "d" * 64}), "another source tree"),
    (blocked, "the decision is"),
    (lambda files: files.update({"release-decision.json": b"not json"}), "cannot be read"),
])
def test_each_difference_from_the_record_is_named(tmp_path, change, expected):
    record, files, _ = synthetic(tmp_path)
    change(files)
    problems = verify.check(verify.read_download(unpack(files, tmp_path / "download")), record)
    assert any(expected in problem for problem in problems), problems


def test_another_zip_is_refused_even_with_the_same_files(tmp_path, capsys):
    record, files, archive = synthetic(tmp_path)
    (tmp_path / "record.json").write_text(json.dumps(record), encoding="utf-8")
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output:  # same files, other bytes
        for name, data in files.items():
            output.writestr(name, data)
    assert verify.main([str(archive), "--record", str(tmp_path / "record.json")]) == 1
    assert "the zip's SHA-256 is" in capsys.readouterr().err


def test_a_symbolic_link_in_the_unpacked_download_is_refused(tmp_path):
    record, files, _ = synthetic(tmp_path)
    directory = unpack(files, tmp_path / "download")
    (directory / "dist" / "pkg-1.0.0.tar.gz").unlink()
    (directory / "dist" / "pkg-1.0.0.tar.gz").symlink_to(tmp_path / "extended-release.zip")
    with pytest.raises(ValueError, match="symbolic link"):
        verify.read_download(directory)


def test_the_real_record_has_what_the_download_check_reads():
    recorded = next(item for item in RECORD["provenance"]["artifacts"] if item["name"] == verify.ARTIFACT)
    assert {"zip_sha256", "contents"} <= set(recorded)
    assert {"commit", "source", "artifacts"} <= set(RECORD["manifest"]) and "tree_sha256" in RECORD["manifest"]["source"]
    assert verify.compact({"initial_release": {"allowed": True},
                           "extended_release": {"allowed": True, "blocked_by": []}}) == RECORD["decision"]
