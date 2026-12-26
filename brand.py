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


# Menu and button icons: one line style on a 24-unit grid (1.8 stroke, round ends).
# The desktop menus and the phone page both draw from these paths.
ICONS = {
    "connection": "M9.5 7H7a5 5 0 0 0 0 10h2.5M14.5 7H17a5 5 0 0 1 0 10h-2.5M8.5 12h7",
    "terminal": "M4 5h16a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1ZM7 10l3 2.5L7 15M12.5 15H17",
    "phone": "M8 3h8a1.5 1.5 0 0 1 1.5 1.5v15A1.5 1.5 0 0 1 16 21H8a1.5 1.5 0 0 1-1.5-1.5v-15A1.5 1.5 0 0 1 8 3ZM11 18h2",
    "mic": "M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3ZM5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3M8.5 21h7",
    "sliders": "M4 7h9M19 7h1M4 17h1M11 17h9M16 9.5a2.5 2.5 0 1 0 0-5a2.5 2.5 0 0 0 0 5ZM8 19.5a2.5 2.5 0 1 0 0-5a2.5 2.5 0 0 0 0 5Z",
    "info": "M12 4a8 8 0 1 0 0 16a8 8 0 0 0 0-16ZM12 11v5M12 8h.01",
    "target": "M12 6a6 6 0 1 0 0 12a6 6 0 0 0 0-12ZM12 2v4M12 18v4M2 12h4M18 12h4M12 12h.01",
    "wrench": "M14.7 6.3a4 4 0 0 0-5.3 5.2L4 17l3 3 5.5-5.4a4 4 0 0 0 5.2-5.3l-2.5 2.5-2.5-.6-.6-2.5Z",
    "pulse": "M3 12h4l2.5-6 4 12 2.5-6H21",
    "window": "M5 5h14a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1ZM4 9.5h16M7 7.3h.01M10 7.3h.01",
    "chat-plus": "M5 5h14a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1h-7l-4 3.5V16H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1ZM12 8v5M9.5 10.5h5",
    "chat": "M5 5h14a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1h-7l-4 3.5V16H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1ZM8 9h8M8 12h5",
    "folder": "M3 7a1 1 0 0 1 1-1h5l2 2h9a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1Z",
    "monitor": "M4 5h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1ZM8.5 21h7M12 17v4",
    "monitor-panes": "M4 5h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1ZM8.5 21h7M12 17v4M12 8v6M8 11h8",
    "file-plus": "M7 3h7l4 4v13a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1ZM14 3v4h4M12 11v6M9 14h6",
    "file-text": "M7 3h7l4 4v13a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1ZM14 3v4h4M9 12h6M9 16h6",
    "history": "M4.5 12a7.5 7.5 0 1 0 2.4-5.5M4 4v4h4M12 8v4.5l3 1.5",
    "send": "M21 3 10.5 13.5M21 3l-6.5 18-4-7.5L3 9.5Z",
    "copy": "M9 9h10a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H9a1 1 0 0 1-1-1V10a1 1 0 0 1 1-1ZM5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1",
    "refresh": "M20 7v5h-5M4 17v-5h5M5.6 7a7.5 7.5 0 0 1 12-2L20 8M4 16l2.4 3a7.5 7.5 0 0 0 12-2",
    "pencil": "M4 20l1-4.2L16.3 4.6a2.1 2.1 0 0 1 3 3L8.1 19 4 20ZM14.3 6.6l3 3",
    "paperclip": "m8.5 12.5 6.6-6.6a3.2 3.2 0 0 1 4.5 4.5l-9.2 9.2a5.2 5.2 0 0 1-7.3-7.3l9.2-9.2a2.2 2.2 0 0 1 3.1 3.1l-9.2 9.2a.9.9 0 0 0 1.3 1.3l7.9-7.9",
    "translate": "M4 6h9M8.5 4v2M11 6c-.6 3.6-3 6.4-6.5 8M6.5 10c1 2 2.8 3.6 5 4.4M13 20l4-9 4 9M14.3 17h5.4",
    "contrast": "M12 4a8 8 0 1 0 0 16a8 8 0 0 0 0-16ZM12 4v16M12 8.2h6.9M12 12h8M12 15.8h6.9",
    "bell": "M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15ZM10 20.5a2.2 2.2 0 0 0 4 0",
}


def line_icon_svg(name, colour="#285b91"):
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{}" stroke-width="1.8" '
            'stroke-linecap="round" stroke-linejoin="round"><path d="{}"/></svg>').format(colour, ICONS[name])
