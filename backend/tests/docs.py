"""Synthetic test documents. Nothing here is a real invoice."""

import io
import zipfile

from PIL import Image


def _escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def pdf(*pages: str, size: tuple[int, int] = (595, 842)) -> bytes:
    """A valid PDF with one page per argument, each carrying that text in Helvetica (a real text layer).

    Each call with different text gives different bytes, so different sha256 values.
    """
    n = len(pages)
    font_id = 3 + 2 * n
    objs: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        (
            "<< /Type /Pages /Kids [" + " ".join(f"{3 + 2 * i} 0 R" for i in range(n)) + f"] /Count {n} >>"
        ).encode(),
    ]
    for i, text in enumerate(pages):
        content = f"BT /F1 12 Tf 72 {size[1] - 72} Td ({_escape(text)}) Tj ET".encode()
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {size[0]} {size[1]}] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {4 + 2 * i} 0 R >>".encode()
        )
        objs.append(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for num, body in enumerate(objs, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % num + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref))
    return out.getvalue()


def encrypted_pdf(text: str = "locked") -> bytes:
    import pikepdf

    src = pikepdf.open(io.BytesIO(pdf(text)))
    out = io.BytesIO()
    src.save(out, encryption=pikepdf.Encryption(owner="owner-pw", user="user-pw"))
    return out.getvalue()


def image(fmt: str = "JPEG", size: tuple[int, int] = (1200, 1600), color: tuple[int, int, int] = (240, 240, 240),
          exif_orientation: int | None = None) -> bytes:  # fmt: skip
    im = Image.new("RGB", size, color)
    out = io.BytesIO()
    kwargs = {}
    if exif_orientation is not None:
        exif = Image.Exif()
        exif[0x0112] = exif_orientation
        kwargs["exif"] = exif.tobytes()
    im.save(out, format=fmt, **kwargs)
    return out.getvalue()


def scanned_pdf(color: tuple[int, int, int] = (250, 250, 250)) -> bytes:
    """An image-only PDF, like a scanner produces: no text layer."""
    out = io.BytesIO()
    Image.new("RGB", (850, 1100), color).save(out, format="PDF", resolution=100)
    return out.getvalue()


def zip_of(files: dict[str, bytes], *, method: int = zipfile.ZIP_DEFLATED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=method) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return out.getvalue()
