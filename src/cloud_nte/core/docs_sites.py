"""Documentation sites shared by catalog sync and update discovery, in priority order."""

DOCS_SITES = (
    ("Netlify 主站", "https://cloudnte.netlify.app/"),
    ("GitHub Pages 备用站", "https://alphaply.github.io/cloud-nte-docs/"),
)

# Match old preferences only. Never add this distribution root to download candidates.
RETIRED_DOCS_BASE = "https://cnb.cool/alpha.ply/cloud-nte-docs/-/git/raw/docs-dist/"
