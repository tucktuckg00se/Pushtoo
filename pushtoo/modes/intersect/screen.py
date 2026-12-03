"""INTERSECT mode's screens. Runs in the renderer process, from plain panel dicts.

Slice and Chop fill the whole display with the waveform, as Simpler does on Push:
slices in their pad colors, the selected one outlined with handles at its edges,
playheads, and auto-chop markers. The encoders' names and values run along the
bottom as a slim strip, each above its knob.
"""

import cairo

STRIP = 24  # the encoder strip under the waveform


def draw(ctx: cairo.Context, panel: dict, x0: float, width: float, accent) -> None:
    from pushtoo.render import screens as s  # screens imports this module at its end

    if not panel.get("connected"):
        _disconnected(s, ctx, panel, accent)
    elif panel.get("menu"):
        _menu(s, ctx, panel["menu"], accent)
    elif panel.get("browser"):
        _browser(s, ctx, panel["browser"], accent)
    elif panel.get("full"):
        _waveform(s, ctx, panel, accent)
        _strip(s, ctx, panel, accent)
    elif panel.get("info"):
        _info(s, ctx, panel, x0, width, accent)
    else:
        _list(s, ctx, panel, x0, width, accent)


def _disconnected(s, ctx, panel, accent) -> None:
    lines = panel.get("lines", [])
    if lines:
        s._centered(ctx, lines[0], s.WIDTH / 2, 74, s.VALUE, accent, bold=True)
    for i, line in enumerate(lines[1:]):
        s._centered(
            ctx,
            s._fit(ctx, line, s.WIDTH - 32, s.BODY),
            s.WIDTH / 2,
            104 + i * 22,
            s.BODY,
            s._c["text_dim"],
        )


def _waveform(s, ctx, panel, accent) -> None:
    top, bottom = s.BAND + 2, s.HEIGHT - s.BAND - STRIP - 2
    mid, half = (top + bottom) / 2, (bottom - top) / 2
    start, length = panel["view_start"], max(1, panel["view_len"])
    width = s.WIDTH

    def x_of(frame: int) -> float:
        return (frame - start) / length * width

    # Slice regions behind the waveform, the selected one brighter.
    for sl in panel["slices"]:
        x1, x2 = max(0.0, x_of(sl["start"])), min(width, x_of(sl["end"]))
        color = s._c.get(sl["color"], accent)
        ctx.set_source_rgba(*color, 0.32 if sl["selected"] else 0.14)
        ctx.rectangle(x1, top, max(1.0, x2 - x1), bottom - top)
        ctx.fill()

    peaks = panel.get("peaks")
    if peaks:
        ctx.set_source_rgb(*s._c.get("ix_waveform", s._c["text"]))
        ctx.set_line_width(1)
        for x in range(min(width, len(peaks) // 2)):
            lo = int.from_bytes(peaks[2 * x : 2 * x + 1], "little", signed=True) / 127
            hi = int.from_bytes(peaks[2 * x + 1 : 2 * x + 2], "little", signed=True) / 127
            ctx.move_to(x + 0.5, mid - hi * half)
            ctx.line_to(x + 0.5, mid - lo * half + 1)
        ctx.stroke()
    else:
        ctx.set_source_rgb(*s._c["track"])
        ctx.rectangle(0, mid, width, 1)
        ctx.fill()

    # Boundaries and numbers; the selected slice gets handles on both edges.
    for sl in panel["slices"]:
        color = s._c.get(sl["color"], accent)
        for frame in (sl["start"], sl["end"]):
            x = x_of(frame)
            if 0 <= x <= width:
                ctx.set_source_rgb(*color)
                ctx.rectangle(
                    x - (1.5 if sl["selected"] else 0.5),
                    top,
                    3 if sl["selected"] else 1,
                    bottom - top,
                )
                ctx.fill()
        label_x = max(2.0, x_of(sl["start"]) + 3)
        if label_x < width - 12:
            s._text(ctx, str(sl["number"]), label_x, top + 12, s.SMALL, color, bold=sl["selected"])
        if sl["selected"]:
            for frame in (sl["start"], sl["end"]):
                x = x_of(frame)
                if 0 <= x <= width:
                    ctx.set_source_rgb(*accent)
                    ctx.rectangle(x - 4, bottom - 8, 8, 8)
                    ctx.fill()

    # Auto-chop markers, dashed.
    if panel.get("chop"):
        ctx.set_source_rgb(*accent)
        ctx.set_line_width(1.5)
        ctx.set_dash([4, 3])
        for frame in panel["chop"]:
            x = x_of(frame)
            if 0 <= x <= width:
                ctx.move_to(x, top)
                ctx.line_to(x, bottom)
        ctx.stroke()
        ctx.set_dash([])

    for frame in panel.get("playheads", []):
        x = x_of(frame)
        if 0 <= x <= width:
            ctx.set_source_rgb(*s._c["text"])
            ctx.rectangle(x, top, 1.5, bottom - top)
            ctx.fill()
    if panel.get("lazy") and panel.get("chop_pos", -1) >= 0:
        x = x_of(panel["chop_pos"])
        if 0 <= x <= width:
            ctx.set_source_rgb(*accent)
            ctx.rectangle(x - 1, top, 2, bottom - top)
            ctx.fill()

    # Titles over the waveform's top corners.
    title = panel.get("title", "")
    if panel.get("track"):
        title = f"{panel['track']} · {title}" if title else panel["track"]
    count = panel.get("slice_count", 0)
    title = f"{title} · {count} slice{'' if count == 1 else 's'}"
    if panel.get("analyzing"):
        title = f"{title} · detecting…"
    elif panel.get("lazy"):
        title = f"{title} · LAZY CHOP: play pads to cut"
    s._text(
        ctx,
        s._fit(ctx, title, width / 2, s.SMALL),
        6,
        s.HEIGHT - s.BAND - STRIP - 6,
        s.SMALL,
        s._c["text_dim"],
    )
    if panel.get("status"):
        warning = s._c.get("ix_color5", s._c["mute"])
        color = warning if panel.get("status_warning") else s._c["text_dim"]
        status = s._fit(ctx, panel["status"], width / 2 - 12, s.SMALL)
        s._font(ctx, s.SMALL, False)
        s._text(
            ctx, status, width - 6 - ctx.text_extents(status).x_advance, top + 12, s.SMALL, color
        )


def _strip(s, ctx, panel, accent) -> None:
    """Each encoder's name and value in one line above it."""
    y = s.HEIGHT - s.BAND - 7
    ctx.set_source_rgb(*s._c["line"])
    ctx.rectangle(0, s.HEIGHT - s.BAND - STRIP, s.WIDTH, 1)
    ctx.fill()
    for col, control in enumerate(panel.get("controls") or []):
        if control is None:
            continue
        x = col * s.COLUMN + 6
        touched = col == panel.get("touched")
        name = s._fit(ctx, control["name"], 46, s.SMALL)
        s._text(ctx, name, x, y, s.SMALL, s._c["text"] if touched else s._c["text_dim"])
        value_color = accent if touched else s._c.get(control.get("color") or "text", s._c["text"])
        value = s._fit(ctx, control["text"], s.COLUMN - 58, s.LABEL, True)
        s._text(ctx, value, x + 50, y, s.LABEL, value_color, bold=True)


def _info(s, ctx, panel, x0, width, accent) -> None:
    """Parameter pages: SAMPLE or SLICE n, large, in its colour, so it's plain which one
    the knobs change."""
    color = s._c.get(panel.get("scope_color", ""), accent)
    ctx.set_source_rgb(*color)
    ctx.rectangle(x0 + 8, s.BAND + 8, 4, s.HEIGHT - 2 * s.BAND - 16)
    ctx.fill()
    scope = s._fit(ctx, panel.get("scope", ""), width - 40, s.HEADING, True)
    s._text(ctx, scope, x0 + 22, 62, s.HEADING, color, True)
    for i, line in enumerate(line for line in panel["info"] if line):
        line = s._fit(ctx, line, width - 40, s.SMALL)
        s._text(ctx, line, x0 + 22, 86 + i * 17, s.SMALL, s._c["text_dim"])
    if panel.get("status_warning") and panel.get("status"):  # why a button did nothing
        warning = s._c.get("ix_color5", s._c["mute"])
        status = s._fit(ctx, panel["status"], width - 40, s.SMALL)
        s._text(ctx, status, x0 + 22, 38, s.SMALL, warning)


def _menu(s, ctx, menu: dict, accent) -> None:
    """The plugin's popups (SET BPM's lengths, RESEQ's root note): a title, the choices in
    a row with the current one filled, and what the controls do."""
    s._text(ctx, s._fit(ctx, menu["title"], s.WIDTH - 32, s.LABEL), 16, 50, s.LABEL, s._c["text"])
    items = menu["items"]
    cell = min(s.WIDTH / max(1, len(items)), 160)
    x0 = (s.WIDTH - cell * len(items)) / 2
    for i, item in enumerate(items):
        x = x0 + i * cell
        selected = i == menu["selected"]
        if selected:
            ctx.set_source_rgb(*accent)
            ctx.rectangle(x + 3, 66, cell - 6, 34)
            ctx.fill()
        color = s._c["background"] if selected else s._c["text_dim"]
        label = s._fit(ctx, item, cell - 10, s.LABEL, selected)
        s._centered(ctx, label, x + cell / 2, 89, s.LABEL, color, selected)
    hint = s._fit(ctx, menu.get("hint", ""), s.WIDTH - 32, s.SMALL)
    s._text(ctx, hint, 16, 124, s.SMALL, s._c["text_dim"])


def _browser(s, ctx, columns: list, accent) -> None:
    """Live-style columns: parent, current folder (the active one), what's inside the
    highlighted folder. Small type, so a folder shows seven rows at once."""
    top, row, size = s.BAND + 6, 15, s.SMALL
    widths = {1: [s.WIDTH], 2: [400, 560], 3: [260, 400, 300]}[min(3, len(columns))]
    x = 0.0
    for col, width in zip(columns, widths, strict=False):
        if x > 0:
            ctx.set_source_rgb(*s._c["line"])
            ctx.rectangle(x, s.BAND, 1, s.HEIGHT - 2 * s.BAND)
            ctx.fill()
        title_color = accent if col.get("active") else s._c["text_dim"]
        s._text(
            ctx,
            s._fit(ctx, col["title"], width - 20, size, True),
            x + 10,
            top + 8,
            size,
            title_color,
            True,
        )
        if "lines" in col:  # a file: what it is and what the buttons will do
            for i, line in enumerate(col["lines"]):
                s._text(
                    ctx,
                    s._fit(ctx, line, width - 20, size),
                    x + 10,
                    top + 30 + i * row,
                    size,
                    s._c["text_dim"],
                )
        else:
            for i, name in enumerate(col["names"]):
                y = top + 26 + i * row
                if i == col["selected"]:
                    if col.get("active"):
                        ctx.set_source_rgb(*accent)
                        ctx.rectangle(x + 4, y - 11, width - 8, row)
                        ctx.fill()
                        color = s._c["background"]
                    else:
                        color = accent
                else:
                    color = s._c["text"] if col.get("active") else s._c["text_dim"]
                bold = i == col["selected"]
                s._text(
                    ctx, s._fit(ctx, name, width - 24, size, bold), x + 10, y, size, color, bold
                )
            if not col["names"]:
                s._text(ctx, "Empty", x + 10, top + 26, size, s._c["text_dim"])
            if col.get("more_below"):
                s._text(ctx, "…", x + width - 18, s.HEIGHT - s.BAND - 6, size, s._c["text_dim"])
        x += width


def _list(s, ctx, panel, x0, width, accent) -> None:
    """Samples and Browse: the list around the selection, like Pushtoo's own Browse."""
    heading = panel.get("folder") or panel.get("title") or ""
    s._text(ctx, s._fit(ctx, heading, width - 32, s.LABEL), x0 + 16, 44, s.LABEL, s._c["text_dim"])
    names, selected = panel.get("list", []), panel.get("selected", -1)
    if not names:
        s._text(ctx, "Nothing here", x0 + 16, 88, s.VALUE, s._c["text"])
    for offset in (-1, 0, 1):
        i = selected + offset
        if 0 <= i < len(names):
            color = accent if offset == 0 else s._c["text_dim"]
            label = s._fit(ctx, names[i], width - 32, s.VALUE, offset == 0)
            s._text(ctx, label, x0 + 16, 88 + offset * 26, s.VALUE, color, bold=offset == 0)
    footer = ""
    if panel.get("stems"):
        footer = f"Stems: {panel['stems']} {panel.get('stems_progress', 0) * 100:.0f}%"
    elif panel.get("audition") and panel["audition"] not in ("idle", "stopped"):
        footer = f"Preview: {panel['audition']}"
    if footer:
        s._text(
            ctx, s._fit(ctx, footer, width - 32, s.BODY), x0 + 16, 130, s.BODY, s._c["text_dim"]
        )
