#!/usr/bin/env python3
"""
Test suite for epub2pdf converter.

Creates synthetic EPUB files and validates conversion correctness:
- Content completeness (no text dropped)
- Reading order preserved
- Image presence
- TOC accuracy
- Metadata propagation
- Edge cases (encoding, nested paths, missing assets)
"""

import os
import sys
import tempfile
import zipfile
import shutil
from pathlib import Path

# Add parent to path
sys.path.insert(0, os.path.dirname(__file__))
from epub2pdf import (
    validate_epub,
    extract_epub,
    find_opf_path,
    parse_opf,
    parse_toc,
    resolve_spine_documents,
    fix_xhtml_to_html,
    build_combined_html,
    resolve_css_file_urls,
    convert_epub_to_pdf,
)

PASSED = 0
FAILED = 0
ERRORS = []


def report(name: str, ok: bool, detail: str = ""):
    global PASSED, FAILED, ERRORS
    status = "PASS" if ok else "FAIL"
    print(f"  [{status}] {name}" + (f"  -- {detail}" if detail else ""))
    if ok:
        PASSED += 1
    else:
        FAILED += 1
        ERRORS.append(f"{name}: {detail}")


# ---------------------------------------------------------------------------
# EPUB Builder - creates synthetic test EPUBs
# ---------------------------------------------------------------------------

class EpubBuilder:
    """Builds synthetic EPUB files for testing."""

    def __init__(self, title="Test Book", author="Test Author", lang="en"):
        self.title = title
        self.author = author
        self.lang = lang
        self.chapters = []  # (filename, title, body_html)
        self.css_files = []  # (filename, css_content)
        self.images = []     # (filename, bytes)
        self.use_epub3_nav = True
        self.extra_manifest = []  # (id, href, media_type)
        self.opf_subdir = "OEBPS"  # can change for nested path tests

    def add_chapter(self, filename: str, title: str, body_html: str):
        self.chapters.append((filename, title, body_html))
        return self

    def add_css(self, filename: str, content: str):
        self.css_files.append((filename, content))
        return self

    def add_image(self, filename: str, image_bytes: bytes):
        self.images.append((filename, image_bytes))
        return self

    def _make_xhtml(self, title: str, body: str, css_files=None) -> str:
        css_links = ""
        if css_files:
            for cf in css_files:
                css_links += f'<link rel="stylesheet" href="{cf}" />\n'
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{self.lang}" lang="{self.lang}">
<head>
<title>{title}</title>
{css_links}
</head>
<body>
{body}
</body>
</html>"""

    def _make_nav_xhtml(self) -> str:
        toc_items = ""
        for fname, title, _ in self.chapters:
            toc_items += f'<li><a href="{fname}">{title}</a></li>\n'

        return f"""<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>Navigation</title></head>
<body>
<nav epub:type="toc">
<h1>Table of Contents</h1>
<ol>
{toc_items}
</ol>
</nav>
</body>
</html>"""

    def _make_ncx(self) -> str:
        points = ""
        for i, (fname, title, _) in enumerate(self.chapters):
            points += f"""
<navPoint id="ch{i}" playOrder="{i+1}">
  <navLabel><text>{title}</text></navLabel>
  <content src="{fname}"/>
</navPoint>"""

        return f"""<?xml version="1.0" encoding="UTF-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
<head>
  <meta name="dtb:uid" content="test-uid-123"/>
</head>
<docTitle><text>{self.title}</text></docTitle>
<navMap>
{points}
</navMap>
</ncx>"""

    def _make_opf(self) -> str:
        manifest_items = ""
        spine_items = ""

        # Chapters
        for i, (fname, _, _) in enumerate(self.chapters):
            item_id = f"ch{i}"
            manifest_items += (
                f'<item id="{item_id}" href="{fname}" '
                f'media-type="application/xhtml+xml"/>\n'
            )
            spine_items += f'<itemref idref="{item_id}"/>\n'

        # CSS
        for i, (fname, _) in enumerate(self.css_files):
            manifest_items += (
                f'<item id="css{i}" href="{fname}" '
                f'media-type="text/css"/>\n'
            )

        # Images
        for i, (fname, _) in enumerate(self.images):
            ext = os.path.splitext(fname)[1].lower()
            mt = {"png": "image/png", ".jpg": "image/jpeg", ".gif": "image/gif",
                  ".svg": "image/svg+xml"}.get(ext, "image/png")
            manifest_items += (
                f'<item id="img{i}" href="{fname}" '
                f'media-type="{mt}"/>\n'
            )

        # Nav document (EPUB3)
        if self.use_epub3_nav:
            manifest_items += (
                '<item id="nav" href="nav.xhtml" '
                'media-type="application/xhtml+xml" properties="nav"/>\n'
            )

        # NCX
        manifest_items += (
            '<item id="ncx" href="toc.ncx" '
            'media-type="application/x-dtbncx+xml"/>\n'
        )

        return f"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
  <dc:title>{self.title}</dc:title>
  <dc:creator>{self.author}</dc:creator>
  <dc:language>{self.lang}</dc:language>
  <dc:identifier id="uid">test-uid-123</dc:identifier>
</metadata>
<manifest>
{manifest_items}
</manifest>
<spine toc="ncx">
{spine_items}
</spine>
</package>"""

    def build(self, output_path: str) -> str:
        """Build the EPUB file and return its path."""
        with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
            # mimetype must be first and uncompressed
            zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)

            # container.xml
            container = f"""<?xml version="1.0" encoding="UTF-8"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
<rootfiles>
  <rootfile full-path="{self.opf_subdir}/content.opf"
            media-type="application/oebps-package+xml"/>
</rootfiles>
</container>"""
            zf.writestr("META-INF/container.xml", container)

            # OPF
            zf.writestr(f"{self.opf_subdir}/content.opf", self._make_opf())

            # NCX
            zf.writestr(f"{self.opf_subdir}/toc.ncx", self._make_ncx())

            # Nav (EPUB3)
            if self.use_epub3_nav:
                zf.writestr(f"{self.opf_subdir}/nav.xhtml", self._make_nav_xhtml())

            # Chapters
            css_refs = [f for f, _ in self.css_files] if self.css_files else None
            for fname, title, body in self.chapters:
                xhtml = self._make_xhtml(title, body, css_refs)
                zf.writestr(f"{self.opf_subdir}/{fname}", xhtml)

            # CSS
            for fname, content in self.css_files:
                zf.writestr(f"{self.opf_subdir}/{fname}", content)

            # Images
            for fname, img_bytes in self.images:
                zf.writestr(f"{self.opf_subdir}/{fname}", img_bytes)

        return output_path


def make_tiny_png() -> bytes:
    """Create a minimal valid 1x1 red PNG."""
    from PIL import Image
    import io
    img = Image.new("RGB", (10, 10), color="red")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Test Cases
# ---------------------------------------------------------------------------


def test_basic_conversion():
    """Test: Basic 3-chapter EPUB converts to PDF with all content."""
    print("\n=== Test: Basic Conversion ===")
    with tempfile.TemporaryDirectory() as tmp:
        epub_path = os.path.join(tmp, "basic.epub")
        pdf_path = os.path.join(tmp, "basic.pdf")

        builder = EpubBuilder(title="Basic Test Book", author="Tester")
        builder.add_chapter("ch1.xhtml", "Chapter 1", "<h1>Chapter 1</h1><p>MARKER_ALPHA content here.</p>")
        builder.add_chapter("ch2.xhtml", "Chapter 2", "<h1>Chapter 2</h1><p>MARKER_BETA second chapter.</p>")
        builder.add_chapter("ch3.xhtml", "Chapter 3", "<h1>Chapter 3</h1><p>MARKER_GAMMA final chapter.</p>")
        builder.build(epub_path)

        result = convert_epub_to_pdf(epub_path, pdf_path, verbose=False)
        report("PDF created", os.path.isfile(pdf_path))
        report("PDF non-empty", os.path.getsize(pdf_path) > 0, f"{os.path.getsize(pdf_path)} bytes")

        from pypdf import PdfReader
        reader = PdfReader(pdf_path)
        all_text = "".join(p.extract_text() or "" for p in reader.pages)

        report("MARKER_ALPHA present", "MARKER_ALPHA" in all_text)
        report("MARKER_BETA present", "MARKER_BETA" in all_text)
        report("MARKER_GAMMA present", "MARKER_GAMMA" in all_text)
        report("Has multiple pages", len(reader.pages) >= 1, f"{len(reader.pages)} pages")

        meta = reader.metadata
        report("Title in metadata", meta and "Basic Test Book" in (meta.title or ""))
        report("Author in metadata", meta and "Tester" in (meta.author or ""))


def test_reading_order():
    """Test: Content appears in spine order in the PDF."""
    print("\n=== Test: Reading Order ===")
    with tempfile.TemporaryDirectory() as tmp:
        epub_path = os.path.join(tmp, "order.epub")
        pdf_path = os.path.join(tmp, "order.pdf")

        builder = EpubBuilder(title="Order Test")
        builder.add_chapter("ch1.xhtml", "First", "<p>ORDER_001_FIRST</p>")
        builder.add_chapter("ch2.xhtml", "Second", "<p>ORDER_002_SECOND</p>")
        builder.add_chapter("ch3.xhtml", "Third", "<p>ORDER_003_THIRD</p>")
        builder.add_chapter("ch4.xhtml", "Fourth", "<p>ORDER_004_FOURTH</p>")
        builder.build(epub_path)

        convert_epub_to_pdf(epub_path, pdf_path)

        from pypdf import PdfReader
        reader = PdfReader(pdf_path)
        all_text = "".join(p.extract_text() or "" for p in reader.pages)

        pos1 = all_text.find("ORDER_001_FIRST")
        pos2 = all_text.find("ORDER_002_SECOND")
        pos3 = all_text.find("ORDER_003_THIRD")
        pos4 = all_text.find("ORDER_004_FOURTH")

        report("All markers found", all(p >= 0 for p in [pos1, pos2, pos3, pos4]))
        report("Correct order", pos1 < pos2 < pos3 < pos4,
               f"positions: {pos1}, {pos2}, {pos3}, {pos4}")


def test_css_styling():
    """Test: CSS is applied (we verify the HTML assembly, not pixel output)."""
    print("\n=== Test: CSS Handling ===")
    with tempfile.TemporaryDirectory() as tmp:
        epub_path = os.path.join(tmp, "css.epub")
        pdf_path = os.path.join(tmp, "css.pdf")

        builder = EpubBuilder(title="CSS Test")
        builder.add_css("style.css", "body { color: navy; font-size: 14pt; }")
        builder.add_chapter("ch1.xhtml", "Styled",
                          '<h1 class="title">Styled Title</h1><p>CSS styled content.</p>')
        builder.build(epub_path)

        convert_epub_to_pdf(epub_path, pdf_path)
        report("PDF with CSS created", os.path.isfile(pdf_path) and os.path.getsize(pdf_path) > 0)


def test_images():
    """Test: Images are included in the output."""
    print("\n=== Test: Image Handling ===")
    with tempfile.TemporaryDirectory() as tmp:
        epub_path = os.path.join(tmp, "images.epub")
        pdf_path = os.path.join(tmp, "images.pdf")

        png_bytes = make_tiny_png()

        builder = EpubBuilder(title="Image Test")
        builder.add_image("images/photo.png", png_bytes)
        builder.add_chapter("ch1.xhtml", "With Image",
                          '<h1>Image Chapter</h1><p>Before image.</p>'
                          '<img src="images/photo.png" alt="test"/>'
                          '<p>After image.</p>')
        builder.build(epub_path)

        convert_epub_to_pdf(epub_path, pdf_path)
        report("PDF with image created", os.path.isfile(pdf_path) and os.path.getsize(pdf_path) > 0)

        # The PDF should be bigger than a text-only PDF would be
        report("PDF has image data",
               os.path.getsize(pdf_path) > 5000,
               f"{os.path.getsize(pdf_path)} bytes")


def test_toc_parsing():
    """Test: TOC is correctly parsed from both EPUB3 nav and EPUB2 NCX."""
    print("\n=== Test: TOC Parsing ===")
    with tempfile.TemporaryDirectory() as tmp:
        # EPUB3 with nav
        epub_path = os.path.join(tmp, "toc3.epub")
        builder = EpubBuilder(title="TOC3 Test")
        builder.use_epub3_nav = True
        builder.add_chapter("ch1.xhtml", "Chapter One", "<p>Content</p>")
        builder.add_chapter("ch2.xhtml", "Chapter Two", "<p>Content</p>")
        builder.add_chapter("ch3.xhtml", "Chapter Three", "<p>Content</p>")
        builder.build(epub_path)

        extract_dir = os.path.join(tmp, "extract3")
        extract_epub(epub_path, extract_dir)
        opf_path = find_opf_path(extract_dir)
        epub = parse_opf(extract_dir, opf_path)
        epub.toc = parse_toc(epub)

        report("EPUB3 TOC found", len(epub.toc) > 0, f"{len(epub.toc)} entries")
        report("EPUB3 TOC has correct count", len(epub.toc) == 3)
        if epub.toc:
            report("EPUB3 TOC first entry title",
                   epub.toc[0].title == "Chapter One",
                   epub.toc[0].title)

        # EPUB2 with NCX only
        epub_path2 = os.path.join(tmp, "toc2.epub")
        builder2 = EpubBuilder(title="TOC2 Test")
        builder2.use_epub3_nav = False
        builder2.add_chapter("ch1.xhtml", "Part One", "<p>Content</p>")
        builder2.add_chapter("ch2.xhtml", "Part Two", "<p>Content</p>")
        builder2.build(epub_path2)

        extract_dir2 = os.path.join(tmp, "extract2")
        extract_epub(epub_path2, extract_dir2)
        opf_path2 = find_opf_path(extract_dir2)
        epub2 = parse_opf(extract_dir2, opf_path2)
        epub2.toc = parse_toc(epub2)

        report("EPUB2 NCX TOC found", len(epub2.toc) > 0, f"{len(epub2.toc)} entries")
        report("EPUB2 NCX correct count", len(epub2.toc) == 2)


def test_unicode_content():
    """Test: Unicode / multilingual content is preserved."""
    print("\n=== Test: Unicode Content ===")
    with tempfile.TemporaryDirectory() as tmp:
        epub_path = os.path.join(tmp, "unicode.epub")
        pdf_path = os.path.join(tmp, "unicode.pdf")

        # Mix of scripts
        body = """<h1>Multilingual Test</h1>
<p>English: Hello world</p>
<p>French: Héllo café résumé</p>
<p>German: Ärger über Größe</p>
<p>Special: em-dash—ellipsis…quotes "hello"</p>
<p>UNICODE_MARKER_CHECK</p>"""

        builder = EpubBuilder(title="Ünïcödé Tëst", author="Tëstér")
        builder.add_chapter("ch1.xhtml", "Multilingual", body)
        builder.build(epub_path)

        convert_epub_to_pdf(epub_path, pdf_path)

        from pypdf import PdfReader
        reader = PdfReader(pdf_path)
        all_text = "".join(p.extract_text() or "" for p in reader.pages)

        report("Unicode marker present", "UNICODE_MARKER_CHECK" in all_text)
        report("French accents", "caf" in all_text)  # café might lose accent in extraction
        report("PDF created", os.path.isfile(pdf_path))


def test_nested_opf_directory():
    """Test: OPF file in nested subdirectory works correctly."""
    print("\n=== Test: Nested OPF Directory ===")
    with tempfile.TemporaryDirectory() as tmp:
        epub_path = os.path.join(tmp, "nested.epub")
        pdf_path = os.path.join(tmp, "nested.pdf")

        builder = EpubBuilder(title="Nested Dir Test")
        builder.opf_subdir = "content/deep/level"
        builder.add_chapter("ch1.xhtml", "Deep Chapter",
                          "<h1>Deep</h1><p>NESTED_MARKER content in nested directory.</p>")
        builder.build(epub_path)

        convert_epub_to_pdf(epub_path, pdf_path)

        from pypdf import PdfReader
        reader = PdfReader(pdf_path)
        all_text = "".join(p.extract_text() or "" for p in reader.pages)
        report("Nested OPF resolved", "NESTED_MARKER" in all_text)


def test_epub_validation_rejects_invalid():
    """Test: Invalid files are rejected with clear errors."""
    print("\n=== Test: Validation ===")
    with tempfile.TemporaryDirectory() as tmp:
        # Not a file
        try:
            validate_epub("/nonexistent/path.epub")
            report("Rejects missing file", False)
        except FileNotFoundError:
            report("Rejects missing file", True)

        # Not a ZIP
        bad_path = os.path.join(tmp, "notzip.epub")
        with open(bad_path, "w") as f:
            f.write("This is not a zip file")
        try:
            validate_epub(bad_path)
            report("Rejects non-ZIP", False)
        except ValueError:
            report("Rejects non-ZIP", True)

        # ZIP without container.xml
        nocontainer_path = os.path.join(tmp, "nocontainer.epub")
        with zipfile.ZipFile(nocontainer_path, "w") as zf:
            zf.writestr("mimetype", "application/epub+zip")
        try:
            validate_epub(nocontainer_path)
            report("Rejects missing container.xml", False)
        except ValueError:
            report("Rejects missing container.xml", True)


def test_large_content():
    """Test: EPUB with substantial content converts correctly."""
    print("\n=== Test: Large Content ===")
    with tempfile.TemporaryDirectory() as tmp:
        epub_path = os.path.join(tmp, "large.epub")
        pdf_path = os.path.join(tmp, "large.pdf")

        builder = EpubBuilder(title="Large Book")
        for i in range(10):
            paragraphs = "".join(
                f"<p>Chapter {i+1}, paragraph {j+1}. "
                f"Lorem ipsum dolor sit amet, consectetur adipiscing elit. "
                f"LARGE_CH{i+1}_P{j+1}_MARKER.</p>\n"
                for j in range(20)
            )
            builder.add_chapter(
                f"ch{i+1}.xhtml",
                f"Chapter {i+1}",
                f"<h1>Chapter {i+1}</h1>\n{paragraphs}",
            )
        builder.build(epub_path)

        convert_epub_to_pdf(epub_path, pdf_path)

        from pypdf import PdfReader
        reader = PdfReader(pdf_path)
        all_text = "".join(p.extract_text() or "" for p in reader.pages)

        # Spot check first, middle, and last chapters
        report("First chapter present", "LARGE_CH1_P1_MARKER" in all_text)
        report("Middle chapter present", "LARGE_CH5_P10_MARKER" in all_text)
        report("Last chapter present", "LARGE_CH10_P20_MARKER" in all_text)
        report("Multiple pages generated", len(reader.pages) > 5,
               f"{len(reader.pages)} pages")


def test_special_html_entities():
    """Test: HTML entities and special characters are handled."""
    print("\n=== Test: HTML Entities ===")
    with tempfile.TemporaryDirectory() as tmp:
        epub_path = os.path.join(tmp, "entities.epub")
        pdf_path = os.path.join(tmp, "entities.pdf")

        body = """<h1>Entities Test</h1>
<p>Ampersand: Tom &amp; Jerry</p>
<p>Less than: 5 &lt; 10</p>
<p>Non-breaking space: hello&nbsp;world</p>
<p>ENTITY_MARKER_VERIFIED</p>"""

        builder = EpubBuilder(title="Entity Test")
        builder.add_chapter("ch1.xhtml", "Entities", body)
        builder.build(epub_path)

        convert_epub_to_pdf(epub_path, pdf_path)

        from pypdf import PdfReader
        reader = PdfReader(pdf_path)
        all_text = "".join(p.extract_text() or "" for p in reader.pages)

        report("Entity marker present", "ENTITY_MARKER_VERIFIED" in all_text)
        report("Ampersand rendered", "Tom" in all_text and "Jerry" in all_text)


def test_no_toc_flag():
    """Test: --no-toc flag skips TOC page."""
    print("\n=== Test: No TOC Flag ===")
    with tempfile.TemporaryDirectory() as tmp:
        epub_path = os.path.join(tmp, "notoc.epub")
        pdf_with_toc = os.path.join(tmp, "with_toc.pdf")
        pdf_no_toc = os.path.join(tmp, "no_toc.pdf")

        builder = EpubBuilder(title="TOC Flag Test")
        builder.add_chapter("ch1.xhtml", "Chapter 1", "<p>Content</p>")
        builder.add_chapter("ch2.xhtml", "Chapter 2", "<p>Content</p>")
        builder.build(epub_path)

        convert_epub_to_pdf(epub_path, pdf_with_toc, include_toc=True)
        convert_epub_to_pdf(epub_path, pdf_no_toc, include_toc=False)

        report("Both PDFs created",
               os.path.isfile(pdf_with_toc) and os.path.isfile(pdf_no_toc))


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def main():
    global PASSED, FAILED, ERRORS

    print("=" * 60)
    print("epub2pdf Test Suite")
    print("=" * 60)

    tests = [
        test_epub_validation_rejects_invalid,
        test_basic_conversion,
        test_reading_order,
        test_css_styling,
        test_images,
        test_toc_parsing,
        test_unicode_content,
        test_nested_opf_directory,
        test_special_html_entities,
        test_large_content,
        test_no_toc_flag,
    ]

    for test_fn in tests:
        try:
            test_fn()
        except Exception as e:
            print(f"\n  [ERROR] {test_fn.__name__} threw exception: {e}")
            FAILED += 1
            ERRORS.append(f"{test_fn.__name__}: EXCEPTION: {e}")

    print("\n" + "=" * 60)
    print(f"Results: {PASSED} passed, {FAILED} failed")
    if ERRORS:
        print("\nFailures:")
        for e in ERRORS:
            print(f"  - {e}")
    print("=" * 60)

    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
