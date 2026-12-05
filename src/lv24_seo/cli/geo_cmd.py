"""Native read-only GEO CLI."""

from typing import Annotated

import typer

from lv24_seo.analysis.geo import inspect_geo
from lv24_seo.cli import emit, run_envelope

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
