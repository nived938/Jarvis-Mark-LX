"""
file_processor.py — JARVIS Universal File Processor

Supported types & conversions:
  image   → describe, ocr, resize, convert (png/jpg/webp/bmp/tiff/gif/ico/pdf), compress, crop
  pdf     → summarize, extract_text, to_word (docx), to_txt, to_md, to_html, to_png/jpg
  docx    → summarize, extract_text, reformat, translate_hint, to_pdf, to_txt, to_md, to_html
  txt/md  → summarize, reformat, translate_hint, word_count, to_pdf, to_word (docx), to_html, to_md, to_txt
  html    → summarize, extract_text, to_txt, to_md, to_docx, to_pdf
  csv/xlsx/json/yaml/xml/toml → analyze, filter, sort, stats, convert across csv/xlsx/json/yaml/xml
  code    → explain, review, fix, run, document
  audio   → transcribe, trim, convert (mp3/wav/ogg/flac/aac/m4a/opus/wma/srt), info
  video   → trim, extract_audio, extract_frame, info, compress, transcribe, convert (mp4/webm/mkv/avi/mov/gif/mp3/srt)
  archive → list, extract, convert (zip/tar/tar.gz/tar.bz2/tar.xz)
  pptx    → summarize, extract_text, analyze, to_pdf, to_txt, to_md, to_html, to_docx
"""

import os
import re
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from datetime import datetime

# Model choice, timeout and fallback ladder all live in core/gemini.py.
from core import gemini

def _get_api_key() -> str:
    config_path = Path(__file__).resolve().parent.parent / "config" / "api_keys.json"
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]


def _gemini_client(tier: str = gemini.SMART):
    """Summarising documents and reading images — the reasoning tier, with a
    long deadline because the input can be a whole file."""
    class _W:
        def generate_content(self, contents):
            resp = gemini.call(contents, tier=tier, timeout_ms=90000)
            if resp is None:
                raise RuntimeError("every Gemini model on the ladder failed")
            return resp

    return _W()


def _detect_type(path: Path) -> str:
    ext = path.suffix.lower().lstrip(".")
    image_exts = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "tiff", "svg", "ico"}
    video_exts = {"mp4", "avi", "mov", "mkv", "wmv", "flv", "webm", "m4v", "3gp"}
    audio_exts = {"mp3", "wav", "ogg", "m4a", "aac", "flac", "wma", "opus"}
    code_exts  = {"py", "js", "ts", "jsx", "tsx", "html", "css", "java", "c",
                  "cpp", "cs", "go", "rs", "rb", "php", "swift", "kt", "sh",
                  "bash", "ps1", "lua", "r", "m", "sql", "yaml", "toml"}
    archive_exts = {"zip", "rar", "tar", "gz", "7z", "bz2", "xz"}

    if ext in image_exts:  return "image"
    if ext in video_exts:  return "video"
    if ext in audio_exts:  return "audio"
    if ext in ("html", "htm"): return "html"
    if ext in ("yaml", "yml"): return "yaml"
    if ext == "toml":      return "toml"
    if ext in code_exts:   return "code"
    if ext in archive_exts: return "archive"
    if ext == "pdf":       return "pdf"
    if ext in ("docx", "doc"): return "docx"
    if ext in ("txt", "md", "rst", "log"): return "text"
    if ext in ("csv", "tsv"): return "csv"
    if ext in ("xlsx", "xls", "ods"): return "excel"
    if ext == "json":      return "json"
    if ext == "xml":       return "xml"
    if ext in ("pptx", "ppt"): return "pptx"
    return "unknown"


def _file_size_str(path: Path) -> str:
    size = path.stat().st_size
    if size < 1024:        return f"{size} B"
    if size < 1024**2:     return f"{size/1024:.1f} KB"
    if size < 1024**3:     return f"{size/1024**2:.1f} MB"
    return f"{size/1024**3:.1f} GB"

def _output_path(src: Path, suffix: str, new_ext: str = None) -> Path:
    ext  = new_ext or src.suffix
    name = f"{src.stem}_{suffix}{ext}"
    return src.parent / name


# ── Shared conversion helpers ────────────────────────────────────────────────

_FMT_ALIASES = {
    "jpeg": "jpg", "tif": "tiff", "word": "docx", "doc": "docx",
    "excel": "xlsx", "markdown": "md", "text": "txt", "yml": "yaml",
    "htm": "html", "tgz": "tar.gz", "tar_gz": "tar.gz",
    "tbz2": "tar.bz2", "tar_bz2": "tar.bz2", "txz": "tar.xz", "tar_xz": "tar.xz",
}


def _norm_fmt(fmt: str) -> str:
    f = str(fmt or "").strip().lower().lstrip(".")
    return _FMT_ALIASES.get(f, f)


def _resolve_convert_target(action: str, params: dict, default_fmt: str = "") -> tuple[bool, str]:
    """Return (is_convert_request, normalized_target_format)."""
    act = (action or "").strip().lower()
    if act == "convert":
        fmt = _norm_fmt(params.get("format") or default_fmt)
        return True, fmt
    if act.startswith("to_") and len(act) > 3:
        return True, _norm_fmt(act[3:])
    return False, ""


def _ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def _run_ffmpeg(cmd: list[str], timeout: int = 600) -> tuple[bool, str]:
    """Run ffmpeg and return (ok, error_message)."""
    if not _ffmpeg_available():
        return False, "ffmpeg not found. Install ffmpeg and ensure it is on PATH."
    try:
        res = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
        )
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()
            return False, f"ffmpeg failed (exit {res.returncode}): {err[-400:]}"
        return True, ""
    except subprocess.TimeoutExpired:
        return False, f"ffmpeg timed out after {timeout}s."
    except Exception as e:
        return False, f"ffmpeg error: {e}"


def _html_to_text(html_str: str) -> str:
    """Extract readable plain text from HTML using stdlib html.parser."""
    from html.parser import HTMLParser
    import html as _html

    class _Parser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.parts: list[str] = []
            self._skip = 0

        def handle_starttag(self, tag, attrs):
            t = tag.lower()
            if t in ("script", "style"):
                self._skip += 1
            elif t in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"):
                self.parts.append("\n")

        def handle_endtag(self, tag):
            t = tag.lower()
            if t in ("script", "style") and self._skip > 0:
                self._skip -= 1
            elif t in ("p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr"):
                self.parts.append("\n")

        def handle_data(self, data):
            if self._skip == 0:
                self.parts.append(data)

    p = _Parser()
    p.feed(html_str)
    text = _html.unescape("".join(p.parts))
    lines = [ln.strip() for ln in text.splitlines()]
    out, blank = [], False
    for ln in lines:
        if not ln:
            if not blank:
                out.append("")
            blank = True
        else:
            out.append(ln)
            blank = False
    return "\n".join(out).strip()


def _md_to_html(md_str: str, title: str = "Document") -> str:
    """Lightweight Markdown-to-HTML converter with zero external dependencies."""
    import html as _html

    def _inline(s: str) -> str:
        s = _html.escape(s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", s)
        return s

    out = [
        "<!DOCTYPE html>",
        "<html><head><meta charset='utf-8'>",
        f"<title>{_html.escape(title)}</title>",
        "<style>body{font-family:system-ui,sans-serif;max-width:820px;margin:2rem auto;line-height:1.6;padding:0 1rem}"
        "pre,code{background:#f4f4f6;padding:2px 5px;border-radius:4px}pre{padding:12px;overflow:auto}</style>",
        "</head><body>",
    ]
    in_code, in_list = False, False
    for raw in md_str.splitlines():
        line = raw.rstrip()
        if line.strip().startswith("```"):
            if in_list:
                out.append("</ul>")
                in_list = False
            if in_code:
                out.append("</code></pre>")
                in_code = False
            else:
                out.append("<pre><code>")
                in_code = True
            continue
        if in_code:
            out.append(_html.escape(raw))
            continue
        if not line.strip():
            if in_list:
                out.append("</ul>")
                in_list = False
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            if in_list:
                out.append("</ul>")
                in_list = False
            lvl = len(m.group(1))
            out.append(f"<h{lvl}>{_inline(m.group(2))}</h{lvl}>")
            continue
        if re.match(r"^\s*[-*•]\s+", line):
            if not in_list:
                out.append("<ul>")
                in_list = True
            item = re.sub(r"^\s*[-*•]\s+", "", line)
            out.append(f"<li>{_inline(item)}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        out.append(f"<p>{_inline(line)}</p>")
    if in_list:
        out.append("</ul>")
    if in_code:
        out.append("</code></pre>")
    out.append("</body></html>")
    return "\n".join(out)


def _text_to_docx(text: str, out_path: Path, title: str = "") -> None:
    from docx import Document
    doc = Document()
    if title:
        doc.add_heading(title, 0)
    for block in text.split("\n\n"):
        b = block.strip()
        if not b:
            continue
        m = re.match(r"^(#{1,3})\s+(.*)$", b)
        if m:
            doc.add_heading(m.group(2).strip(), level=len(m.group(1)))
        else:
            doc.add_paragraph(b)
    doc.save(out_path)


def _text_to_pdf_pillow(text: str, out_path: Path) -> None:
    """Render plain text into a multi-page PDF using Pillow (no external tools)."""
    import textwrap
    from PIL import Image, ImageDraw, ImageFont

    page_w, page_h = 1240, 1754  # A4 @ 150 DPI
    margin_x, margin_y = 90, 90
    font = None
    for candidate in ("arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"):
        try:
            font = ImageFont.truetype(candidate, 24)
            break
        except Exception:
            pass
    if font is None:
        font = ImageFont.load_default()

    line_h = 34
    max_chars = 86
    wrapped: list[str] = []
    for raw in (text or "").splitlines():
        if not raw.strip():
            wrapped.append("")
        else:
            wrapped.extend(textwrap.wrap(raw, width=max_chars) or [""])

    lines_per_page = max(1, (page_h - 2 * margin_y) // line_h)
    pages: list[Image.Image] = []
    for i in range(0, max(1, len(wrapped)), lines_per_page):
        img = Image.new("RGB", (page_w, page_h), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        y = margin_y
        for ln in wrapped[i:i + lines_per_page]:
            draw.text((margin_x, y), ln, fill=(20, 20, 20), font=font)
            y += line_h
        pages.append(img)

    pages[0].save(out_path, "PDF", resolution=150.0, save_all=True, append_images=pages[1:])


def _office_to_pdf(src_path: Path, out_path: Path) -> bool:
    """Try LibreOffice or Windows Office COM for rich document-to-PDF conversion."""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice:
        try:
            res = subprocess.run(
                [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(out_path.parent), str(src_path)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120
            )
            generated = out_path.parent / f"{src_path.stem}.pdf"
            if res.returncode == 0 and generated.exists():
                if generated != out_path:
                    shutil.move(str(generated), str(out_path))
                return True
        except Exception:
            pass

    if os.name == "nt" and src_path.suffix.lower() in (".docx", ".doc", ".pptx", ".ppt"):
        try:
            import win32com.client
            ext = src_path.suffix.lower()
            if ext in (".docx", ".doc"):
                app = win32com.client.Dispatch("Word.Application")
                app.Visible = False
                doc = app.Documents.Open(str(src_path.resolve()))
                try:
                    doc.SaveAs(str(out_path.resolve()), FileFormat=17)  # wdFormatPDF
                finally:
                    doc.Close(False)
                    app.Quit()
                return out_path.exists()
            else:
                app = win32com.client.Dispatch("PowerPoint.Application")
                prs = app.Presentations.Open(str(src_path.resolve()), WithWindow=False)
                try:
                    prs.SaveAs(str(out_path.resolve()), 32)  # ppSaveAsPDF
                finally:
                    prs.Close()
                    app.Quit()
                return out_path.exists()
        except Exception:
            pass
    return False


def _convert_document(src_path: Path, text_content: str, target_fmt: str,
                      title: str = "", html_source: str = "") -> str:
    """Shared converter for TXT, MD, HTML, DOCX, PPTX, PDF text into txt/md/html/docx/pdf."""
    fmt = _norm_fmt(target_fmt)
    if fmt == "txt":
        out = _output_path(src_path, "converted", ".txt")
        out.write_text(text_content, encoding="utf-8")
        return f"Converted to TXT. Saved: {out.name}"
    if fmt == "md":
        out = _output_path(src_path, "converted", ".md")
        out.write_text(text_content, encoding="utf-8")
        return f"Converted to Markdown. Saved: {out.name}"
    if fmt == "html":
        out = _output_path(src_path, "converted", ".html")
        out.write_text(html_source or _md_to_html(text_content, title or src_path.stem), encoding="utf-8")
        return f"Converted to HTML. Saved: {out.name}"
    if fmt == "docx":
        try:
            out = _output_path(src_path, "converted", ".docx")
            _text_to_docx(text_content, out, title=title or src_path.stem)
            return f"Converted to DOCX. Saved: {out.name}"
        except ImportError:
            return "python-docx not installed. Run: pip install python-docx"
    if fmt == "pdf":
        out = _output_path(src_path, "converted", ".pdf")
        if src_path.suffix.lower() in (".docx", ".doc", ".pptx", ".ppt", ".html", ".htm"):
            if _office_to_pdf(src_path, out):
                return f"Converted to PDF. Saved: {out.name}"
        _text_to_pdf_pillow(text_content, out)
        return f"Converted to PDF. Saved: {out.name}"
    return f"Unsupported document conversion target: '{target_fmt}'. Supported: txt, md, html, docx, pdf"

def _process_image(path: Path, action: str, params: dict, speak=None) -> str:
    try:
        from PIL import Image
    except ImportError:
        return "Pillow is not installed. Run: pip install Pillow"

    action = action or "describe"

    if action in ("describe", "ocr", "analyze", "read", "extract_text"):
        try:
            model  = _gemini_client()
            img    = Image.open(path)
            prompt = {
                "describe": "Describe this image in detail.",
                "ocr":      "Extract all text visible in this image. Return only the text, formatted clearly.",
                "analyze":  "Analyze this image thoroughly: objects, colors, composition, any text, context.",
                "read":     "Read all text in this image, preserving structure and formatting.",
                "extract_text": "Extract all text from this image.",
            }.get(action, "Describe this image.")

            if params.get("instruction"):
                prompt = params["instruction"]

            response = model.generate_content([prompt, img])
            result   = response.text.strip()

            if len(result) > 500 and params.get("save", True):
                out = _output_path(path, "result", ".txt")
                out.write_text(result, encoding="utf-8")
                return f"{result[:300]}...\n\nFull result saved to: {out}"
            return result
        except Exception as e:
            return f"AI image analysis failed: {e}"

    if action == "resize":
        width  = int(params.get("width",  0))
        height = int(params.get("height", 0))
        scale  = float(params.get("scale", 0))
        try:
            img = Image.open(path)
            w, h = img.size
            if scale:
                new_size = (int(w * scale), int(h * scale))
            elif width and height:
                new_size = (width, height)
            elif width:
                new_size = (width, int(h * width / w))
            elif height:
                new_size = (int(w * height / h), height)
            else:
                return "Please specify width, height, or scale."
            out = _output_path(path, f"resized_{new_size[0]}x{new_size[1]}")
            img.resize(new_size, Image.LANCZOS).save(out)
            return f"Resized from {w}x{h} to {new_size[0]}x{new_size[1]}. Saved: {out.name}"
        except Exception as e:
            return f"Resize failed: {e}"

    is_conv, conv_fmt = _resolve_convert_target(action, params, "png")
    if is_conv:
        fmt = conv_fmt or "png"
        fmt_map = {
            "jpg": "JPEG", "png": "PNG", "webp": "WEBP", "bmp": "BMP",
            "tiff": "TIFF", "gif": "GIF", "ico": "ICO", "pdf": "PDF", "eps": "EPS",
        }
        if path.suffix.lower() == ".svg":
            out = _output_path(path, "converted", f".{fmt}")
            try:
                import cairosvg
                if fmt == "png":
                    cairosvg.svg2png(url=str(path), write_to=str(out))
                    return f"Converted SVG to PNG. Saved: {out.name}"
                if fmt == "pdf":
                    cairosvg.svg2pdf(url=str(path), write_to=str(out))
                    return f"Converted SVG to PDF. Saved: {out.name}"
                tmp_png = _output_path(path, "_svgtmp", ".png")
                cairosvg.svg2png(url=str(path), write_to=str(tmp_png))
                try:
                    img = Image.open(tmp_png)
                    if fmt in ("jpg", "bmp", "eps") and img.mode in ("RGBA", "LA", "P"):
                        img = img.convert("RGB")
                    img.save(out, fmt_map.get(fmt, fmt.upper()))
                finally:
                    tmp_png.unlink(missing_ok=True)
                return f"Converted SVG to {fmt.upper()}. Saved: {out.name}"
            except ImportError:
                pass
            for cli in ("inkscape", "magick"):
                exe = shutil.which(cli)
                if exe:
                    cmd = ([exe, str(path), f"--export-filename={out}"] if cli == "inkscape"
                           else [exe, str(path), str(out)])
                    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                    if res.returncode == 0 and out.exists():
                        return f"Converted SVG to {fmt.upper()}. Saved: {out.name}"
            return "SVG conversion requires cairosvg (pip install cairosvg), Inkscape, or ImageMagick."

        pil_fmt = fmt_map.get(fmt, fmt.upper())
        try:
            img = Image.open(path)
            if pil_fmt in ("JPEG", "BMP", "PDF", "EPS") and img.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", img.size, (255, 255, 255))
                if img.mode == "P":
                    img = img.convert("RGBA")
                if "A" in img.mode:
                    bg.paste(img, mask=img.split()[-1])
                    img = bg
                else:
                    img = img.convert("RGB")
            elif pil_fmt in ("JPEG", "BMP", "PDF", "EPS") and img.mode != "RGB":
                img = img.convert("RGB")
            out = _output_path(path, "converted", f".{fmt}")
            img.save(out, pil_fmt)
            return f"Converted to {fmt.upper()}. Saved: {out.name}"
        except Exception as e:
            return f"Convert failed: {e}"

    if action == "compress":
        quality = int(params.get("quality", 70))
        try:
            img = Image.open(path).convert("RGB")
            out = _output_path(path, f"compressed_q{quality}", ".jpg")
            img.save(out, "JPEG", quality=quality, optimize=True)
            before = _file_size_str(path)
            after  = _file_size_str(out)
            return f"Compressed: {before} → {after}. Saved: {out.name}"
        except Exception as e:
            return f"Compress failed: {e}"

    if action == "info":
        try:
            img = Image.open(path)
            return (f"Image info: {img.format}, {img.size[0]}x{img.size[1]}px, "
                    f"mode: {img.mode}, size: {_file_size_str(path)}")
        except Exception as e:
            return f"Info failed: {e}"

    return _process_image(path, "describe", {"instruction": f"{action}: {params}"})

def _process_pdf(path: Path, action: str, params: dict, speak=None) -> str:
    action = action or "summarize"

    def _extract_pdf_text(max_chars=50000) -> str:
        text = ""
        try:
            import pdfplumber
            with pdfplumber.open(path) as pdf:
                for page in pdf.pages:
                    text += (page.extract_text() or "") + "\n"
        except ImportError:
            try:
                import PyPDF2
                with open(path, "rb") as f:
                    reader = PyPDF2.PdfReader(f)
                    for page in reader.pages:
                        text += page.extract_text() + "\n"
            except ImportError:
                return ""
        return text[:max_chars]

    if action in ("summarize", "extract_text", "translate_hint", "analyze", "reformat"):
        text = _extract_pdf_text()
        if not text.strip():
            return "Could not extract text from PDF (may be scanned/image-based)."

        if action == "extract_text":
            out = _output_path(path, "text", ".txt")
            out.write_text(text, encoding="utf-8")
            return f"Text extracted ({len(text)} chars). Saved: {out.name}"

        prompt_map = {
            "summarize":      f"Summarize this PDF document concisely:\n\n{text}",
            "analyze":        f"Analyze this document thoroughly:\n\n{text}",
            "translate_hint": f"What language is this document in and what does it say? Summarize:\n\n{text}",
            "reformat":       f"Reformat this text cleanly with proper structure:\n\n{text}",
        }
        try:
            model    = _gemini_client()
            response = model.generate_content(prompt_map.get(action, f"Analyze:\n\n{text}"))
            result   = response.text.strip()
            if len(result) > 600 and params.get("save", True):
                out = _output_path(path, action, ".txt")
                out.write_text(result, encoding="utf-8")
                return f"{result[:400]}...\n\nFull result saved: {out.name}"
            return result
        except Exception as e:
            return f"AI analysis failed: {e}"

    if action == "info":
        try:
            import pdfplumber
            with pdfplumber.open(path) as pdf:
                pages = len(pdf.pages)
            return f"PDF: {pages} pages, size: {_file_size_str(path)}"
        except Exception:
            return f"PDF size: {_file_size_str(path)}"

    is_conv, conv_fmt = _resolve_convert_target(action, params, "docx")
    if is_conv:
        fmt = conv_fmt or "docx"
        if fmt in ("png", "jpg", "webp"):
            try:
                import fitz
                doc = fitz.open(path)
                saved = []
                for idx, page in enumerate(doc, 1):
                    pix = page.get_pixmap(dpi=150)
                    out = _output_path(path, f"page_{idx}", f".{fmt}")
                    pix.save(str(out))
                    saved.append(out.name)
                return f"Converted {len(saved)} PDF page(s) to {fmt.upper()}. Saved: {', '.join(saved[:5])}"
            except ImportError:
                pdftoppm = shutil.which("pdftoppm")
                if pdftoppm and fmt in ("png", "jpg"):
                    flag = "-png" if fmt == "png" else "-jpeg"
                    prefix = path.parent / f"{path.stem}_page"
                    res = subprocess.run([pdftoppm, flag, str(path), str(prefix)], capture_output=True, text=True, timeout=120)
                    if res.returncode == 0:
                        return f"Converted PDF pages to {fmt.upper()} in {path.parent.name}/."
                return "PDF-to-image conversion requires PyMuPDF (pip install pymupdf) or poppler (pdftoppm)."
        text = _extract_pdf_text()
        if not text.strip():
            return "Could not extract text from PDF (may be scanned/image-based)."
        return _convert_document(path, text, fmt, title=path.stem)

    return f"Unknown PDF action: '{action}'. Try: summarize, extract_text, info, to_word, convert"

def _process_text_doc(path: Path, file_type: str, action: str,
                       params: dict, speak=None) -> str:
    action = action or "summarize"

    def _read_content(as_markdown: bool = False) -> str:
        if file_type == "docx":
            try:
                from docx import Document
                doc  = Document(path)
                parts = []
                for p in doc.paragraphs:
                    t = p.text.strip()
                    if not t:
                        continue
                    style_name = (p.style.name or "").lower() if p.style else ""
                    if as_markdown and style_name.startswith("heading"):
                        lvl_m = re.search(r"(\d+)", style_name)
                        lvl = min(6, int(lvl_m.group(1))) if lvl_m else 1
                        parts.append(f"{'#' * lvl} {t}")
                    else:
                        parts.append(t)
                return "\n\n".join(parts)
            except ImportError:
                return "python-docx not installed."
            except Exception as e:
                return f"Read failed: {e}"
        if file_type == "html":
            raw = path.read_text(encoding="utf-8", errors="ignore")
            return _html_to_text(raw)
        return path.read_text(encoding="utf-8", errors="ignore")

    raw_html = path.read_text(encoding="utf-8", errors="ignore") if file_type == "html" else ""
    content = _read_content(as_markdown=(_resolve_convert_target(action, params)[1] == "md"))
    if not content.strip():
        return "File appears to be empty."

    if action == "word_count":
        words = len(content.split())
        chars = len(content)
        lines = content.count("\n")
        return f"Word count: {words} words, {chars} characters, {lines} lines."

    if action == "extract_text":
        if file_type != "text" or path.suffix.lower() != ".txt":
            out = _output_path(path, "extracted", ".txt")
            out.write_text(content, encoding="utf-8")
            return f"Text extracted. Saved: {out.name}"
        return content[:2000]

    if action != "to_bullet":
        is_conv, conv_fmt = _resolve_convert_target(action, params, "pdf")
        if is_conv:
            return _convert_document(path, content, conv_fmt or "pdf", title=path.stem, html_source=raw_html)

    instruction = params.get("instruction", "")
    prompt_map  = {
        "summarize":  f"Summarize this document concisely:\n\n{content[:40000]}",
        "analyze":    f"Analyze this document:\n\n{content[:40000]}",
        "reformat":   f"Reformat this text with clean structure, proper headings and paragraphs:\n\n{content[:40000]}",
        "fix":        f"Fix grammar, spelling and style issues in this text:\n\n{content[:40000]}",
        "translate_hint": f"What language is this and what does it say? Summarize:\n\n{content[:10000]}",
        "to_bullet":  f"Convert this text into a clear bullet-point summary:\n\n{content[:40000]}",
        "custom":     f"{instruction}\n\n{content[:40000]}",
    }

    if action not in prompt_map:

        action  = "custom"
        instruction = action

    try:
        model    = _gemini_client()
        response = model.generate_content(prompt_map[action])
        result   = response.text.strip()
        if len(result) > 600 and params.get("save", True):
            out = _output_path(path, action, ".txt")
            out.write_text(result, encoding="utf-8")
            return f"{result[:400]}...\n\nFull result saved: {out.name}"
        return result
    except Exception as e:
        return f"AI processing failed: {e}"


def _read_structured_data(path: Path, src_type: str):
    """Read csv/excel/json/yaml/xml/toml into Python objects (list[dict] or dict) without requiring pandas."""
    import csv as _csv
    import xml.etree.ElementTree as ET

    if src_type == "csv":
        delim = "\t" if path.suffix.lower() == ".tsv" else ","
        with open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
            return list(_csv.DictReader(f, delimiter=delim))
    if src_type == "excel":
        if path.suffix.lower() == ".xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
            ws = wb.active
            rows = list(ws.iter_rows(values_only=True))
            wb.close()
            if not rows:
                return []
            headers = [str(h) if h is not None else f"col_{i+1}" for i, h in enumerate(rows[0])]
            return [
                {headers[i]: (r[i] if i < len(r) else None) for i in range(len(headers))}
                for r in rows[1:] if any(v is not None for v in r)
            ]
        import pandas as pd
        return pd.read_excel(path).to_dict(orient="records")
    if src_type == "json":
        return json.loads(path.read_text(encoding="utf-8"))
    if src_type == "yaml":
        import yaml
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    if src_type == "toml":
        import tomllib
        return tomllib.loads(path.read_text(encoding="utf-8"))
    if src_type == "xml":
        def _elem_to_obj(elem):
            children = list(elem)
            if not children:
                return (elem.text or "").strip()
            grouped: dict = {}
            for c in children:
                val = _elem_to_obj(c)
                if c.tag in grouped:
                    if not isinstance(grouped[c.tag], list):
                        grouped[c.tag] = [grouped[c.tag]]
                    grouped[c.tag].append(val)
                else:
                    grouped[c.tag] = val
            return grouped

        root = ET.fromstring(path.read_text(encoding="utf-8", errors="ignore"))
        children = list(root)
        if children and all(c.tag == children[0].tag for c in children) and len(children) > 1:
            return [_elem_to_obj(c) for c in children]
        return {root.tag: _elem_to_obj(root)}
    raise ValueError(f"Unsupported structured source type: {src_type}")


def _to_rows(data) -> list[dict]:
    """Normalize parsed JSON/YAML/XML/TOML data into a list of flat-ish dicts for CSV/XLSX."""
    if isinstance(data, list):
        if not data:
            return []
        if all(isinstance(x, dict) for x in data):
            return [
                {str(k): (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
                 for k, v in row.items()}
                for row in data
            ]
        return [{"value": x} for x in data]
    if isinstance(data, dict):
        if len(data) == 1:
            only_val = next(iter(data.values()))
            if isinstance(only_val, list):
                return _to_rows(only_val)
        return [
            {str(k): (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
             for k, v in data.items()}
        ]
    return [{"value": data}]


def _convert_structured(path: Path, src_type: str, target_fmt: str) -> str:
    """Convert freely across csv, xlsx, json, yaml, xml without requiring pandas."""
    import csv as _csv
    import xml.etree.ElementTree as ET

    fmt = _norm_fmt(target_fmt)
    if fmt not in ("csv", "xlsx", "json", "yaml", "xml"):
        return f"Unsupported data conversion target: '{target_fmt}'. Supported: csv, xlsx, json, yaml, xml"
    try:
        data = _read_structured_data(path, src_type)
    except Exception as e:
        return f"Could not read {src_type.upper()} file: {e}"

    try:
        if fmt == "json":
            out = _output_path(path, "converted", ".json")
            out.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
            return f"Converted to JSON. Saved: {out.name}"
        if fmt == "yaml":
            import yaml
            out = _output_path(path, "converted", ".yaml")
            out.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
            return f"Converted to YAML. Saved: {out.name}"
        if fmt == "xml":
            def _append_obj(parent, obj):
                if isinstance(obj, dict):
                    for k, v in obj.items():
                        tag = re.sub(r"[^A-Za-z0-9_.-]", "_", str(k)) or "item"
                        if tag[0].isdigit():
                            tag = f"n_{tag}"
                        if isinstance(v, list):
                            for item in v:
                                child = ET.SubElement(parent, tag)
                                _append_obj(child, item)
                        else:
                            child = ET.SubElement(parent, tag)
                            _append_obj(child, v)
                elif isinstance(obj, list):
                    for item in obj:
                        child = ET.SubElement(parent, "row")
                        _append_obj(child, item)
                else:
                    parent.text = "" if obj is None else str(obj)

            root = ET.Element("root")
            _append_obj(root, data)
            ET.indent(root, space="  ")
            out = _output_path(path, "converted", ".xml")
            ET.ElementTree(root).write(out, encoding="utf-8", xml_declaration=True)
            return f"Converted to XML. Saved: {out.name}"
        if fmt == "csv":
            rows = _to_rows(data)
            out = _output_path(path, "converted", ".csv")
            if not rows:
                out.write_text("", encoding="utf-8")
                return f"Converted to CSV (empty). Saved: {out.name}"
            headers = list(dict.fromkeys(k for r in rows for k in r.keys()))
            with open(out, "w", encoding="utf-8", newline="") as f:
                writer = _csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
            return f"Converted to CSV. Saved: {out.name}"
        if fmt == "xlsx":
            import openpyxl
            rows = _to_rows(data)
            out = _output_path(path, "converted", ".xlsx")
            wb = openpyxl.Workbook()
            ws = wb.active
            if rows:
                headers = list(dict.fromkeys(k for r in rows for k in r.keys()))
                ws.append(headers)
                for r in rows:
                    ws.append([r.get(h) for h in headers])
            wb.save(out)
            return f"Converted to XLSX. Saved: {out.name}"
    except Exception as e:
        return f"Convert failed: {e}"


def _process_data(path: Path, file_type: str, action: str,
                  params: dict, speak=None) -> str:
    action = action or "analyze"
    is_conv, conv_fmt = _resolve_convert_target(action, params, "csv")
    if is_conv:
        return _convert_structured(path, file_type, conv_fmt or "csv")

    if action == "info":
        try:
            rows = _read_structured_data(path, file_type)
            cols = list(rows[0].keys()) if rows else []
            return (f"Rows: {len(rows)}, Columns: {len(cols)}\n"
                    f"Columns: {', '.join(cols)}\n"
                    f"Size: {_file_size_str(path)}")
        except Exception as e:
            return f"Could not read file: {e}"

    try:
        import pandas as pd
    except ImportError:
        if action in ("analyze",):
            try:
                rows = _read_structured_data(path, file_type)
                cols = list(rows[0].keys()) if rows else []
                preview = json.dumps(rows[:30], indent=2, ensure_ascii=False, default=str)[:8000]
                model = _gemini_client()
                response = model.generate_content(
                    f"Analyze this dataset. Columns: {cols}\nRows: {len(rows)}\nPreview:\n{preview}"
                )
                return response.text.strip()
            except Exception as e:
                return f"AI analysis failed: {e}"
        return "pandas not installed for stats/filter/sort. Run: pip install pandas openpyxl"

    try:
        if file_type == "csv":
            df = pd.read_csv(path, encoding="utf-8", errors="replace")
        else:
            df = pd.read_excel(path)
    except Exception as e:
        return f"Could not read file: {e}"

    if action == "stats":
        try:
            desc = df.describe(include="all").to_string()
            return f"Statistics:\n{desc[:2000]}"
        except Exception as e:
            return f"Stats failed: {e}"

    if action == "analyze":
        preview = df.head(50).to_string()
        prompt  = (f"Analyze this dataset. Columns: {list(df.columns)}\n"
                   f"Rows: {len(df)}\nPreview:\n{preview}\n\n"
                   f"Give insights, patterns, and notable findings.")
        try:
            model    = _gemini_client()
            response = model.generate_content(prompt)
            return response.text.strip()
        except Exception as e:
            return f"AI analysis failed: {e}"

    if action == "filter":
        col       = params.get("column", "")
        value     = params.get("value", "")
        condition = params.get("condition", "equals")
        if not col or col not in df.columns:
            return f"Column '{col}' not found. Available: {', '.join(df.columns)}"
        try:
            if condition == "equals":     filtered = df[df[col] == value]
            elif condition == "contains": filtered = df[df[col].astype(str).str.contains(str(value), case=False)]
            elif condition == "gt":       filtered = df[df[col] > float(value)]
            elif condition == "lt":       filtered = df[df[col] < float(value)]
            else:                         filtered = df[df[col] == value]
            out = _output_path(path, "filtered", ".csv")
            filtered.to_csv(out, index=False)
            return f"Filtered: {len(filtered)} rows match. Saved: {out.name}"
        except Exception as e:
            return f"Filter failed: {e}"

    if action == "sort":
        col = params.get("column", df.columns[0])
        asc = params.get("ascending", True)
        try:
            sorted_df = df.sort_values(col, ascending=asc)
            out = _output_path(path, "sorted", path.suffix)
            sorted_df.to_csv(out, index=False)
            return f"Sorted by '{col}'. Saved: {out.name}"
        except Exception as e:
            return f"Sort failed: {e}"

    preview = df.head(30).to_string()
    try:
        model    = _gemini_client()
        response = model.generate_content(
            f"Task: {action}\nDataset ({len(df)} rows, cols: {list(df.columns)}):\n{preview}"
        )
        return response.text.strip()
    except Exception as e:
        return f"Processing failed: {e}"


def _process_structured(path: Path, src_type: str, action: str, params: dict, speak=None) -> str:
    action = action or "analyze"
    is_conv, conv_fmt = _resolve_convert_target(action, params, "csv")
    if is_conv:
        return _convert_structured(path, src_type, conv_fmt or "csv")

    try:
        data = _read_structured_data(path, src_type)
    except Exception as e:
        return f"Invalid {src_type.upper()}: {e}"

    if action == "validate":
        return f"Valid {src_type.upper()}. Type: {type(data).__name__}, size: {_file_size_str(path)}"

    if action == "format" and src_type == "json":
        out = _output_path(path, "formatted", ".json")
        out.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return f"Formatted JSON saved: {out.name}"

    if action in ("analyze", "summarize", "extract"):
        preview = json.dumps(data, indent=2, ensure_ascii=False, default=str)[:8000]
        prompt  = f"Task: {action} this {src_type.upper()} data:\n{preview}"
        if params.get("instruction"):
            prompt = f"{params['instruction']}\n\n{src_type.upper()} data:\n{preview}"
        try:
            model    = _gemini_client()
            response = model.generate_content(prompt)
            return response.text.strip()
        except Exception as e:
            return f"AI processing failed: {e}"

    return _process_structured(path, src_type, "analyze", {"instruction": action}, speak)


def _process_json(path: Path, action: str, params: dict, speak=None) -> str:
    return _process_structured(path, "json", action, params, speak)

def _process_code(path: Path, action: str, params: dict, speak=None) -> str:
    action  = action or "explain"
    content = path.read_text(encoding="utf-8", errors="ignore")
    ext     = path.suffix.lstrip(".")

    if action == "run":
        if ext == "py":
            try:
                result = subprocess.run(
                    ["python", str(path)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
                )
                out = result.stdout or result.stderr
                return f"Output:\n{out[:2000]}" if out else "No output."
            except subprocess.TimeoutExpired:
                return "Execution timed out (30s)."
            except Exception as e:
                return f"Run failed: {e}"
        return f"Direct execution not supported for .{ext} files."

    if action == "info":
        lines = content.count("\n")
        words = len(content.split())
        return f"Code file: {lines} lines, {words} words, {_file_size_str(path)}"

    prompt_map = {
        "explain":   f"Explain this {ext} code clearly:\n\n```{ext}\n{content[:30000]}\n```",
        "review":    f"Review this {ext} code for bugs, issues, and improvements:\n\n```{ext}\n{content[:30000]}\n```",
        "fix":       f"Fix any bugs in this {ext} code and return the corrected version:\n\n```{ext}\n{content[:30000]}\n```",
        "optimize":  f"Optimize this {ext} code for performance and readability:\n\n```{ext}\n{content[:30000]}\n```",
        "document":  f"Add proper documentation/comments to this {ext} code:\n\n```{ext}\n{content[:30000]}\n```",
        "summarize": f"Summarize what this {ext} code does:\n\n```{ext}\n{content[:30000]}\n```",
        "test":      f"Write unit tests for this {ext} code:\n\n```{ext}\n{content[:30000]}\n```",
    }

    instruction = params.get("instruction", "")
    if action not in prompt_map:
        prompt = f"{action}\n\n```{ext}\n{content[:30000]}\n```"
        if instruction:
            prompt = f"{instruction}\n\n```{ext}\n{content[:30000]}\n```"
    else:
        prompt = prompt_map[action]

    try:
        model    = _gemini_client()
        response = model.generate_content(prompt)
        result   = response.text.strip()

        if action in ("fix", "optimize", "document") and params.get("save", True):
            out = _output_path(path, action)
            code_match = re.search(r"```(?:\w+)?\n(.*?)```", result, re.DOTALL)
            code_to_save = code_match.group(1) if code_match else result
            out.write_text(code_to_save, encoding="utf-8")
            return f"{result[:400]}...\n\nSaved: {out.name}"
        return result
    except Exception as e:
        return f"AI processing failed: {e}"

def _process_audio(path: Path, action: str, params: dict, speak=None) -> str:
    action = action or "transcribe"

    if action == "info":
        try:
            from pydub import AudioSegment
            audio    = AudioSegment.from_file(path)
            duration = len(audio) / 1000
            mins, secs = divmod(int(duration), 60)
            return (f"Audio: {mins}m {secs}s, "
                    f"{audio.channels} ch, "
                    f"{audio.frame_rate}Hz, "
                    f"{_file_size_str(path)}")
        except ImportError:
            return f"Audio file: {_file_size_str(path)} (install pydub for more info)"
        except Exception as e:
            return f"Info failed: {e}"

    if action == "transcribe":
        try:
            model   = _gemini_client()
            content = path.read_bytes()
            mime    = {
                "mp3": "audio/mp3", "wav": "audio/wav",
                "ogg": "audio/ogg", "m4a": "audio/mp4",
                "aac": "audio/aac", "flac": "audio/flac",
            }.get(path.suffix.lstrip(".").lower(), "audio/mpeg")
            response = model.generate_content([
                "Transcribe all speech in this audio file accurately.",
                {"mime_type": mime, "data": content}
            ])
            result = response.text.strip()
            if params.get("save", True):
                out = _output_path(path, "transcript", ".txt")
                out.write_text(result, encoding="utf-8")
                return f"Transcription saved: {out.name}\n\nPreview: {result[:300]}"
            return result
        except Exception as e:
            return f"Transcription failed: {e}"

    is_conv, conv_fmt = _resolve_convert_target(action, params, "mp3")
    if is_conv:
        fmt = conv_fmt or "mp3"
        if fmt == "srt":
            try:
                model   = _gemini_client()
                content = path.read_bytes()
                mime    = {
                    "mp3": "audio/mp3", "wav": "audio/wav",
                    "ogg": "audio/ogg", "m4a": "audio/mp4",
                    "aac": "audio/aac", "flac": "audio/flac",
                }.get(path.suffix.lstrip(".").lower(), "audio/mpeg")
                response = model.generate_content([
                    "Transcribe this audio into valid SubRip (.srt) subtitle format with timestamps.",
                    {"mime_type": mime, "data": content}
                ])
                out = _output_path(path, "subtitles", ".srt")
                out.write_text(response.text.strip(), encoding="utf-8")
                return f"Converted to SRT subtitles. Saved: {out.name}"
            except Exception as e:
                return f"SRT conversion failed: {e}"
        out = _output_path(path, "converted", f".{fmt}")
        ok, err = _run_ffmpeg(["ffmpeg", "-y", "-i", str(path), str(out)], timeout=300)
        if ok:
            return f"Converted to {fmt.upper()}. Saved: {out.name}"
        try:
            from pydub import AudioSegment
            audio = AudioSegment.from_file(path)
            audio.export(out, format=fmt)
            return f"Converted to {fmt.upper()}. Saved: {out.name}"
        except ImportError:
            return err
        except Exception as e:
            return f"Convert failed: {e}"

    if action == "trim":
        start = float(params.get("start", 0))
        end   = float(params.get("end",   0))
        out   = _output_path(path, f"trim_{int(start)}s_{int(end)}s")
        cmd   = ["ffmpeg", "-y", "-i", str(path), "-ss", str(start)]
        if end:
            cmd += ["-to", str(end)]
        cmd.append(str(out))
        ok, err = _run_ffmpeg(cmd, timeout=300)
        if ok:
            return f"Trimmed audio ({int(start)}s–{int(end)}s). Saved: {out.name}"
        try:
            from pydub import AudioSegment
            audio   = AudioSegment.from_file(path)
            end_ms  = int(end * 1000) if end else len(audio)
            trimmed = audio[int(start * 1000):end_ms]
            trimmed.export(out, format=path.suffix.lstrip("."))
            return f"Trimmed audio ({int(start)}s–{int(end)}s). Saved: {out.name}"
        except ImportError:
            return err
        except Exception as e:
            return f"Trim failed: {e}"

    return f"Unknown audio action: '{action}'. Try: transcribe, info, convert, trim"

def _process_video(path: Path, action: str, params: dict, speak=None) -> str:
    action = action or "info"

    if action == "info":
        try:
            result = subprocess.run(
                ["ffprobe", "-v", "quiet", "-print_format", "json",
                 "-show_format", "-show_streams", str(path)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10
            )
            data     = json.loads(result.stdout)
            fmt      = data.get("format", {})
            duration = float(fmt.get("duration", 0))
            mins, secs = divmod(int(duration), 60)
            size     = _file_size_str(path)
            streams  = data.get("streams", [])
            video_s  = next((s for s in streams if s["codec_type"] == "video"), {})
            w        = video_s.get("width", "?")
            h        = video_s.get("height", "?")
            fps      = video_s.get("r_frame_rate", "?")
            return f"Video: {mins}m {secs}s, {w}x{h}, {fps} fps, {size}"
        except Exception:
            return f"Video file: {_file_size_str(path)}"

    if action == "extract_audio":
        fmt = _norm_fmt(params.get("format", "mp3")) or "mp3"
        out = _output_path(path, "audio", f".{fmt}")
        cmd = ["ffmpeg", "-y", "-i", str(path), "-vn"]
        if fmt == "mp3":
            cmd += ["-q:a", "0"]
        cmd += ["-map", "a", str(out)]
        ok, err = _run_ffmpeg(cmd, timeout=300)
        return f"Audio extracted ({fmt.upper()}). Saved: {out.name}" if ok else err

    if action == "trim":
        start = params.get("start", "00:00:00")
        end   = params.get("end",   "")
        if not _ffmpeg_available():
            return "ffmpeg not found."
        out = _output_path(path, f"trim", path.suffix)
        try:
            cmd = ["ffmpeg", "-i", str(path), "-ss", str(start)]
            if end:
                cmd += ["-to", str(end)]
            cmd += ["-c", "copy", str(out), "-y"]
            subprocess.run(cmd, capture_output=True, timeout=600)
            return f"Trimmed video saved: {out.name}"
        except Exception as e:
            return f"Trim failed: {e}"

    if action == "extract_frame":
        timestamp = params.get("timestamp", "00:00:01")
        if not _ffmpeg_available():
            return "ffmpeg not found."
        out = _output_path(path, f"frame_{timestamp.replace(':', '')}", ".jpg")
        try:
            subprocess.run(
                ["ffmpeg", "-i", str(path), "-ss", timestamp,
                 "-vframes", "1", str(out), "-y"],
                capture_output=True, timeout=30
            )
            return f"Frame extracted at {timestamp}. Saved: {out.name}"
        except Exception as e:
            return f"Extract frame failed: {e}"

    if action == "compress":
        crf = int(params.get("quality", 28))  
        if not _ffmpeg_available():
            return "ffmpeg not found."
        out = _output_path(path, f"compressed_crf{crf}", ".mp4")
        try:
            subprocess.run(
                ["ffmpeg", "-i", str(path),
                 "-c:v", "libx264", "-crf", str(crf),
                 "-preset", "medium", "-c:a", "copy",
                 str(out), "-y"],
                capture_output=True, timeout=1800
            )
            before = _file_size_str(path)
            after  = _file_size_str(out)
            return f"Compressed: {before} → {after}. Saved: {out.name}"
        except Exception as e:
            return f"Compress failed: {e}"

    if action == "transcribe":
        if not _ffmpeg_available():
            return "ffmpeg not found. Needed for video transcription."
        tmp_audio = Path(tempfile.mktemp(suffix=".mp3"))
        try:
            subprocess.run(
                ["ffmpeg", "-i", str(path), "-q:a", "0", "-map", "a",
                 str(tmp_audio), "-y"],
                capture_output=True, timeout=300
            )
            result = _process_audio(tmp_audio, "transcribe", params, speak)
            return result
        except Exception as e:
            return f"Video transcription failed: {e}"
        finally:
            if tmp_audio.exists():
                tmp_audio.unlink()

    is_conv, conv_fmt = _resolve_convert_target(action, params, "mp4")
    if is_conv:
        fmt = conv_fmt or "mp4"
        if fmt in ("mp3", "wav", "ogg", "flac", "aac", "m4a", "opus"):
            return _process_video(path, "extract_audio", {**params, "format": fmt}, speak)
        if fmt == "srt":
            tmp_audio = Path(tempfile.mktemp(suffix=".mp3"))
            try:
                ok, err = _run_ffmpeg(
                    ["ffmpeg", "-y", "-i", str(path), "-q:a", "0", "-map", "a", str(tmp_audio)],
                    timeout=300,
                )
                if not ok:
                    return err
                res = _process_audio(tmp_audio, "to_srt", params, speak)
                gen_srt = _output_path(tmp_audio, "subtitles", ".srt")
                if gen_srt.exists():
                    out = _output_path(path, "subtitles", ".srt")
                    shutil.move(str(gen_srt), str(out))
                    return f"Converted to SRT subtitles. Saved: {out.name}"
                return res
            finally:
                tmp_audio.unlink(missing_ok=True)
        out = _output_path(path, "converted", f".{fmt}")
        if fmt == "gif":
            vf = "fps=12,scale=480:-1:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"
            ok, err = _run_ffmpeg(["ffmpeg", "-y", "-i", str(path), "-vf", vf, str(out)], timeout=600)
        else:
            ok, err = _run_ffmpeg(["ffmpeg", "-y", "-i", str(path), str(out)], timeout=1800)
        return f"Converted to {fmt.upper()}. Saved: {out.name}" if ok else err

    return f"Unknown video action: '{action}'. Try: info, trim, extract_audio, extract_frame, compress, transcribe, convert"

def _process_archive(path: Path, action: str, params: dict, speak=None) -> str:
    action = action or "list"

    if action == "list":
        try:
            import zipfile, tarfile
            ext = path.suffix.lower()
            if ext == ".zip":
                with zipfile.ZipFile(path) as z:
                    names = z.namelist()
            elif ext in (".tar", ".gz", ".bz2", ".xz"):
                with tarfile.open(path) as t:
                    names = t.getnames()
            else:
                return f"Unsupported archive format: {ext}"
            preview = "\n".join(names[:30])
            suffix  = f"\n... and {len(names)-30} more" if len(names) > 30 else ""
            return f"Archive contains {len(names)} files:\n{preview}{suffix}"
        except Exception as e:
            return f"List failed: {e}"

    if action == "extract":
        dest = Path(params.get("destination", str(path.parent / path.stem)))
        dest.mkdir(parents=True, exist_ok=True)
        try:
            shutil.unpack_archive(path, dest)
            return f"Extracted to: {dest}"
        except Exception as e:
            return f"Extract failed: {e}"

    is_conv, conv_fmt = _resolve_convert_target(action, params, "zip")
    if is_conv:
        fmt = conv_fmt or "zip"
        tar_modes = {
            "tar": ("w", ".tar"),
            "tar.gz": ("w:gz", ".tar.gz"),
            "tar.bz2": ("w:bz2", ".tar.bz2"),
            "tar.xz": ("w:xz", ".tar.xz"),
        }
        if fmt != "zip" and fmt not in tar_modes:
            return f"Unsupported archive target: '{fmt}'. Supported: zip, tar, tar.gz, tar.bz2, tar.xz"
        try:
            import zipfile, tarfile
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_root = Path(tmpdir)
                shutil.unpack_archive(path, tmp_root)
                if fmt == "zip":
                    out = _output_path(path, "converted", ".zip")
                    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
                        for item in tmp_root.rglob("*"):
                            if item.is_file():
                                zf.write(item, item.relative_to(tmp_root))
                else:
                    mode, ext = tar_modes[fmt]
                    out = _output_path(path, "converted", ext)
                    with tarfile.open(out, mode) as tf:
                        for item in tmp_root.iterdir():
                            tf.add(item, arcname=item.name)
            return f"Converted to {fmt.upper()}. Saved: {out.name}"
        except Exception as e:
            return f"Archive convert failed: {e}"

    return f"Unknown archive action: '{action}'. Try: list, extract, convert"

def _process_pptx(path: Path, action: str, params: dict, speak=None) -> str:
    action = action or "summarize"

    def _read_pptx_text(as_markdown: bool = False) -> str:
        try:
            from pptx import Presentation
            prs  = Presentation(path)
            text = []
            for i, slide in enumerate(prs.slides, 1):
                slide_text = f"\n## Slide {i}\n" if as_markdown else f"\n--- Slide {i} ---\n"
                for shape in slide.shapes:
                    if hasattr(shape, "text") and shape.text.strip():
                        slide_text += shape.text.strip() + "\n"
                text.append(slide_text)
            return "\n".join(text)
        except ImportError:
            return "python-pptx not installed."

    is_conv, conv_fmt = _resolve_convert_target(action, params, "pdf")
    if is_conv:
        fmt = conv_fmt or "pdf"
        text = _read_pptx_text(as_markdown=(fmt == "md"))
        if text == "python-pptx not installed.":
            return text
        return _convert_document(path, text, fmt, title=path.stem)

    if action in ("summarize", "extract_text", "analyze"):
        text = _read_pptx_text()
        if action == "extract_text":
            out = _output_path(path, "text", ".txt")
            out.write_text(text, encoding="utf-8")
            return f"Text extracted. Saved: {out.name}"
        try:
            model    = _gemini_client()
            prompt   = f"{'Summarize' if action == 'summarize' else 'Analyze'} this presentation:\n{text[:30000]}"
            response = model.generate_content(prompt)
            return response.text.strip()
        except Exception as e:
            return f"AI processing failed: {e}"

    return f"Unknown PPTX action: '{action}'. Try: summarize, extract_text, analyze, convert"

from core import outcome


def file_processor(parameters: dict, player=None, speak=None) -> str:
    file_path_str = parameters.get("file_path", "").strip()
    if not file_path_str:
        return "No file path provided."

    path = Path(file_path_str)
    if not path.exists():
        return f"File not found: {file_path_str}"
    if not path.is_file():
        return f"Path is not a file: {file_path_str}"

    file_type   = _detect_type(path)
    action      = (parameters.get("action") or "").lower().strip()
    instruction = parameters.get("instruction", "")
    params      = {**parameters, "instruction": instruction}

    log_msg = f"[FileProcessor] {file_type.upper()} | {path.name} | action={action or 'auto'}"
    print(log_msg)
    if player:
        player.write_log(log_msg)

    if file_type == "unknown":
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")[:10000]
            model   = _gemini_client()
            prompt  = f"File: {path.name}\nContent preview:\n{content}\n\nTask: {action or instruction or 'Describe what this file contains and what can be done with it.'}"
            response = model.generate_content(prompt)
            return response.text.strip()
        except Exception as e:
            return f"Unknown file type ({path.suffix}). Could not process: {e}"

    dispatch = {
        "image":   _process_image,
        "pdf":     _process_pdf,
        "docx":    lambda p, a, pm, s: _process_text_doc(p, "docx", a, pm, s),
        "text":    lambda p, a, pm, s: _process_text_doc(p, "text", a, pm, s),
        "html":    lambda p, a, pm, s: _process_text_doc(p, "html", a, pm, s),
        "csv":     lambda p, a, pm, s: _process_data(p, "csv",   a, pm, s),
        "excel":   lambda p, a, pm, s: _process_data(p, "excel", a, pm, s),
        "json":    _process_json,
        "xml":     lambda p, a, pm, s: _process_structured(p, "xml",  a, pm, s),
        "yaml":    lambda p, a, pm, s: _process_structured(p, "yaml", a, pm, s),
        "toml":    lambda p, a, pm, s: _process_structured(p, "toml", a, pm, s),
        "code":    _process_code,
        "audio":   _process_audio,
        "video":   _process_video,
        "archive": _process_archive,
        "pptx":    _process_pptx,
    }

    handler = dispatch.get(file_type)
    if not handler:
        return f"Unsupported file type: {file_type}"

    try:
        result = handler(path, action, params, speak)
        # A document's contents are not the user speaking. A PDF, a spreadsheet
        # or a text file can carry anything its author put there, including a
        # sentence addressed to whatever reads it — so what comes out of one
        # goes to the model marked as data. See core/outcome.untrusted().
        return outcome.untrusted(f"file:{path.suffix.lstrip('.') or 'text'}",
                                 result) if result else outcome.done(
            "file_processor", file=path.name, note="nothing to report")
    except Exception as e:
        import traceback
        traceback.print_exc()
        return f"Processing failed: {e}"


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "file_processor",
    "description": "Processes and converts any file that the user has uploaded or dropped onto the interface. Use this when the user refers to an uploaded file and wants an action or format conversion on it. Supports: images (describe/ocr/resize/compress/convert to png/jpg/webp/bmp/tiff/gif/ico/pdf), PDFs (summarize/extract_text/convert to docx/txt/md/html/png/jpg), Word/HTML/text/MD (summarize/fix/reformat/translate/convert across txt/md/html/docx/pdf), CSV/Excel/JSON/YAML/XML/TOML (analyze/stats/filter/sort/validate/convert across csv/xlsx/json/yaml/xml), code files (explain/review/fix/optimize/run/document/test), audio (transcribe/trim/convert to mp3/wav/ogg/flac/aac/m4a/opus/srt/info), video (trim/extract_audio/extract_frame/compress/transcribe/convert to mp4/webm/mkv/avi/mov/gif/mp3/srt/info), archives (list/extract/convert across zip/tar/tar.gz/tar.bz2/tar.xz), presentations (summarize/extract_text/convert to pdf/txt/md/html/docx). ALWAYS call this tool when a file has been uploaded and the user gives a command about it.",
    # Used in place of `description` only when a small model is on a tool
    # budget - Gemini still gets the full text. See providers/schema.py.
    "brief": (
        "Reads or converts a local file (images, PDF, DOCX, PPTX, TXT/MD/HTML, CSV/XLSX/JSON/YAML/XML, audio, video, archives). Put the path in 'file_path', action in 'action', and target format in 'format'."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "file_path": {
                "type": "STRING",
                "description": "Full path to the uploaded file. Leave empty to use the currently uploaded file."
            },
            "action": {
                "type": "STRING",
                "description": "What to do with the file. Use 'convert' (with 'format') or shorthand 'to_<fmt>' (e.g. to_pdf, to_word, to_csv, to_yaml, to_gif). Examples by type:\nimage: describe | ocr | resize | compress | convert | info\npdf: summarize | extract_text | to_word | convert | info\ndocx/txt/md/html: summarize | fix | reformat | translate_hint | word_count | to_bullet | convert\ncsv/excel: analyze | stats | filter | sort | convert | info\njson/yaml/xml/toml: validate | format | analyze | convert\ncode: explain | review | fix | optimize | run | document | test\naudio: transcribe | trim | convert | info\nvideo: trim | extract_audio | extract_frame | compress | transcribe | convert | info\narchive: list | extract | convert\npptx: summarize | extract_text | analyze | convert"
            },
            "instruction": {
                "type": "STRING",
                "description": "Free-form instruction if action doesn't cover it. E.g. 'translate this to Turkish', 'find all email addresses'"
            },
            "format": {
                "type": "STRING",
                "description": "Target format for conversion. E.g. 'mp3', 'wav', 'gif', 'pdf', 'docx', 'html', 'md', 'txt', 'csv', 'xlsx', 'json', 'yaml', 'xml', 'png', 'jpg', 'webp', 'ico', 'zip', 'tar.gz'"
            },
            "width": {
                "type": "INTEGER",
                "description": "Target width for image resize"
            },
            "height": {
                "type": "INTEGER",
                "description": "Target height for image resize"
            },
            "scale": {
                "type": "NUMBER",
                "description": "Scale factor for image resize (e.g. 0.5)"
            },
            "quality": {
                "type": "INTEGER",
                "description": "Quality 1-100 for image/video compress"
            },
            "start": {
                "type": "STRING",
                "description": "Start time for trim: seconds or HH:MM:SS"
            },
            "end": {
                "type": "STRING",
                "description": "End time for trim: seconds or HH:MM:SS"
            },
            "timestamp": {
                "type": "STRING",
                "description": "Timestamp for video frame extraction HH:MM:SS"
            },
            "column": {
                "type": "STRING",
                "description": "Column name for CSV filter/sort"
            },
            "value": {
                "type": "STRING",
                "description": "Filter value for CSV filter"
            },
            "condition": {
                "type": "STRING",
                "description": "Filter condition: equals|contains|gt|lt"
            },
            "ascending": {
                "type": "BOOLEAN",
                "description": "Sort order for CSV sort (default: true)"
            },
            "save": {
                "type": "BOOLEAN",
                "description": "Save result to file (default: true)"
            },
            "destination": {
                "type": "STRING",
                "description": "Output folder for archive extract"
            }
        },
        "required": []
    },
    "handler": file_processor,
}
