"""Qualify actual distribution artifacts; never publish or call providers."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.metadata
import json
import os
import platform
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).resolve()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(
    argv: list[str],
    cwd: Path,
    *,
    env: dict[str, str] | None = None,
    expected: int = 0,
    timeout: int = 300,
) -> str:
    # All commands are explicit local tool invocations, never shell strings.
    result = subprocess.run(  # noqa: S603
        argv,
        cwd=cwd,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if result.returncode != expected:
        print(result.stdout[-4000:], file=sys.stderr)
        print(result.stderr[-4000:], file=sys.stderr)
        raise RuntimeError(f"{Path(argv[0]).name} exited {result.returncode}; expected {expected}")
    return result.stdout


def runtime_env(home: Path) -> dict[str, str]:
    home.mkdir(parents=True, exist_ok=True)
    keys = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keys}
    for key in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "TEMP",
        "TMP",
        "TMPDIR",
    ):
        target = home / key.lower()
        target.mkdir(exist_ok=True)
        env[key] = str(target)
    env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", NO_COLOR="1", TZ="UTC")
    return env


_NPM_TRACKED = {
    "packages/npm/package.json",
    "packages/npm/README.md",
    "packages/npm/bin/lv24-seo.js",
    "packages/npm/test/launcher.test.js",
    "LICENSE",
}


def stage_npm(root: Path, destination: Path) -> Path:
    """Copy only expected committed regular files, never ignored local configuration."""
    tracked = set(run(["git", "ls-files", "--", "packages/npm", "LICENSE"], root).splitlines())
    require(tracked == _NPM_TRACKED, "npm source inventory drift")
    for name in sorted(tracked):
        source = root / name
        require(source.is_file() and not source.is_symlink(), "invalid npm source file")
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    return destination / "packages/npm"


def npm_env(home: Path) -> dict[str, str]:
    env = runtime_env(home)
    for name in ("user.npmrc", "global.npmrc"):
        (home / name).write_text("", encoding="utf-8")
    env.update(
        NPM_CONFIG_USERCONFIG=str(home / "user.npmrc"),
        NPM_CONFIG_GLOBALCONFIG=str(home / "global.npmrc"),
        NPM_CONFIG_CACHE=str(home / "npm-cache"),
        NPM_CONFIG_OFFLINE="true",
        NPM_CONFIG_AUDIT="false",
        NPM_CONFIG_FUND="false",
        NPM_CONFIG_UPDATE_NOTIFIER="false",
    )
    return env


def one(directory: Path, pattern: str) -> Path:
    paths = sorted(directory.glob(pattern))
    require(len(paths) == 1, f"expected exactly one {pattern} artifact")
    return paths[0]


def installed_paths(venv: Path) -> tuple[Path, Path]:
    directory = venv / ("Scripts" if os.name == "nt" else "bin")
    suffix = ".exe" if os.name == "nt" else ""
    return directory / ("python" + suffix), directory / ("lv24-seo" + suffix)


async def mcp_smoke(cli: Path, expected: set[str], cwd: Path) -> dict[str, Any]:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=str(cli), args=["mcp", "serve"], cwd=str(cwd), env=runtime_env(cwd / "mcp-home")
    )
    async with (
        asyncio.timeout(30),
        stdio_client(params) as (read, write),
        ClientSession(read, write) as session,
    ):
        init = await session.initialize()
        result = await session.list_tools()
        names = {tool.name for tool in result.tools}
        require(
            names == expected and len(result.tools) == len(expected),
            "installed MCP tool inventory differs from source registry",
        )
        return {"protocol": str(init.protocol_version), "tools": sorted(names)}


def installed_smoke(cli: Path, registry: Path, version: str, cwd: Path) -> None:
    from importlib.resources import files

    import lv24_seo
    from lv24_seo.store import Store

    require(
        Path(lv24_seo.__file__ or "").resolve().is_relative_to(Path(sys.prefix).resolve()),
        "engine imported outside the isolated environment",
    )
    require(importlib.metadata.version("lv24-seo") == version, "installed version mismatch")
    require(files("lv24_seo").joinpath("py.typed").is_file(), "missing py.typed")
    require(files("lv24_seo").joinpath("store/schema.sql").is_file(), "missing SQLite schema")
    with Store(":memory:") as store:
        require(
            store.conn.execute("PRAGMA quick_check").fetchone()[0] == "ok",
            "installed SQLite schema failed quick_check",
        )
    names = {item["name"] for item in json.loads(registry.read_text(encoding="utf-8"))["tools"]}
    print(json.dumps(asyncio.run(mcp_smoke(cli, names, cwd))))


def qualify(output: Path, dist: Path | None, offline: bool) -> None:
    require(not output.exists(), "output directory must be new")
    require(not output.is_relative_to(ROOT), "output directory must be outside the source tree")
    require(not run(["git", "status", "--porcelain"], ROOT).strip(), "source tree must be clean")
    commit = run(["git", "rev-parse", "HEAD"], ROOT).strip()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    package = json.loads((ROOT / "packages/npm/package.json").read_text(encoding="utf-8"))
    registry = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    require(package["version"] == registry["version"] == version, "distribution version drift")
    require(
        all(p["version"] == version for p in registry["packages"]), "registry package version drift"
    )
    output.mkdir(parents=True)
    flags = ["--offline"] if offline else []
    requirements = output / "requirements.txt"
    run(
        [
            "uv",
            "export",
            "--locked",
            "--no-dev",
            "--no-emit-project",
            "--format",
            "requirements-txt",
            "--output-file",
            str(requirements),
            *flags,
        ],
        ROOT,
    )
    if dist is None:
        dist = output / "dist"
        run(["uv", "build", "--out-dir", str(dist), *flags], ROOT)
    wheel, sdist = one(dist, "*.whl"), one(dist, "*.tar.gz")
    report: dict[str, Any] = {
        "source_commit": commit,
        "version": version,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "offline": offline,
        "lock_sha256": sha(ROOT / "uv.lock"),
        "requirements_sha256": sha(requirements),
        "artifacts": {},
        "installed": {},
        "published": False,
    }
    cli_wheel = None
    for kind, artifact in (("wheel", wheel), ("sdist", sdist)):
        print(f"qualifying {kind}: {artifact.name}", flush=True)
        digest = sha(artifact)
        venv = output / f"{kind}-venv"
        run(["uv", "venv", str(venv), "--python", sys.executable, *flags], output)
        python, cli = installed_paths(venv)
        run(
            [
                "uv",
                "pip",
                "sync",
                "--require-hashes",
                "--python",
                str(python),
                str(requirements),
                *flags,
            ],
            output,
        )
        run(
            ["uv", "pip", "install", "--no-deps", "--python", str(python), str(artifact), *flags],
            output,
        )
        run(["uv", "pip", "check", "--python", str(python)], output)
        cwd = output / f"{kind}-runtime"
        cwd.mkdir()
        env = runtime_env(cwd / "home")
        run([str(cli), "--help"], cwd, env=env)
        payload = json.loads(run([str(cli), "version", "--json"], cwd, env=env))
        require(payload["ok"] and payload["data"]["version"] == version, "CLI version mismatch")
        run([str(cli), "export", "skills", "--out", str(output / f"{kind}-skills")], cwd, env=env)
        smoke = json.loads(
            run(
                [
                    str(python),
                    "-I",
                    str(SCRIPT),
                    "--installed-smoke",
                    str(cli),
                    str(ROOT / "schemas/tools.json"),
                    version,
                    str(cwd),
                ],
                cwd,
                env=env,
            )
        )
        env["LV24_SEO_CONTRACT_CLI"] = str(cli)
        summary = run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-o",
                "addopts=",
                "-q",
                "tests/contract",
                "-p",
                "no:cacheprovider",
                "--basetemp",
                str(output / f"{kind}-contract"),
            ],
            ROOT,
            env=env,
        )
        require(
            "passed" in summary and "skipped" not in summary, "contract suite did not fully run"
        )
        require(sha(artifact) == digest, "distribution changed during qualification")
        report["installed"][kind] = {"mcp": smoke, "cli_contract": summary.strip().splitlines()[-1]}
        report["artifacts"][artifact.name] = {"size": artifact.stat().st_size, "sha256": digest}
        if kind == "wheel":
            cli_wheel = cli
    assert cli_wheel is not None
    print("qualifying packed npm launcher", flush=True)
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    node = shutil.which("node")
    require(npm is not None and node is not None, "Node and npm are required")
    assert npm is not None and node is not None
    npm_source = stage_npm(ROOT, output / "npm-source")
    npm_isolated = npm_env(output / "npm-build-home")
    launcher = run([node, "--test", "test/launcher.test.js"], npm_source, env=npm_isolated)
    packed = json.loads(
        run(
            [npm, "pack", "--offline", "--json", "--pack-destination", str(output)],
            npm_source,
            env=npm_isolated,
        )
    )
    require(len(packed) == 1 and packed[0]["version"] == version, "unexpected npm package")
    require(
        {item["path"] for item in packed[0]["files"]}
        == {"LICENSE", "README.md", "bin/lv24-seo.js", "package.json"},
        "npm contents drift",
    )
    tarball = one(output, "*.tgz")
    target = output / "npm-install"
    target.mkdir()
    run(
        [
            npm,
            "install",
            "--offline",
            "--ignore-scripts",
            "--no-audit",
            "--no-fund",
            "--no-save",
            "--prefix",
            str(target),
            str(tarball),
        ],
        target,
        env=npm_isolated,
    )
    env = runtime_env(output / "npm-home")
    env["LV24_SEO_BIN"] = str(cli_wheel)
    entry = target / "node_modules/@lv24/seo/bin/lv24-seo.js"
    version_result = json.loads(run([node, str(entry), "version", "--json"], target, env=env))
    require(
        version_result["ok"] and version_result["data"]["version"] == version,
        "packed launcher did not use the qualified binary",
    )
    run([node, str(entry), "--not-a-valid-option"], target, env=env, expected=2)
    report["artifacts"][tarball.name] = {"size": tarball.stat().st_size, "sha256": sha(tarball)}
    report["npm"] = {"launcher_tests": "passed", "packed_version": version, "invalid_exit": 2}
    (output / "npm-tests.txt").write_text(launcher, encoding="utf-8")
    require(
        not run(["git", "status", "--porcelain"], ROOT).strip(),
        "source tree changed during qualification",
    )
    (output / "qualification.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print("DISTRIBUTION_QUALIFICATION_PASS", flush=True)


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "--installed-smoke":
        cli, registry, version, cwd = sys.argv[2:]
        installed_smoke(Path(cli), Path(registry), version, Path(cwd))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--dist", type=Path, help="qualify existing wheel and sdist instead of building"
    )
    parser.add_argument(
        "--offline", action="store_true", help="use only cached Python dependencies"
    )
    args = parser.parse_args()
    qualify(args.output.resolve(), args.dist.resolve() if args.dist else None, args.offline)


if __name__ == "__main__":
    main()
