"""Crisp Lucide-style vector SVG icon engine rendered at native HiDPI DPR via PyQt6.QtSvg."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QByteArray, QRectF, Qt
from PyQt6.QtGui import QIcon, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer

# Consistent 24x24 viewBox, 2px stroke width, round linecap/linejoin (UI/UX Pro Max: Zero Emoji Icons)
_SVG_PATHS: dict[str, str] = {
    "play": '<polygon points="6 4 20 12 6 20 6 4" fill="currentColor" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>',
    "stop": '<rect x="5" y="5" width="14" height="14" rx="2.5" fill="currentColor"/>',
    "refresh": (
        '<path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/>'
        '<path d="M3 3v5h5"/>'
        '<path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/>'
        '<path d="M16 16h5v5"/>'
    ),
    "scan": (
        '<path d="M3 7V5a2 2 0 0 1 2-2h2"/>'
        '<path d="M17 3h2a2 2 0 0 1 2 2v2"/>'
        '<path d="M21 17v2a2 2 0 0 1-2 2h-2"/>'
        '<path d="M7 21H5a2 2 0 0 1-2-2v-2"/>'
        '<rect x="7" y="7" width="10" height="10" rx="2"/>'
    ),
    "check-all": (
        '<rect x="3" y="3" width="18" height="18" rx="4"/>'
        '<path d="m8.5 12.5 2.5 2.5 5-5.5"/>'
    ),
    "wallet": (
        '<path d="M19 7V4a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 4h3a1 1 0 0 0 1-1v-2a1 1 0 0 0-1-1"/>'
        '<path d="M3 5v14a2 2 0 0 0 2 2h15a1 1 0 0 0 1-1v-4"/>'
    ),
    "cpu": (
        '<rect x="5" y="5" width="14" height="14" rx="2.5"/>'
        '<rect x="9" y="9" width="6" height="6" rx="1"/>'
        '<path d="M9 1v4M15 1v4M9 19v4M15 19v4M1 9h4M1 15h4M19 9h4M19 15h4"/>'
    ),
    "bolt": '<path d="M13 2 4 14h7l-1 8 9-12h-7l1-8z"/>',
    "key": (
        '<circle cx="7.5" cy="15.5" r="4.5"/>'
        '<path d="m11 12 9-9"/>'
        '<path d="m17 6 3 3"/>'
        '<path d="m14.5 8.5 2.5 2.5"/>'
    ),
    "phone": (
        '<rect x="6" y="2" width="12" height="20" rx="2.5"/>'
        '<path d="M12 18h.01"/>'
    ),
    "film": (
        '<rect x="2" y="4" width="20" height="16" rx="2.5"/>'
        '<path d="M7 4v16M17 4v16M2 9h5M2 15h5M17 9h5M17 15h5"/>'
    ),
    "edit": (
        '<path d="M12 20h9"/>'
        '<path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>'
    ),
    "terminal": (
        '<polyline points="4 17 10 11 4 5"/>'
        '<line x1="12" y1="19" x2="20" y2="19"/>'
    ),
    "focus": (
        '<path d="M15 3h6v6"/>'
        '<path d="M10 14 21 3"/>'
        '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>'
    ),
    "trash": (
        '<path d="M3 6h18"/>'
        '<path d="M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2"/>'
        '<path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/>'
    ),
    "copy": (
        '<rect x="9" y="9" width="13" height="13" rx="2"/>'
        '<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>'
    ),
    "x-circle": (
        '<circle cx="12" cy="12" r="9"/>'
        '<path d="m15 9-6 6M9 9l6 6"/>'
    ),
    "sun": (
        '<circle cx="12" cy="12" r="4"/>'
        '<path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>'
    ),
    "moon": '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>',
    "eye": (
        '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z"/>'
        '<circle cx="12" cy="12" r="3"/>'
    ),
    "eye-off": (
        '<path d="M9.88 9.88a3 3 0 1 0 4.24 4.24"/>'
        '<path d="M10.73 5.08A10.43 10.43 0 0 1 12 5c6.5 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68"/>'
        '<path d="M6.61 6.61A13.526 13.526 0 0 0 2 12s3.5 7 10 7a9.74 9.74 0 0 0 5.39-1.61"/>'
        '<line x1="2" y1="2" x2="22" y2="22"/>'
    ),
    "search": (
        '<circle cx="11" cy="11" r="7"/>'
        '<path d="m21 21-4.3-4.3"/>'
    ),
    "form": (
        '<rect x="4" y="3" width="16" height="18" rx="2.5"/>'
        '<path d="M8 8h8M8 12h8M8 16h5"/>'
    ),
    "gift": (
        '<rect x="3" y="8" width="18" height="4" rx="1"/>'
        '<path d="M12 8v13"/>'
        '<path d="M19 12v7a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-7"/>'
        '<path d="M7.5 8a2.5 2.5 0 0 1 0-5A4.8 8 0 0 1 12 8a4.8 8 0 0 1 4.5-5 2.5 2.5 0 0 1 0 5"/>'
    ),
    "logout": (
        '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/>'
        '<polyline points="16 17 21 12 16 7"/>'
        '<line x1="21" y1="12" x2="9" y2="12"/>'
    ),
    "save": (
        '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2Z"/>'
        '<polyline points="17 21 17 13 7 13 7 21"/>'
        '<polyline points="7 3 7 8 15 8"/>'
    ),
    "layers": (
        '<polygon points="12 2 2 7 12 12 22 7 12 2"/>'
        '<polyline points="2 12 12 17 22 12"/>'
        '<polyline points="2 17 12 22 22 17"/>'
    ),
}

BRAND_MARK_SVG = """
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <defs>
    <linearGradient id="bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#1E293B"/>
      <stop offset="100%" stop-color="#0F172A"/>
    </linearGradient>
    <linearGradient id="em" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#4ADE80"/>
      <stop offset="100%" stop-color="#22C55E"/>
    </linearGradient>
  </defs>
  <rect x="2" y="2" width="60" height="60" rx="15" fill="url(#bg)" stroke="#334155" stroke-width="2.5"/>
  <path d="M16 19 L29 46 L35 46 L48 19 L40.5 19 L32 37.5 L23.5 19 Z" fill="url(#em)"/>
  <circle cx="48" cy="45" r="5" fill="#38BDF8"/>
</svg>
""".strip()


def _wrap_svg(body: str, color: str, stroke_width: float = 2.0) -> bytes:
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'fill="none" stroke="{color}" stroke-width="{stroke_width}" '
        f'stroke-linecap="round" stroke-linejoin="round" color="{color}">'
        f"{body}</svg>"
    )
    return svg.encode("utf-8")


def render_svg_pixmap(svg_bytes: bytes, size: int = 16, dpr: float = 2.0) -> QPixmap:
    """Render SVG bytes into a HiDPI QPixmap so icons never blur at 125%/150%/200% scaling."""
    px = max(1, int(round(size * dpr)))
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(svg_bytes))
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(painter, QRectF(0, 0, px, px))
    painter.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def make_icon(name: str, color: str, size: int = 16, dpr: float = 2.0) -> QIcon:
    body = _SVG_PATHS.get(name, _SVG_PATHS["bolt"])
    pm = render_svg_pixmap(_wrap_svg(body, color), size=size, dpr=dpr)
    return QIcon(pm)


def make_brand_pixmap(size: int = 28, dpr: float = 2.0) -> QPixmap:
    return render_svg_pixmap(BRAND_MARK_SVG.encode("utf-8"), size=size, dpr=dpr)


def make_app_icon() -> QIcon:
    icon = QIcon()
    raw = BRAND_MARK_SVG.encode("utf-8")
    for sz in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(render_svg_pixmap(raw, size=sz, dpr=1.0))
    return icon


def ensure_chrome_svgs(assets_dir: Path) -> dict[str, str]:
    """Ensure crisp vector SVG chrome icons exist for QSS checkboxes, comboboxes, and spinboxes."""
    assets_dir.mkdir(parents=True, exist_ok=True)
    specs = {
        "check_on_dark": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="#052E16" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M3.2 8.4 6.5 11.6 12.8 4.6"/></svg>'
        ),
        "check_on_light": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="#FFFFFF" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M3.2 8.4 6.5 11.6 12.8 4.6"/></svg>'
        ),
        "chevron_down_dark": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="#94A3B8" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="m4 6 4 4 4-4"/></svg>'
        ),
        "chevron_down_light": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="#475569" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="m4 6 4 4 4-4"/></svg>'
        ),
        "chevron_up_dark": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="#94A3B8" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="m4 10 4-4 4 4"/></svg>'
        ),
        "chevron_up_light": (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
            'stroke="#475569" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
            '<path d="m4 10 4-4 4 4"/></svg>'
        ),
    }
    paths: dict[str, str] = {}
    for key, content in specs.items():
        p = assets_dir / f"{key}.svg"
        if not p.exists() or p.read_text(encoding="utf-8") != content:
            p.write_text(content, encoding="utf-8")
        paths[key] = p.resolve().as_posix()
    return paths


def ensure_ico_file(ico_path: Path) -> bool:
    """Generate a crisp multi-resolution Windows .ico file from BRAND_MARK_SVG using Pillow."""
    try:
        from PIL import Image
    except ImportError:
        return False

    ico_path.parent.mkdir(parents=True, exist_ok=True)
    raw = BRAND_MARK_SVG.encode("utf-8")
    # Render master at 256x256 with QtSvg and save multi-size ICO via Pillow
    pm = render_svg_pixmap(raw, size=256, dpr=1.0)
    qimg = pm.toImage().convertToFormat(pm.toImage().Format.Format_RGBA8888)
    buf = qimg.bits()
    buf.setsize(qimg.sizeInBytes())
    pil_img = Image.frombytes("RGBA", (qimg.width(), qimg.height()), bytes(buf), "raw", "RGBA")
    pil_img.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return True
