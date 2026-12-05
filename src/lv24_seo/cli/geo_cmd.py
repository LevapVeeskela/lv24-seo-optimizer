"""Native read-only GEO CLI."""

from pathlib import Path
from typing import Annotated, Any

import typer

from lv24_seo.analysis.aeo import inspect_content_file, inspect_content_url
from lv24_seo.analysis.geo import inspect_geo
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
