"""Tests for the full CLI surface (WP6.1-WP6.4).

Everything here is offline: provider access goes through a fake ``SeoService`` and secrets
through a fake ``SecretStore``. The tests assert the public contract only вЂ” envelope shape,
exit codes, redaction, host-config JSON and the files written by ``init``/``export``/``report``.
"""

from __future__ import annotations

import json
import os
import re
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any, ClassVar

import pytest
from typer.testing import CliRunner

from lv24_seo.cli import auth as cli_auth
from lv24_seo.cli import main as cli_main
from lv24_seo.core.config import load_config
from lv24_seo.core.envelope import fail, ok
from lv24_seo.core.errors import AUTH_REQUIRED, SeoError
from lv24_seo.core.secrets import SECRET_NAMES, SecretStatus

RUNNER = CliRunner()

REPORT_DATA: dict[str, Any] = {
    "kind": "weekly",
    "property_id": "sc-domain:example.com",
    "period": {"start": "2026-11-01", "end": "2026-11-07"},
    "generated_at": "2026-11-10T06:00:00",
    "headline": "clicks +12%",
    "sections": [
        {
            "key": "gsc",
            "title": "Google Search Console",
            "summary": "clicks +12%",
            "rows": [{"metric": "clicks", "current": 10.0, "previous": 8.0}],
            "notes": [],
        }
    ],
    "limitations": ["data lag 2-3 days"],
    "warnings": [],
}


@pytest.fixture(autouse=True)
def _isolated_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every command out of the repository checkout."""
    monkeypatch.chdir(tmp_path)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hermetic config: no ambient ``LV24_SEO_*`` overrides."""
    for name in list(os.environ):
        if name.startswith("LV24_SEO_"):
            monkeypatch.delenv(name, raising=False)


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    path = tmp_path / "seo.toml"
    path.write_text(
        "[project]\n"
        'name = "Example"\n'
        'base_url = "https://example.com"\n'
        'default_property = "sc-domain:example.com"\n',
        encoding="utf-8",
    )
    return path


def _invoke(*args: str, input: str | None = None, env: dict[str, str] | None = None) -> Any:
    return RUNNER.invoke(cli_main.app, list(args), input=input, env=env)


def _stdout(result: Any) -> str:
    return getattr(result, "stdout", None) or result.output


def _json(result: Any) -> dict[str, Any]:
    assert result.exit_code == 0, _stdout(result)
    return json.loads(_stdout(result))


def _payload(result: Any) -> dict[str, Any]:
    return json.loads(_stdout(result))


def test_version_json_envelope() -> None:
    payload = _json(_invoke("version", "--json"))

    assert payload["ok"] is True
    assert payload["data"]["name"] == "lv24-seo"
    assert payload["data"]["version"]
    assert payload["meta"]["version"] == payload["data"]["version"]
    assert payload["warnings"] == []


def test_version_human_output_has_no_ansi() -> None:
    result = _invoke("version")

    assert result.exit_code == 0
    assert "lv24-seo" in _stdout(result)
    assert "\x1b[" not in _stdout(result)


def test_init_writes_template_and_data_dir(tmp_path: Path) -> None:
    target = tmp_path / "seo.toml"

    payload = _json(
        _invoke(
            "init",
            "--config",
            str(target),
            "--property",
            "https://example.com",
            "--json",
        )
    )

    assert target.is_file()
    assert (tmp_path / "data").is_dir()
    assert payload["data"]["overwritten"] is False
    config = load_config(target, env={})
    assert config.project.base_url == "https://example.com"
    assert config.project.default_property == "sc-domain:example.com"
    assert config.providers.gsc is not None
    parsed = tomllib.loads(target.read_text(encoding="utf-8"))
    assert parsed["project"]["name"] == "example.com"
    assert parsed["providers"]["yandex_webmaster"]["host_id"] == "https:example.com:443"


def test_init_refuses_existing_config_without_force(tmp_path: Path) -> None:
    target = tmp_path / "seo.toml"
    target.write_text("sentinel = 1\n", encoding="utf-8")

    result = _invoke("init", "--config", str(target), "--json")

    assert result.exit_code == 2
    payload = _payload(result)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "CONFIG_INVALID"
    assert target.read_text(encoding="utf-8") == "sentinel = 1\n"


def test_init_force_overwrites_existing_config(tmp_path: Path) -> None:
    target = tmp_path / "seo.toml"
    target.write_text("sentinel = 1\n", encoding="utf-8")

    payload = _json(_invoke("init", "--config", str(target), "--force", "--json"))

    assert payload["data"]["overwritten"] is True
    text = target.read_text(encoding="utf-8")
    assert "sentinel" not in text
    assert "[project]" in text


def test_config_show_json_uses_redacted_dump(
    monkeypatch: pytest.MonkeyPatch,
    workspace: Path,
) -> None:
    seen: dict[str, Any] = {}

    def fake_dump(config: Any) -> dict[str, Any]:
        seen["config"] = config
        return {
            "project": {"name": config.project.name},
            "providers": {"gsc": {"property": "sc-domain:example.com", "token": "***"}},
        }

    monkeypatch.setattr(cli_main, "redacted_dump", fake_dump)

    payload = _json(_invoke("config", "show", "--config", str(workspace), "--json"))

    assert payload["meta"]["redacted"] is True
    assert payload["data"]["config"]["providers"]["gsc"]["token"] == "***"
    assert seen["config"].project.name == "Example"
    assert "super-secret" not in json.dumps(payload)


class FakeSecretStore:
    """In-memory SecretStore with the real read/write/status surface."""

    values: ClassVar[dict[str, str]] = {}
    calls: ClassVar[list[tuple[str, str]]] = []

    def __init__(self, *, data_dir: Path | None = None, **_: Any) -> None:
        self.data_dir = data_dir

    def set(self, name: str, value: str) -> None:
        self.values[name] = value
        self.calls.append((name, value))

    def delete(self, name: str) -> None:
        self.values.pop(name, None)

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def status(self, names: Sequence[str] | None = None) -> list[SecretStatus]:
        selected = list(names) if names is not None else list(SECRET_NAMES)
        return [
            SecretStatus(
                name=name,
                present=name in self.values,
                source="file" if name in self.values else "missing",
            )
            for name in selected
        ]


@pytest.fixture()
def fake_secrets(monkeypatch: pytest.MonkeyPatch) -> type[FakeSecretStore]:
    FakeSecretStore.values = {}
    FakeSecretStore.calls = []
    monkeypatch.setattr(cli_auth, "SecretStore", FakeSecretStore)
    return FakeSecretStore


def test_auth_set_then_status_never_leaks_the_secret(
    fake_secrets: type[FakeSecretStore],
    workspace: Path,
) -> None:
    result = _invoke(
        "auth",
        "set",
        "--provider",
        "gsc",
        "--stdin",
        "--config",
        str(workspace),
        input="token-value\n",
    )

    assert result.exit_code == 0
    assert "token-value" not in _stdout(result)
    assert json.loads(_stdout(result)) == {
        "provider": "gsc",
        "stored": True,
        "source": "file",
    }
    assert fake_secrets.values["gsc_token"] == "token-value"

    payload = _json(_invoke("auth", "status", "--config", str(workspace), "--json"))
    providers = {entry["provider"]: entry for entry in payload["data"]["providers"]}
    assert providers["gsc"]["present"] is True
    assert providers["gsc"]["source"] == "file"
    assert providers["yandex"]["present"] is False
    assert providers["metrika"]["present"] is False
    assert payload["data"]["present"] == ["gsc"]
    assert "token-value" not in json.dumps(payload)


def test_auth_set_without_a_secret_is_a_usage_error(
    fake_secrets: type[FakeSecretStore],
    workspace: Path,
) -> None:
    result = _invoke(
        "auth",
        "set",
        "--provider",
        "gsc",
        "--stdin",
        "--config",
        str(workspace),
        "--json",
        input="\n",
    )

    assert result.exit_code == 2
    payload = _payload(result)
    assert payload["error"]["code"] == "INVALID_INPUT"
    assert fake_secrets.values == {}


def test_auth_login_prints_manual_instructions(workspace: Path) -> None:
    result = _invoke("auth", "login", "--provider", "gsc", "--config", str(workspace))

    assert result.exit_code == 0
    output = _stdout(result)
    assert "auth set --provider gsc --stdin" in output
    assert "manual" in output


class FakeService:
    """Fake SeoService; records calls and returns prepared envelopes."""

    calls: ClassVar[list[dict[str, Any]]] = []
    response: ClassVar[dict[str, Any]] = {}

    def __init__(
        self,
        config: Any,
        *,
        store: Any = None,
        secrets: Any = None,
        clients: Any = None,
    ) -> None:
        self.config = config
        self.store = store
        self.secrets = secrets
        self.clients = clients

    def properties(self) -> dict[str, Any]:
        return ok(
            {
                "project": {
                    "name": self.config.project.name,
                    "base_url": self.config.project.base_url,
                    "default_property": self.config.project.default_property,
                },
                "providers": [],
            },
            meta={"configured": []},
        )

    def gsc_query(
        self,
        *,
        start: Any,
        end: Any,
        dimensions: Sequence[str] = ("query",),
        limit: int = 100,
        **kwargs: Any,
    ) -> dict[str, Any]:
        type(self).calls.append(
            {
                "start": start,
                "end": end,
                "dimensions": tuple(dimensions),
                "limit": limit,
                **kwargs,
            }
        )
        return type(self).response

    def weekly_report(
        self,
        *,
        days: int = 7,
        lag_days: int = 2,
        send: bool = False,
    ) -> dict[str, Any]:
        type(self).calls.append({"days": days, "lag_days": lag_days, "send": send})
        return ok(
            REPORT_DATA,
            meta={"period": REPORT_DATA["period"], "locale": self.config.report.locale},
        )


@pytest.fixture()
def fake_service(monkeypatch: pytest.MonkeyPatch) -> type[FakeService]:
    FakeService.calls = []
    FakeService.response = ok(
        {"rows": [{"query": "seo", "clicks": 3.0}]},
        meta={"source": "gsc", "rows": 1, "data_age_days": 2},
    )
    monkeypatch.setattr(cli_main, "SeoService", FakeService)
    return FakeService


def test_gsc_query_envelope(fake_service: type[FakeService], workspace: Path) -> None:
    payload = _json(
        _invoke(
            "gsc",
            "query",
            "--start",
            "2026-11-01",
            "--end",
            "2026-11-07",
            "--dimensions",
            "query,page",
            "--limit",
            "5",
            "--config",
            str(workspace),
            "--json",
        )
    )

    assert payload["ok"] is True
    assert payload["data"]["rows"] == [{"query": "seo", "clicks": 3.0}]
    assert payload["meta"]["source"] == "gsc"
    call = fake_service.calls[-1]
    assert call["dimensions"] == ("query", "page")
    assert call["limit"] == 5
    assert call["start"].isoformat() == "2026-11-01"
    assert call["end"].isoformat() == "2026-11-07"


def test_failed_service_result_exits_non_zero(
    monkeypatch: pytest.MonkeyPatch,
    workspace: Path,
) -> None:
    class FailingService(FakeService):
        def gsc_query(self, **_: Any) -> dict[str, Any]:
            return fail(
                SeoError(
                    code=AUTH_REQUIRED,
                    message="Google Search Console token is missing",
                    next_action="lv24-seo auth set --provider gsc --stdin",
                )
            )

    monkeypatch.setattr(cli_main, "SeoService", FailingService)

    result = _invoke(
        "gsc",
        "query",
        "--start",
        "2026-11-01",
        "--end",
        "2026-11-07",
        "--config",
        str(workspace),
        "--json",
    )

    assert result.exit_code == 3
    payload = _payload(result)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "AUTH_REQUIRED"


@pytest.mark.parametrize("client", ["claude", "cursor"])
def test_install_print_for_claude_style_clients(client: str) -> None:
    result = _invoke("install", "--client", client, "--print")

    assert result.exit_code == 0
    document = json.loads(_stdout(result))
    server = document["mcpServers"]["lv24-seo"]
    assert server == {
        "command": "uvx",
        "args": ["--from", "lv24-seo", "lv24-seo", "mcp", "serve"],
    }


def test_install_print_for_opencode() -> None:
    result = _invoke("install", "--client", "opencode", "--print")

    assert result.exit_code == 0
    document = json.loads(_stdout(result))
    server = document["mcp"]["lv24-seo"]
    assert server["type"] == "local"
    assert server["command"] == ["uvx", "--from", "lv24-seo", "lv24-seo", "mcp", "serve"]


def test_install_writes_and_merges_existing_servers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target = tmp_path / "claude_desktop_config.json"
    target.write_text(
        json.dumps({"mcpServers": {"other": {"command": "other-server"}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(cli_main, "_client_config_path", lambda client: target)

    payload = _json(_invoke("install", "--client", "claude", "--json"))

    assert payload["data"]["written"] is True
    document = json.loads(target.read_text(encoding="utf-8"))
    assert document["mcpServers"]["other"]["command"] == "other-server"
    assert document["mcpServers"]["lv24-seo"]["command"] == "uvx"


def test_export_tools_writes_valid_json(tmp_path: Path) -> None:
    destination = tmp_path / "schemas" / "tools.json"

    payload = _json(_invoke("export", "tools", "--out", str(destination), "--json"))

    document = json.loads(destination.read_text(encoding="utf-8"))
    assert document["schema_version"] == 1
    assert len(document["tools"]) == payload["data"]["tools"] == 20
    names = {tool["name"] for tool in document["tools"]}
    assert "seo_properties" in names
    assert "seo_weekly_report" in names
    assert "seo_log_analysis" in names


def test_cwv_collect_help_lists_the_documented_options() -> None:
    # Pin the rich table width: CI terminals are narrower and wrap/truncate option names.
    result = _invoke("cwv", "collect", "--help", env={"COLUMNS": "160"})

    assert result.exit_code == 0
    help_text = _stdout(result)
    # Rich may split an option across lines or inject ANSI resets at narrow widths.
    plain = re.sub(r"\x1b\[[0-9;]*m", "", help_text)
    compact = re.sub(r"\s+", "", plain)
    for flag in (
        "--url",
        "--device",
        "--source",
        "--category",
        "--limit",
        "--config",
        "--json",
    ):
        assert flag in compact
    assert "phone,desktop,tabletorall" in compact


def test_cwv_collect_emits_the_standard_envelope(
    monkeypatch: pytest.MonkeyPatch, workspace: Path
) -> None:
    captured: dict[str, Any] = {}

    def fake_collect(
        self: Any,
        *,
        urls: Sequence[str],
        device: str = "phone",
        source: str = "crux",
        limit: int = 10,
        categories: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        del self
        captured.update(
            urls=list(urls),
            device=device,
            source=source,
            limit=limit,
            categories=list(categories or []),
        )
        return ok(
            {
                "date": "2026-11-16",
                "property_id": "sc-domain:example.com",
                "rows": [],
                "lab": [],
                "skipped_urls": [],
                "written": {"crux": 0, "psi": 0},
                "sources": {},
            },
            meta={
                "source": source,
                "devices": [device],
                "total": 1,
                "processed": 1,
                "truncated": False,
                "data_age_days": 2,
                "limitations": [],
            },
        )

    monkeypatch.setattr(cli_main.SeoService, "cwv_collect", fake_collect)
    payload = _json(
        _invoke(
            "cwv",
            "collect",
            "--url",
            "https://example.com/blog/42",
            "--device",
            "phone",
            "--source",
            "crux",
            "--limit",
            "5",
            "--config",
            str(workspace),
            "--json",
        )
    )

    assert captured == {
        "urls": ["https://example.com/blog/42"],
        "device": "phone",
        "source": "crux",
        "limit": 5,
        "categories": [],
    }
    assert payload["ok"] is True
    assert payload["meta"]["total"] == 1
    assert payload["meta"]["truncated"] is False
    assert payload["data"]["written"] == {"crux": 0, "psi": 0}


def test_root_command_tree_exposes_twenty_seven_top_level_entries() -> None:
    groups = {info.name for info in cli_main.app.registered_groups}
    commands = {getattr(info.callback, "__name__", "") for info in cli_main.app.registered_commands}

    assert {
        "logs",
        "tasks",
        "backup",
        "portfolio",
        "cwv",
        "bing",
        "metrika",
        "indexing",
        "geo",
    } <= groups
    assert len(groups) == 20
    assert commands == {"version", "doctor", "init", "properties", "stats", "crawl", "install"}
    assert len(groups) + len(commands) == 27
    help_text = _stdout(_invoke("--help"))
    for name in (
        "logs",
        "tasks",
        "backup",
        "portfolio",
        "cwv",
        "bing",
        "metrika",
        "indexing",
        "geo",
    ):
        assert name in help_text


def test_metrika_pages_reads_organic_rows(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_pages(
        self: Any, *, days: int = 7, lag_days: int = 2, limit: int = 100
    ) -> dict[str, Any]:
        del self
        captured.update(days=days, lag_days=lag_days, limit=limit)
        return ok(
            {
                "counter": "111384866",
                "rows": [
                    {
                        "startURLPath": "/catalog",
                        "visits": 4.0,
                        "users": 4.0,
                        "bounceRate": 25.0,
                        "avgVisitDurationSeconds": 61.0,
                        "pageDepth": 2.0,
                        "pageviews": 8.0,
                    }
                ],
            },
            meta={
                "source": "yandex_metrika",
                "start": "2026-11-09",
                "end": "2026-11-15",
                "data_age_days": 1,
                "organic_only": True,
                "sampled": True,
                "sample_share": 0.5,
                "limitations": ["sampled"],
            },
            warnings=["sampled"],
        )

    monkeypatch.setattr(cli_main.SeoService, "metrika_pages", fake_pages)
    payload = _json(
        _invoke(
            "metrika",
            "pages",
            "--days",
            "7",
            "--lag-days",
            "2",
            "--limit",
            "5",
            "--config",
            str(workspace),
            "--json",
        )
    )

    assert captured == {"days": 7, "lag_days": 2, "limit": 5}
    assert payload["ok"] is True
    assert payload["meta"]["organic_only"] is True
    assert payload["data"]["rows"][0]["startURLPath"] == "/catalog"


def test_metrika_group_exposes_every_read_command() -> None:
    result = _invoke("metrika", "--help")
    output = _stdout(result)

    for name in ("pages", "goals", "queries", "devices", "countries", "engagement", "bytime"):
        assert name in output


def test_portfolio_list_is_registered_and_scans_local_projects(workspace: Path) -> None:
    payload = _json(_invoke("portfolio", "list", "--root", str(workspace.parent), "--json"))

    assert payload["ok"] is True
    sites = payload["data"]["sites"]
    assert len(sites) == 1
    assert sites[0]["config_path"] == str(workspace)
    assert payload["meta"]["read_only"] is True


def test_schedule_print_cron(workspace: Path) -> None:
    result = _invoke(
        "schedule",
        "print",
        "--cron",
        "0 6 * * 1",
        "--target",
        "cron",
        "--config",
        str(workspace),
    )

    assert result.exit_code == 0
    output = _stdout(result)
    assert "0 6 * * 1" in output
    assert "CRON_TZ=" in output
    assert "report weekly" in output


def test_schedule_print_json_envelope(workspace: Path) -> None:
    payload = _json(
        _invoke(
            "schedule",
            "print",
            "--cron",
            "0 6 * * 1",
            "--target",
            "cron",
            "--config",
            str(workspace),
            "--json",
        )
    )

    files = payload["data"]["files"]
    assert "lv24-seo-weekly.cron" in files
    assert payload["data"]["dry_run"] is True
    assert payload["data"]["target"] == "cron"


def test_report_weekly_writes_json_and_html(
    fake_service: type[FakeService],
    workspace: Path,
    tmp_path: Path,
) -> None:
    out = tmp_path / "reports"

    payload = _json(
        _invoke(
            "report",
            "weekly",
            "--out",
            str(out),
            "--config",
            str(workspace),
            "--json",
        )
    )

    report_json = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report_json["headline"] == "clicks +12%"
    html = (out / "report.html").read_text(encoding="utf-8")
    assert "<!DOCTYPE html>" in html
    assert '<html lang="ru"' in html
    assert payload["meta"]["artifacts"]["json"].endswith("report.json")


def test_report_weekly_human_output_uses_meta_locale(
    fake_service: type[FakeService],
    monkeypatch: pytest.MonkeyPatch,
    workspace: Path,
) -> None:
    seen: dict[str, str] = {}

    def fake_render_text(report: Any, *, locale: str = "en") -> str:
        seen["locale"] = locale
        return "rendered report"

    monkeypatch.setattr(cli_main, "render_text", fake_render_text, raising=False)
    result = _invoke("report", "weekly", "--config", str(workspace))

    assert result.exit_code == 0
    assert "rendered report" in _stdout(result)
    assert seen["locale"] == "ru"


def test_report_lines_reads_locale_from_meta(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    def fake_render_text(report: Any, *, locale: str = "en") -> str:
        seen["locale"] = locale
        return "line"

    monkeypatch.setattr(cli_main, "render_text", fake_render_text, raising=False)
    payload = ok(REPORT_DATA, meta={"period": REPORT_DATA["period"], "locale": "zh"})

    assert cli_main._report_lines(payload) == ["line"]
    assert seen["locale"] == "zh"


def test_report_out_uses_zh_config_locale(
    fake_service: type[FakeService],
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "zh.toml"
    workspace.write_text(
        '[project]\nname = "Example"\n[report]\nlocale = "zh"\n',
        encoding="utf-8",
    )
    out = tmp_path / "reports-zh"

    payload = _json(
        _invoke(
            "report",
            "weekly",
            "--out",
            str(out),
            "--config",
            str(workspace),
            "--json",
        )
    )

    html = (out / "report.html").read_text(encoding="utf-8")
    assert payload["meta"]["locale"] == "zh"
    assert '<html lang="zh-Hans"' in html


def test_report_out_falls_back_for_unstructured_data(
    monkeypatch: pytest.MonkeyPatch,
    workspace: Path,
    tmp_path: Path,
) -> None:
    class DictService(FakeService):
        def weekly_report(self, **_: Any) -> dict[str, Any]:
            return ok({"foo": "bar"})

    monkeypatch.setattr(cli_main, "SeoService", DictService)
    out = tmp_path / "reports"

    _json(
        _invoke(
            "report",
            "weekly",
            "--out",
            str(out),
            "--config",
            str(workspace),
            "--json",
        )
    )

    assert json.loads((out / "report.json").read_text(encoding="utf-8")) == {"foo": "bar"}
    html = (out / "report.html").read_text(encoding="utf-8")
    assert '<html lang="ru">' in html
    assert "SEO report" in html
    assert "foo" in html


def test_report_out_fallback_uses_zh_locale(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    class DictService(FakeService):
        def weekly_report(self, **_: Any) -> dict[str, Any]:
            return ok({"foo": "bar"})

    monkeypatch.setattr(cli_main, "SeoService", DictService)
    workspace = tmp_path / "zh-fallback.toml"
    workspace.write_text('[report]\nlocale = "zh"\n', encoding="utf-8")
    out = tmp_path / "fallback-zh"

    _json(
        _invoke(
            "report",
            "weekly",
            "--out",
            str(out),
            "--config",
            str(workspace),
            "--json",
        )
    )

    html = (out / "report.html").read_text(encoding="utf-8")
    assert '<html lang="zh">' in html
    assert "foo" in html


def test_fallback_html_normalizes_unknown_locale() -> None:
    document = cli_main._fallback_html({"foo": "bar"}, locale="de")

    assert '<html lang="en">' in document
    assert "foo" in document


def test_doctor_json_reports_checks() -> None:
    payload = _json(_invoke("doctor", "--json"))

    ids = {check["id"] for check in payload["data"]["checks"]}
    assert {"python", "platform", "config", "data_dir", "tokens"} <= ids
    assert payload["data"]["healthy"] is True


def test_unknown_command_exits_two() -> None:
    result = _invoke("does-not-exist")

    assert result.exit_code == 2


def test_install_print_for_vscode_uses_servers_key() -> None:
    result = _invoke("install", "--client", "vscode", "--print")

    assert result.exit_code == 0
    document = json.loads(_stdout(result))
    server = document["servers"]["lv24-seo"]
    assert server["type"] == "stdio"
    assert server["command"] == "uvx"


# -- ENG-08: --strict ------------------------------------------------------------------------


def _strict_args(workspace: Path) -> tuple[str, ...]:
    return (
        "gsc",
        "query",
        "--start",
        "2026-11-01",
        "--end",
        "2026-11-07",
        "--config",
        str(workspace),
        "--json",
    )


def test_strict_exits_five_for_truncated_data(
    monkeypatch: pytest.MonkeyPatch, workspace: Path
) -> None:
    class TruncatedService(FakeService):
        def gsc_query(self, **_: Any) -> dict[str, Any]:
            return ok({"rows": []}, meta={"truncated": True})

    monkeypatch.setattr(cli_main, "SeoService", TruncatedService)

    result = _invoke(*_strict_args(workspace), "--strict")

    assert result.exit_code == 5
    payload = _payload(result)
    assert payload["ok"] is True
    assert payload["meta"]["strict"] is True
    assert payload["meta"]["truncated"] is True
    assert payload["meta"]["limitations"], "strict truncation must explain what is missing"
    assert "truncated" in payload["meta"]["limitations"][0]


def test_strict_with_complete_data_is_a_normal_success(
    fake_service: type[FakeService], workspace: Path
) -> None:
    assert fake_service  # the fixture wires the fake service

    payload = _json(_invoke(*_strict_args(workspace), "--strict"))

    assert payload["meta"]["strict"] is True
    assert not payload["meta"].get("truncated")


def test_without_strict_truncation_still_exits_zero(
    fake_service: type[FakeService], workspace: Path
) -> None:
    fake_service.response = ok({"rows": []}, meta={"truncated": True})

    result = _invoke(*_strict_args(workspace))

    assert result.exit_code == 0
    payload = _payload(result)
    assert payload["meta"]["truncated"] is True
    assert "strict" not in payload["meta"]
