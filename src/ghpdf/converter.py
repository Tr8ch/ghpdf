"""Core conversion functions for ghpdf."""

import base64
import io
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

import markdown
from weasyprint import HTML

STATIC_DIR = Path(__file__).parent / "static"
GITHUB_CSS_PATH = STATIC_DIR / "github.css"

# Page break marker pattern - matches various formats
PAGE_BREAK_PATTERN = re.compile(
    r"^(?:---\s*pagebreak\s*---|<!--\s*pagebreak\s*-->|\\pagebreak)\s*$",
    re.MULTILINE | re.IGNORECASE,
)
PAGE_BREAK_HTML = '<div class="pagebreak"></div>'

# Mermaid fenced code blocks: ```mermaid ... ```
MERMAID_PATTERN = re.compile(
    r"^```mermaid[ \t]*\n(.*?)\n```[ \t]*$",
    re.MULTILINE | re.DOTALL,
)
MERMAID_INK_URL = "https://mermaid.ink/img/{}?type=png"
MERMAID_TIMEOUT = 15
MERMAID_USER_AGENT = "ghpdf/1.0 (+https://github.com/atlekbai/md2pdf)"
MERMAID_CLI_TIMEOUT = 60
MERMAID_CLI_SCALE = "3"  # 3x SVG → ≥150 DPI when downscaled to A4 width
MERMAID_OFFLINE_ENV = "GHPDF_MERMAID_OFFLINE"  # "1" disables network fallback

# CSS for page numbers
PAGE_NUMBERS_CSS = """
@page {
    @bottom-center {
        content: counter(page);
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
        font-size: 11px;
        color: #656d76;
    }
}
"""


def get_github_css() -> str:
    """Load GitHub-style CSS."""
    return GITHUB_CSS_PATH.read_text()


def preprocess_pagebreaks(md_content: str) -> str:
    """Convert page break markers to HTML."""
    return PAGE_BREAK_PATTERN.sub(PAGE_BREAK_HTML, md_content)


def _render_mermaid_png_local(source: str) -> bytes | None:
    """Render via mermaid-cli (mmdc) to PNG. None if unavailable or failed.

    PNG (rather than SVG) is used because mermaid lays out labels using HTML
    metrics inside <foreignObject>, which downstream SVG rasterizers (e.g.
    WeasyPrint) cannot reproduce — text would overflow and overlap.
    """
    cli = shutil.which("mmdc")
    if not cli:
        return None
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            input_path = Path(tmpdir) / "diagram.mmd"
            output_path = Path(tmpdir) / "diagram.png"
            input_path.write_text(source, encoding="utf-8")
            result = subprocess.run(
                [
                    cli,
                    "-i", str(input_path),
                    "-o", str(output_path),
                    "-e", "png",
                    "-s", MERMAID_CLI_SCALE,
                    "-b", "white",
                    "-q",
                ],
                capture_output=True,
                timeout=MERMAID_CLI_TIMEOUT,
            )
            if result.returncode != 0 or not output_path.exists():
                return None
            return output_path.read_bytes()
    except (subprocess.TimeoutExpired, OSError):
        return None


def _render_mermaid_png_remote(source: str) -> bytes | None:
    """Render via mermaid.ink PNG endpoint. None on failure or non-200."""
    encoded = base64.urlsafe_b64encode(source.encode("utf-8")).decode("ascii")
    request = urllib.request.Request(
        MERMAID_INK_URL.format(encoded),
        headers={"User-Agent": MERMAID_USER_AGENT},
    )
    try:
        with urllib.request.urlopen(request, timeout=MERMAID_TIMEOUT) as resp:
            if resp.status != 200:
                return None
            return resp.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        return None


def _render_mermaid_png(diagram: str) -> bytes | None:
    """Render mermaid source to PNG bytes.

    Order of attempts:
      1. Local mermaid-cli (mmdc) if installed — works offline.
      2. mermaid.ink unless GHPDF_MERMAID_OFFLINE=1.
    """
    source = diagram.strip()
    if not source:
        return None

    png = _render_mermaid_png_local(source)
    if png is None and os.environ.get(MERMAID_OFFLINE_ENV) != "1":
        png = _render_mermaid_png_remote(source)
    return png


def preprocess_mermaid(md_content: str) -> str:
    """Replace ```mermaid blocks with rendered PNG; fall back to original on failure."""
    def replace(match: re.Match) -> str:
        png = _render_mermaid_png(match.group(1))
        if png is None:
            return match.group(0)
        data_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        return f'\n\n<div class="mermaid"><img src="{data_url}" alt="mermaid diagram"></div>\n\n'

    return MERMAID_PATTERN.sub(replace, md_content)


def markdown_to_html(md_content: str) -> str:
    """Convert markdown to HTML with extensions."""
    md_content = preprocess_mermaid(md_content)
    md_content = preprocess_pagebreaks(md_content)

    extensions = [
        "markdown.extensions.fenced_code",
        "markdown.extensions.codehilite",
        "markdown.extensions.tables",
        "markdown.extensions.toc",
        "markdown.extensions.nl2br",
        "markdown.extensions.sane_lists",
        "markdown.extensions.smarty",
        "markdown.extensions.admonition",
        "markdown.extensions.def_list",
        "markdown.extensions.abbr",
        "markdown.extensions.footnotes",
        "markdown.extensions.md_in_html",
    ]

    extension_configs = {
        "markdown.extensions.codehilite": {
            "css_class": "highlight",
            "guess_lang": True,
            "linenums": False,
        },
        "markdown.extensions.toc": {
            "permalink": False,
        },
    }

    md = markdown.Markdown(extensions=extensions, extension_configs=extension_configs)
    return md.convert(md_content)


def create_html_document(body: str, css: str, page_numbers: bool = False) -> str:
    """Create a complete HTML document with styling."""
    extra_css = PAGE_NUMBERS_CSS if page_numbers else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <style>
{css}
{extra_css}
    </style>
</head>
<body>
{body}
</body>
</html>"""


def html_to_pdf(html_content: str) -> bytes:
    """Convert HTML to PDF using WeasyPrint."""
    html = HTML(string=html_content)
    pdf_buffer = io.BytesIO()
    html.write_pdf(pdf_buffer)
    return pdf_buffer.getvalue()


def convert(content: str, page_numbers: bool = False) -> bytes:
    """Convert markdown content to PDF bytes.

    Args:
        content: Markdown text to convert
        page_numbers: Add page numbers at bottom center

    Returns:
        PDF file as bytes
    """
    css = get_github_css()
    html_body = markdown_to_html(content)
    html_document = create_html_document(html_body, css, page_numbers=page_numbers)
    return html_to_pdf(html_document)
