"""Verify an immutable tagged npm release retry; never publish from this script."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import tarfile
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import urlopen

REPO = "LevapVeeskela/lv24-seo-optimizer"


def require(value: bool, message: str) -> None:
    if not value:
        raise ValueError(message)


def version_for_tag(tag: str) -> str:
    require(bool(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag)), "invalid release tag")
    return tag[1:]


def verify_run(run: dict[str, Any], jobs: list[dict[str, Any]], tag: str, sha: str) -> None:
    version_for_tag(tag)
    require(bool(re.fullmatch(r"[0-9a-f]{40}", sha)), "invalid source SHA")
    expected = {
        "name": "release",
        "path": ".github/workflows/release.yml",
        "event": "push",
        "head_branch": tag,
        "head_sha": sha,
        "status": "completed",
    }
    require(all(run.get(k) == v for k, v in expected.items()), "wrong release run")
    require(run.get("head_repository", {}).get("full_name") == REPO, "wrong source repository")
    for name in ("build distributions", "verify release candidate", "publish to PyPI"):
        matches = [j for j in jobs if j.get("name") == name]
        require(
            len(matches) == 1 and matches[0].get("conclusion") == "success",
            f"unqualified release job: {name}",
        )


def verify_artifact(directory: Path, tag: str, sha: str) -> tuple[Path, dict[str, Any]]:
    version = version_for_tag(tag)
    report_path = directory / "qualification.json"
    require(
        report_path.is_file() and not report_path.is_symlink(),
        "missing qualification receipt",
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    require(report["source_commit"] == sha and report["version"] == version, "receipt mismatch")
    expected = {n: v for n, v in report["artifacts"].items() if n.endswith(".tgz")}
    paths = list(directory.glob("*.tgz"))
    require(len(expected) == len(paths) == 1, "unexpected tarball inventory")
    path = paths[0]
    require(path.name in expected and path.is_file() and not path.is_symlink(), "bad tarball")
    entry = expected[path.name]
    require(
        type(entry["size"]) is int
        and 0 < entry["size"] <= 16 * 1024 * 1024
        and path.stat().st_size == entry["size"],
        "tarball size mismatch",
    )
    require(
        hashlib.sha256(path.read_bytes()).hexdigest() == entry["sha256"],
        "tarball digest mismatch",
    )
    with tarfile.open(path, "r:gz") as archive:
        members = [m for m in archive if m.name == "package/package.json"]
        require(
            len(members) == 1 and members[0].isfile() and members[0].size <= 1024 * 1024,
            "invalid npm metadata",
        )
        stream = archive.extractfile(members[0])
        require(stream is not None, "missing npm metadata")
        if stream is None:
            raise ValueError("missing npm metadata")
        with stream:
            package = json.load(stream)
    require(package["name"] == "@lv24/seo" and package["version"] == version, "wrong package")
    return path.resolve(), report


def verify_pypi(metadata: dict[str, Any], report: dict[str, Any]) -> None:
    expected = {n: v for n, v in report["artifacts"].items() if n.endswith((".whl", ".tar.gz"))}
    require(len(expected) == 2, "unexpected Python artifact inventory")
    actual = {
        f["filename"]: {"sha256": f["digests"]["sha256"], "size": f["size"]}
        for f in metadata["urls"]
        if not f.get("yanked")
    }
    require(metadata["info"]["version"] == report["version"], "PyPI version mismatch")
    require(expected == actual, "published Python artifacts differ from receipt")


def registry_json(url: str, *, allow_missing: bool = False) -> dict[str, Any] | None:
    try:
        with urlopen(url, timeout=20) as response:  # noqa: S310
            raw = response.read(2 * 1024 * 1024 + 1)
    except HTTPError as error:
        if allow_missing and error.code == 404:
            return None
        raise
    require(len(raw) <= 2 * 1024 * 1024, "registry response too large")
    return json.loads(raw)


def output(key: str, value: str) -> None:
    require("\n" not in value and "\r" not in value, "invalid workflow output")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"{key}={value}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["run", "artifact"])
    parser.add_argument("--tag", required=True)
    parser.add_argument("--run")
    parser.add_argument("--sha")
    parser.add_argument("--directory", type=Path, default=Path("qualified-release"))
    args = parser.parse_args()
    version = version_for_tag(args.tag)
    if args.phase == "run":
        require(bool(re.fullmatch(r"[0-9]+", args.run or "")), "invalid run ID")
        require(os.environ["GITHUB_REPOSITORY"] == REPO, "wrong workflow repository")
        require(os.environ["GITHUB_REF"] == "refs/heads/main", "recovery requires main")
        require(os.environ["GITHUB_ACTOR"].lower() == REPO.split("/")[0].lower(), "owner required")
        sha = subprocess.check_output(  # noqa: S603
            ["git", "rev-parse", f"refs/tags/{args.tag}^{{commit}}"],  # noqa: S607
            text=True,
        ).strip()
        endpoint = f"repos/{REPO}/actions/runs/{args.run}"
        run = json.loads(subprocess.check_output(["gh", "api", endpoint]))  # noqa: S603, S607
        jobs = json.loads(
            subprocess.check_output(["gh", "api", f"{endpoint}/jobs?per_page=100"])  # noqa: S603, S607
        )
        require(jobs["total_count"] <= 100, "unexpected paginated jobs")
        verify_run(run, jobs["jobs"], args.tag, sha)
        output("sha", sha)
        print(f"Verified original tagged run {args.run} / {sha}")
    else:
        path, report = verify_artifact(args.directory, args.tag, args.sha or "")
        pypi = registry_json(f"https://pypi.org/pypi/lv24-seo/{version}/json")
        if pypi is None:
            raise ValueError("PyPI version unavailable")
        verify_pypi(pypi, report)
        npm = registry_json(f"https://registry.npmjs.org/@lv24%2fseo/{version}", allow_missing=True)
        if npm is not None:
            digest = base64.b64encode(hashlib.sha512(path.read_bytes()).digest()).decode("ascii")
            require(npm["version"] == version, "npm version mismatch")
            require(npm["dist"]["integrity"] == f"sha512-{digest}", "existing npm bytes differ")
        output("path", str(path))
        output("skip", "true" if npm is not None else "false")
        print("Verified qualified tarball and public PyPI artifact identity")


if __name__ == "__main__":
    main()
