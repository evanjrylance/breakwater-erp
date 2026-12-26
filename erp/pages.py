"""One function per screen. Each returns (page title, HTML)."""
import csv
import io
import json
import math
import uuid
from datetime import date, timedelta
from urllib.parse import quote, urlencode

from . import mrp, reports, service, twin
from .db import ROOT, TODAY, days_from_today, today
from .service import RuleError
from .ui import LABELS, UNITS, chart, compact, day, e, lines, link, money, num, options, pill, plain, table, tabs, tile

po_link = lambda n: link(f"/purchasing/{n}", f"PO-{n}", "id")
wo_link = lambda n: link(f"/production/{n}", f"WO-{n}", "id")
so_link = lambda n: link(f"/sales/{n}", f"SO-{n}", "id")
item_link = lambda i, text=None: link(f"/inventory/{quote(i)}", text or i, "" if text else "id")
HOW = {"make": "Make", "buy": "Buy"}
TYPES = {"finished": "Products", "subassembly": "Subassemblies", "component": "Materials"}


def head(title, sub="", actions="", back=""):
    crumb = f'<p class="crumb">{link(*back)}</p>' if back else ""
    return f'{crumb}<header class="page"><div><h1>{e(title)}</h1><p class="note">{sub}</p></div><div class="actions">{actions}</div></header>'


def form(action, body, cls="", confirm=""):
    """Every form carries a one-time token, so a double click cannot repeat the action."""
    ask = f' data-confirm="{e(confirm)}"' if confirm else ""
    return f'<form method="post" action="{e(action)}" class="{cls}"{ask}><input type="hidden" name="token" value="{uuid.uuid4().hex}">{body}</form>'


def button(action, text, cls="", confirm="", **fields):
    hidden = "".join(f'<input type="hidden" name="{e(k)}" value="{e(v)}">' for k, v in fields.items())
    return form(action, f'{hidden}<button class="{cls}">{e(text)}</button>', "inline", confirm)


def card(title, body, note="", cls=""):
    return f'<section class="card {cls}"><h2>{e(title)}</h2>{f"<p class=note>{e(note)}</p>" if note else ""}{body}</section>'


def facts(pairs):
    return '<dl class="facts">' + "".join(f"<div><dt>{e(k)}</dt><dd>{v}</dd></div>" for k, v in pairs) + "</dl>"


def paged(base, query, total, size=100, **keep):
    """Page links for a long list. Returns (first row, last row, links)."""
    pages = max(1, math.ceil(total / size))
    text = query.get("page", "1")
    page = min(max(1, int(text)), pages) if text.isascii() and text.isdecimal() and len(text) < 9 else 1
    turn = lambda n, words: link(f"{base}?" + urlencode({**{k: v for k, v in keep.items() if v}, "page": n}), words, "button")
    links = (f'<nav class="pager" aria-label="Pages">{turn(page - 1, "Newer") if page > 1 else ""}<span>Page {page:,} of {pages:,}</span>'
             f'{turn(page + 1, "Older") if page < pages else ""}</nav>') if pages > 1 else ""
    return (page - 1) * size, page * size, links


# ---------------------------------------------------------------- Dashboard
def first(rows, limit, url):
    """A 'See all' link when a dashboard list is cut short."""
    return link(url, f"See all {len(rows)}", "more") if len(rows) > limit else ""


def dashboard(con, q):
    inv = reports.inventory(con)
    act = sorted((r for r in inv if r["health"] in reports.NEEDS_ACTION), key=lambda r: r["days_left"] or 0)
    sales, late_pos, wrong = reports.open_sales(con), reports.purchase_orders(con, "late"), reports.invoices(con, "mismatch")
    late_so, late_count = reports.sales_orders(con, "late", size=6)
    now = reports.on_time_between(con, days_from_today(-30), today())
    before = reports.on_time_between(con, days_from_today(-60), days_from_today(-30))
    score = reports.supplier_scorecard(con)
    top, spend = score[0], sum(s["spend"] or 0 for s in score)
    tiles = "".join([
        tile("Shipped on time, last 30 days", "–" if now is None else f"{now:.1f}%", "" if before is None else f"{before:.1f}% in the 30 days before"),
        tile("Open customer orders", f"{sales['orders']:,}", f"{money(sales['value'])} to ship, {sales['late']} late", "/sales?status=active"),
        tile("Items needing action", len(act), f"of {len(inv)} items", "/inventory?health=act"),
        tile("Late supplier orders", len(late_pos), "past the due date", "/purchasing?status=late"),
        tile("Overbilling to question", money(sum(v["overbilled"] for v in wrong)), f"on {len(wrong)} unpaid invoices", "/invoices?status=mismatch"),
        tile("Share of spend, top supplier", f"{(top['spend'] or 0) / spend:.0%}" if spend else "–",
             f"{top['name']}, {top['on_time'] or 0:.0f}% on time", "/suppliers"),
    ])
    todo = card("Act on these items first", table("Items needing action", ["Item", "How", "#Available", "#Days left", "Status"],
                [[item_link(r["item_id"], r["name"]), HOW[r["source"]], num(r["available"]), num(r["days_left"], 1), pill(r["health"])] for r in act[:8]],
                empty="Nothing needs action.") + first(act, 8, "/inventory?health=act"),
                "Shortest supply first. “Runs out first” means stock will be gone before the next delivery. Use Planning to schedule the items marked Make.")
    tour = card("Try it in five minutes", "<ol>"
                f"<li>{item_link('ROP-SPD', 'Jump ropes')} are running low. Order more, approve the order, then receive it with a few rejects.</li>"
                f"<li>{link('/planning', 'The production plan')} shows leather running short in January. See why, and which supplier can help.</li>"
                f"<li>{item_link('RM-PU', 'Synthetic leather')} will run out before the next delivery. See which order is late.</li>"
                f"<li>A supplier billed too much. {link('/invoices?status=mismatch', 'Find the invoice')}, then get it corrected and paid.</li>"
                f"<li>What if the port closes for a month? {link('/twin', 'Ask the digital twin')} which response is worth paying for.</li></ol>"
                '<p class="note">Reset demo data, in the menu, puts everything back.</p>')
    late = card("Late customer orders", table("Late customer orders", ["Order", "Customer", "Promised"],
                [[so_link(r["so_id"]), e(r["customer"]), day(r["promised_date"])] for r in late_so], empty="No customer orders are late.") +
                (link("/sales?status=late", f"See all {late_count}", "more") if late_count > 6 else ""))
    pos = card("Late supplier orders", table("Late supplier orders", ["Order", "Supplier", "Due"],
               [[po_link(r["po_id"]), e(r["supplier"]), day(r["due"])] for r in late_pos[:6]], empty="No supplier orders are late.") + first(late_pos, 6, "/purchasing?status=late"))
    bills = card("Invoices to question", table("Unpaid invoices that do not match", ["Invoice", "Supplier", "#Overbilled"],
                 [[link(f"/purchasing/{v['po_id']}", f"INV-{v['invoice_id']}", "id"), e(v["supplier"]), money(v["overbilled"], 2)] for v in wrong[:5]],
                 empty="Every unpaid invoice matches.") + first(wrong, 5, "/invoices?status=mismatch"))
    on_time, revenue = reports.on_time_by_month(con), reports.revenue_by_month(con)
    step = 200_000
    ceiling = max(1, math.ceil(max((r["revenue"] for r in revenue), default=1) / step)) * step
    charts = chart("line", "Orders shipped on time, by month", "Share shipped by the promised date, by month ordered",
                   [(r["label"], r["pct"]) for r in on_time], lambda v: f"{v:.0f}%", 100, range(0, 101, 25)) + \
        chart("bar", "Sales by month", "Value of orders placed, excluding cancelled. The current month is not finished.",
              [(r["label"], r["revenue"]) for r in revenue], compact, ceiling, range(0, ceiling + 1, step))
    return "Dashboard", head("Dashboard", "What needs attention today") + f'<div class="tiles">{tiles}</div>' \
        f'<div class="two"><div>{todo}{tour}</div><div>{late}{pos}{bills}</div></div><div class="two">{charts}</div>'


# ---------------------------------------------------------------- Inventory
def suggested_order(con, r, supplier=None):
    """The shortage, raised to the supplier's minimum order for items we buy."""
    need = math.ceil(r["suggested"])
    if not need or r["source"] == "make":
        return need
    offer = con.execute("SELECT min_order_qty FROM supplier_items WHERE item_id = ? AND (supplier_id = ? OR (? IS NULL AND is_primary = 1))",
                        (r["item_id"], supplier, supplier)).fetchone()
    return max(need, int(offer[0])) if offer else need


def inventory(con, q):
    kind, health, search = q.get("type", ""), q.get("health", ""), q.get("q", "").strip()
    rows = reports.filter_inventory(reports.inventory(con), q)
    body = [[item_link(r["item_id"]), e(r["name"]), pill(r["health"]), (r["on_hand"], num(r["on_hand"])), (r["promised"], num(r["promised"])), (r["available"], num(r["available"])),
             (r["on_order"], num(r["on_order"])), (r["days_left"] if r["days_left"] is not None else 1e9, num(r["days_left"], 1)),
             (r["reorder_point"], num(round(r["reorder_point"]))), (r["value"], money(r["value"]))] for r in rows]
    filters = (f'<form class="filters" method="get"><label>Search <input type="search" name="q" value="{e(search)}" placeholder="Item or name"></label>'
               f'<label>Type <select name="type">{options([("", "All types"), *TYPES.items()], kind)}</select></label>'
               f'<label>Status <select name="health">{options([("", "Any status"), ("act", "Needs action"), *((k, LABELS[k][0]) for k in ("out", "expedite", "reorder", "low", "ok"))], health)}</select></label>'
               f'<button>Apply</button></form>')
    export = link("/inventory.csv?" + urlencode({k: v for k, v in (("q", search), ("type", kind), ("health", health)) if v}), "Download for Excel", "button")
    legend = ('<details class="card help"><summary>How these numbers work</summary><ul><li><b>Available</b> is on hand at both sites, minus what customers have been promised.</li>'
              '<li><b>Incoming</b> is on approved purchase orders and open work orders.</li>'
              '<li><b>Days left</b> is how long available stock lasts: against the forecast for products, or at the average rate of the last 90 days for materials.</li>'
              '<li><b>Reorder point</b> is expected use during the lead time plus the safety stock days. <b>Reorder</b> means available plus incoming is below it.</li>'
              '<li><b>Runs out first</b> means a purchased item will be gone before its next delivery. Late deliveries are not counted on.</li>'
              '<li>These statuses are a quick check of totals. <b>Planning</b> looks week by week, so it can find a shortage in an item marked OK.</li>'
              '<li><b>Value</b> uses standard cost: list material prices plus direct labor. Work in progress is not included.</li></ul></details>')
    return "Inventory", head("Inventory", f"{len(rows)} items, {money(sum(r['value'] for r in rows))} at standard cost", export) + filters + \
        card("Stock by item", table("Stock by item", ["Item", "Name", "Status", "#On hand", "#Promised", "#Available", "#Incoming", "#Days left", "#Reorder point", "#Value"],
                                    body, sortable=True, empty="No items match these filters.")) + legend


def inventory_csv(con, q):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["item_id", "name", "type", "unit", "at_plant", "at_dc", "on_hand", "promised", "available", "incoming", "next_due",
                "daily_use", "days_left", "reorder_point", "unit_cost", "value", "status"])
    for r in reports.filter_inventory(reports.inventory(con), q):
        w.writerow([r["item_id"], r["name"], r["item_type"], r["uom"], r["at_plant"], r["at_dc"], r["on_hand"], r["promised"], r["available"],
                    r["on_order"], r["next_due"] or "", round(r["daily_use"], 2), "" if r["days_left"] is None else round(r["days_left"], 1),
                    round(r["reorder_point"]), round(r["cost"], 2), round(r["value"], 2), LABELS[r["health"]][0]])
    return out.getvalue()


MOVES = {"opening": "Opening balance", "po_receipt": "Received from supplier", "wo_issue": "Used in production", "wo_completion": "Finished production",
         "transfer": "Moved between warehouses", "so_shipment": "Shipped to customer", "adjustment": "Stock count"}


def reference(ref):
    ref = ref or ""
    for prefix, fn in (("PO-", po_link), ("SO-", so_link), ("WO-", wo_link)):
        if ref.startswith(prefix) and ref[3:].isdigit():
            return fn(int(ref[3:]))
    return e(ref)


def item_advice(con, r, need):
    """Plain-language next steps for one item. Returns ready-made HTML sentences."""
    advice = []
    incoming = reports.all_rows(con, f"SELECT p.po_id, l.due_date {reports.OPEN_PO_LINES} AND l.item_id = ? ORDER BY l.due_date", (r["item_id"],))
    late = [p for p in incoming if p["due_date"] < today()]
    if r["health"] == "expedite":
        text = f"Stock lasts about {num(r['days_left'], 1)} days"
        text += f", but the next delivery is due in {(date.fromisoformat(r['next_due']) - TODAY).days} days." if r["next_due"] else ", and every delivery on order is already late."
        advice.append(text + (f" Chase the late order first: {', '.join(po_link(p['po_id']) for p in late)}." if late else " Ask the supplier to ship sooner."))
    if need and r["source"] == "buy":
        text = f"Available and incoming stock are {num(math.ceil(r['suggested']))} below the reorder point. Order {num(need)}."
        advice.append(text + (" That is the supplier's minimum order." if need > math.ceil(r["suggested"]) else ""))
    if need and r["source"] == "make":
        advice.append(f"Available stock and the {num(r['on_order'])} in production are {num(need)} below the reorder point. {link('/planning', 'Planning')} suggests what to make and when.")
    for p in mrp.build_plan(con)["problems"]:
        if p["item"]["item_id"] == r["item_id"] and p["short"]:
            _, what, todo = problem_row(p)
            advice.append(f"{link('/planning/' + quote(r['item_id']), 'The plan')} sees trouble ahead. {what} {todo}")
    drafts = con.execute("SELECT p.po_id, l.qty FROM purchase_orders p JOIN purchase_order_lines l USING (po_id) WHERE p.status = 'draft' AND l.item_id = ?", (r["item_id"],)).fetchall()
    if drafts:
        advice.append("Already drafted: " + ", ".join(f"{po_link(d['po_id'])} for {num(d['qty'])}" for d in drafts) + ". Approve it before ordering more.")
    return advice


def item(con, item_id, q):
    r = next((r for r in reports.inventory(con) if r["item_id"] == item_id), None)
    if not r:
        return None
    need, home = suggested_order(con, r), service.home_warehouse(r)
    where = {"PLANT": r["at_plant"], "DC": r["at_dc"]}
    offers = reports.all_rows(con, "SELECT o.*, s.name FROM supplier_items o JOIN suppliers s USING (supplier_id) WHERE item_id = ? ORDER BY is_primary DESC", (item_id,))
    action = ""
    if offers:
        main = offers[0]
        action = link(f"/purchasing/new?{urlencode({'supplier': main['supplier_id'], 'qty_' + item_id: need or int(main['min_order_qty'])})}", "Order more", "button primary")
    top = facts([("On hand", num(r["on_hand"])), ("Promised", num(r["promised"])), ("Available", num(r["available"])), ("Incoming", num(r["on_order"])),
                 ("Days left", num(r["days_left"], 1)), ("Reorder point", num(round(r["reorder_point"]))), ("At plant / in DC", f"{num(r['at_plant'])} / {num(r['at_dc'])}"),
                 ("Standard cost", money(r["cost"], 2)), ("Lead time", f"{r['lead_time_days']} days"), ("Status", pill(r["health"]))])
    advice = "".join(f'<p class="banner warn">{text}</p>' for text in item_advice(con, r, need))
    moves = reports.all_rows(con, "SELECT *, SUM(qty) OVER (PARTITION BY warehouse_id ORDER BY txn_id) balance FROM inventory_transactions "
                                  "WHERE item_id = ? ORDER BY txn_id DESC LIMIT 25", (item_id,))
    ledger = card("Recent stock movements", table("Recent stock movements", ["Date", "What happened", "Warehouse", "#Change", "#Balance", "Reference"],
                  [[day(m["txn_date"]), e(MOVES[m["txn_type"]]), e(m["warehouse_id"]), f"{'+' if m['qty'] > 0 else ''}{num(m['qty'])}", num(m["balance"]), reference(m["reference"])] for m in moves]),
                  "The last 25 entries in the inventory ledger. Balances are for that warehouse.")
    parts = reports.all_rows(con, "SELECT b.*, i.name, i.uom FROM bom_lines b JOIN items i ON i.item_id = component_item_id WHERE parent_item_id = ?", (item_id,))
    used = reports.all_rows(con, "SELECT b.*, i.name FROM bom_lines b JOIN items i ON i.item_id = parent_item_id WHERE component_item_id = ?", (item_id,))
    side = ""
    if parts:
        side += card("What it's made from", table("Bill of materials", ["Part", "#Per unit", "Unit", "#Scrap"],
                     [[item_link(p["component_item_id"], p["name"]), f"{p['qty_per']:g}", e(p["uom"]), f"{p['scrap_rate']:.0%}"] for p in parts]))
    if used:
        side += card("Used to make", table("Used to make", ["Item", "#Per unit"], [[item_link(p["parent_item_id"], p["name"]), f"{p['qty_per']:g}"] for p in used]))
    if offers:
        side += card("Suppliers", table("Suppliers", ["Supplier", "#Price", "#Lead time", "#Minimum"],
                     [[e(o["name"]) + (" (main)" if o["is_primary"] else " (backup)"), money(service.current_cost(con, o["supplier_id"], item_id), 3 if o["unit_cost"] < 10 else 2),
                       f"{o['lead_time_days']} days", num(o["min_order_qty"])] for o in offers]))
    wh = options([(w, f"{w}: {num(n)} on hand") for w, n in where.items()], q.get("warehouse", home))
    if r["source"] == "make":
        side += card("Make more", form(f"/inventory/{quote(item_id)}/make", f'<label>Quantity <input name="make_qty" type="text" inputmode="decimal" autocomplete="off" value="{e(q.get("make_qty", ""))}" required></label>'
                     '<button>Plan a work order</button>', "fields"), "For a one-off order. Use Planning for the regular schedule.")
    if r["item_type"] == "finished" and r["on_hand"]:
        origin = q.get("origin", "PLANT" if r["at_plant"] else "DC")
        side += '<div id="move"></div>' + card("Move stock", form(f"/inventory/{quote(item_id)}/move", f'<label>From <select name="origin">{options([(w, f"{w}: {num(n)} on hand") for w, n in where.items()], origin)}</select></label>'
                     f'<label>Quantity <input name="qty" type="text" inputmode="decimal" autocomplete="off" value="{e(q.get("qty", plain(r["at_plant"]) if r["at_plant"] else ""))}" required></label><button>Move to the other site</button>', "fields"),
                     "Customer orders ship from the DC, so finished goods must move there first.")
    side += card("Record a stock count", form(f"/inventory/{quote(item_id)}/count", f'<label>Warehouse <select name="warehouse">{wh}</select></label>'
                 f'<label>Counted quantity <input name="counted" type="text" inputmode="decimal" autocomplete="off" value="{e(q.get("counted", ""))}" required></label>'
                 f'<label>Reason <input name="reason" maxlength="80" value="{e(q.get("reason", ""))}" required placeholder="Example: monthly shelf count"></label><button>Save count</button>', "fields"),
                 "Enter what you physically counted. The difference is added to the ledger.")
    return r["name"], head(r["name"], f"{e(item_id)}, unit: {e(r['uom'])}", link(f"/planning/{quote(item_id)}", f"See the {mrp.WEEKS}-week plan", "button") + action, ("/inventory", "Inventory")) + advice + top + \
        f'<div class="two wide-left">{ledger}<div class="stack">{side}</div></div>'


# ---------------------------------------------------------------- Planning
def week_label(week):
    return "Now" if week == 0 else day(mrp.week_start(week).isoformat())


def describe(s, unit):
    """A shortage in words: when it starts, and how bad it gets."""
    when = lambda week: "now" if week == 0 else f"the week of {week_label(week)}"
    count = math.ceil(s["units"])
    text = f"short {when(s['week'])} by {num(count)} {unit.removesuffix('s') if count == 1 else unit}"
    if s["worst_week"] != s["week"]:
        text += f", growing to {num(math.ceil(s['worst']))} {when(s['worst_week'])}"
    return text


def order_links(orders):
    return " and ".join((po_link if s["kind"] == "PO" else wo_link)(s["number"]) for s in orders)


def problem_row(p):
    """One planning problem in plain words: [item, what happens, what to do]."""
    i, what, todo = p["item"], [], []
    unit, buying = UNITS.get(i["uom"], i["uom"]), i["source"] == "buy"
    if p["backlog"]:
        what.append(f"{num(math.ceil(p['backlog']))} {unit} already sold are not in stock.")
    if p["short"]:
        text = describe(p["short"], unit)
        what.append(text[0].upper() + text[1:] + ".")
    if p["if_late"]:
        what.append(f"If {order_links(p['late'])} {('do' if len(p['late']) > 1 else 'does') + ' not arrive' if buying else ('are' if len(p['late']) > 1 else 'is') + ' not finished'}: {describe(p['if_late'], unit)}.")
        todo.append(f"Ask the supplier for a new date for {order_links(p['late'])}." if buying else f"Finish {order_links(p['late'])} first.")
    if p["if_draft"]:
        what.append(f"Without draft {order_links(p['drafts'])}: {describe(p['if_draft'], unit)}.")
        todo.append(f"Approve {order_links(p['drafts'])}.")
    if p["backup"]:
        b = p["backup"]
        url = "/purchasing/new?" + urlencode({"supplier": b["offer"]["supplier_id"], "qty_" + i["item_id"]: b["qty"]})
        todo.append(f"{link(url, 'Order ' + num(b['qty']) + ' from ' + b['offer']['name'])}, here by {day(b['arrives'].isoformat())} at {money(b['offer']['unit_cost'], 2)} each. "
                    "This covers the shortage after that date but does not rebuild safety stock.")
    if p["sooner"]:
        todo.append(f"{'Or ask' if p['backup'] else 'Ask'} for {order_links(p['sooner'][:2])} sooner.")
    if not todo:
        todo.append("Start its next work order before other items." if not buying else "Use up what is on hand carefully. No open order can come sooner.")
    return [link(f"/planning/{quote(i['item_id'])}", i["name"]), " ".join(what), " ".join(todo)]


def material_status(con, orders):
    """Can each order start with what is at the plant? Planned work orders come first, then this list in order,
    so two orders never count on the same part."""
    taken, result = reports.planned_material_use(con), []
    for o in orders:
        parts = reports.wo_materials(con, {"item_id": o["item_id"], "qty_planned": o["qty"]})
        short = [m for m in parts if m["needed"] > m["at_plant"] - taken.get(m["item_id"], 0)]
        if not short:
            for m in parts:
                taken[m["item_id"]] = taken.get(m["item_id"], 0) + m["needed"]
        result.append(pill("ready") if not short else pill("short") + f"<br><small>{e(', '.join(m['name'] for m in short))}</small>")
    return result


def pick_box(o, q):
    """A tick box named after exactly what it orders. After an error, only the boxes that were ticked stay ticked."""
    name = f"pick_{o['item_id']}_{o['due'].isoformat()}_{int(o['qty'])}"
    ticked = " checked" if "token" not in q or name in q else ""
    return f'<input type="checkbox" name="{e(name)}" value="1"{ticked} aria-label="Include {e(o["name"])} due {day(o["due"].isoformat())}">'


def planning(con, q):
    plan = mrp.build_plan(con)
    now, later = [o for o in plan["orders"] if o["now"]], [o for o in plan["orders"] if not o["now"]]
    make, buy = [o for o in now if o["type"] == "make"], [o for o in now if o["type"] == "buy"]
    names = dict(con.execute("SELECT supplier_id, name FROM suppliers").fetchall())
    due = lambda o: day(o["due"].isoformat())
    name = lambda o: link(f"/planning/{quote(o['item_id'])}", o["name"])
    trouble = card("Problems to solve first", table("Planning problems", ["Item", "What happens", "What to do"], [problem_row(p) for p in plan["problems"]],
                   empty="No shortages, and no late or unapproved orders the plan depends on."), "Shortages a normal order cannot fix in time, and late or unapproved orders the plan counts on.")
    make_rows = [[pick_box(o, q), name(o), num(o["qty"]), day(o["start"].isoformat()), due(o), ready] for o, ready in zip(make, material_status(con, make))]
    make_card = card("Start making this week", form("/planning/accept", table("Suggested work orders", ["Use", "Item", "#Quantity", "Start", "Ready by", "Materials now"], make_rows) +
                     '<div class="submit"><button class="primary">Create work orders</button></div>') if make else '<p class="empty">Nothing needs to start this week.</p>',
                     "“Material short” means the order can be planned but not started yet. Work orders already planned get materials first.")
    cost = {(o["supplier"], o["item_id"]): service.current_cost(con, o["supplier"], o["item_id"]) for o in buy}
    buy_rows = [[pick_box(o, q), name(o), e(names[o["supplier"]]), num(o["qty"]), money(o["qty"] * cost[o["supplier"], o["item_id"]]), day(o["start"].isoformat()), due(o)] for o in buy]
    total = sum(o["qty"] * cost[o["supplier"], o["item_id"]] for o in buy)
    buy_card = card("Order this week", form("/planning/accept", table("Suggested purchases", ["Use", "Item", "Supplier", "#Quantity", "#Cost", "Order by", "Arrives"], buy_rows) +
                    '<div class="submit"><button class="primary">Create draft purchase orders</button></div>') if buy else '<p class="empty">Nothing needs to be ordered this week.</p>',
                    f"{money(total)} in total. One draft is created per supplier, for you to approve." if buy else "")
    shown = 12
    load_rows = [["On the floor", *[f"{c['on_floor']:,.0f} hours" for c in plan["load"].values()]]]
    for w in range(shown):
        share = [c["hours"][w] / c["capacity"] for c in plan["load"].values()]
        load_rows.append([week_label(w) if w else f"Now to {day((mrp.week_start(1) - date.resolution).isoformat())}", *[f"{s:.0%}" + (f" {pill('over')}" if s > 1.005 else "") for s in share]])
    load = card("Is there enough capacity?", table("Workload by week", ["Week", *["#" + c["name"] for c in plan["load"].values()]], load_rows),
                "Hours needed as a share of a normal five-day week. Work on the floor is extra: it is not in the percentages, because the data does not show how much of it is left. MRP does not move work by itself. When a week is over capacity, add overtime, start earlier, or accept lower safety stock.")
    after = "<details class='card'><summary>" + f"Later in the plan: {len(later)} more suggestions</summary>" + \
        table("Later suggestions", ["Item", "How", "#Quantity", "Start or order by", "Ready"], [[name(o), HOW[o["type"]], num(o["qty"]), day(o["start"].isoformat()), due(o)] for o in later]) + "</details>"
    jump = f'<nav class="tabs" aria-label="On this page"><a href="#problems">Problems ({len(plan["problems"])})</a><a href="#make">Make ({len(make)})</a><a href="#buy">Buy ({len(buy)})</a><a href="#capacity">Capacity</a></nav>'
    end = day((mrp.week_start(mrp.WEEKS) - date.resolution).isoformat())
    help_ = ('<details class="card help"><summary>How MRP works here</summary><ol><li>Start with the forecast for each product, plus orders customers have already placed.</li>'
             "<li>Subtract stock and orders already on the way. If a week would end below safety stock, plan a new order.</li>"
             "<li>Count back by the lead time to find the start date.</li><li>Use the bill of materials to work out the parts each new order needs, then repeat for foam cores and materials.</li></ol>"
             "<p>The plan is recalculated every time this page opens. Late orders are counted as arriving now, and listed as problems when the plan depends on them. Draft orders count too, so nothing is suggested twice. New customer orders add to the forecast instead of replacing part of it. Rejects and capacity limits are not planned for.</p></details>")
    return "Planning", head("Production and purchasing plan", f"What to make and buy through {end}") + jump + \
        "".join(f'<div id="{k}" class="anchor">{section}</div>' for k, section in (("problems", trouble), ("make", make_card), ("buy", buy_card), ("capacity", load))) + after + help_


def planning_item(con, item_id, q):
    plan = mrp.build_plan(con)
    p = plan["items"].get(item_id)
    if not p:
        return None
    i, starts = p["item"], {}
    for o in p["orders"]:
        w = mrp.week_of(o["start"])
        starts[w] = starts.get(w, 0) + o["qty"]
    rows = []
    for n, w in enumerate(p["weeks"]):
        flag = " " + pill("short_week") if w["ending"] < 0 else " " + pill("below") if w["ending"] < p["safety"] - 0.01 else ""
        rows.append([week_label(n), num(round(w["needed"])), num(w["arriving"]) if w["arriving"] else "–", num(w["planned"]) if w["planned"] else "–", num(round(w["ending"])) + flag, num(starts[n]) if n in starts else "–"])
    verb = "make" if i["source"] == "make" else "buy"
    grid = card(f"{mrp.WEEKS}-week plan", table(f"Plan for {i['name']}", ["Week of", "#Needed", "#Already on order", "#New orders ready", "#Stock at end of week", f"#Start to {verb}"], rows),
                "Stock at the end of each week is last week's stock, plus both kinds of orders, minus what is needed. New orders refill to safety stock, rounded up to tens and to any supplier minimum." +
                ("" if i["item_type"] == "finished" else " The last weeks look light because products planned after this window are not included."))
    parents = {k: v["item"]["name"] for k, v in plan["items"].items()}
    why = sorted(p["sources"].items(), key=lambda s: -s[1])
    need = card("Where the need comes from", table("Sources of demand", ["Source", "#Units"], [["Customer forecast" if k == "forecast" else link(f"/planning/{quote(k)}", parents[k]), num(round(v))] for k, v in why], empty="Nothing needs this item."))
    supply = card("Already on order", table("Open orders", ["Order", "#Units", "Due"], [[(po_link if s["kind"] == "PO" else wo_link)(s["number"]), num(s["qty"]), day(s["due"].isoformat()) + (" " + pill("late") if s["late"] else "") + (" " + pill("draft") if s["status"] == "draft" else "")]
                  for s in sorted(p["supply"], key=lambda s: s["due"])], empty="Nothing is on order."))
    top = facts([("Available today" if i["item_type"] == "finished" else "At the plant today", num(p["starting"])), ("Safety stock", num(round(p["safety"]))), ("Earliest a new order can be ready", day(p["earliest"].isoformat())), ("New orders planned", len(p["orders"]))])
    notes = "".join(f'<p class="banner warn">{what} {todo}</p>' for x in plan["problems"] if x["item"]["item_id"] == item_id for _, what, todo in [problem_row(x)])
    return f"Plan: {i['name']}", head(i["name"], f"{e(item_id)}, {mrp.WEEKS}-week plan", link(f"/inventory/{quote(item_id)}", "Item details", "button"), ("/planning", "Planning")) + notes + top + \
        grid + f'<div class="two">{need}{supply}</div>'


# ---------------------------------------------------------------- Digital twin
STARTS, LENGTHS = (1, 2, 4, 6, 8), (1, 2, 3, 4, 6, 8)
DURING = {"port": "Port closed", "slow": "Ships late", "supplier": "Supplier stopped", "stitching": "Machines down", "demand": "Demand up"}


def pick(q, name, allowed, default):
    """A number from a drop-down, or the default if the address holds anything else."""
    value = q.get(name, "")
    return int(value) if value in {str(a) for a in allowed} else default


def twin_page(con, q):
    kind = q.get("kind") if q.get("kind") in twin.KINDS else "port"
    start, weeks = pick(q, "start", STARTS, 2), pick(q, "weeks", LENGTHS, 4)
    sizes = twin.SIZES.get(kind, ())
    size = pick(q, "size", sizes, sizes[1]) if sizes else 0
    r = twin.answer(con, kind, start * 7, weeks, size)
    normal, nothing = r["normal"], r["plans"]["none"]
    shown = q.get("plan") if q.get("plan") in r["plans"] and q.get("plan") != "none" else r["profit"] or r["value"] or next(k for k in r["plans"] if k != "none")
    plan = r["plans"][shown]
    here = lambda key: "/twin?" + urlencode({"kind": kind, "start": start, "weeks": weeks, **({"size": size} if size else {}), "plan": key}) + "#plans"
    begins, ends = TODAY + timedelta(days=start * 7), TODAY + timedelta(days=(start + weeks) * 7)
    span = lambda n: f"{n} week{'' if n == 1 else 's'}"
    severity = [(n, {"slow": f"Ships {n // 7} week{'' if n == 7 else 's'} late", "stitching": f"{n}% of capacity lost"}.get(kind, f"{n}% more orders")) for n in sizes]
    choose = card("Choose a disruption", '<form class="filters" method="get" action="/twin" data-wait="Running…">'
                  f'<label>What goes wrong <select name="kind">{options(twin.KINDS.items(), kind)}</select></label>'
                  f'<label>Starts in <select name="start">{options([(n, span(n)) for n in STARTS], start)}</select></label>'
                  f'<label>Lasts <select name="weeks">{options([(n, span(n)) for n in LENGTHS], weeks)}</select></label>'
                  + (f'<label>How severe <select name="size">{options(severity, size)}</select></label>' if sizes else "") +
                  '<button class="primary">Run the twin</button></form>',
                  f"{twin.RUNS} possible futures are simulated for each plan, starting from today's stock, orders and work in progress. It takes a few seconds." + (" You can choose how severe it is after the first run." if not sizes else ""))
    extra = r["extra"]
    low = min(range(len(nothing["weekly"])), key=lambda w: nothing["weekly"][w] - normal["weekly"][w])
    week = lambda w: day((TODAY + timedelta(days=7 * w + 1)).isoformat())
    tiles = "".join([tile("On time, no disruption", f"{normal['on_time']:.0f}%", f"usually {normal['low']:.0f}% to {normal['high']:.0f}%"),
                     tile("On time if you do nothing", f"{nothing['on_time']:.0f}%", f"usually {nothing['low']:.0f}% to {nothing['high']:.0f}%"),
                     tile("Extra units late", num(round(max(0, extra))), "over 26 weeks"),
                     tile("Hardest-hit week", week(low).rsplit(",", 1)[0], f"{nothing['weekly'][low]:.0f}% on time, normally {normal['weekly'][low]:.0f}%")])
    found = card("What the twin found", "<p>" + "</p><p>".join(twin_advice(r, kind)) + "</p>")
    rows = []
    for key, p in r["plans"].items():
        tag = (" " + pill("profit") if key == r["profit"] else "") + (" " + pill("value") if key == r["value"] else "") + (" " + pill("best") if key == r["best"] else "")
        name = e(p["name"]) if key == "none" else f'<span class="chosen">{e(p["name"])}</span>' if key == shown else link(here(key), p["name"])
        money_ = ["–"] * 4 if key == "none" else [money(round(p["spent"])), "–" if p["each"] is None else money(p["each"], 2),
                                                  ("+" if p["gain"] >= 0.5 else "") + money(round(p["gain"])), f"{p['ahead']} of {r['runs']}"]
        rows.append([f"<div>{name}{tag}<br><small>{e(p['how'])}</small></div>", f"{p['on_time']:.0f}%", f"{p['low']:.0f}% to {p['high']:.0f}%", num(round(p["late"])), *money_])
    plans = card("Compare the plans", '<div class="stackable">' + table("Plans compared", ["Plan", "#On time", "#Usual range", "#Units late", "#Cost of the plan", "#Cost per unit saved", "#Profit vs. doing nothing", "#More profit in"], rows) + "</div>",
                 "Choose a plan to see it on the chart. The usual range covers the middle 8 in 10 futures. “Cost per unit saved” is the plan's cost for each extra unit that ships on time. "
                 "Profit is after paying for the plan, and “More profit in” counts the futures where the plan earned more than doing nothing. Neither includes customers who quietly stop buying.")
    labels = [f"{TODAY + timedelta(days=7 * w + 1):%b} {(TODAY + timedelta(days=7 * w + 1)).day}" for w in range(len(normal["weekly"]))]
    chart_ = lines("Units shipped on time, by week", "Average of all futures, by the week each order was promised. In winter the twin tends to predict lower than what really happens, so compare the lines more than their height.", labels,
                   [("No disruption", "before", normal["weekly"]), ("Do nothing new", "trouble", nothing["weekly"]), (plan["name"], "plan", plan["weekly"])],
                   lambda v: f"{v:.0f}%", 100, range(0, 101, 25), shade=(start, min(start + weeks, len(labels)), DURING[kind]), x_title="Week starting")
    names = dict(con.execute("SELECT item_id, name FROM items").fetchall())
    hit = sorted(nothing["products"], key=lambda i: normal["products"][i]["late"] - nothing["products"][i]["late"])
    items = [[link(f"/planning/{quote(i)}", names[i]), f"{normal['products'][i]['on_time']:.0f}%", f"{nothing['products'][i]['on_time']:.0f}%", f"{plan['products'][i]['on_time']:.0f}%",
              num(round(max(0, nothing["products"][i]["late"] - normal["products"][i]["late"]))), week(nothing["products"][i]["worst"])] for i in hit[:8]]
    products = card("Which products suffer most", table("Products", ["Product", "#On time normally", "#If you do nothing", "#With the plan shown", "#Extra late if you do nothing", "Hardest week if you do nothing"], items),
                    f"The plan shown is: {plan['name'][0].lower() + plan['name'][1:]}.")
    kinds = dict(con.execute("SELECT item_id, item_type FROM items").fetchall())
    stops = sorted((i for i in nothing["idle"] if kinds[i] == "component" and nothing["idle"][i] >= 0.5), key=lambda i: normal["idle"].get(i, 0) - nothing["idle"][i])
    materials = card("What holds up production", table("Materials", ["Material", "#Days normally", "#Days if you do nothing", "#Days with the plan shown"],
                     [[link(f"/planning/{quote(i)}", names[i]), *[f"{x['idle'].get(i, 0):.0f}" for x in (normal, nothing, plan)]] for i in stops[:8]], empty="No material holds up production."),
                     "Working days when at least one work order could not start because this material was short.")
    return "Digital twin", head("Digital twin", f"What if: {e(twin.KINDS[kind][0].lower() + twin.KINDS[kind][1:]) if kind != 'port' else 'the Port of Long Beach closes'}, {day(begins.isoformat())} to {day(ends.isoformat())}",
                                link("/twin/accuracy", "How accurate is it?", "button")) + choose + f'<div class="tiles">{tiles}</div>' + found + \
        f'<div id="plans" class="anchor">{plans}</div>' + chart_ + products + materials + twin_notes()


def twin_advice(r, kind):
    """What the results mean, in sentences. Service and profit can disagree, so report both."""
    normal, nothing, all_plans = r["normal"], r["plans"]["none"], r["plans"]
    called = lambda p: f"“{e(p['name'])}”"
    hundred = lambda n: money(round(n, -2))

    def profit(p):
        if not p["clear"]:
            return f"The profit difference is too small to be sure of: it earned more than doing nothing in {p['ahead']} of {r['runs']} futures."
        return f"After paying for it, profit is on average about {hundred(abs(p['gain']))} {'higher' if p['gain'] > 0 else 'lower'} than doing nothing. It earned more in {p['ahead']} of {r['runs']} futures."
    if r["extra"] < twin.LITTLE:
        return ["<b>This disruption makes little difference.</b> The company can absorb it with its normal stock, deliveries and working hours, so none of the plans is needed for it."]
    if not r["value"]:
        return ["<b>None of these plans helps much.</b> Each one recovers less than a tenth of the extra lateness."]
    c, b, rich = all_plans[r["value"]], all_plans[r["best"]], all_plans.get(r["profit"])
    does = lambda p: f"It gets about {num(round(p['saved'], -2))} more units out on time ({p['on_time']:.0f}% instead of {nothing['on_time']:.0f}%) for {hundred(p['spent'])}. {profit(p)}"
    text, said = [], []
    for words, p in (("Highest profit", rich), ("Lowest cost per unit", c), ("Best service", b)):
        if p is b and any(f"{x['on_time']:.0f}" == f"{b['on_time']:.0f}" for x in said):
            continue                                        # no real difference in service from a plan already named
        if p and p not in said:
            also = [w.lower() for w, x in (("Lowest cost per unit", c), ("Best service", b)) if x is p and w != words]
            text.append(f"<b>{' and '.join([words, *also])}: {called(p)}.</b> {does(p)}"); said.append(p)
    if not rich:
        text.insert(0, "<b>No plan clearly earns more than doing nothing.</b> The question is how much better service is worth.")
    close = [called(p) for k, p in all_plans.items() if k != r["value"] and p["each"] and p["each"] <= 1.15 * c["each"]]
    if close:
        text.append(f"{' and '.join(close)} cost{'s' if len(close) == 1 else ''} about the same per unit as {called(c)}.")
    if b["saved"] < 0.5 * r["extra"]:
        text.append("No plan recovers even half of the extra lateness.")
    if b["on_time"] > normal["on_time"] + 0.5:
        text.append("Overtime can beat a season with no disruption, because it also clears the plant's winter backlog. That part of the benefit has nothing to do with the disruption.")
    leather = all_plans.get("leather")
    if kind in ("port", "slow") and leather["saved"] < 0.1 * r["extra"]:
        text.append(f"{called(leather)} helps very little here. Leather is only one of the materials that come by sea.")
    if any(p["clear"] and p["gain"] < 0 for p in said):
        text.append("Paying for better service can still be right. The twin counts cancelled orders, but not customers who leave for good.")
    return text


def twin_notes():
    give = twin.GIVE_UP
    return ('<details class="card help"><summary>What the twin knows, and what it assumes</summary><p><b>Learned from the ERP\'s records:</b> stock, open orders and work in progress today, '
            "how late each supplier tends to be, reject and scrap rates, how wrong the forecast has been, how orders split by customer type and weekday, and how long work orders have been taking.</p>"
            "<p><b>Assumed, because there are no records to learn from:</b></p><ul>"
            f"<li>Online customers cancel after {give['online']} days late. Gyms and wholesalers cancel after {give['gym']}.</li>"
            "<li>When a closed port reopens, it unloads the waiting ships in order at twice its normal speed.</li>"
            f"<li>Another port adds {twin.DIVERT_DAYS} days and {twin.DIVERT_COST:.0%} of the goods' value.</li>"
            f"<li>Ocean orders are at sea for the last {twin.SEA_DAYS} days of their lead time, so a supplier shutdown does not stop those already shipped.</li>"
            f"<li>Overtime adds {twin.OVERTIME:.0%} more hours. Only the extra half of time and a half counts as a cost, because normal pay is already in the product's cost.</li></ul>"
            "<p><b>Left out:</b> every item ships on its own, but a real order can wait for its last item, so real results may be a little worse. Draft purchase orders are not counted. "
            "Each Monday, planners follow the Planning screen's approach, simplified to run quickly. They do not react to the disruption unless the plan says so.</p></details>")


def twin_accuracy(con, q):
    try:
        return accuracy_report()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ZeroDivisionError):    # missing, damaged, or from an older version
        return "Twin accuracy", head("How accurate is the twin?", "", "", ("/twin", "Digital twin")) + card("No results yet", "<p>Run <code>python3 check_twin.py</code> to test the twin against history.</p>")


def accuracy_report():
    r = json.loads((ROOT / "data" / "twin_check.json").read_text(encoding="utf-8"))
    n, pct = len(r["rows"]), lambda v: f"{v:.1f}%"
    tiles = "".join([tile("Replay: average miss", f"{r['replay_miss']:.1f} points", "given the real orders and decisions"),
                     tile("Prediction: average miss", f"{r['predict_miss']:.1f} points", f"guessing “same as the last 12 weeks” misses by {r['repeat_miss']:.1f}"),
                     tile("Inside the usual range", f"{r['inside']} of {n}", f"about {round(0.8 * n)} would be ideal")])
    ten = card("Can it judge a disruption?", table("Disruptions in ten histories", ["What happened", "#Really on time", "#Twin, not told", "#Twin, told", "#Average miss, not told", "#Average miss, told", "#Inside the usual range"],
               [[e(x["name"]), pct(x["real"]), pct(x["untold"]), pct(x["told"]), f"{x['miss_untold']:.1f} points", f"{x['miss_told']:.1f} points", f"{x['inside']} of {x['tests']}"] for x in r["histories"]]),
               "Averages over ten other simulated histories of the company, each with the same four disruptions. The twin starts before each one and is told only what went wrong, how badly and for how long.")
    events = card("The same events in this history", table("Disruptions in this history", ["What happened", "#Really on time", "#Twin, not told", "#Twin, told", "#Usual range, told"],
                  [[e(x["name"]), pct(x["real"]), pct(x["untold"]), pct(x["told"]), f"{x['low']:.0f}% to {x['high']:.0f}%"] for x in r["events"]]),
                  "One event is one roll of the dice, so a single row can be far off in either direction.")
    rows = [[day(x["start"]), pct(x["real"]), pct(x["replay"]), pct(x["middle"]), f"{x['low']:.0f}% to {x['high']:.0f}%", pill("inside" if x["low"] <= x["real"] <= x["high"] else "outside")] for x in r["rows"]]
    history = card(f"{n} starting dates", table("Predictions compared with reality", ["12 weeks after", "#Really on time", "#Replay", "#Predicted", "#Usual range", "Result"], rows),
                   "Replay uses the real orders, deliveries and planning decisions. Predicted uses only records from before the date, plus the forecasts, which are not dated and are assumed to have been known. Orders that were cancelled are left out of the real results. The 12-week periods overlap, so these are not independent tests.")
    worst = max(r["events"], key=lambda x: abs(x["told"] - x["real"]))
    better = [x["name"].split(",")[0].lower() for x in r["histories"] if x["miss_told"] < 0.8 * x["miss_untold"]]
    helped = ("For a single event, being told clearly reduced the miss only for the " + " and the ".join(better) + "." if better else "For a single event, being told did not clearly reduce the miss.")
    cold = [x["middle"] - x["real"] for x in r["rows"] if x["start"][5:7] in ("11", "12", "01", "02")]
    gloom = -sum(cold) / max(1, len(cold))
    winter = (f"<li><b>It is too gloomy in winter.</b> {sum(g < 0 for g in cold)} of {len(cold)} predictions made from November to February were below the real result, by about {gloom:.0f} points on average. "
              "Part of the reason is that forecast misses from quiet months are applied to the busy season, when sales are steadier. The rest is not explained yet. Today is a winter start, so expect the same.</li>") if gloom > 1 else ""
    lessons = card("What this means", "<ul><li><b>The factory and shipping rules work well, but are slightly optimistic.</b> With the real inputs, the twin landed within 3 points on "
                   f"{sum(abs(x['replay'] - x['real']) <= 3 for x in r['rows'])} of {n} dates.</li>"
                   "<li><b>Told about a disruption, it gets the average about right, but not each case.</b> "
                   f"{helped} "
                   f"Its biggest miss in this history is {e(worst['name'][0].lower() + worst['name'][1:])}: it said {worst['told']:.0f}%, and the real result was {worst['real']:.0f}%. One important ship arriving early or late can decide the outcome.</li>"
                   "<li><b>It cannot see surprises coming.</b> It was too hopeful before most of the supply disruptions. After trouble it was often too gloomy, partly because it had just learned that such things happen.</li>"
                   f"{winter}"
                   f"<li><b>It builds about {r['built_miss']:.0f}% too much.</b> It follows the ERP's planning rules, and past planners kept less stock than those rules ask for.</li>"
                   "<li><b>Use it to compare plans, not to promise a number.</b> Every plan faces the same futures, so the gap between plans is more reliable than any single percentage.</li></ul>")
    return "Twin accuracy", head("How accurate is the twin?", "Tested against what really happened in the company's simulated history", "", ("/twin", "Digital twin")) + f'<div class="tiles">{tiles}</div>' + ten + events + lessons + history


# ---------------------------------------------------------------- Production
def production(con, q):
    status, search = q.get("status", "active"), q.get("q", "").strip()
    rows = reports.work_orders(con, "" if status == "all" else status, search=search)
    note = f"{len(rows):,} work order{'' if len(rows) == 1 else 's'}" 
    a, b, pager = paged("/production", q, len(rows), status=status, q=search)
    body = [[(r["wo_id"], wo_link(r["wo_id"])), item_link(r["item_id"], r["name"]), (r["qty_planned"], num(r["qty_planned"])), (r["start_date"] or "", day(r["start_date"])), (r["due_date"], day(r["due_date"])),
             (r["completed_date"] or "", day(r["completed_date"])), pill(r["status"]) + (" " + pill("late") if r["late"] else "")] for r in rows[a:b]]
    filters = f'<form class="filters" method="get"><input type="hidden" name="status" value="{e(status)}"><label>Order number <input type="search" name="q" value="{e(search)}" placeholder="WO-1100"></label><button>Apply</button></form>'
    return "Work orders", head("Work orders", note, link("/planning", "Go to planning", "button primary")) + \
        tabs("/production", [("active", "Active"), ("late", "Late"), ("planned", "Planned"), ("completed", "Completed"), ("cancelled", "Cancelled"), ("all", "All")], status, q=search) + filters + \
        card("Work orders", table("Work orders", ["Order", "Item", "#Quantity", "Start", "Due", "Finished", "Status"], body, sortable=not pager, empty="No work orders match.") + pager, cls="bare")


def work_order(con, wo_id, q):
    try:
        w = service.get_wo(con, wo_id)
    except RuleError:
        return None
    st, base = w["status"], f"/production/{wo_id}"
    late = st in ("planned", "released", "in_progress") and w["due_date"] < today()
    top = facts([("Item", item_link(w["item_id"], w["name"])), ("Quantity", num(w["qty_planned"])), ("Start", day(w["start_date"])), ("Due", day(w["due_date"])),
                 ("Good units", num(w["qty_completed"]) if st == "completed" else "–"), ("Scrapped", num(w["qty_scrapped"]) if st == "completed" else "–"), ("Status", pill(st) + (" " + pill("late") if late else ""))])
    actions = extra = ""
    if st == "planned":
        materials = reports.wo_materials(con, w)
        short = [m for m in materials if m["needed"] > m["at_plant"]]
        others = reports.planned_material_use(con, except_wo=wo_id)
        rows = [[item_link(m["item_id"], m["name"]), num(m["needed"]), num(m["at_plant"]), num(others.get(m["item_id"], 0)), pill("short") if m in short else pill("ready")] for m in materials]
        parts = card("Materials", table("Materials needed", ["Material", "#Needed", "#At the plant", "#Needed by other planned orders", "Status"], rows), "Includes expected scrap. Starting the order takes these out of stock.")
        if short:
            extra = f'<p class="banner warn">This cannot start until the plant has enough {e(", ".join(m["name"] for m in short))}. See what is coming: {", ".join(link("/planning/" + quote(m["item_id"]), m["name"]) for m in short)}.</p>'
        else:
            actions += button(f"{base}/start", "Start production", "primary")
        actions += button(f"{base}/cancel", "Cancel order", "danger", f"Cancel WO-{wo_id}? This cannot be undone.")
    else:
        used = reports.all_rows(con, "SELECT t.txn_date, t.qty, i.item_id, i.name FROM inventory_transactions t JOIN items i USING (item_id) WHERE t.reference = ? AND t.txn_type = 'wo_issue' ORDER BY txn_id", (f"WO-{wo_id}",))
        parts = card("Materials used", table("Materials used", ["Date", "Material", "#Quantity"], [[day(u["txn_date"]), item_link(u["item_id"], u["name"]), num(-u["qty"])] for u in used], empty="No materials were taken for this order."))
    finish = ""
    if st in ("released", "in_progress"):
        finish = card("Finish this order", form(f"{base}/finish", f'<label>Units scrapped <input name="scrapped" type="text" inputmode="decimal" autocomplete="off" value="{e(q.get("scrapped", "0"))}" required></label><button class="primary">Finish order</button>', "fields"),
                      f"The rest of the {num(w['qty_planned'])} go into stock at the plant.")
    steps = reports.all_rows(con, "SELECT r.*, c.name FROM routing_steps r JOIN work_centers c USING (work_center_id) WHERE item_id = ? ORDER BY step_no", (w["item_id"],))
    labor = card("Labor", table("Labor steps", ["Step", "#Hours"], [[e(s["name"]), f"{s['hours_per_unit'] * w['qty_planned']:,.1f}"] for s in steps]), "Standard hours for the full quantity.")
    return f"WO-{wo_id}", head(f"Work order WO-{wo_id}", e(w["name"]), actions, ("/production", "Work orders")) + extra + top + f'<div class="two wide-left">{parts}<div>{finish}{labor}</div></div>'


# ---------------------------------------------------------------- Purchasing
def purchasing(con, q):
    status, supplier, search = q.get("status", "active"), q.get("supplier", ""), q.get("q", "").strip()
    if status == "all": status = ""
    rows = reports.purchase_orders(con, status, supplier, search)
    names = [(r["supplier_id"], r["name"]) for r in con.execute("SELECT * FROM suppliers ORDER BY name")]
    a, b, pager = paged("/purchasing", q, len(rows), status=status or "all", supplier=supplier, q=search)
    body = [[(r["po_id"], po_link(r["po_id"])), e(r["supplier"]), (r["order_date"], day(r["order_date"])), (r["due"], day(r["due"])), (r["total"], money(r["total"])),
             pill(r["status"]) + (" " + pill("late") if r["late"] else "")] for r in rows[a:b]]
    filters = (f'<form class="filters" method="get"><input type="hidden" name="status" value="{e(status or "all")}"><label>Order number <input type="search" name="q" value="{e(search)}" placeholder="PO-1234"></label>'
               f'<label>Supplier <select name="supplier">{options([("", "All suppliers"), *names], supplier)}</select></label><button>Apply</button></form>')
    note = f"{len(rows):,} order{'' if len(rows) == 1 else 's'}, {money(sum(r['total'] for r in rows))} in total"
    return "Purchasing", head("Purchase orders", note, link("/purchasing/new", "New purchase order", "button primary")) + \
        tabs("/purchasing", [("active", "Active"), ("late", "Late"), ("draft", "Drafts"), ("received", "Received"), ("closed", "Closed early"), ("cancelled", "Cancelled"), ("all", "All")], status or "all", supplier=supplier, q=search) + filters + \
        card("Orders", table("Purchase orders", ["Order", "Supplier", "Ordered", "First due", "#Total", "Status"], body, sortable=not pager, empty="No purchase orders match.") + pager, cls="bare")


def purchase_new(con, q):
    names = [(r["supplier_id"], r["name"]) for r in con.execute("SELECT * FROM suppliers ORDER BY name")]
    chosen = q.get("supplier", "")
    pick = card("1. Choose a supplier", f'<form class="filters" method="get"><label>Supplier <select name="supplier" required>{options([("", "Choose one"), *names], chosen)}</select></label><button>Show items</button></form>')
    lines = ""
    if chosen in dict(names):
        inv = {r["item_id"]: r for r in reports.inventory(con)}
        rows = []
        for o in con.execute("SELECT * FROM supplier_items WHERE supplier_id = ?", (chosen,)):
            r = inv[o["item_id"]]
            tip = suggested_order(con, r, chosen)
            rows.append([item_link(r["item_id"], r["name"]), num(r["available"]), num(r["on_order"]), num(tip) if tip else "–", money(service.current_cost(con, chosen, r["item_id"]), 3),
                         f"{o['lead_time_days']} days", num(o["min_order_qty"]),
                         f'<input name="qty_{e(r["item_id"])}" type="text" inputmode="decimal" autocomplete="off" value="{e(q.get("qty_" + r["item_id"], ""))}" aria-label="Quantity of {e(r["name"])}">'])
        lines = card("2. Enter quantities", form("/purchasing/new", f'<input type="hidden" name="supplier" value="{e(chosen)}">' +
                     table("Items from this supplier", ["Item", "#Available", "#Incoming", "#Suggested", "#Price", "#Lead time", "#Minimum", "#Quantity"], rows) +
                     '<div class="submit"><button class="primary">Create draft order</button></div>'),
                     "Leave an item blank to skip it. The order starts as a draft, and nothing is sent until you approve it.")
    return "New purchase order", head("New purchase order", back=("/purchasing", "Purchase orders")) + pick + lines


def purchase(con, po_id, q):
    try:
        po = service.get_po(con, po_id)
    except RuleError:
        return None
    s = con.execute("SELECT * FROM suppliers WHERE supplier_id = ?", (po["supplier_id"],)).fetchone()
    lines, st = reports.po_lines(con, po_id), po["status"]
    base, can_receive = f"/purchasing/{po_id}", st in ("approved", "partial")
    late = can_receive and any(l["due_date"] < today() and l["received"] < l["qty"] for l in lines)
    actions = ""
    if st == "partial": actions += button(f"{base}/close", "Close the rest", "", f"Stop waiting for the rest of PO-{po_id}? This cannot be undone.")
    if st == "draft": actions += button(f"{base}/approve", "Approve order", "primary")
    if st in ("draft", "approved"): actions += button(f"{base}/cancel", "Cancel order", "danger", f"Cancel PO-{po_id}? This cannot be undone.")
    rows = []
    for l in lines:
        left = round(l["qty"] - l["received"], 2)
        cells = [item_link(l["item_id"], l["name"]), num(l["qty"]), num(l["received"]), num(l["rejected"]), money(l["unit_cost"], 3), money(l["qty"] * l["unit_cost"]), day(l["due_date"])]
        if can_receive:
            n = l["line_no"]
            cells += [f'<input name="got_{n}" type="text" inputmode="decimal" autocomplete="off" value="{e(q.get(f"got_{n}", ""))}" placeholder="{plain(left)} left" aria-label="Received quantity of {e(l["name"])}">',
                      f'<input name="bad_{n}" type="text" inputmode="decimal" autocomplete="off" value="{e(q.get(f"bad_{n}", ""))}" placeholder="0" aria-label="Rejected quantity of {e(l["name"])}">'] if left > 0 else ["Done", ""]
        rows.append(cells)
    heads = ["Item", "#Ordered", "#Received", "#Rejected", "#Price", "#Total", "Due"] + (["#Arrived now", "#Of those, rejected"] if can_receive else [])
    grid = table("Order lines", heads, rows)
    order = card("Order lines", form(f"{base}/receive", grid + '<div class="submit"><button class="primary">Receive goods</button></div>') if can_receive else grid,
                 "Enter what arrived. Rejected units are recorded but never enter stock." if can_receive else "")
    receipts = reports.all_rows(con, "SELECT r.*, l.item_id, l.due_date FROM receipts r JOIN purchase_order_lines l USING (po_id, line_no) WHERE po_id = ? ORDER BY receipt_id DESC", (po_id,))
    got = card("Deliveries", table("Deliveries", ["Date", "Item", "#Received", "#Rejected", "On time?"],
               [[day(r["receipt_date"]), item_link(r["item_id"]), num(r["qty_received"]), num(r["qty_rejected"]), "Yes" if r["receipt_date"] <= r["due_date"] else pill("late")] for r in receipts], empty="Nothing has arrived yet."))
    bills = card("Supplier invoices", invoice_table(reports.invoices(con, po_id=po_id), f"/purchasing/{po_id}", show_po=False),
                 "An invoice can be paid only when the order, the delivery and the invoice agree.")
    add = ""
    if st not in ("draft", "cancelled"):
        opts = options([(l["line_no"], f"{l['item_id']}: {num(max(service.billable(con, po_id, l['line_no']), 0))} accepted and unbilled, {money(l['unit_cost'], 3)} each") for l in lines], q.get("line", ""))
        add = card("Record an invoice", form(f"{base}/invoice", f'<label>Order line <select name="line">{opts}</select></label><label>Units billed <input name="qty" type="text" inputmode="decimal" autocomplete="off" value="{e(q.get("qty", ""))}" required></label>'
                   f'<label>Price each, in dollars <input name="cost" type="text" inputmode="decimal" autocomplete="off" value="{e(q.get("cost", ""))}" required></label><button>Save invoice</button>', "fields"))
    top = facts([("Supplier", e(s["name"])), ("From", f"{e(s['city'])}, {e(s['country'])}"), ("Ships by", e(s["transport_mode"].capitalize()) + (f" via {e(s['port_of_entry'])}" if s["port_of_entry"] else "")),
                 ("Ordered", day(po["order_date"])), ("Total", money(sum(l["qty"] * l["unit_cost"] for l in lines), 2)), ("Status", pill(st) + (" " + pill("late") if late else ""))])
    return f"PO-{po_id}", head(f"Purchase order PO-{po_id}", e(s["name"]), actions, ("/purchasing", "Purchase orders")) + top + order + bills + f'<div class="two">{got}{add}</div>'


def invoice_table(rows, back, show_po=True):
    out = []
    for v in rows:
        url, st, acts = f"/invoices/{v['invoice_id']}", v["status"], ""
        if st == "pending" and not v["problems"]: acts += button(url, "Approve", do="approve", back=back)
        if st == "matched" and not v["problems"]: acts += button(url, "Pay", "", f"Mark INV-{v['invoice_id']} as paid: {money(v['total'], 2)}? This cannot be undone.", do="pay", back=back)
        if st in ("pending", "matched"): acts += button(url, "Dispute", do="dispute", back=back)
        if st == "disputed":
            fair = min(v["qty_billed"], v["billable"]) * min(v["unit_cost_billed"], v["unit_cost"])
            if fair: acts += button(url, f"Accept corrected bill: {money(fair, 2)}", do="replace", back=back)
            acts += button(url, "Void", "danger", f"Void INV-{v['invoice_id']}? It will never be paid.", do="void", back=back)
        check = f'{pill("mismatch")}<br><small>{e("; ".join(v["problems"]).capitalize())}</small>' if v["mismatch"] else pill("waiting") if v["waiting"] else "–" if st == "void" else "Matches"
        replaced = f'<br><small>Replaces INV-{v["replaces_id"]}</small>' if v["replaces_id"] else ""
        out.append([(v["invoice_id"], f'<span class="id">INV-{v["invoice_id"]}</span>{replaced}')] + ([(v["po_id"], po_link(v["po_id"])), e(v["supplier"])] if show_po else []) +
                   [(v["invoice_date"], day(v["invoice_date"])), f'<span class="id">{e(v["item_id"])}</span>', (v["total"], money(v["total"], 2)), check, pill(st), f'<div class="row-actions">{acts}</div>'])
    return '<div class="stackable">' + table("Supplier invoices", ["Invoice"] + (["Order", "Supplier"] if show_po else []) + ["Date", "Item", "#Billed", "Three-way match", "Status", "Actions"], out,
                 sortable=show_po, empty="No invoices.") + "</div>"


def invoices(con, q):
    status = q.get("status", "todo")
    rows = reports.invoices(con, "" if status == "all" else status)
    over = sum(v["overbilled"] for v in rows)
    note = f"{len(rows)} invoices, {money(sum(v['total'] for v in rows))} billed" + (f", {money(over, 2)} more than it should be" if over else "")
    if len(rows) > 200: note += ". Showing the newest 200"
    about = {"overpaid": "These were paid before this ERP checked invoices. The overpayment could be claimed back from the supplier.",
             "mismatch": "Unpaid invoices where the price or quantity is more than the order and delivery support."}.get(status, "")
    return "Supplier invoices", head("Supplier invoices", note) + \
        tabs("/invoices", [("todo", "To do"), ("mismatch", "Does not match"), ("disputed", "Disputed"), ("overpaid", "Overpaid"), ("paid", "Paid"), ("void", "Void"), ("all", "All")], status) + \
        card("Invoices", (f'<p class="note">{about}</p>' if about else "") + invoice_table(rows[:200], f"/invoices?status={quote(status)}"), cls="bare")


def suppliers(con, q):
    rows = reports.supplier_scorecard(con)
    total = sum(r["spend"] or 0 for r in rows)
    body = [[(r["name"], link(f"/purchasing?status=all&supplier={r['supplier_id']}", r["name"])), e(f"{r['city']}, {r['country']}"), (r["spend"] or 0, money(r["spend"] or 0)),
             (r["spend"] or 0, f"{(r['spend'] or 0) / total:.0%}" if total else "–"), (r["receipts"] or 0, num(r["receipts"] or 0)),
             (r["on_time"] or 0, "–" if r["on_time"] is None else f"{r['on_time']:.0f}%"), (r["rejects"] or 0, "–" if r["rejects"] is None else f"{r['rejects']:.1f}%")] for r in rows]
    return "Suppliers", head("Supplier scorecard", "Spend covers the last 12 months. Delivery and quality cover all history. Orders that are late and still not here are not counted yet.") + \
        card("Suppliers", table("Supplier scorecard", ["Supplier", "Location", "#Spend", "#Share", "#Deliveries", "#On time", "#Rejected"], body, sortable=True), cls="bare")


# ---------------------------------------------------------------- Sales
CHANNELS = [("wholesale", "Wholesale"), ("gym", "Gym"), ("online", "Online")]


def sales(con, q):
    status, channel, search = q.get("status", "active"), q.get("channel", ""), q.get("q", "").strip()
    if status == "all": status = ""
    try: page = max(1, min(int(q.get("page", "1")), 100_000))
    except ValueError: page = 1
    rows, total = reports.sales_orders(con, status, channel, search, page)
    pages = max(1, math.ceil(total / 50))
    if page > pages:
        page = pages; rows, total = reports.sales_orders(con, status, channel, search, page)
    body = [[so_link(r["so_id"]), e(r["customer"]), e(r["channel"].capitalize()), day(r["order_date"]), day(r["promised_date"]), num(r["units"]), money(r["total"], 2),
             pill(r["status"]) + (" " + pill("late") if r["late"] else "")] for r in rows]
    keep = {k: v for k, v in (("status", status or "all"), ("channel", channel), ("q", search)) if v}
    turn = lambda n, text: link("/sales?" + urlencode({**keep, "page": n}), text, "button")
    pager = f'<nav class="pager" aria-label="Pages">{turn(page - 1, "Newer") if page > 1 else ""}<span>Page {page:,} of {pages:,}</span>{turn(page + 1, "Older") if page < pages else ""}</nav>' if pages > 1 else ""
    filters = (f'<form class="filters" method="get"><input type="hidden" name="status" value="{e(status or "all")}"><label>Search <input type="search" name="q" value="{e(search)}" placeholder="Order or customer"></label>'
               f'<label>Channel <select name="channel">{options([("", "All channels"), *CHANNELS], channel)}</select></label><button>Apply</button></form>')
    return "Sales", head("Sales orders", f"{total:,} order{'' if total == 1 else 's'}", link("/sales/new", "New sales order", "button primary")) + \
        tabs("/sales", [("active", "Active"), ("late", "Late"), ("shipped", "Shipped"), ("closed", "Closed early"), ("cancelled", "Cancelled"), ("all", "All")], status or "all", channel=channel, q=search) + filters + \
        card("Orders", table("Sales orders", ["Order", "Customer", "Channel", "Ordered", "Promised", "#Units", "#Total", "Status"], body, empty="No sales orders match.") + pager, cls="bare")


def sales_new(con, q):
    names = con.execute("SELECT name FROM customers WHERE channel <> 'online' ORDER BY name").fetchall()
    rows = []
    for r in reports.inventory(con):
        if r["item_type"] == "finished":
            rows.append([item_link(r["item_id"], r["name"]), num(max(r["available"], 0)), money(r["list_price"]),
                         f'<input name="qty_{e(r["item_id"])}" type="text" inputmode="decimal" autocomplete="off" value="{e(q.get("qty_" + r["item_id"], ""))}" aria-label="Quantity of {e(r["name"])}">'])
    rates = "".join(f"<li>{e(c['channel'].capitalize())}: {c['price_vs_list']:.0%} of list price, promised in {c['promised_days']} days</li>" for c in con.execute("SELECT * FROM channels"))
    body = form("/sales/new", f'<label class="wide">Customer <input name="customer" list="customers" required autocomplete="off" value="{e(q.get("customer", ""))}" placeholder="Start typing a gym or retailer"></label>'
                f'<datalist id="customers">{"".join(f"<option value={chr(34)}{e(n[0])}{chr(34)}>" for n in names)}</datalist>'
                '<p class="note">For an online buyer, type a name such as Online Customer 00001.</p>' +
                table("Products", ["Product", "#Available, all sites", "#List price", "#Quantity"], rows) + '<div class="submit"><button class="primary">Create order</button></div>')
    return "New sales order", head("New sales order", back=("/sales", "Sales orders")) + \
        f'<div class="two wide-left">{card("Order details", body, "You can sell more than is available. The rest waits until stock arrives.")}{card("Price and delivery promise", f"<ul>{rates}</ul>", "Set automatically by customer type.")}</div>'


def sale(con, so_id, q):
    try:
        so = service.get_so(con, so_id)
    except RuleError:
        return None
    lines, st, base = reports.so_lines(con, so_id), so["status"], f"/sales/{so_id}"
    active = st in ("open", "partial")
    rows, warnings, all_promised = [], [], reports.promised(con)
    for l in lines:
        left = l["qty"] - l["shipped"]
        can = int(max(0, min(left, l["at_dc"])))
        others = all_promised.get(l["item_id"], 0) - left if active else 0       # units other customers are waiting for
        if active and can < left:
            text = f"{e(l['name'])}: {num(l['at_dc'])} in the DC, but {num(left)} still to ship."
            if l["at_plant"]:
                text += f" Another {num(l['at_plant'])} are at the plant. {link('/inventory/' + quote(l['item_id']) + '#move', 'Move them')}."
            warnings.append(text)
        if active and can and can > l["at_dc"] - others:
            warnings.append(f"{e(l['name'])}: shipping {num(can)} uses {num(min(can, can - (l['at_dc'] - others)))} units that other customers are waiting for.")
        cells = [item_link(l["item_id"], l["name"]), num(l["qty"]), num(l["shipped"]), money(l["unit_price"], 2), money(l["qty"] * l["unit_price"], 2)]
        if active:
            cells += [num(l["at_dc"]), num(others), f'<input name="qty_{l["line_no"]}" type="text" inputmode="decimal" autocomplete="off" value="{e(q.get("qty_" + str(l["line_no"]), can))}" aria-label="Ship quantity of {e(l["name"])}">' if left > 0 else "Done"]
        rows.append(cells)
    grid = table("Order lines", ["Product", "#Ordered", "#Shipped", "#Price", "#Total"] + (["#In the DC", "#Promised to others", "#Ship now"] if active else []), rows)
    if active:
        best = service.CARRIERS[0 if so["channel"] == "wholesale" else 2]
        grid = form(f"{base}/ship", grid + f'<div class="submit"><label>Carrier <select name="carrier">{options([(c, c) for c in service.CARRIERS], q.get("carrier", best))}</select></label>'
                    f'<label>Freight cost, optional <input name="freight" type="text" inputmode="decimal" autocomplete="off" value="{e(q.get("freight", ""))}"></label><button class="primary">Ship</button></div>')
    late = active and so["promised_date"] < today()
    actions = button(f"{base}/cancel", "Cancel order", "danger", f"Cancel SO-{so_id}? This cannot be undone.") if st == "open" else \
        button(f"{base}/close", "Close the rest", "", f"Close SO-{so_id} without shipping the rest? This cannot be undone.") if st == "partial" else ""
    top = facts([("Customer", link("/sales?" + urlencode({"status": "all", "q": so["name"]}), so["name"])), ("Type", e(so["channel"].capitalize())), ("Ship to", e(f"{so['city']}, {so['state']}")),
                 ("Ordered", day(so["order_date"])), ("Promised", day(so["promised_date"])), ("Total", money(sum(l["qty"] * l["unit_price"] for l in lines), 2)), ("Status", pill(st) + (" " + pill("late") if late else ""))])
    warn = "".join(f'<p class="banner warn">{w}</p>' for w in warnings)
    ships = reports.all_rows(con, "SELECT s.*, SUM(l.qty) units FROM shipments s JOIN shipment_lines l USING (shipment_id) WHERE s.so_id = ? GROUP BY shipment_id ORDER BY shipment_id DESC", (so_id,))
    sent = card("Shipments", table("Shipments", ["Shipment", "Date", "Carrier", "#Units", "#Freight", "On time?"],
                [[str(s["shipment_id"]), day(s["ship_date"]), e(s["carrier"]), num(s["units"]), money(s["freight_cost"], 2), "Yes" if s["ship_date"] <= so["promised_date"] else pill("late")] for s in ships], empty="Nothing has shipped yet."))
    return f"SO-{so_id}", head(f"Sales order SO-{so_id}", e(so["name"]), actions, ("/sales", "Sales orders")) + warn + top + card("Order lines", grid) + sent
