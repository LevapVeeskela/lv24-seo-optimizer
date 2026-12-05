"""Report contradictory static image priority and loading hints, not measured LCP."""

from lv24_seo.crawl.models import Issue, RuleContext
from lv24_seo.crawl.rules.base import Rule


def _check(ctx: RuleContext) -> list[Issue]:
    issues = []
    for page in ctx.pages:
        if page.status != 200 or page.error:
            continue
        if page.content_type.split(";", 1)[0].strip().lower() not in {
            "text/html",
            "application/xhtml+xml",
        }:
            continue
        conflicting = sum(
            image.get("loading") == "lazy" and image.get("fetchpriority") == "high"
            for image in page.images
        )
        if conflicting:
            issues.append(
                Issue(
                    rule_id="image-loading-conflict",
                    severity="low",
                    url=page.url,
                    detail={
                        "conflicting": conflicting,
                        "total": len(page.images),
                        "evidence": "static_html_attributes",
                        "measured_lcp": False,
                    },
                )
            )
    return issues


RULE = Rule(
    id="image-loading-conflict",
    severity="low",
    title="Conflicting image loading hints",
    description="Inspect images explicitly marked both loading=lazy and fetchpriority=high. "
    "This is an advisory markup signal, not measured LCP or CLS.",
    check=_check,
    tags=("performance", "images"),
)
