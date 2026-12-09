"""Write prototype/preview.html: the template with the card JS, the YAML and NOTES inlined.

One self-contained file (no fetch, no CDN script) so it opens from disk and as an Artifact.
    python3 prototype/build_preview.py
"""

from pathlib import Path

HERE = Path(__file__).parent


def build() -> str:
    page = (HERE / "preview.template.html").read_text()
    parts = {
        "@@CARD@@": (HERE / "card/ev-charge-monitor-card.js").read_text(),
        "@@YAML@@": (HERE / "dashboard-native.yaml").read_text(),
        "@@NOTES@@": (HERE / "NOTES.md").read_text(),
    }
    for marker, text in parts.items():
        assert "</script" not in text.lower(), marker  # would close the inline script early
        page = page.replace(marker, text)
    return page


if __name__ == "__main__":
    (HERE / "preview.html").write_text(build())
