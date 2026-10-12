"""Dependency-free builder for small synthetic PDFs used in unit tests.

Writes raw PDF syntax (Helvetica, absolute text positioning, vector lines)
so tests can place text and tables at exact coordinates without pulling a PDF
authoring library into the CI toolchain.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

#: ``(x, y, text)`` in PDF points, origin at the bottom-left of the page.
TextItem = tuple[float, float, str]
#: ``(x1, y1, x2, y2)`` in PDF points for stroking vector lines.
LineItem = tuple[float, float, float, float]

PAGE_WIDTH = 612.0  # US Letter
PAGE_HEIGHT = 792.0

_PAD = (
    b"\x28\xbf\x4e\x5e\x4e\x75\x8a\x41\x64\x00\x4e\x56\xff\xfa\x01\x08"
    b"\x2e\x2e\x00\xb6\xd0\x68\x3e\x80\x2f\x0c\xa9\xfe\x64\x53\x69\x7a"
)


def _rc4(key: bytes, data: bytes) -> bytes:
    """Minimal pure-Python RC4 cipher for PDF revision 2 security handling."""
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) % 256
        s[i], s[j] = s[j], s[i]
    i = j = 0
    out = bytearray()
    for byte in data:
        i = (i + 1) % 256
        j = (j + s[i]) % 256
        s[i], s[j] = s[j], s[i]
        out.append(byte ^ s[(s[i] + s[j]) % 256])
    return bytes(out)


def _escape(text: str) -> str:
    """Escape characters that are special inside a PDF literal string."""
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_pdf(
    pages: Sequence[Sequence[TextItem]],
    font_size: float = 11.0,
    width: float = PAGE_WIDTH,
    height: float = PAGE_HEIGHT,
    lines: Sequence[Sequence[LineItem]] | None = None,
    rotate: int = 0,
) -> bytes:
    """Return the bytes of a PDF with one page per entry in ``pages``.

    Args:
        pages: For each page, the text items to draw at absolute positions.
        font_size: Helvetica size used for every item.
        width: Page width in points.
        height: Page height in points.
        lines: Optional vector lines to draw per page (e.g. table borders).
        rotate: Optional page rotation in degrees (e.g. 0, 90, 180, 270).
    """
    n_pages = len(pages)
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
    rotate_str = f" /Rotate {rotate}" if rotate else ""

    for i, (page_id, items) in enumerate(zip(page_ids, pages)):
        ops: list[str] = []
        if lines and i < len(lines):
            for x1, y1, x2, y2 in lines[i]:
                ops.append(f"{x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S")
        for x, y, t in items:
            ops.append(
                f"BT /F1 {font_size} Tf 1 0 0 1 {x:.2f} {y:.2f} Tm ({_escape(t)}) Tj ET"
            )
        # WinAnsiEncoding is (nearly) cp1252, so bullets and dashes work.
        stream = "\n".join(ops).encode("cp1252")
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}]"
                f"{rotate_str} "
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


def build_encrypted_pdf(
    pages: Sequence[Sequence[TextItem]],
    user_password: str = "s3cret",
    owner_password: str = "owner-secret",
    font_size: float = 11.0,
    width: float = PAGE_WIDTH,
    height: float = PAGE_HEIGHT,
) -> bytes:
    """Return bytes of an encrypted PDF using standard revision 2 security handler."""
    doc_id = b"0123456789abcdef"
    p_val = -4
    p_bytes = (p_val & 0xFFFFFFFF).to_bytes(4, "little")

    u_pwd = (user_password.encode("ascii") + _PAD)[:32]
    o_pwd = (owner_password.encode("ascii") + _PAD)[:32]
    owner_key = hashlib.md5(o_pwd).digest()[:5]
    o_val = _rc4(owner_key, u_pwd)
    user_key = hashlib.md5(u_pwd + o_val + p_bytes + doc_id).digest()[:5]
    u_val = _rc4(user_key, _PAD)

    n_pages = len(pages)
    page_ids = [4 + 2 * i for i in range(n_pages)]
    enc_id = 4 + 2 * n_pages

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
        raw_stream = "\n".join(ops).encode("cp1252")
        content_id = page_id + 1
        obj_key = hashlib.md5(
            user_key + content_id.to_bytes(3, "little") + (0).to_bytes(2, "little")
        ).digest()[:10]
        enc_stream = _rc4(obj_key, raw_stream)
        objects.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] "
                f"/Resources << /Font << /F1 3 0 R >> >> "
                f"/Contents {content_id} 0 R >>"
            ).encode()
        )
        objects.append(
            b"<< /Length %d >>\nstream\n" % len(enc_stream)
            + enc_stream
            + b"\nendstream"
        )

    objects.append(
        (
            f"<< /Filter /Standard /V 1 /R 2 /O <{o_val.hex()}> "
            f"/U <{u_val.hex()}> /P {p_val} >>"
        ).encode()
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
    out += (
        b"trailer\n<< /Size %d /Root 1 0 R /Encrypt %d 0 R /ID [<%s> <%s>] >>\n"
        b"startxref\n%d\n%%%%EOF\n"
        % (
            len(objects) + 1,
            enc_id,
            doc_id.hex().encode(),
            doc_id.hex().encode(),
            xref_at,
        )
    )
    return bytes(out)
