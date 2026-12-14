"""Release gate tests: synthetic artifacts, no publish/network actions."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "qualify_distributions", ROOT / "scripts/qualify_distributions.py"
)
assert SPEC is not None and SPEC.loader is not None
qualify = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(qualify)


def test_stage_npm_copies_only_expected_tracked_files(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    for name in qualify._NPM_TRACKED:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(name, encoding="utf-8")
    (root / "packages/npm/.npmrc").write_text("synthetic-local-config", encoding="utf-8")
    (root / "packages/npm/ignored.txt").write_text("not tracked", encoding="utf-8")
    monkeypatch.setattr(qualify, "run", lambda *_: "\n".join(sorted(qualify._NPM_TRACKED)))
    dest = tmp_path / "stage"
    assert qualify.stage_npm(root, dest) == dest / "packages/npm"
    assert {
        p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()
    } == qualify._NPM_TRACKED


def test_stage_npm_refuses_inventory_drift(tmp_path, monkeypatch):
    monkeypatch.setattr(
        qualify, "run", lambda *_: "\n".join(sorted(qualify._NPM_TRACKED | {"packages/npm/.npmrc"}))
    )
    with pytest.raises(RuntimeError, match="inventory drift"):
        qualify.stage_npm(tmp_path, tmp_path / "stage")
    assert not (tmp_path / "stage").exists()


def test_npm_environment_drops_inherited_credentials_and_config(tmp_path, monkeypatch):
    for key in (
        "NPM_TOKEN",
        "NODE_AUTH_TOKEN",
        "npm_config_registry",
        "NPM_CONFIG_USERCONFIG",
        "LV24_SEO_TEST",
        "NODE_OPTIONS",
    ):
        monkeypatch.setenv(key, "synthetic-override")
    home = tmp_path / "isolated"
    env = qualify.npm_env(home)
    assert (
        not {"NPM_TOKEN", "NODE_AUTH_TOKEN", "npm_config_registry", "LV24_SEO_TEST", "NODE_OPTIONS"}
        & env.keys()
    )
    for key in ("NPM_CONFIG_USERCONFIG", "NPM_CONFIG_GLOBALCONFIG"):
        assert Path(env[key]).parent == home
        assert Path(env[key]).read_text() == ""
    assert Path(env["NPM_CONFIG_CACHE"]).parent == home
    assert env["NPM_CONFIG_OFFLINE"] == "true"


def test_qualifier_npm_install_uses_explicit_isolated_prefix():
    """The real qualifier must pin the install root; cwd alone is insufficient on npm 11."""
    import ast

    source = (ROOT / "scripts/qualify_distributions.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    qualifier = next(
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "qualify"
    )
    installs = [
        call
        for call in ast.walk(qualifier)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == "run"
        and call.args
        and isinstance(call.args[0], ast.List)
        and any(
            isinstance(arg, ast.Constant) and arg.value == "--no-save" for arg in call.args[0].elts
        )
    ]
    assert len(installs) == 1, "expected exactly one npm install invocation"
    args = installs[0].args[0].elts
    prefixes = [
        i for i, arg in enumerate(args) if isinstance(arg, ast.Constant) and arg.value == "--prefix"
    ]
    assert len(prefixes) == 1
    assert isinstance(args[prefixes[0] + 1], ast.Call) and isinstance(
        args[prefixes[0] + 1].func, ast.Name
    )
    assert args[prefixes[0] + 1].func.id == "str"
    assert isinstance(args[prefixes[0] + 1].args[0], ast.Name)
    assert args[prefixes[0] + 1].args[0].id == "target"


def _workflow_gate(name):
    source = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    section = source.split(f"      - name: {name}\n", 1)[1]
    code = section.split("python3 - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
    return textwrap.dedent(code)


@pytest.fixture
def artifacts(tmp_path):
    qualified = tmp_path / "qualified-release"
    dist = tmp_path / "dist"
    qualified.mkdir()
    dist.mkdir()
    wheel = dist / "synthetic.whl"
    sdist = dist / "synthetic.tar.gz"
    wheel.write_bytes(b"synthetic wheel")
    sdist.write_bytes(b"synthetic sdist")
    npm = qualified / "synthetic.tgz"
    raw = json.dumps({"name": "@lv24/seo", "version": "0.18.0"}).encode()
    with tarfile.open(npm, "w:gz") as archive:
        info = tarfile.TarInfo("package/package.json")
        info.size = len(raw)
        archive.addfile(info, io.BytesIO(raw))
    report = {
        "source_commit": "a" * 40,
        "version": "0.18.0",
        "artifacts": {
            p.name: {"size": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
            for p in (wheel, sdist, npm)
        },
    }
    (qualified / "qualification.json").write_text(json.dumps(report), encoding="utf-8")
    return wheel, sdist, npm


@pytest.mark.parametrize("optimize", ["0", "1"])
@pytest.mark.parametrize("kind", ["Python", "npm"])
@pytest.mark.parametrize(
    "damage", ["none", "sha", "commit", "tag", "extra", "missing", "size", "bad_report"]
)
def test_workflow_publish_gate_refuses_unqualified_artifacts(
    tmp_path, artifacts, kind, damage, optimize
):
    wheel, _, npm = artifacts
    env = {**os.environ, "GITHUB_SHA": "a" * 40, "GITHUB_REF_NAME": "v0.18.0"}
    env["PYTHONOPTIMIZE"] = optimize
    path = wheel if kind == "Python" else npm
    if damage == "sha":
        data = bytearray(path.read_bytes())
        data[0] ^= 1
        path.write_bytes(data)
    elif damage == "commit":
        env["GITHUB_SHA"] = "b" * 40
    elif damage == "tag":
        env["GITHUB_REF_NAME"] = "v0.19.0"
    elif damage == "missing":
        path.unlink()
    elif damage == "size":
        path.write_bytes(path.read_bytes() + b"x")
    elif damage == "bad_report":
        (tmp_path / "qualified-release/qualification.json").write_text("{", encoding="utf-8")
    elif damage == "extra":
        (path.parent / ("extra.whl" if kind == "Python" else "extra.tgz")).write_bytes(b"extra")
    name = (
        "Verify qualified Python artifact digests"
        if kind == "Python"
        else "Verify qualified npm artifact digest and tag"
    )
    result = subprocess.run(
        [sys.executable, "-c", _workflow_gate(name)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert (result.returncode == 0) is (damage == "none"), result.stderr


@pytest.mark.parametrize(
    "damage", ["two_wheels", "duplicate_metadata", "symlink_metadata", "wrong_package"]
)
def test_publish_gate_rejects_malformed_inventory(tmp_path, artifacts, damage):
    _wheel, sdist, npm = artifacts
    report_path = tmp_path / "qualified-release/qualification.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    kind = "Python" if damage == "two_wheels" else "npm"
    if damage == "two_wheels":
        replacement = sdist.with_suffix(".whl")
        sdist.rename(replacement)
        report["artifacts"][replacement.name] = report["artifacts"].pop(sdist.name)
    else:
        raw = json.dumps(
            {"name": "other" if damage == "wrong_package" else "@lv24/seo", "version": "0.18.0"}
        ).encode()
        with tarfile.open(npm, "w:gz") as archive:
            info = tarfile.TarInfo("package/package.json")
            if damage == "symlink_metadata":
                info.type = tarfile.SYMTYPE
                info.linkname = "other.json"
                archive.addfile(info)
            else:
                info.size = len(raw)
                archive.addfile(info, io.BytesIO(raw))
                if damage == "duplicate_metadata":
                    archive.addfile(info, io.BytesIO(raw))
        report["artifacts"][npm.name] = {
            "size": npm.stat().st_size,
            "sha256": hashlib.sha256(npm.read_bytes()).hexdigest(),
        }
    report_path.write_text(json.dumps(report), encoding="utf-8")
    name = (
        "Verify qualified Python artifact digests"
        if kind == "Python"
        else "Verify qualified npm artifact digest and tag"
    )
    result = subprocess.run(
        [sys.executable, "-O", "-c", _workflow_gate(name)],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_SHA": "a" * 40, "GITHUB_REF_NAME": "v0.18.0"},
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert result.returncode != 0


@pytest.mark.parametrize("damage", ["none", "tag", "npm", "registry", "empty_registry", "init"])
def test_candidate_metadata_gate(tmp_path, damage):
    import shutil

    for name in (
        "pyproject.toml",
        "server.json",
        "packages/npm/package.json",
        "src/lv24_seo/__init__.py",
    ):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    env = {**os.environ, "GITHUB_REF": "refs/heads/candidate"}
    if damage == "tag":
        env["GITHUB_REF"] = "refs/tags/v9.9.9"
    elif damage in {"npm", "registry", "empty_registry"}:
        path = tmp_path / ("packages/npm/package.json" if damage == "npm" else "server.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        if damage == "npm":
            data["version"] = "9.9.9"
        elif damage == "registry":
            data["packages"].append({**data["packages"][0], "version": "9.9.9"})
        else:
            data["packages"] = []
        path.write_text(json.dumps(data), encoding="utf-8")
    elif damage == "init":
        (tmp_path / "src/lv24_seo/__init__.py").write_text(
            '__version__ = "9.9.9"', encoding="utf-8"
        )
    result = subprocess.run(
        [sys.executable, "-c", _workflow_gate("Check candidate metadata and optional tag")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert (result.returncode == 0) is (damage == "none"), result.stderr
