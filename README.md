# epub2pdf

A correctness-focused EPUB to PDF converter CLI tool.

## Features

- **Full EPUB 2 & 3 support** — parses OPF manifests, NCX and EPUB3 nav documents
- **Spine-order fidelity** — content appears in exact reading order
- **CSS rendering via WeasyPrint** — full CSS 2.1 + CSS3 paged media support
- **PDF bookmarks** — auto-generated from h1/h2/h3 headings via `bookmark-level`
- **Page numbers** — rendered via CSS `@page` counters (e.g. "3 / 12")
- **Image handling** — raster images and SVG with correct path resolution
- **Unicode support** — UTF-8 content with accented characters, special entities
- **Metadata propagation** — title, author, language carried into PDF metadata
- **Table of contents** — extracted from nav/NCX and rendered as a TOC page
- **Nested directory support** — OPF files in any subdirectory depth
- **Validation pipeline** — post-conversion checks for completeness
- **No system binaries required** — pure Python + Cairo (no wkhtmltopdf, no xvfb)

## Setup

### 1. Install system libraries for WeasyPrint

WeasyPrint depends on Pango and Cairo for text layout and rendering. These are typically already present on Linux; on macOS you install them via Homebrew.

**macOS (Homebrew):**

```bash
brew install pango libffi
```

**Ubuntu / Debian:**

```bash
sudo apt install libpango-1.0-0 libpangocairo-1.0-0 libgdk-pixbuf2.0-0 libffi-dev
```

**Fedora / RHEL:**

```bash
sudo dnf install pango gdk-pixbuf2 libffi-devel
```

**Arch Linux:**

```bash
sudo pacman -S pango gdk-pixbuf2
```

### 2. Set up Python and create a virtual environment

If you're using pyenv (recommended):

```bash
pyenv install 3.12.8
pyenv shell 3.12.8
```

Then create the venv and install:

```bash
cd epub2pdf

python3 -m venv .venv
source .venv/bin/activate   # Linux/macOS
# .venv\Scripts\activate    # Windows (PowerShell)

# Install the package with all dependencies
pip install .

# Or install in editable/dev mode
pip install -e ".[dev]"
```

This installs the `epub2pdf` command into your venv's PATH.

### 3. Verify the installation

```bash
epub2pdf --help
```

You should see:

```
usage: epub2pdf [-h] [-o OUTPUT] [--page-size {a4,letter,a5,b5}]
                [--margin MARGIN] [--no-toc] [-v]
                input

Convert EPUB files to PDF with high fidelity.
...
```

## Usage

```bash
# Basic conversion (output: book.pdf in current directory)
epub2pdf book.epub

# Specify output path and page size
epub2pdf book.epub -o ~/Documents/book.pdf --page-size letter

# Custom margins, no TOC page
epub2pdf book.epub --margin 25mm --no-toc

# Verbose logging (shows all pipeline stages + WeasyPrint CSS warnings)
epub2pdf book.epub -v
```

You can also run it directly without installing:

```bash
python epub2pdf.py book.epub -o output.pdf
```

## Options

| Flag | Default | Description |
|------|---------|-------------|
| `-o, --output` | `<input>.pdf` | Output PDF path |
| `--page-size` | `a4` | Page size: a4, letter, a5, b5 |
| `--margin` | `20mm` | Page margins (e.g. 20mm, 1in) |
| `--no-toc` | off | Skip table of contents page |
| `-v, --verbose` | off | Verbose logging |

## Architecture

```
epub2pdf pipeline:

1. Parse & Extract
   ├── Validate ZIP/EPUB structure
   ├── Locate OPF via container.xml (never hardcoded)
   ├── Parse manifest, spine, metadata
   └── Parse TOC (EPUB3 nav → NCX fallback)

2. Resolve & Assemble
   ├── Resolve spine documents to filesystem paths
   ├── Fix XHTML → HTML (entities, encoding, doctypes)
   ├── Resolve all relative paths (images, CSS, fonts)
   ├── Resolve CSS url() references in stylesheets
   ├── Inject @page rules (size, margins, page counters)
   ├── Inject bookmark-level CSS for PDF outline
   └── Combine into single ordered HTML

3. Render (WeasyPrint)
   ├── CSS @page for page geometry and numbering
   ├── bookmark-level for PDF outline/bookmarks
   ├── Embedded fonts via @font-face
   └── Cairo/Pango for text and image rendering

4. Post-process & Validate
   ├── Set PDF metadata via pypdf
   ├── Validate PDF exists, non-empty, has pages
   └── Check text extraction for completeness
```

## Testing

```bash
# With dev dependencies installed
pip install -e ".[dev]"

# Run the test suite
python test_epub2pdf.py
```

The test suite creates synthetic EPUBs from scratch (no test fixtures needed) and validates:

- Content completeness (marker strings present in PDF)
- Reading order (markers appear in spine order)
- CSS application
- Image inclusion
- TOC parsing (both EPUB2 NCX and EPUB3 nav)
- Unicode / entity handling
- Nested OPF directories
- Large content (10 chapters, 200 paragraphs)
- Input validation (rejects non-EPUB files)

## Known Limitations

- **DRM-encrypted EPUBs** — not supported (will fail at extraction)
- **MathML** — WeasyPrint does not render MathML natively; consider preprocessing with MathJax
- **Fixed-layout EPUBs** — converted but viewport dimensions not enforced
- **Font obfuscation** — Adobe/IDPF obfuscated fonts not de-obfuscated
- **CSS flexbox/grid** — WeasyPrint has partial support; most EPUB content uses simpler CSS
