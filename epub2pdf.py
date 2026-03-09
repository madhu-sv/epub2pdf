#!/usr/bin/env python3
"""
epub2pdf - A correctness-focused EPUB to PDF converter.

Parses EPUB 2/3 archives, resolves all assets, respects spine ordering,
and renders via WeasyPrint for high-fidelity CSS-to-PDF output.

Usage:
    python epub2pdf.py input.epub [-o output.pdf] [--page-size a4|letter]
                                  [--margin MARGIN] [--no-toc] [--verbose]
"""

import argparse
import html
import logging
import os
import re
import shutil
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urljoin
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup
from bs4 import XMLParsedAsHTMLWarning
import warnings
warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

from lxml import etree
from PIL import Image

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logger = logging.getLogger("epub2pdf")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
CONTAINER_PATH = "META-INF/container.xml"
NAMESPACES = {
    "container": "urn:oasis:names:tc:opendocument:xmlns:container",
    "opf": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
    "ncx": "http://www.daisy.org/z3986/2005/ncx/",
    "xhtml": "http://www.w3.org/1999/xhtml",
    "epub": "http://www.idpf.org/2007/ops",
}

# WeasyPrint uses CSS @page dimensions directly
PAGE_DIMENSIONS = {
    "a4":     ("210mm", "297mm"),
    "letter": ("8.5in", "11in"),
    "a5":     ("148mm", "210mm"),
    "b5":     ("176mm", "250mm"),
}

# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class ManifestItem:
    """A single item in the OPF manifest."""
    id: str
    href: str
    media_type: str
    properties: str = ""
    abs_path: str = ""


@dataclass
class SpineItem:
    """A single itemref in the OPF spine."""
    idref: str
    linear: str = "yes"


@dataclass
class TocEntry:
    """A table-of-contents entry."""
    title: str
    href: str
    level: int = 1
    children: list = field(default_factory=list)


@dataclass
class EpubMetadata:
    """Core EPUB metadata."""
    title: str = "Untitled"
    creator: str = ""
    language: str = "en"
    identifier: str = ""
    publisher: str = ""
    date: str = ""
    description: str = ""


@dataclass
class ParsedEpub:
    """Complete parsed representation of an EPUB."""
    metadata: EpubMetadata = field(default_factory=EpubMetadata)
    manifest: dict = field(default_factory=dict)
    spine: list = field(default_factory=list)
    toc: list = field(default_factory=list)
    opf_dir: str = ""
    extract_dir: str = ""


# ---------------------------------------------------------------------------
# Stage 1: Parse & Extract
# ---------------------------------------------------------------------------


def validate_epub(epub_path: str) -> None:
    """Validate that the file is a valid ZIP/EPUB archive."""
    if not os.path.isfile(epub_path):
        raise FileNotFoundError(f"File not found: {epub_path}")
    if not zipfile.is_zipfile(epub_path):
        raise ValueError(f"Not a valid ZIP archive: {epub_path}")
    with zipfile.ZipFile(epub_path, "r") as zf:
        names = zf.namelist()
        if CONTAINER_PATH not in names:
            raise ValueError(
                f"Missing {CONTAINER_PATH} - not a valid EPUB archive"
            )
        if "mimetype" in names:
            mime = zf.read("mimetype").decode("utf-8", errors="replace").strip()
            if mime != "application/epub+zip":
                logger.warning(
                    f"Unexpected mimetype: '{mime}' (expected 'application/epub+zip')"
                )


def extract_epub(epub_path: str, dest_dir: str) -> str:
    """Extract EPUB contents, return extraction directory."""
    with zipfile.ZipFile(epub_path, "r") as zf:
        zf.extractall(dest_dir)
    return dest_dir


def find_opf_path(extract_dir: str) -> str:
    """
    Parse META-INF/container.xml to locate the OPF file.
    Never hardcode content.opf - the spec allows any path.
    """
    container_file = os.path.join(extract_dir, CONTAINER_PATH)
    tree = etree.parse(container_file)
    rootfiles = tree.xpath(
        "//container:rootfile",
        namespaces={"container": NAMESPACES["container"]},
    )
    if not rootfiles:
        raise ValueError("No rootfile found in container.xml")

    opf_path = rootfiles[0].get("full-path")
    if not opf_path:
        raise ValueError("rootfile has no full-path attribute")

    full_opf = os.path.join(extract_dir, opf_path)
    if not os.path.isfile(full_opf):
        raise FileNotFoundError(f"OPF file not found at: {full_opf}")

    logger.info(f"OPF location: {opf_path}")
    return opf_path


def parse_opf(extract_dir: str, opf_path: str) -> ParsedEpub:
    """Parse the OPF file into a structured ParsedEpub."""
    full_opf = os.path.join(extract_dir, opf_path)
    opf_dir = os.path.dirname(opf_path)

    parser = etree.XMLParser(recover=True, encoding="utf-8")
    with open(full_opf, "rb") as f:
        tree = etree.parse(f, parser)
    root = tree.getroot()

    epub = ParsedEpub(extract_dir=extract_dir, opf_dir=opf_dir)
    epub.metadata = _parse_metadata(root)
    epub.manifest = _parse_manifest(root, opf_dir)
    epub.spine = _parse_spine(root)

    for sp in epub.spine:
        if sp.idref not in epub.manifest:
            logger.warning(f"Spine idref '{sp.idref}' not found in manifest")

    logger.info(
        f"Parsed: {len(epub.manifest)} manifest items, "
        f"{len(epub.spine)} spine items"
    )
    return epub


def _parse_metadata(root) -> EpubMetadata:
    """Extract metadata from OPF."""
    meta = EpubMetadata()
    ns = NAMESPACES

    def _text(xpath: str) -> str:
        elems = root.xpath(xpath, namespaces=ns)
        if elems and elems[0].text:
            return elems[0].text.strip()
        return ""

    meta.title = _text("//dc:title") or "Untitled"
    meta.creator = _text("//dc:creator")
    meta.language = _text("//dc:language") or "en"
    meta.identifier = _text("//dc:identifier")
    meta.publisher = _text("//dc:publisher")
    meta.date = _text("//dc:date")
    meta.description = _text("//dc:description")

    logger.info(f"Metadata: title='{meta.title}', creator='{meta.creator}'")
    return meta


def _parse_manifest(root, opf_dir: str) -> dict:
    """Parse manifest items, resolving paths relative to OPF directory."""
    ns = NAMESPACES
    manifest = {}
    items = root.xpath("//opf:manifest/opf:item", namespaces=ns)

    for item in items:
        item_id = item.get("id", "")
        href = item.get("href", "")
        media_type = item.get("media-type", "")
        properties = item.get("properties", "")

        if not item_id or not href:
            logger.warning(f"Manifest item missing id or href: {etree.tostring(item)}")
            continue

        href_decoded = unquote(href)

        if opf_dir:
            abs_path = os.path.normpath(os.path.join(opf_dir, href_decoded))
        else:
            abs_path = os.path.normpath(href_decoded)

        manifest[item_id] = ManifestItem(
            id=item_id,
            href=href_decoded,
            media_type=media_type,
            properties=properties,
            abs_path=abs_path,
        )

    return manifest


def _parse_spine(root) -> list:
    """Parse spine itemrefs in order."""
    ns = NAMESPACES
    spine = []
    itemrefs = root.xpath("//opf:spine/opf:itemref", namespaces=ns)

    for ref in itemrefs:
        idref = ref.get("idref", "")
        linear = ref.get("linear", "yes")
        if idref:
            spine.append(SpineItem(idref=idref, linear=linear))

    return spine


# ---------------------------------------------------------------------------
# Stage 1b: TOC Parsing
# ---------------------------------------------------------------------------


def parse_toc(epub: ParsedEpub) -> list:
    """
    Parse the table of contents from either:
    - EPUB3 nav document (properties="nav")
    - EPUB2 NCX file
    """
    nav_item = None
    for item in epub.manifest.values():
        if "nav" in item.properties:
            nav_item = item
            break

    if nav_item:
        toc = _parse_epub3_nav(epub, nav_item)
        if toc:
            logger.info(f"Parsed EPUB3 nav: {len(toc)} top-level entries")
            return toc

    ncx_item = None
    for item in epub.manifest.values():
        if item.media_type == "application/x-dtbncx+xml":
            ncx_item = item
            break

    if ncx_item:
        toc = _parse_ncx(epub, ncx_item)
        if toc:
            logger.info(f"Parsed NCX: {len(toc)} top-level entries")
            return toc

    logger.warning("No table of contents found")
    return []


def _parse_epub3_nav(epub: ParsedEpub, nav_item: ManifestItem) -> list:
    """Parse EPUB3 navigation document."""
    nav_path = os.path.join(epub.extract_dir, nav_item.abs_path)
    if not os.path.isfile(nav_path):
        logger.warning(f"Nav file not found: {nav_path}")
        return []

    with open(nav_path, "rb") as f:
        soup = BeautifulSoup(f, "lxml")

    toc_nav = None
    for nav in soup.find_all("nav"):
        epub_type = nav.get("epub:type", "") or nav.get("type", "")
        if "toc" in epub_type:
            toc_nav = nav
            break

    if not toc_nav:
        toc_nav = soup.find("nav")
        if not toc_nav:
            return []

    return _parse_nav_ol(toc_nav.find("ol"), level=1)


def _parse_nav_ol(ol_elem, level: int) -> list:
    """Recursively parse an <ol> in an EPUB3 nav document."""
    if not ol_elem:
        return []

    entries = []
    for li in ol_elem.find_all("li", recursive=False):
        a_tag = li.find("a")
        if a_tag:
            title = a_tag.get_text(strip=True)
            href = a_tag.get("href", "")
            entry = TocEntry(title=title, href=href, level=level)
            nested_ol = li.find("ol")
            if nested_ol:
                entry.children = _parse_nav_ol(nested_ol, level + 1)
            entries.append(entry)

    return entries


def _parse_ncx(epub: ParsedEpub, ncx_item: ManifestItem) -> list:
    """Parse EPUB2 NCX table of contents."""
    ncx_path = os.path.join(epub.extract_dir, ncx_item.abs_path)
    if not os.path.isfile(ncx_path):
        logger.warning(f"NCX file not found: {ncx_path}")
        return []

    parser = etree.XMLParser(recover=True)
    tree = etree.parse(ncx_path, parser)
    root = tree.getroot()

    ns = {"ncx": NAMESPACES["ncx"]}
    nav_map = root.xpath("//ncx:navMap", namespaces=ns)
    if not nav_map:
        return []

    return _parse_ncx_points(nav_map[0], ns, level=1)


def _parse_ncx_points(parent, ns: dict, level: int) -> list:
    """Recursively parse NCX navPoints."""
    entries = []
    points = parent.xpath("ncx:navPoint", namespaces=ns)

    for point in points:
        label_elems = point.xpath("ncx:navLabel/ncx:text", namespaces=ns)
        content_elems = point.xpath("ncx:content", namespaces=ns)

        title = ""
        href = ""
        if label_elems and label_elems[0].text:
            title = label_elems[0].text.strip()
        if content_elems:
            href = content_elems[0].get("src", "")

        entry = TocEntry(title=title, href=href, level=level)
        entry.children = _parse_ncx_points(point, ns, level + 1)
        entries.append(entry)

    return entries


# ---------------------------------------------------------------------------
# Stage 2: Resolve & Assemble
# ---------------------------------------------------------------------------


def resolve_spine_documents(epub: ParsedEpub) -> list:
    """
    Return ordered list of absolute filesystem paths for spine documents.
    Validates each file exists.
    """
    docs = []
    for sp in epub.spine:
        item = epub.manifest.get(sp.idref)
        if not item:
            logger.warning(f"Spine idref '{sp.idref}' not in manifest, skipping")
            continue

        full_path = os.path.join(epub.extract_dir, item.abs_path)
        if not os.path.isfile(full_path):
            logger.warning(f"Spine document not found: {full_path}")
            continue

        docs.append(full_path)
        logger.debug(f"Spine doc: {item.abs_path}")

    if not docs:
        raise ValueError("No valid spine documents found")

    logger.info(f"Resolved {len(docs)} spine documents")
    return docs


def fix_xhtml_to_html(content: bytes, base_dir: str) -> str:
    """
    Convert XHTML content to well-formed HTML suitable for rendering.

    Key corrections:
    - Strip XML declaration
    - Resolve relative asset paths to absolute filesystem paths
    - Handle encoding issues
    """
    text = content.decode("utf-8", errors="replace")
    text = re.sub(r'<\?xml[^?]*\?>', '', text, count=1)

    soup = BeautifulSoup(text, "lxml")

    # Resolve image paths
    for img in soup.find_all("img"):
        src = img.get("src", "")
        if src and not src.startswith(("http://", "https://", "data:", "file://")):
            abs_src = os.path.normpath(os.path.join(base_dir, unquote(src)))
            if os.path.isfile(abs_src):
                img["src"] = "file://" + abs_src
            else:
                logger.warning(f"Image not found: {abs_src}")

    # Resolve SVG image hrefs
    for img in soup.find_all("image"):
        for attr in ["href", "xlink:href"]:
            src = img.get(attr, "")
            if src and not src.startswith(("http://", "https://", "data:", "file://")):
                abs_src = os.path.normpath(os.path.join(base_dir, unquote(src)))
                if os.path.isfile(abs_src):
                    img[attr] = "file://" + abs_src

    # Resolve CSS link paths
    for link in soup.find_all("link", rel="stylesheet"):
        href = link.get("href", "")
        if href and not href.startswith(("http://", "https://", "data:", "file://")):
            abs_href = os.path.normpath(os.path.join(base_dir, unquote(href)))
            if os.path.isfile(abs_href):
                link["href"] = "file://" + abs_href
            else:
                logger.warning(f"Stylesheet not found: {abs_href}")

    # Resolve CSS url() references inside <style> blocks
    for style in soup.find_all("style"):
        if style.string:
            style.string = _resolve_css_urls(style.string, base_dir)

    return str(soup)


def _resolve_css_urls(css_text: str, base_dir: str) -> str:
    """Resolve url() references in inline CSS."""
    def replace_url(match):
        url = match.group(1).strip("'\"")
        if url.startswith(("http://", "https://", "data:", "file://")):
            return match.group(0)
        abs_path = os.path.normpath(os.path.join(base_dir, unquote(url)))
        if os.path.isfile(abs_path):
            return f"url('file://{abs_path}')"
        return match.group(0)

    return re.sub(r'url\(([^)]+)\)', replace_url, css_text)


def resolve_css_file_urls(epub: ParsedEpub) -> None:
    """
    Walk all CSS files in the extraction dir and resolve relative url() paths
    to absolute file:// paths. Modifies files in place.
    """
    for item in epub.manifest.values():
        if item.media_type == "text/css":
            css_path = os.path.join(epub.extract_dir, item.abs_path)
            if not os.path.isfile(css_path):
                continue
            css_dir = os.path.dirname(css_path)
            with open(css_path, "r", encoding="utf-8", errors="replace") as f:
                css_text = f.read()
            resolved = _resolve_css_urls(css_text, css_dir)
            if resolved != css_text:
                with open(css_path, "w", encoding="utf-8") as f:
                    f.write(resolved)
                logger.debug(f"Resolved URLs in CSS: {item.abs_path}")


def build_combined_html(
    epub: ParsedEpub,
    spine_docs: list,
    work_dir: str,
    page_size: str = "a4",
    margin: str = "20mm",
) -> str:
    """
    Build a single combined HTML file from all spine documents.

    Strategy:
    - Extract <body> content from each spine document
    - Collect all <link> stylesheets and <style> blocks
    - Combine into one HTML file with proper ordering
    - Insert page breaks between chapters
    - Inject @page CSS rule for WeasyPrint page geometry
    - Inject bookmark-level rules for PDF outline generation

    Returns path to the combined HTML file.
    """
    all_styles = []
    all_bodies = []
    seen_css_paths = set()

    for doc_path in spine_docs:
        with open(doc_path, "rb") as f:
            raw = f.read()

        doc_dir = os.path.dirname(doc_path)
        html_str = fix_xhtml_to_html(raw, doc_dir)
        soup = BeautifulSoup(html_str, "lxml")

        head = soup.find("head")
        if head:
            for link in head.find_all("link", rel="stylesheet"):
                href = link.get("href", "")
                if href and href not in seen_css_paths:
                    seen_css_paths.add(href)
                    all_styles.append(("link", href))
            for style in head.find_all("style"):
                if style.string:
                    all_styles.append(("inline", style.string))

        body = soup.find("body")
        if body:
            body_classes = body.get("class", [])
            if isinstance(body_classes, str):
                body_classes = body_classes.split()
            body_id = body.get("id", "")

            # Add chapter-break class for all chapters after the first
            classes = list(body_classes)
            if len(all_bodies) > 0:
                classes.append("epub2pdf-chapter-break")

            inner = "".join(str(c) for c in body.children)

            # Build the wrapper div
            attrs = ""
            if classes:
                attrs += f' class="{" ".join(classes)}"'
            if body_id:
                attrs += f' id="{body_id}"'

            all_bodies.append(f"<div{attrs}>{inner}</div>")
        else:
            logger.warning(f"No <body> found in: {doc_path}")

    # Build stylesheet references
    style_block = ""
    for stype, content in all_styles:
        if stype == "link":
            style_block += f'<link rel="stylesheet" href="{content}" />\n'
        else:
            style_block += f"<style>{content}</style>\n"

    # Resolve page dimensions for @page rule
    pw, ph = PAGE_DIMENSIONS.get(page_size.lower(), PAGE_DIMENSIONS["a4"])

    # IMPORTANT: Our overrides go AFTER the EPUB stylesheets so they win
    # the cascade. We use !important on critical layout rules to prevent
    # EPUB CSS from collapsing pagination.
    combined = f"""<!DOCTYPE html>
<html lang="{html.escape(epub.metadata.language)}">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{html.escape(epub.metadata.title)}</title>
{style_block}
<style>
/* epub2pdf overrides — MUST come after EPUB stylesheets */

/* Page geometry */
@page {{
    size: {pw} {ph} !important;
    margin: {margin} !important;

    @bottom-center {{
        content: counter(page) " / " counter(pages);
        font-size: 9pt;
        color: #666;
    }}
}}

/* Chapter page breaks — use both CSS3 and legacy properties */
.epub2pdf-chapter-break {{
    break-before: page !important;
    page-break-before: always !important;
}}

/* Prevent EPUB styles from collapsing layout */
html, body {{
    width: auto !important;
    height: auto !important;
    overflow: visible !important;
    position: static !important;
    columns: auto !important;
}}

/* Base EPUB-like styles (low specificity, EPUB CSS can override these) */
body {{
    font-family: serif;
    line-height: 1.5;
    margin: 0;
    padding: 0;
}}
img {{
    max-width: 100% !important;
    height: auto;
}}
svg {{
    max-width: 100%;
}}

/* PDF bookmark generation via WeasyPrint */
h1 {{ bookmark-level: 1; }}
h2 {{ bookmark-level: 2; }}
h3 {{ bookmark-level: 3; }}
</style>
</head>
<body>
{"".join(all_bodies)}
</body>
</html>"""

    output_path = os.path.join(work_dir, "combined.html")
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(combined)

    logger.info(f"Combined HTML: {len(all_bodies)} sections, {len(all_styles)} stylesheets")
    return output_path


# ---------------------------------------------------------------------------
# Stage 2b: TOC HTML
# ---------------------------------------------------------------------------


def build_toc_html(epub: ParsedEpub, work_dir: str) -> Optional[str]:
    """Build a standalone HTML TOC page for the PDF."""
    if not epub.toc:
        return None

    def render_entries(entries: list, depth: int = 0) -> str:
        if not entries:
            return ""
        items = ""
        for e in entries:
            items += f"<li>{html.escape(e.title)}"
            if e.children:
                items += render_entries(e.children, depth + 1)
            items += "</li>\n"
        tag = "ol" if depth == 0 else "ul"
        return f"<{tag}>{items}</{tag}>"

    toc_html = f"""<!DOCTYPE html>
<html lang="{html.escape(epub.metadata.language)}">
<head>
<meta charset="UTF-8" />
<title>Table of Contents</title>
<style>
body {{
    font-family: serif;
    max-width: 600px;
    margin: 40px auto;
    line-height: 1.8;
}}
h1 {{
    text-align: center;
    margin-bottom: 30px;
}}
ol, ul {{
    padding-left: 24px;
}}
li {{
    margin-bottom: 4px;
}}
</style>
</head>
<body>
<h1>Table of Contents</h1>
{render_entries(epub.toc)}
</body>
</html>"""

    path = os.path.join(work_dir, "toc.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(toc_html)
    return path


def prepend_toc_to_html(toc_html_path: str, main_html_path: str) -> None:
    """Prepend the TOC content into the main combined HTML file."""
    with open(toc_html_path, "r", encoding="utf-8") as f:
        toc_soup = BeautifulSoup(f, "lxml")
    toc_body = toc_soup.find("body")
    if not toc_body:
        return

    toc_inner = "".join(str(c) for c in toc_body.children)
    toc_block = (
        '<div style="break-after: page; page-break-after: always;">'
        f"{toc_inner}</div>\n"
    )

    with open(main_html_path, "r", encoding="utf-8") as f:
        content = f.read()

    content = content.replace("<body>", f"<body>\n{toc_block}", 1)

    with open(main_html_path, "w", encoding="utf-8") as f:
        f.write(content)

    logger.debug("Prepended TOC into combined HTML")


# ---------------------------------------------------------------------------
# Stage 3: Render to PDF via WeasyPrint
# ---------------------------------------------------------------------------


def render_pdf(
    html_path: str,
    output_pdf: str,
    metadata: EpubMetadata,
    page_size: str = "a4",
    margin: str = "20mm",
    toc_html_path: Optional[str] = None,
    include_toc: bool = True,
    verbose: bool = False,
) -> str:
    """
    Render HTML to PDF using WeasyPrint.

    WeasyPrint is a CSS-to-PDF renderer built on Cairo and Pango.
    It supports:
    - CSS @page rules (size, margins, page counters)
    - PDF bookmarks via bookmark-level CSS property
    - Embedded fonts via @font-face
    - Full CSS 2.1 + selected CSS3 features

    No external binaries or xvfb required.
    """
    import weasyprint

    # If we have a TOC and it should be included, prepend it into the HTML
    if toc_html_path and include_toc and os.path.isfile(toc_html_path):
        prepend_toc_to_html(toc_html_path, html_path)

    logger.info("Rendering PDF with WeasyPrint...")

    # Suppress WeasyPrint's verbose CSS warnings unless in verbose mode
    if not verbose:
        logging.getLogger("weasyprint").setLevel(logging.ERROR)
        logging.getLogger("fontTools").setLevel(logging.ERROR)

    try:
        # WeasyPrint resolves file:// URLs and relative paths from base_url
        base_url = "file://" + os.path.dirname(os.path.abspath(html_path)) + "/"

        html_doc = weasyprint.HTML(filename=html_path, base_url=base_url)
        html_doc.write_pdf(output_pdf)

    except Exception as e:
        raise RuntimeError(f"WeasyPrint rendering failed: {e}")

    if not os.path.isfile(output_pdf):
        raise RuntimeError(f"PDF was not created at: {output_pdf}")

    file_size = os.path.getsize(output_pdf)
    logger.info(f"PDF created: {output_pdf} ({file_size:,} bytes)")
    return output_pdf


# ---------------------------------------------------------------------------
# Stage 4: Post-processing & Validation
# ---------------------------------------------------------------------------


def set_pdf_metadata(pdf_path: str, metadata: EpubMetadata) -> None:
    """Set PDF metadata using pypdf."""
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(pdf_path)
    writer = PdfWriter()

    for page in reader.pages:
        writer.add_page(page)

    writer.add_metadata({
        "/Title": metadata.title,
        "/Author": metadata.creator,
        "/Subject": metadata.description,
        "/Creator": "epub2pdf",
        "/Producer": "epub2pdf + WeasyPrint",
    })

    tmp_path = pdf_path + ".tmp"
    with open(tmp_path, "wb") as f:
        writer.write(f)
    shutil.move(tmp_path, pdf_path)
    logger.info("PDF metadata updated")


def validate_output(pdf_path: str, epub: ParsedEpub, spine_docs: list) -> dict:
    """
    Validate the output PDF for correctness.
    Returns a dict with validation results.
    """
    from pypdf import PdfReader

    results = {
        "pdf_exists": False,
        "pdf_size_bytes": 0,
        "pdf_pages": 0,
        "spine_docs_count": len(spine_docs),
        "warnings": [],
        "errors": [],
    }

    if not os.path.isfile(pdf_path):
        results["errors"].append("PDF file does not exist")
        return results

    results["pdf_exists"] = True
    results["pdf_size_bytes"] = os.path.getsize(pdf_path)

    if results["pdf_size_bytes"] == 0:
        results["errors"].append("PDF file is empty")
        return results

    try:
        reader = PdfReader(pdf_path)
        results["pdf_pages"] = len(reader.pages)

        if results["pdf_pages"] == 0:
            results["errors"].append("PDF has zero pages")

        meta = reader.metadata
        if meta:
            if meta.title:
                logger.info(f"PDF title: {meta.title}")
            if meta.author:
                logger.info(f"PDF author: {meta.author}")

        total_text_len = 0
        for page in reader.pages:
            text = page.extract_text() or ""
            total_text_len += len(text)

        if total_text_len < 100:
            results["warnings"].append(
                f"Very little text extracted from PDF ({total_text_len} chars). "
                "This may indicate a rendering issue, or the EPUB may be image-heavy."
            )

    except Exception as e:
        results["errors"].append(f"Failed to read PDF: {e}")

    return results


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------


def convert_epub_to_pdf(
    epub_path: str,
    output_pdf: Optional[str] = None,
    page_size: str = "a4",
    margin: str = "20mm",
    include_toc: bool = True,
    verbose: bool = False,
) -> str:
    """
    Main conversion pipeline.

    Args:
        epub_path: Path to input .epub file
        output_pdf: Path to output .pdf file (auto-generated if None)
        page_size: Page size key (a4, letter, a5, b5)
        margin: Page margin (e.g. "20mm", "1in")
        include_toc: Whether to include TOC page
        verbose: Verbose logging

    Returns:
        Path to the generated PDF file.
    """
    log_level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(levelname)s: %(message)s",
    )

    if not output_pdf:
        base = os.path.splitext(os.path.basename(epub_path))[0]
        output_pdf = os.path.join(os.getcwd(), f"{base}.pdf")

    logger.info(f"Converting: {epub_path} -> {output_pdf}")

    # Stage 1: Validate & Extract
    logger.info("Stage 1: Parsing EPUB...")
    validate_epub(epub_path)

    with tempfile.TemporaryDirectory(prefix="epub2pdf_") as tmp_dir:
        extract_dir = os.path.join(tmp_dir, "epub")
        work_dir = os.path.join(tmp_dir, "work")
        os.makedirs(work_dir, exist_ok=True)

        extract_epub(epub_path, extract_dir)
        opf_path = find_opf_path(extract_dir)
        epub = parse_opf(extract_dir, opf_path)
        epub.toc = parse_toc(epub)

        # Stage 2: Resolve & Assemble
        logger.info("Stage 2: Resolving assets and assembling...")
        resolve_css_file_urls(epub)
        spine_docs = resolve_spine_documents(epub)
        combined_html = build_combined_html(
            epub, spine_docs, work_dir,
            page_size=page_size, margin=margin,
        )

        toc_html = None
        if include_toc:
            toc_html = build_toc_html(epub, work_dir)

        # If verbose, save a copy of the combined HTML for debugging
        if verbose:
            debug_html = os.path.splitext(output_pdf)[0] + ".debug.html"
            shutil.copy2(combined_html, debug_html)
            logger.info(f"Debug HTML saved: {debug_html}")

        # Stage 3: Render
        logger.info("Stage 3: Rendering PDF...")
        render_pdf(
            html_path=combined_html,
            output_pdf=output_pdf,
            metadata=epub.metadata,
            page_size=page_size,
            margin=margin,
            toc_html_path=toc_html,
            include_toc=include_toc,
            verbose=verbose,
        )

        # Stage 4: Post-process & Validate
        logger.info("Stage 4: Post-processing...")
        set_pdf_metadata(output_pdf, epub.metadata)

        results = validate_output(output_pdf, epub, spine_docs)
        if results["errors"]:
            for err in results["errors"]:
                logger.error(f"Validation error: {err}")
            raise RuntimeError(
                f"Validation failed: {'; '.join(results['errors'])}"
            )
        for warn in results.get("warnings", []):
            logger.warning(f"Validation warning: {warn}")

        logger.info(
            f"Done! PDF has {results['pdf_pages']} pages "
            f"({results['pdf_size_bytes']:,} bytes)"
        )

    return output_pdf


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(
        prog="epub2pdf",
        description="Convert EPUB files to PDF with high fidelity.",
        epilog="Example: epub2pdf book.epub -o book.pdf --page-size a4",
    )
    parser.add_argument(
        "input",
        help="Path to input .epub file",
    )
    parser.add_argument(
        "-o", "--output",
        help="Path to output .pdf file (default: <input>.pdf)",
        default=None,
    )
    parser.add_argument(
        "--page-size",
        choices=list(PAGE_DIMENSIONS.keys()),
        default="a4",
        help="Page size (default: a4)",
    )
    parser.add_argument(
        "--margin",
        default="20mm",
        help="Page margin, e.g. '20mm' or '1in' (default: 20mm)",
    )
    parser.add_argument(
        "--no-toc",
        action="store_true",
        help="Don't include table of contents page",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Verbose output",
    )

    args = parser.parse_args()

    try:
        output = convert_epub_to_pdf(
            epub_path=args.input,
            output_pdf=args.output,
            page_size=args.page_size,
            margin=args.margin,
            include_toc=not args.no_toc,
            verbose=args.verbose,
        )
        print(f"\nSuccess: {output}")
    except Exception as e:
        logger.error(str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
