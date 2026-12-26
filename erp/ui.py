"""Small helpers that turn data into safe HTML."""
from datetime import date
from html import escape
from urllib.parse import urlencode

LABELS = {  # status -> (words shown, tone)
    "open": ("Open", "info"), "partial": ("Partial", "warn"), "shipped": ("Shipped", "good"), "cancelled": ("Cancelled", "mute"),
    "draft": ("Draft", "mute"), "approved": ("Approved", "info"), "received": ("Received", "good"),
    "pending": ("Pending", "mute"), "matched": ("Approved to pay", "info"), "void": ("Void", "mute"), "closed": ("Closed early", "mute"), "disputed": ("Disputed", "bad"), "paid": ("Paid", "good"),
    "out": ("None available", "bad"), "reorder": ("Reorder", "warn"), "expedite": ("Runs out first", "bad"), "low": ("Low, more coming", "info"), "ok": ("OK", "good"),
    "planned": ("Planned", "mute"), "released": ("Started", "info"), "in_progress": ("In progress", "info"), "completed": ("Completed", "good"),
    "waiting": ("Waiting for goods", "info"), "profit": ("Highest profit", "good"), "value": ("Lowest cost per unit", "info"), "best": ("Best service", "info"), "inside": ("Inside", "good"), "outside": ("Outside", "warn"),
    "short": ("Material short", "bad"), "short_week": ("Short", "bad"), "below": ("Below safety stock", "warn"), "ready": ("Ready", "good"), "over": ("Over capacity", "bad"), "late": ("Late", "bad"), "mismatch": ("Does not match", "bad"),
}
UNITS = {"pair": "pairs", "each": "units", "set": "sets", "kit": "kits", "sqft": "sq ft", "yard": "yards", "cone": "cones", "lb": "lb"}
ICONS = {"good": "✓", "warn": "!", "bad": "✕", "info": "•", "mute": "–"}


def e(value):
    return escape(str(value), quote=True)


def pill(status):
    text, tone = LABELS.get(status, (status, "mute"))
    return f'<span class="pill {tone}"><span aria-hidden="true">{ICONS[tone]}</span> {e(text)}</span>'


def num(n, digits=0):
    if n is None:
        return "–"
    if digits == 0 and abs(n - round(n)) > 0.005:
        digits = 2
    return f"{n:,.{digits}f}"


def money(n, digits=0):
    return "–" if n is None else f"-${-n:,.{digits}f}" if n < 0 else f"${n:,.{digits}f}"


def compact(n):
    for size, unit in ((1e6, "M"), (1e3, "K")):
        if abs(n) >= size:
            return f"${n / size:,.2f}{unit}" if unit == "M" else f"${n / size:,.0f}{unit}"
    return f"${n:,.0f}"


def day(iso):
    if not iso:
        return "–"
    d = date.fromisoformat(iso)
    return f"{d:%b}\u00a0{d.day}, {d.year}".replace(" ", "\u00a0")   # keep dates on one line


def month(label):
    return f"{date.fromisoformat(label + '-01'):%b %Y}"


def plain(n):
    """A number for an input box: no commas, at most two decimals."""
    return f"{n:.2f}".rstrip("0").rstrip(".")


def link(url, text, cls=""):
    return f'<a class="{cls}" href="{e(url)}">{e(text)}</a>'


def table(caption, heads, rows, *, empty="Nothing to show.", sortable=False, hide_caption=True):
    """heads: 'Name' for text or '#Name' for numbers. rows: lists of ready-made HTML cells,
    or (sort_value, html) pairs when the shown text does not sort correctly by itself."""
    if not rows:
        return f'<p class="empty">{e(empty)}</p>'
    right = [h.startswith("#") for h in heads]
    names = [h.lstrip("#") for h in heads]
    out = [f'<div class="scroll" tabindex="0" role="region" aria-label="{e(caption)}"><table{" data-sortable" if sortable else ""}>'
           f'<caption{" class=sr" if hide_caption else ""}>{e(caption)}</caption><thead><tr>']
    out += [f'<th scope="col"{" class=r" if r else ""}>{e(h)}</th>' for h, r in zip(names, right)]
    out.append("</tr></thead><tbody>")
    for cells in rows:
        out.append("<tr>")
        for c, r, name in zip(cells, right, names):
            sort, html = c if isinstance(c, tuple) else (None, c)
            attrs = (' class="r"' if r else "") + (f' data-sort="{e(sort)}"' if sort is not None else "")
            out.append(f'<td{attrs} data-label="{e(name)}">{html}</td>')
        out.append("</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def tile(label, value, note="", href=""):
    body = f'<span class="tile-label">{e(label)}</span><strong>{e(value)}</strong><span class="tile-note">{e(note)}</span>'
    return f'<a class="tile" href="{e(href)}">{body}</a>' if href else f'<div class="tile">{body}</div>'


def options(pairs, chosen):
    return "".join(f'<option value="{e(v)}"{" selected" if str(v) == str(chosen) else ""}>{e(t)}</option>' for v, t in pairs)


def tabs(base, pairs, chosen, **keep):
    keep = {k: v for k, v in keep.items() if v}
    links = []
    for value, text in pairs:
        query = urlencode({**({"status": value} if value else {}), **keep})
        links.append(f'<a href="{e(base + ("?" + query if query else ""))}"{" aria-current=page" if value == chosen else ""}>{e(text)}</a>')
    return f'<nav class="tabs" aria-label="Filter by status">{"".join(links)}</nav>'


def chart(kind, title, note, points, fmt, top, ticks, bottom=0):
    """A one-series chart as SVG. points: [(label, value)]. kind: 'line' or 'bar'."""
    W, H, L, R, T, B = 640, 240, 58, 16, 16, 30
    pw, ph, n = W - L - R, H - T - B, max(len(points), 1)
    x = lambda i: L + pw * (i + 0.5) / n
    y = lambda v: T + ph * (1 - (v - bottom) / (top - bottom))
    svg = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{e(title)}. The numbers are in the table below.">']
    for t in ticks:
        svg.append(f'<line class="{"axis" if t == bottom else "grid"}" x1="{L}" x2="{W - R}" y1="{y(t):.1f}" y2="{y(t):.1f}"/>'
                   f'<text x="{L - 8}" y="{y(t) + 4:.1f}" text-anchor="end">{e(fmt(t))}</text>')
    for i, (label, _) in enumerate(points):
        if i % (12 if n > 36 else 4) == 0:             # one label a year when there are many months
            svg.append(f'<text x="{x(i):.1f}" y="{H - 8}" text-anchor="middle">{e(month(label))}</text>')
    if kind == "line" and points:
        path = " ".join(f'{"M" if i == 0 else "L"}{x(i):.1f},{y(v):.1f}' for i, (_, v) in enumerate(points))
        svg.append(f'<path class="line" d="{path}"/>')
        low = min(range(n), key=lambda i: points[i][1])
        for i in {low, n - 1}:
            svg.append(f'<circle class="dot" cx="{x(i):.1f}" cy="{y(points[i][1]):.1f}" r="4"/>')
        svg.append(f'<text class="value" x="{x(low):.1f}" y="{y(points[low][1]) + 18:.1f}" text-anchor="middle">{e(fmt(points[low][1]))}</text>')
    for i, (label, v) in enumerate(points):
        if kind == "bar":
            w, h = min(24, pw / n - 4), max(y(bottom) - y(v), 0.1)
            r = min(4, h)
            x0, y0, yb = x(i) - w / 2, y(v), y(bottom)
            svg.append(f'<path class="bar" d="M{x0:.1f},{yb:.1f}V{y0 + r:.1f}Q{x0:.1f},{y0:.1f} {x0 + r:.1f},{y0:.1f}H{x0 + w - r:.1f}'
                       f'Q{x0 + w:.1f},{y0:.1f} {x0 + w:.1f},{y0 + r:.1f}V{yb:.1f}Z"/>')
        svg.append(f'<rect class="hit" x="{x(i) - pw / n / 2:.1f}" y="{T}" width="{pw / n:.1f}" height="{ph}" '
                   f'data-tip="{e(month(label))}: {e(fmt(v))}" data-x="{x(i):.1f}" data-y="{y(v):.1f}"/>')
    svg.append("</svg>")
    data = table(title, ["Month", "#Value"], [[e(month(a)), e(fmt(b))] for a, b in points])
    return (f'<section class="card chart"><h2>{e(title)}</h2><p class="note">{e(note)}</p><div class="plot" tabindex="0" role="region" aria-label="{e(title)} chart">{"".join(svg)}'
            f'<div class="tip" hidden></div></div><details><summary>Show the numbers</summary>{data}</details></section>')


def lines(title, note, labels, series, fmt, top, ticks, bottom=0, shade=None, x_title=""):
    """Several lines on one chart. series: [(name, css class, values)]. shade: (first, last, words) marks a stretch of weeks."""
    W, H, L, R, T, B = 1000, 300, 58, 16, 26, 46
    pw, ph, n = W - L - R, H - T - B, max(len(labels), 1)
    x = lambda i: L + pw * (i + 0.5) / n
    y = lambda v: T + ph * (1 - (max(bottom, min(top, v)) - bottom) / (top - bottom))
    svg = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{e(title)}. The numbers are in the table below.">']
    if shade:
        a, b, words = shade
        svg.append(f'<rect class="shade" x="{L + pw * a / n:.1f}" y="{T}" width="{pw * (b - a) / n:.1f}" height="{ph}"/>'
                   f'<text x="{min(L + pw * a / n, W - R - 150):.1f}" y="{T - 9}">{e(words)}</text>')
    for t in ticks:
        svg.append(f'<line class="{"axis" if t == bottom else "grid"}" x1="{L}" x2="{W - R}" y1="{y(t):.1f}" y2="{y(t):.1f}"/>'
                   f'<text x="{L - 8}" y="{y(t) + 4:.1f}" text-anchor="end">{e(fmt(t))}</text>')
    for i, label in enumerate(labels):
        if i % 4 == 0:
            svg.append(f'<text x="{x(i):.1f}" y="{H - 24}" text-anchor="middle">{e(label)}</text>')
    svg.append(f'<text x="{L + pw / 2:.1f}" y="{H - 5}" text-anchor="middle">{e(x_title)}</text>')
    for _, cls, values in series:
        svg.append(f'<path class="line {cls}" d="{" ".join(("M" if i == 0 else "L") + f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(values))}"/>')
    for i, label in enumerate(labels):
        tip = f"Week of {label}: " + ", ".join(f"{name} {fmt(values[i])}" for name, _, values in series)
        svg.append(f'<rect class="hit" x="{L + pw * i / n:.1f}" y="{T}" width="{pw / n:.1f}" height="{ph}" data-tip="{e(tip)}" data-x="{x(i):.1f}" data-y="{min(y(v[i]) for _, _, v in series):.1f}"/>')
    svg.append("</svg>")
    legend = "".join(f'<li><svg viewBox="0 0 28 8" aria-hidden="true"><path class="line {cls}" d="M1,4H27"/></svg>{e(name)}</li>' for name, cls, _ in series)
    data = table(title, ["Week of", *["#" + name for name, _, _ in series]], [[e(label), *[e(fmt(v[i])) for _, _, v in series]] for i, label in enumerate(labels)])
    return (f'<section class="card chart"><h2>{e(title)}</h2><p class="note">{e(note)}</p><ul class="legend">{legend}</ul>'
            f'<div class="plot" data-from-start tabindex="0" role="region" aria-label="{e(title)} chart">{"".join(svg)}<div class="tip" hidden></div></div>'
            f'<details><summary>Show the numbers</summary>{data}</details></section>')
