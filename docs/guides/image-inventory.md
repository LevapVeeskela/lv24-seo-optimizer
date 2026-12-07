# Static image inventory (development)

```bash
lv24-seo geo images --file page.html --strict --json
```

This offline command reads one UTF-8 HTML snapshot (at most 500000 bytes) and
returns the `static_image_inventory_v1` profile. The input must have explicit
html/head/body and matching tags, as in the HTML regression profile. A tolerant
browser DOM is not simulated. The combined inventory is capped at 500 img and
direct picture/source declarations. Exceeding the cap, ambiguous duplicate
attributes on an inspected element or incomplete structure yields unknown
inventories/counts rather than a clean result. Strict unknown exits 5; invalid
input exits 2.

For each img, observe:

- Width and height separately: absent, zero, positive, or invalid/out of scope
  (only one to nine ASCII digits, optional surrounding HTML whitespace).
- Alt, src, srcset and sizes attribute presence: absent, empty/whitespace-only,
  or present. Alt text quality and decorative intent are not inferred.
- Recognized src URL suffix as a format hint (e.g. jpeg, webp, avif), never the
  downloaded file's format. Data and blob URLs remain unknown.
- Whether the immediate parent is picture, explicit loading and fetchpriority
  token states, and a conflicting lazy/high-priority declaration.

For direct picture/source elements, observe recognized image MIME declaration
and presence of srcset, sizes and media. These are separate ordered inventories,
not an association between chosen assets and individual images. No srcset
syntax validation, candidate selection, CSS evaluation, JavaScript execution or
image decoding occurs. Elements under head, template, noscript, SVG and MathML
are outside this profile.

Actual pixel dimensions and asset bytes remain null. No image request, provider
call, workspace database, file write, new dependency or MCP tool. Source URLs,
query parameters, alt text and arbitrary attribute strings are not returned.
The result includes the snapshot SHA-256, byte length, observed counts and
limitations. A successful strict exit confirms only this static markup profile;
it is not a performance, accessibility, SEO ranking or site-coverage verdict.
Desktop integration requires a published engine contract.
