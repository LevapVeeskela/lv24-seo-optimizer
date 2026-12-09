"""Native read-only GEO CLI."""

from pathlib import Path
from typing import Annotated, Any

import typer

from lv24_seo.analysis.aeo import inspect_content_file, inspect_content_url
from lv24_seo.analysis.canonical_graph import inspect_canonical_file
from lv24_seo.analysis.clusters import inspect_cluster_file
from lv24_seo.analysis.geo import inspect_geo
from lv24_seo.analysis.hreflang_graph import inspect_hreflang_file
from lv24_seo.analysis.image_inventory import inspect_image_file
from lv24_seo.analysis.orphan_topology import inspect_orphan_file
from lv24_seo.analysis.regression import FailOn, compare_html_files
from lv24_seo.analysis.regression_ci import CIFormat, render_ci, validate_ci_options
from lv24_seo.analysis.schema_regression import compare_schema_files
from lv24_seo.analysis.topics import inspect_local_topics, inspect_topic_file
from lv24_seo.cli import emit, run_envelope
from lv24_seo.core.errors import INVALID_INPUT, SeoError

geo_app = typer.Typer(add_completion=False, no_args_is_help=True)


@geo_app.command("policy")
def policy(
    site: Annotated[str, typer.Option("--site", help="Explicit HTTP(S) origin.")],
    strict: Annotated[bool, typer.Option("--strict")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Observe bot robots rules and optional llms.txt structure."""
    payload = run_envelope(lambda: inspect_geo(site, strict=strict))
    lines: list[str] = []
    if payload["ok"]:
        data = payload["data"]
        lines = [
            f"robots.txt: {data['robots']['state']}",
            f"llms.txt: {data['llms_txt']['state']}",
            *[
                row["agent"] + ": " + ", ".join(f"{p}={v}" for p, v in row["paths"].items())
                for row in data["agents"]
            ],
            *payload["meta"]["limitations"],
        ]
    emit(payload, as_json=as_json, lines=lines)


@geo_app.command("content")
def content(
    file: Annotated[Path | None, typer.Option("--file", help="Local UTF-8 HTML file.")] = None,
    url: Annotated[str | None, typer.Option("--url", help="Absolute page URL.")] = None,
    strict: Annotated[bool, typer.Option("--strict")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Observe answer and citation markup from one file or URL."""

    def action() -> dict[str, Any]:
        if (file is None) == (url is None):
            raise SeoError(code=INVALID_INPUT, message="specify exactly one of --file or --url")
        if file is not None:
            return inspect_content_file(file, strict=strict)
        assert url is not None
        return inspect_content_url(url, strict=strict)

    payload = run_envelope(action)
    lines: list[str] = []
    if payload["ok"]:
        data = payload["data"]
        lines = [f"content: {data['state']}"]
        if data["signals"] is not None:
            lines.extend(f"{key}: {value}" for key, value in data["signals"].items())
        lines.extend(payload["meta"]["limitations"])
    emit(payload, as_json=as_json, lines=lines)


@geo_app.command("regression")
def regression(
    baseline: Annotated[Path, typer.Option("--baseline", help="Baseline UTF-8 HTML file.")],
    candidate: Annotated[Path, typer.Option("--candidate", help="Candidate UTF-8 HTML file.")],
    fail_on: Annotated[FailOn, typer.Option("--fail-on")] = FailOn.MEDIUM,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    output_format: Annotated[CIFormat | None, typer.Option("--format")] = None,
    artifact_uri: Annotated[str | None, typer.Option("--artifact-uri")] = None,
) -> None:
    """Fail CI on new or increased findings in a fixed local HTML rule profile."""

    def action() -> dict[str, Any]:
        validate_ci_options(output_format, as_json, artifact_uri)
        return compare_html_files(baseline, candidate, fail_on=fail_on)

    payload = run_envelope(action)
    if output_format is not None and not as_json:
        # Invalid URI/options never reach the renderer as location metadata.
        try:
            uri = validate_ci_options(output_format, as_json, artifact_uri)
        except SeoError:
            uri = None
        report, code = render_ci(
            payload, output_format, profile="single_page_markup_v1", artifact_uri=uri
        )
        typer.echo(report)
        raise typer.Exit(code=code)
    lines: list[str] = []
    exit_code: int | None = None
    if payload["ok"]:
        data = payload["data"]
        lines = [f"regression gate: {data['state']}"]
        for row in data["changes"] or []:
            lines.append(
                f"{row['rule_id']}: {row['baseline_count']} -> {row['candidate_count']}"
                f" ({row['change']})"
            )
        lines.extend(payload["meta"]["limitations"])
        exit_code = payload["meta"]["gate_exit_code"]
    emit(payload, as_json=as_json, lines=lines, exit_code=exit_code)


@geo_app.command("schema-regression")
def schema_regression(
    baseline: Annotated[Path, typer.Option("--baseline", help="Baseline UTF-8 HTML file.")],
    candidate: Annotated[Path, typer.Option("--candidate", help="Candidate UTF-8 HTML file.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
    output_format: Annotated[CIFormat | None, typer.Option("--format")] = None,
    artifact_uri: Annotated[str | None, typer.Option("--artifact-uri")] = None,
) -> None:
    """Compare literal JSON-LD declarations and existing LV24 rule findings."""

    def action() -> dict[str, Any]:
        validate_ci_options(output_format, as_json, artifact_uri)
        return compare_schema_files(baseline, candidate)

    payload = run_envelope(action)
    if output_format is not None and not as_json:
        # Invalid URI/options never reach the renderer as location metadata.
        try:
            uri = validate_ci_options(output_format, as_json, artifact_uri)
        except SeoError:
            uri = None
        report, code = render_ci(
            payload, output_format, profile="literal_jsonld_v1", artifact_uri=uri
        )
        typer.echo(report)
        raise typer.Exit(code=code)
    lines: list[str] = []
    exit_code: int | None = None
    if payload["ok"]:
        data = payload["data"]
        lines = [f"schema regression gate: {data['state']}"]
        for row in data["changes"] or []:
            if row["declaration_loss"] or row["incomplete_increased"]:
                lines.append(
                    f"{row['type']}: declared {row['baseline_declared']} -> "
                    f"{row['candidate_declared']}, incomplete "
                    f"{row['baseline_incomplete']} -> {row['candidate_incomplete']}"
                )
        lines.extend(payload["meta"]["limitations"])
        exit_code = payload["meta"]["gate_exit_code"]
    emit(payload, as_json=as_json, lines=lines, exit_code=exit_code)


@geo_app.command("clusters")
def clusters(
    manifest: Annotated[Path, typer.Option("--manifest", help="Local JSON cluster manifest.")],
    strict: Annotated[bool, typer.Option("--strict")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Audit explicit hub/spoke assignments against observed links."""
    payload = run_envelope(lambda: inspect_cluster_file(manifest, strict=strict))
    lines: list[str] = []
    if payload["ok"]:
        data = payload["data"]
        lines = [
            f"Pages: {data['counts']['pages']}",
            f"Unknown sources: {data['counts']['unknown_sources']}",
            *[
                f"{row['cluster']}: {row['observed_edges']}/{row['expected_edges']} observed"
                for row in data["clusters"]
            ],
            *payload["meta"]["limitations"],
        ]
    emit(payload, as_json=as_json, lines=lines)


@geo_app.command("topics")
def topics(
    manifest: Annotated[Path, typer.Option("--manifest", help="Local heading inventory JSON.")],
    local_embedding_model: Annotated[
        str | None, typer.Option("--local-embedding-model", help="Opt in to loopback inference.")
    ] = None,
    local_embedding_port: Annotated[
        int | None, typer.Option("--local-embedding-port", min=1, max=65535)
    ] = None,
    strict: Annotated[bool, typer.Option("--strict")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Find lexical or embedding cluster candidates and observed heading gaps."""

    def action() -> dict[str, Any]:
        if local_embedding_model is None:
            if local_embedding_port is not None:
                raise SeoError(code=INVALID_INPUT, message="embedding port requires a model")
            return inspect_topic_file(manifest, strict=strict)
        return inspect_local_topics(
            manifest,
            model=local_embedding_model,
            port=local_embedding_port or 1234,
            strict=strict,
        )

    payload = run_envelope(action)
    lines: list[str] = []
    if payload["ok"]:
        data = payload["data"]
        lines = [
            f"Pages: {data['counts']['pages']}",
            f"Cluster candidates: {data['counts']['cluster_candidates']}",
            f"Gap candidates: {data['counts']['gap_candidates']}",
            *payload["meta"]["limitations"],
        ]
    emit(payload, as_json=as_json, lines=lines)


@geo_app.command("retrieval-benchmark")
def retrieval_benchmark(
    manifest: Annotated[Path, typer.Option("--manifest", help="Labelled local retrieval corpus.")],
    k: Annotated[int, typer.Option("--k", min=1, max=10)] = 5,
    local_embedding_model: Annotated[
        str | None, typer.Option("--local-embedding-model", help="Opt in to loopback inference.")
    ] = None,
    local_embedding_port: Annotated[
        int | None, typer.Option("--local-embedding-port", min=1, max=65535)
    ] = None,
    hybrid: Annotated[
        bool, typer.Option("--hybrid", help="Evaluate fixed reciprocal rank fusion.")
    ] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Compare FTS5 lexical retrieval and optional local embeddings on fixed labels."""
    from lv24_seo.analysis.retrieval import evaluate_retrieval_file

    payload = run_envelope(
        lambda: evaluate_retrieval_file(
            manifest,
            k=k,
            model=local_embedding_model,
            port=local_embedding_port,
            hybrid=hybrid,
        )
    )
    lines: list[str] = []
    if payload["ok"]:
        data = payload["data"]
        lines = [
            f"Documents: {data['documents']}; queries: {data['queries']}; K: {data['k']}",
            f"Lexical: {data['lexical']['overall']}",
            f"Embedding: {data['embedding']['overall'] if data['embedding'] else 'not evaluated'}",
            *([f"Hybrid: {data['hybrid']['overall']}"] if hybrid else []),
            *payload["meta"]["limitations"],
        ]
    emit(payload, as_json=as_json, lines=lines)


@geo_app.command("orphans")
def orphans(
    observations: Annotated[Path, typer.Option("--observations", help="Native crawl export JSON.")],
    root: Annotated[str, typer.Option("--root", help="Explicit root URL.")],
    strict: Annotated[bool, typer.Option("--strict")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Inspect export-scoped orphan candidates and observed link topology offline."""
    payload = run_envelope(lambda: inspect_orphan_file(observations, root, strict=strict))
    lines = []
    if payload["ok"]:
        data = payload["data"]
        lines = [
            f"Pages: {data['counts']['pages']}",
            f"Orphan candidates: {data['counts']['orphan_candidates']}",
            f"Disconnected candidates: {data['counts']['disconnected_candidates']}",
            f"Unknown: {data['counts']['unknown']}",
            *payload["meta"]["limitations"],
        ]
    emit(payload, as_json=as_json, lines=lines)


@geo_app.command("images")
def images(
    file: Annotated[Path, typer.Option("--file", help="Local UTF-8 HTML snapshot.")],
    strict: Annotated[bool, typer.Option("--strict")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Observe static image declarations without fetching assets."""
    payload = run_envelope(lambda: inspect_image_file(file, strict=strict))
    lines = []
    if payload["ok"]:
        data = payload["data"]
        lines = [
            f"Image inventory: {data['state']}",
            *[f"{key}: {value}" for key, value in (data["counts"] or {}).items()],
            *payload["meta"]["limitations"],
        ]
    emit(payload, as_json=as_json, lines=lines)


@geo_app.command("canonicals")
def canonicals(
    manifest: Annotated[Path, typer.Option("--manifest", help="Local HTML snapshot manifest.")],
    strict: Annotated[bool, typer.Option("--strict")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Inspect canonical declarations and their observed graph offline."""
    payload = run_envelope(lambda: inspect_canonical_file(manifest, strict=strict))
    lines = []
    if payload["ok"]:
        data = payload["data"]
        lines = [
            f"Pages: {data['counts']['pages']}",
            f"Cycles: {data['counts']['cycles']}",
            f"Conflicts: {data['counts']['conflicting_declaration_pages']}",
            *payload["meta"]["limitations"],
        ]
    emit(payload, as_json=as_json, lines=lines)


@geo_app.command("hreflang")
def hreflang(
    manifest: Annotated[Path, typer.Option("--manifest", help="Local multilingual HTML manifest.")],
    strict: Annotated[bool, typer.Option("--strict")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Inspect observed language-alternate declarations and reciprocal links offline."""
    payload = run_envelope(lambda: inspect_hreflang_file(manifest, strict=strict))
    lines = []
    if payload["ok"]:
        data = payload["data"]
        lines = [
            f"Pages: {data['counts']['pages']}",
            f"Components: {data['counts']['components']}",
            f"Unknown pages: {data['counts']['unknown_pages']}",
            *payload["meta"]["limitations"],
        ]
    emit(payload, as_json=as_json, lines=lines)
