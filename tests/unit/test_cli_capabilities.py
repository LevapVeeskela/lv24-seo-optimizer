"""Declarations must refer to real registered CLI surfaces."""

import json
import re

from typer.main import get_command
from typer.testing import CliRunner

from lv24_seo.cli.capabilities import FEATURES, capability_manifest
from lv24_seo.cli.main import app


def test_capability_manifest_matches_registered_commands():
    command = get_command(app)
    assert hasattr(command, "commands")
    for name, path in FEATURES.items():
        assert re.fullmatch(r"[a-z0-9_]+(?:\.[a-z0-9_]+)+", name)
        current = command
        for part in path:
            if part.startswith("--"):
                assert any(part in getattr(p, "opts", []) for p in current.params), name
            else:
                assert hasattr(current, "commands")
                current = current.commands[part]
    m = capability_manifest()
    assert m == {"schema_version": 1, "features": sorted(FEATURES)}
    m["features"].clear()
    assert capability_manifest()["features"]


def test_version_capability_manifest_offline(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["version", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"]["capabilities"] == capability_manifest()
    assert not list(tmp_path.iterdir())
