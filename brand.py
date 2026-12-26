"""The Claude Bridge mark: one drawing for the window, the taskbar, the phone page and the program file.

A suspension bridge on a rounded tile. The normal tile is blue; the alert tile is
amber and tells the user that a reply arrived while they were looking elsewhere.
"""
from __future__ import annotations

TILES = {
    False: {"top": "#3585dc", "bottom": "#1a4c88", "line": "#ffffff", "soft": "#cfe3fa"},
    True: {"top": "#ffd24a", "bottom": "#f0a012", "line": "#17355a", "soft": "#6b4a05"},
}
TEMPLATE = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<defs><linearGradient id="tile" x1="0" y1="0" x2="0" y2="1">'
    '<stop offset="0" stop-color="{top}"/><stop offset="1" stop-color="{bottom}"/></linearGradient></defs>'
    '<rect width="64" height="64" rx="14" fill="url(#tile)"/>'
    '<g fill="none" stroke-linecap="round" stroke-linejoin="round">{hangers}'
    '<path stroke="{line}" stroke-width="{cable}" d="M8 38Q16 35 22 19Q32 43 42 19Q48 35 56 38"/>'
    '<path stroke="{line}" stroke-width="{deck}" d="M22 18V48M42 18V48"/>'
    '<path stroke="{line}" stroke-width="{deck}" d="M8 44H56"/>'
    '</g></svg>'
)
# Drawn first, so the cable and deck sit on top of them.
HANGERS = '<path stroke="{soft}" stroke-width="1.6" d="M27 31.5V44M32 34V44M37 31.5V44M15 33V44M49 33V44"/>'


def icon_svg(alert=False, *, small=False):
    """The mark as SVG. `small` drops the thin hangers and thickens the lines for 16–24 pixel sizes."""
    colours = TILES[bool(alert)]
    return TEMPLATE.format(hangers="" if small else HANGERS.format(**colours),
                           cable="4.4" if small else "3.2", deck="5.6" if small else "4.4", **colours)
