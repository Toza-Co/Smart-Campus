"""Dependency-free builder for small synthetic PDFs used in unit tests.

Writes raw PDF syntax (Helvetica, absolute text positioning) so tests can place
text at exact coordinates - e.g. inside the header/footer margins - without
pulling a PDF authoring library into the CI toolchain.
"""

from __future__ import annotations

from collections.abc import Sequence

#: ``(x, y, text)`` in PDF points, origin at the bottom-left of the page.
TextItem = tuple[float, float, str]

PAGE_WIDTH = 612.0  # US Letter
PAGE_HEIGHT = 792.0


def _escape(text: str) -> str:
    """Escape characters that are special inside a PDF literal string."""
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_pdf(
    pages: Sequence[Sequence[TextItem]],
    font_size: float = 11.0,
    width: float = PAGE_WIDTH,
    height: float = PAGE_HEIGHT,
) -> bytes:
    """Return the bytes of a PDF with one page per entry in ``pages``.

    Args:
        pages: For each page, the text items to draw at absolute positions.
        font_size: Helvetica size used for every item.
        width: Page width in points.
        height: Page height in points.
    """
    n_pages = len(pages)
    # Object numbering: 1 catalog, 2 page tree, 3 font, then (page, content)
    # pairs starting at 4.
    page_ids = [4 + 2 * i for i in range(n_pages)]
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        (
            f"<< /Type /Pages /Kids [{' '.join(f'{p} 0 R' for p in page_ids)}] "
            f"/Count {n_pages} >>"
        ).encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
        b"/Encoding /WinAnsiEncoding >>",
    ]
    for page_id, items in zip(page_ids, pages):
        ops = [
            f"BT /F1 {font_size} Tf 1 0 0 1 {x:.2f} {y:.2f} Tm ({_escape(t)}) Tj ET"
            for x, y, t in items
        ]
        # WinAnsiEncoding is (nearly) cp1252, so bullets and dashes work.
        stream = "\n".join(ops).encode("cp1252")
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] "
                f"/Resources << /Font << /F1 3 0 R >> >> "
                f"/Contents {page_id + 1} 0 R >>"
            ).encode()
        )
        objects.append(
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"
        )

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref_at = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref_at,
    )
    return bytes(out)
