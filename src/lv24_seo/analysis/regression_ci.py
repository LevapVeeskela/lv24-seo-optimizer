"""Deterministic CI projections of native regression envelopes.

No analysis, file reads, writes or network activity occurs in these renderers.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from urllib.parse import quote
from xml.etree import ElementTree as ET

from lv24_seo.core.envelope import envelope_exit_code
from lv24_seo.core.errors import INVALID_INPUT, SeoError


class CIFormat(StrEnum):
    SARIF = "sarif"
    JUNIT = "junit"


@dataclass(frozen=True, slots=True)
class Check:
    key: str
    message: str
    level: str | None
    outcome: str = "passed"


def validate_ci_options(
    output_format: CIFormat | None, as_json: bool, artifact_uri: str | None
) -> str | None:
    if output_format is not None and as_json:
        raise SeoError(code=INVALID_INPUT, message="--format and --json are mutually exclusive")
    if artifact_uri is None:
        return None
    if output_format != CIFormat.SARIF:
        raise SeoError(code=INVALID_INPUT, message="--artifact-uri requires SARIF")
    if (
        len(artifact_uri) > 512
        or not re.fullmatch(r"[A-Za-z0-9_./ -]+", artifact_uri)
        or any(part in {"", ".", ".."} for part in artifact_uri.split("/"))
        or artifact_uri != artifact_uri.strip()
    ):
        raise SeoError(code=INVALID_INPUT, message="expected a relative repository artifact path")
    return quote(artifact_uri, safe="/")


def _checks(payload: dict[str, Any], profile: str) -> tuple[dict[str, Any], list[Check], int]:
    if not payload["ok"]:
        code = envelope_exit_code(payload)
        return (
            {"profile": profile, "gateState": "error", "gateExitCode": code},
            [
                Check(
                    "gate-error",
                    "Regression evaluation failed; inspect the CLI JSON error.",
                    "error",
                    "error",
                )
            ],
            code,
        )
    data = payload["data"]
    code = int(payload["meta"]["gate_exit_code"])
    props = {
        "profile": data["profile"],
        "gateState": data["state"],
        "gateExitCode": code,
        "baselineSha256": data["baseline"]["sha256"],
        "candidateSha256": data["candidate"]["sha256"],
        "limitations": payload["meta"]["limitations"],
    }
    if "fail_on" in data:
        props["failOn"] = data["fail_on"]
    if data["state"] == "unknown":
        return (
            props,
            [
                Check(
                    "evidence-unknown",
                    "Incomplete snapshot evidence; gate cannot pass.",
                    "warning",
                    "error",
                )
            ],
            code,
        )
    checks = []
    for row in data["changes"]:
        if "rule_id" in row:
            key = row["rule_id"]
            blocking = key in data["blocking_rules"]
            increased = row["change"] in {"new", "increased"}
            message = (
                f"{key}: {row['baseline_count']} -> {row['candidate_count']} "
                f"({row['change']}, severity {row['severity']})"
            )
        else:
            key = "schema-" + row["type"]
            blocking = row["type"] in data["blocking_types"]
            increased = blocking
            message = (
                f"{key}: declarations {row['baseline_declared']} -> {row['candidate_declared']}, "
                f"incomplete {row['baseline_incomplete']} -> {row['candidate_incomplete']}"
            )
        checks.append(
            Check(
                key,
                message,
                "error" if blocking else "warning" if increased else None,
                "failed" if blocking else "passed",
            )
        )
    return props, checks, code


def render_ci(
    payload: dict[str, Any],
    output_format: CIFormat,
    *,
    profile: str,
    artifact_uri: str | None = None,
) -> tuple[str, int]:
    props, checks, code = _checks(payload, profile)
    if output_format == CIFormat.SARIF:
        rules = [{"id": c.key, "shortDescription": {"text": c.key}} for c in checks]
        results = []
        for index, check in enumerate(checks):
            if check.level is None:
                continue
            result: dict[str, Any] = {
                "ruleId": check.key,
                "ruleIndex": index,
                "level": check.level,
                "message": {"text": check.message},
            }
            if artifact_uri is not None:
                result["locations"] = [
                    {"physicalLocation": {"artifactLocation": {"uri": artifact_uri}}}
                ]
            results.append(result)
        document = {
            "$schema": "https://docs.oasis-open.org/sarif/sarif/v2.1.0/os/schemas/"
            "sarif-schema-2.1.0.json",
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {
                        "driver": {
                            "name": "lv24-seo",
                            "version": payload["meta"]["version"],
                            "rules": rules,
                        }
                    },
                    "invocations": [
                        {
                            "executionSuccessful": props["gateState"] in {"passed", "failed"},
                            "exitCode": code,
                        }
                    ],
                    "properties": props,
                    "results": results,
                }
            ],
        }
        return json.dumps(document, ensure_ascii=True, sort_keys=True), code

    suite = ET.Element(
        "testsuite",
        {
            "name": profile,
            "tests": str(len(checks)),
            "failures": str(sum(c.outcome == "failed" for c in checks)),
            "errors": str(sum(c.outcome == "error" for c in checks)),
            "skipped": "0",
        },
    )
    properties = ET.SubElement(suite, "properties")
    for key, value in sorted(props.items()):
        name = {"gateState": "gate_state", "gateExitCode": "gate_exit_code"}.get(key, key)
        ET.SubElement(
            properties,
            "property",
            {
                "name": name,
                "value": json.dumps(value, ensure_ascii=True)
                if isinstance(value, list)
                else str(value),
            },
        )
    for check in checks:
        case = ET.SubElement(suite, "testcase", {"name": check.key, "classname": profile})
        if check.outcome != "passed":
            node = ET.SubElement(
                case,
                "failure" if check.outcome == "failed" else "error",
                {"message": check.message},
            )
            node.text = check.message
        else:
            ET.SubElement(case, "system-out").text = check.message
    return ET.tostring(suite, encoding="unicode"), code
