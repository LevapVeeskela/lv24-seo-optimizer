from lv24_seo.crawl.html import parse_html
from lv24_seo.crawl.models import RuleContext
from lv24_seo.crawl.rules import load_rules
from lv24_seo.crawl.rules.rule_image_alt_missing import RULE as ALT
from lv24_seo.crawl.rules.rule_image_loading_conflict import RULE as LOADING

URL = "https://example.com"


def test_parser_and_rules_preserve_absent_vs_empty_alt():
    page = parse_html(
        URL,
        '<img src="/a" loading="LAZY" fetchpriority="HIGH">'
        '<img src="/b" alt="" loading="lazy">'
        '<img src="/c" alt="Photo" loading="eager" fetchpriority="high">',
    )
    assert "alt" not in page.images[0]
    assert page.images[1]["alt"] == ""
    ctx = RuleContext(pages=[page], site_url=URL)
    assert ALT.run(ctx)[0].detail == {"missing": 1, "total": 3}
    assert LOADING.run(ctx)[0].detail == {
        "conflicting": 1,
        "total": 3,
        "evidence": "static_html_attributes",
        "measured_lcp": False,
    }
    assert LOADING.id in {rule.id for rule in load_rules()}


def test_no_guess_from_first_image_or_noscript():
    page = parse_html(
        URL,
        '<img src="/a" loading="lazy">'
        '<noscript><img src="/fallback" loading="lazy" fetchpriority="high"></noscript>'
        '<img src="/b" loading="invalid" fetchpriority="high">',
    )
    assert not LOADING.run(RuleContext(pages=[page], site_url=URL))


def test_skip_non_html_error_and_non_200():
    body = '<img loading="lazy" fetchpriority="high">'
    pages = [
        parse_html(URL, body, status=404),
        parse_html(URL, body, headers={"content-type": "application/json"}),
        parse_html(URL, body),
    ]
    pages[-1].error = "parse_error"
    assert not LOADING.run(RuleContext(pages=pages, site_url=URL))
