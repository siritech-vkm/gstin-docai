"""Page preparation for one document, run in a CHILD PROCESS (architecture doc §6.1 step 3).

PDF and image parsers are C code that reads untrusted input. Running them in a separate process with
a time limit and resource limits means a hostile or broken file can at worst fail its own document:
it cannot hang or crash the worker.

This file is executed as a script (`python -I render.py '<json>'`), so it must import nothing from
`app`. It writes `{n}.png` (and `{n}.txt` for PDFs) into the output folder and prints one JSON line:
  {"ok": true, "pages": [{"n": 1, "width": 1545, "height": 2000, "text_chars": 812}]}
  {"ok": false, "code": "PDF_ENCRYPTED", "message": "..."}

The parent (`prepare.py`) owns the timeout. Codes here are stable API: the UI shows them.
"""

import json
import sys
import warnings
from pathlib import Path

# The largest scale applied to a PDF page (about 300 dpi). Small pages are not blown up beyond this.
MAX_PDF_SCALE = 300 / 72
PDFIUM_ERR_PASSWORD = 4


class Refused(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def _limit_resources(cpu_seconds: int, memory_bytes: int) -> None:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
        if sys.platform.startswith("linux"):  # RLIMIT_AS is not enforced on macOS
            resource.setrlimit(resource.RLIMIT_AS, (memory_bytes, memory_bytes))
    except (ImportError, ValueError, OSError):
        pass


def _fit(width: int, height: int, long_edge: int) -> tuple[int, int]:
    scale = min(1.0, long_edge / max(width, height))
    return max(1, round(width * scale)), max(1, round(height * scale))


def render_pdf(src: Path, out: Path, *, max_pages: int, long_edge: int) -> list[dict]:
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(src)
    except pdfium.PdfiumError as exc:
        if getattr(exc, "err_code", None) == PDFIUM_ERR_PASSWORD:
            raise Refused(
                "PDF_ENCRYPTED", "The PDF is password-protected. Upload an unprotected copy"
            ) from exc
        raise Refused("PDF_CORRUPT", "The PDF is damaged and cannot be read") from exc
    try:
        count = len(pdf)
        if count == 0:
            raise Refused("PDF_CORRUPT", "The PDF has no pages")
        if count > max_pages:
            raise Refused("TOO_MANY_PAGES", f"The PDF has {count} pages; the limit is {max_pages}")
        pages = []
        for i in range(count):
            page = pdf[i]
            try:
                w, h = page.get_size()
                if not (w > 0 and h > 0):
                    raise Refused("PDF_CORRUPT", f"Page {i + 1} has no size")
                scale = min(MAX_PDF_SCALE, long_edge / max(w, h))
                image = page.render(scale=scale).to_pil().convert("RGB")
                textpage = page.get_textpage()
                text = textpage.get_text_range()
                textpage.close()
            except pdfium.PdfiumError as exc:
                raise Refused("PDF_CORRUPT", f"Page {i + 1} cannot be read") from exc
            finally:
                page.close()
            n = i + 1
            image.save(out / f"{n}.png", format="PNG", optimize=False)
            (out / f"{n}.txt").write_text(text, encoding="utf-8")
            non_space = sum(1 for ch in text if not ch.isspace())
            pages.append({"n": n, "width": image.width, "height": image.height, "text_chars": non_space})
        return pages
    finally:
        pdf.close()


def render_image(src: Path, out: Path, *, expected: str, long_edge: int, max_pixels: int) -> list[dict]:
    from PIL import Image, ImageOps, UnidentifiedImageError

    Image.MAX_IMAGE_PIXELS = max_pixels
    warnings.simplefilter("error", Image.DecompressionBombWarning)
    try:
        with Image.open(src) as im:
            if (im.format or "").upper() != expected:
                raise Refused("IMAGE_CORRUPT", "The image's content does not match its type")
            im.load()  # decodes fully: truncated or corrupt data fails here
            im = ImageOps.exif_transpose(im)  # phone photos carry their rotation in EXIF
            im = im.convert("RGB")
            if im.width < 1 or im.height < 1:
                raise Refused("IMAGE_CORRUPT", "The image is empty")
            size = _fit(im.width, im.height, long_edge)
            if size != (im.width, im.height):
                im = im.resize(size, Image.Resampling.LANCZOS)
            im.save(out / "1.png", format="PNG")
            return [{"n": 1, "width": im.width, "height": im.height, "text_chars": 0}]
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise Refused("IMAGE_TOO_LARGE", "The image has too many pixels") from exc
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise Refused("IMAGE_CORRUPT", "The image is damaged and cannot be read") from exc


def main(argv: list[str]) -> int:
    req = json.loads(argv[1])
    _limit_resources(int(req["cpu_seconds"]), int(req["memory_bytes"]))
    src, out = Path(req["src"]), Path(req["out"])
    try:
        mime = req["mime"]
        if mime == "application/pdf":
            pages = render_pdf(src, out, max_pages=req["max_pages"], long_edge=req["long_edge"])
        elif mime in ("image/jpeg", "image/png"):
            fmt = "JPEG" if mime == "image/jpeg" else "PNG"
            pages = render_image(
                src, out, expected=fmt, long_edge=req["long_edge"], max_pixels=req["max_pixels"]
            )
        else:
            raise Refused("UNSUPPORTED_TYPE", "This file type cannot be prepared")
        result = {"ok": True, "pages": pages}
    except Refused as r:
        result = {"ok": False, "code": r.code, "message": r.message}
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
