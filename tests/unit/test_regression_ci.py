"""CI formats preserve gate semantics without disclosing source bodies or local paths."""

import json
from xml.etree import ElementTree as ET

import pytest
from typer.testing import CliRunner

from lv24_seo.cli.main import app

GOOD = (
    '<html><head><title>Example</title><meta name="description" content="Example">'
    "</head><body><h1>Example</h1></body></html>"
)
BAD = "<html><head></head><body><p>secret-body-marker</p></body></html>"
SCHEMA = (
    '<html><head><script type="application/ld+json">{"@type":"Organization"}</script>'
    "</head><body></body></html>"
)
UNKNOWN = "<html><body>secret-body-marker"


@pytest.mark.parametrize("command,baseline", [("regression", GOOD), ("schema-regression", SCHEMA)])
@pytest.mark.parametrize(
    "state,exit_code", [("passed", 0), ("failed", 6), ("unknown", 5), ("error", 2)]
)
def test_regression_formats(tmp_path, command, baseline, state, exit_code):
    old, new = tmp_path / "private-baseline.html", tmp_path / "private-candidate.html"
    old.write_text(baseline, encoding="utf-8")
    if state != "error":
        new.write_text(
            {"passed": baseline, "failed": BAD, "unknown": UNKNOWN}[state], encoding="utf-8"
        )
    args = ["geo", command, "--baseline", str(old), "--candidate", str(new)]
    runner = CliRunner()
    original = runner.invoke(app, [*args, "--json"])
    assert original.exit_code == exit_code
    envelope = json.loads(original.stdout)
    sarif = runner.invoke(app, [*args, "--format", "sarif", "--artifact-uri", "site/page.html"])
    junit = runner.invoke(app, [*args, "--format", "junit"])
    for result in (sarif, junit):
        assert result.exit_code == exit_code, result.output
        assert "secret-body-marker" not in result.stdout
        assert "private-candidate.html" not in result.stdout
        assert "private-baseline.html" not in result.stdout
    report = json.loads(sarif.stdout)
    assert report["version"] == "2.1.0"
    run = report["runs"][0]
    assert run["properties"]["gateState"] == state
    assert run["properties"]["gateExitCode"] == exit_code
    assert run["invocations"][0]["executionSuccessful"] is (state in {"passed", "failed"})
    assert all(
        "region" not in loc["physicalLocation"]
        for row in run["results"]
        for loc in row.get("locations", [])
    )
    if state == "failed":
        assert any(row["level"] == "error" for row in run["results"])
        assert all(
            row["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "site/page.html"
            for row in run["results"]
        )
    suite = ET.fromstring(junit.stdout)
    assert suite.tag == "testsuite"
    assert int(suite.attrib["tests"]) == len(suite.findall("testcase"))
    assert int(suite.attrib["failures"]) == len(suite.findall("testcase/failure"))
    assert int(suite.attrib["errors"]) == len(suite.findall("testcase/error"))
    assert (
        int(suite.attrib["failures"]) > 0
        if state == "failed"
        else int(suite.attrib["failures"]) == 0
    )
    assert int(suite.attrib["errors"]) == (1 if state in {"unknown", "error"} else 0)
    assert suite.find("properties/property[@name='gate_state']").attrib["value"] == state
    if envelope["ok"]:
        assert run["properties"]["candidateSha256"] == envelope["data"]["candidate"]["sha256"]


@pytest.mark.parametrize(
    "extra",
    [
        ["--json", "--format", "sarif"],
        ["--format", "junit", "--artifact-uri", "page.html"],
        ["--format", "sarif", "--artifact-uri", "../page.html"],
        ["--format", "sarif", "--artifact-uri", "https://example.com/page.html"],
        ["--format", "sarif", "--artifact-uri", "C:\\private\\page.html"],
    ],
)
def test_format_arguments_reject_ambiguous_or_unsafe_options(tmp_path, extra):
    file = tmp_path / "page.html"
    file.write_text(GOOD, encoding="utf-8")
    result = CliRunner().invoke(
        app, ["geo", "regression", "--baseline", str(file), "--candidate", str(file), *extra]
    )
    assert result.exit_code == 2


def test_below_threshold_is_warning_not_failure_and_output_is_deterministic(tmp_path):
    old, new = tmp_path / "old.html", tmp_path / "new.html"
    old.write_text(GOOD, encoding="utf-8")
    new.write_text(
        GOOD.replace(
            "</body>", '<img src="x.jpg" alt="" loading="lazy" fetchpriority="high"></body>'
        ),
        encoding="utf-8",
    )
    args = ["geo", "regression", "--baseline", str(old), "--candidate", str(new)]
    runner = CliRunner()
    result = runner.invoke(app, [*args, "--format", "sarif"])
    assert result.exit_code == 0
    run = json.loads(result.stdout)["runs"][0]
    assert run["properties"]["gateState"] == "passed"
    assert [(r["ruleId"], r["level"]) for r in run["results"]] == [
        ("image-loading-conflict", "warning")
    ]
    assert all("locations" not in row for row in run["results"])
    assert runner.invoke(app, [*args, "--format", "sarif"]).stdout == result.stdout
    junit = ET.fromstring(runner.invoke(app, [*args, "--format", "junit"]).stdout)
    assert junit.attrib["failures"] == "0"
    assert junit.attrib["errors"] == "0"
    assert runner.invoke(app, [*args, "--fail-on", "low", "--format", "junit"]).exit_code == 6
