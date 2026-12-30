"""Tiny QR helper. Uses ReportLab's pure-Python QR encoder and renders the module
matrix as an inline SVG string (no image library needed)."""
from reportlab.graphics.barcode import qrencoder

_LEVELS = {
    "L": qrencoder.QRErrorCorrectLevel.L,
    "M": qrencoder.QRErrorCorrectLevel.M,
    "Q": qrencoder.QRErrorCorrectLevel.Q,
    "H": qrencoder.QRErrorCorrectLevel.H,
}


def qr_matrix(text: str, level: str = "M"):
    """Return the QR code as a list of rows of booleans (True = dark module)."""
    qr = qrencoder.QRCode(None, _LEVELS[level])  # version=None -> smallest that fits
    qr.addData(text)
    qr.make()
    n = qr.getModuleCount()
    return [[bool(qr.isDark(r, c)) for c in range(n)] for r in range(n)]


def qr_svg(text: str, level: str = "M", quiet: int = 4, dark: str = "#2c070d",
           light: str = "#ffffff", label: str = "QR ticket") -> str:
    """Return an SVG string for `text`. A 4-module quiet zone keeps scanners happy."""
    m = qr_matrix(text, level)
    n = len(m)
    size = n + quiet * 2
    parts = []
    for r, row in enumerate(m):
        c = 0
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                parts.append(f"M{start + quiet} {r + quiet}h{c - start}v1h-{c - start}z")
            else:
                c += 1
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
        f'shape-rendering="crispEdges" role="img" aria-label="{label}">'
        f'<rect width="{size}" height="{size}" fill="{light}"/>'
        f'<path d="{"".join(parts)}" fill="{dark}"/></svg>'
    )
