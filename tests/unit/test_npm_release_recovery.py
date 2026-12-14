"""Recovery must reuse the qualified tag bytes and fail closed."""

import importlib.util
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[2] / "scripts" / "recover_npm_release.py"
spec = importlib.util.spec_from_file_location("recover_npm_release", MODULE)
assert spec and spec.loader
recovery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery)


def test_normal_publish_path_is_explicitly_local():
    workflow = (MODULE.parents[1] / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "npm publish ./qualified-release/*.tgz --access public --provenance" in workflow
    assert "npm publish qualified-release/*.tgz" not in workflow


@pytest.mark.parametrize("damage", ["none", "sha", "repo", "branch", "event", "job", "missing_job"])
def test_verify_tagged_run(damage):
    tag, sha = "v0.18.0", "a" * 40
    run = {
        "name": "release",
        "path": ".github/workflows/release.yml",
        "event": "push",
        "head_branch": tag,
        "head_sha": sha,
        "status": "completed",
        "head_repository": {"full_name": recovery.REPO},
    }
    jobs = [
        {"name": n, "conclusion": "success"}
        for n in ("build distributions", "verify release candidate", "publish to PyPI")
    ]
    if damage == "sha":
        run["head_sha"] = "b" * 40
    elif damage == "repo":
        run["head_repository"]["full_name"] = "unrelated/repo"
    elif damage == "branch":
        run["head_branch"] = "main"
    elif damage == "event":
        run["event"] = "pull_request"
    elif damage == "job":
        jobs[1]["conclusion"] = "failure"
    elif damage == "missing_job":
        jobs.pop()
    if damage == "none":
        recovery.verify_run(run, jobs, tag, sha)
    else:
        with pytest.raises(ValueError):
            recovery.verify_run(run, jobs, tag, sha)


@pytest.mark.parametrize("damage", ["none", "digest", "version", "missing"])
def test_pypi_requires_identical_published_files(damage):
    report = {
        "version": "0.18.0",
        "artifacts": {
            "a.whl": {"size": 5, "sha256": "a" * 64},
            "a.tar.gz": {"size": 7, "sha256": "b" * 64},
        },
    }
    data = {
        "info": {"version": "0.18.0"},
        "urls": [
            {"filename": n, "size": v["size"], "digests": {"sha256": v["sha256"]}}
            for n, v in report["artifacts"].items()
        ],
    }
    if damage == "digest":
        data["urls"][0]["digests"]["sha256"] = "c" * 64
    elif damage == "version":
        data["info"]["version"] = "0.17.0"
    elif damage == "missing":
        data["urls"].pop()
    if damage == "none":
        recovery.verify_pypi(data, report)
    else:
        with pytest.raises(ValueError):
            recovery.verify_pypi(data, report)


def test_invalid_tag():
    with pytest.raises(ValueError):
        recovery.version_for_tag("main")
