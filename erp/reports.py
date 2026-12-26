"""Read-only questions the screens ask of the database."""
from functools import lru_cache

from datetime import date, timedelta

from .db import TODAY, days_from_today, today


def all_rows(con, sql, args=()):
    return [dict(r) for r in con.execute(sql, args)]


def standard_costs(con):
    """Materials plus direct labor for every item, rolled up through the bill of materials."""
    items = {r["item_id"]: r for r in con.execute("SELECT * FROM items")}
    labor = dict(con.execute("SELECT item_id, SUM(hours_per_unit * labor_rate) FROM routing_steps "
                             "JOIN work_centers USING (work_center_id) GROUP BY item_id").fetchall())
    parts = {}
    for r in con.execute("SELECT * FROM bom_lines"):
        parts.setdefault(r["parent_item_id"], []).append((r["component_item_id"], r["qty_per"] * (1 + r["scrap_rate"])))

    @lru_cache(None)
    def cost(i):
        if items[i]["source"] == "buy":
            return items[i]["buy_cost"]
        return labor.get(i, 0) + sum(q * cost(c) for c, q in parts.get(i, []))
    return {i: cost(i) for i in items}


# Units already shipped on a sales order line, and already received on a purchase order line
SHIPPED = "ROUND(COALESCE((SELECT SUM(s.qty) FROM shipment_lines s WHERE s.so_id = l.so_id AND s.line_no = l.line_no), 0), 2)"
RECEIVED = "ROUND(COALESCE((SELECT SUM(r.qty_received) FROM receipts r WHERE r.po_id = l.po_id AND r.line_no = l.line_no), 0), 2)"
OPEN_PO_LINES = (f"FROM purchase_orders p JOIN purchase_order_lines l USING (po_id) "
                 f"WHERE p.status IN ('approved', 'partial') AND l.qty > {RECEIVED}")


def by_item(con, sql, *args):
    """Run a query that returns (item_id, value) rows and give back a dictionary."""
    return dict(con.execute(sql, args).fetchall())


def promised(con):
    """Units customers have ordered that have not shipped."""
    return by_item(con, f"SELECT l.item_id, SUM(l.qty - {SHIPPED}) FROM sales_orders o JOIN sales_order_lines l USING (so_id) "
                        "WHERE o.status IN ('open', 'partial') GROUP BY l.item_id")


def being_bought(con):
    return by_item(con, f"SELECT l.item_id, SUM(l.qty - {RECEIVED}) {OPEN_PO_LINES} GROUP BY l.item_id")


def being_made(con):
    return by_item(con, "SELECT item_id, SUM(qty_planned) FROM work_orders "
                        "WHERE status IN ('planned', 'released', 'in_progress') GROUP BY item_id")


def next_delivery(con):
    """The next supplier due date that has not already been missed."""
    return by_item(con, f"SELECT l.item_id, MIN(l.due_date) {OPEN_PO_LINES} AND l.due_date >= ? GROUP BY l.item_id", today())


def daily_forecast(con):
    """Expected customer demand per day for each product, starting tomorrow."""
    demand = {}
    for r in con.execute("SELECT * FROM forecasts WHERE week_start > ? ORDER BY item_id, week_start", (days_from_today(-7),)):
        monday = date.fromisoformat(r["week_start"])
        for n in range(7):
            if monday + timedelta(days=n) > TODAY:
                demand.setdefault(r["item_id"], []).append(r["qty"] / 7)
    return demand


def days_covered(units, demand):
    """How many days of this demand the units will last."""
    for day, needed in enumerate(demand):
        if units < needed:
            return day + max(units, 0) / needed
        units -= needed
    return float(len(demand))


def inventory(con):
    """One row per item: what we have, what is promised, what is coming, and whether to act.

    available     = on hand - promised to customers
    reorder point = expected use during the lead time plus the safety stock days
    expected use  = the forecast for products, or the average of the last 90 days for materials
    """
    costs, promises, buying, making = standard_costs(con), promised(con), being_bought(con), being_made(con)
    arrivals, forecast = next_delivery(con), daily_forecast(con)
    stock = {(r[0], r[1]): r[2] for r in con.execute("SELECT item_id, warehouse_id, on_hand FROM stock_on_hand")}
    used = by_item(con, "SELECT item_id, -SUM(qty) / 90.0 FROM inventory_transactions "
                        "WHERE txn_type = 'wo_issue' AND txn_date > ? GROUP BY item_id", days_from_today(-90))
    rows = all_rows(con, "SELECT * FROM items")
    for r in rows:
        i = r["item_id"]
        demand = forecast.get(i, []) if r["item_type"] == "finished" else [used.get(i, 0)] * 365
        r["at_plant"], r["at_dc"] = round(stock.get((i, "PLANT"), 0), 2) + 0.0, round(stock.get((i, "DC"), 0), 2) + 0.0
        r["on_hand"] = round(r["at_plant"] + r["at_dc"], 2)
        r["promised"] = promises.get(i, 0)
        r["available"] = round(r["on_hand"] - r["promised"], 2)
        r["on_order"] = round(buying.get(i, 0) + making.get(i, 0), 2)
        r["daily_use"] = sum(demand[:28]) / 28
        r["days_left"] = days_covered(r["available"], demand) if r["daily_use"] else None
        r["safety_stock"] = sum(demand[:r["safety_stock_days"]])
        r["reorder_point"] = sum(demand[:r["lead_time_days"] + r["safety_stock_days"]])
        r["suggested"] = max(0, r["reorder_point"] - r["available"] - r["on_order"])
        r["next_due"] = arrivals.get(i)
        r["cost"] = costs[i]
        r["value"] = r["on_hand"] * r["cost"]
        r["health"] = health(r)
    return rows


def health(r):
    if r["available"] <= 0:
        return "out"
    if r["source"] == "buy" and r["on_order"] and r["days_left"] is not None:
        # If every delivery is already late, assume a new one is a full lead time away.
        wait = (date.fromisoformat(r["next_due"]) - TODAY).days if r["next_due"] else r["lead_time_days"]
        if r["days_left"] < wait:
            return "expedite"
    if r["suggested"] > 0:
        return "reorder"
    return "low" if r["available"] < r["safety_stock"] else "ok"


NEEDS_ACTION = ("out", "expedite", "reorder")


def filter_inventory(rows, q):
    """Apply the search box and drop-downs. The screen and the Excel download share this."""
    kind, status, search = q.get("type", ""), q.get("health", ""), q.get("q", "").strip().lower()
    if kind:
        rows = [r for r in rows if r["item_type"] == kind]
    if status == "act":
        rows = [r for r in rows if r["health"] in NEEDS_ACTION]
    elif status:
        rows = [r for r in rows if r["health"] == status]
    return [r for r in rows if search in f"{r['item_id']} {r['name']}".lower()]


ON_TIME = """SELECT {group} label, 100.0 * AVG(status = 'shipped' AND last_ship <= promised_date) pct, COUNT(*) orders
    FROM (SELECT o.*, (SELECT MAX(ship_date) FROM shipments s WHERE s.so_id = o.so_id) last_ship
          FROM sales_orders o WHERE status <> 'cancelled' AND promised_date < ? {where}) GROUP BY 1 ORDER BY 1"""


def on_time_by_month(con):
    return all_rows(con, ON_TIME.format(group="substr(order_date, 1, 7)", where=""), (today(),))


def on_time_between(con, start, end):
    r = con.execute(ON_TIME.format(group="1", where="AND promised_date >= ?"), (end, start)).fetchone()
    return r["pct"] if r else None


def revenue_by_month(con):
    return all_rows(con, "SELECT substr(order_date, 1, 7) label, SUM(qty * unit_price) revenue, COUNT(DISTINCT so_id) orders "
                         "FROM sales_orders JOIN sales_order_lines USING (so_id) WHERE status <> 'cancelled' GROUP BY 1 ORDER BY 1")


def open_sales(con):
    return dict(con.execute(
        "SELECT COUNT(DISTINCT so_id) orders, COUNT(DISTINCT CASE WHEN promised_date < ? THEN so_id END) late, "
        "COALESCE(SUM(unit_price * (qty - COALESCE((SELECT SUM(s.qty) FROM shipment_lines s WHERE s.so_id = l.so_id "
        "AND s.line_no = l.line_no), 0))), 0) value FROM sales_orders o JOIN sales_order_lines l USING (so_id) "
        "WHERE status IN ('open', 'partial')", (today(),)).fetchone())


PO_LIST = f"""SELECT p.*, s.name supplier, COUNT(*) lines, SUM(l.qty * l.unit_cost) total, COALESCE(MIN(CASE WHEN l.qty > {RECEIVED} THEN l.due_date END), MIN(l.due_date)) due,
      SUM(l.due_date < :today AND l.qty > {RECEIVED}) late_lines
    FROM purchase_orders p JOIN suppliers s USING (supplier_id) JOIN purchase_order_lines l USING (po_id)
    {{where}} GROUP BY p.po_id ORDER BY p.po_id DESC"""


def purchase_orders(con, status="", supplier="", search=""):
    where, args = [], {"today": today()}
    if status == "active":
        where.append("p.status IN ('draft', 'approved', 'partial')")
    elif status == "late":
        where.append("p.status IN ('approved', 'partial')")
    elif status:
        where.append("p.status = :status"); args["status"] = status
    if supplier:
        where.append("p.supplier_id = :supplier"); args["supplier"] = supplier
    if search:
        where.append("CAST(p.po_id AS TEXT) = :search"); args["search"] = search.upper().removeprefix("PO-").strip()
    rows = all_rows(con, PO_LIST.format(where="WHERE " + " AND ".join(where) if where else ""), args)
    for r in rows:
        r["late"] = r["status"] in ("approved", "partial") and r["late_lines"] > 0
    if status == "late":
        return sorted((r for r in rows if r["late"]), key=lambda r: r["due"])    # most overdue first
    return rows


def supplier_scorecard(con):
    return all_rows(con, f"""
        SELECT s.*, v.receipts, 100 * v.on_time_rate on_time, 100 * v.reject_rate rejects,
          (SELECT SUM(l.unit_cost * CASE WHEN p.status = 'closed' THEN {RECEIVED} ELSE l.qty END)
            FROM purchase_orders p JOIN purchase_order_lines l USING (po_id)
            WHERE p.supplier_id = s.supplier_id AND p.status NOT IN ('draft', 'cancelled') AND p.order_date > ?) spend
        FROM suppliers s LEFT JOIN supplier_on_time v USING (supplier_id) ORDER BY spend DESC""", (days_from_today(-365),))


INVOICES = """
    SELECT v.*, l.item_id, l.unit_cost, l.qty ordered, p.status po_status, s.name supplier,
      (SELECT COALESCE(SUM(r.qty_received - r.qty_rejected), 0) FROM receipts r
        WHERE r.po_id = v.po_id AND r.line_no = v.line_no) accepted,
      (SELECT l.qty - COALESCE(SUM(r.qty_received), 0) FROM receipts r WHERE r.po_id = v.po_id AND r.line_no = v.line_no) still_coming,
      (SELECT COALESCE(SUM(x.qty_billed), 0) FROM supplier_invoices x
        WHERE x.po_id = v.po_id AND x.line_no = v.line_no AND x.invoice_id <> v.invoice_id
          AND x.status NOT IN ('disputed', 'void')
          AND (x.invoice_id < v.invoice_id OR v.status = 'disputed')) billed_elsewhere
    FROM supplier_invoices v JOIN purchase_order_lines l USING (po_id, line_no)
    JOIN purchase_orders p USING (po_id) JOIN suppliers s USING (supplier_id)
    WHERE (:po IS NULL OR v.po_id = :po) AND (:invoice IS NULL OR v.invoice_id = :invoice)
    ORDER BY v.invoice_id DESC"""


def invoices(con, status="", po_id=None, invoice_id=None):
    """Supplier invoices with the three-way match: order price, accepted units and billed amount.

    Accepted units go to the oldest live invoice first. Disputed and void invoices do not use any up.
    """
    rows = all_rows(con, INVOICES, {"po": po_id, "invoice": invoice_id})
    for r in rows:
        r["total"] = r["qty_billed"] * r["unit_cost_billed"]
        r["billable"] = max(0, round(r["accepted"] - r["billed_elsewhere"], 2))
        r["over_price"] = r["unit_cost_billed"] > r["unit_cost"] + 1e-6
        r["over_qty"] = r["qty_billed"] > r["billable"] + 1e-6
        r["problems"] = []
        if r["over_price"]:
            r["problems"].append(f"billed ${r['unit_cost_billed']:,.3f} each, but the order says ${r['unit_cost']:,.3f}")
        if r["over_qty"]:
            r["problems"].append(f"billed {r['qty_billed']:,g} units, but only {r['billable']:,g} accepted units are unbilled")
        # Billed for goods still on their way: nothing is wrong yet, but it cannot be paid until they arrive.
        r["waiting"] = (r["over_qty"] and not r["over_price"] and r["status"] in ("pending", "matched") and r["po_status"] in ("approved", "partial")
                        and r["qty_billed"] <= r["accepted"] - r["billed_elsewhere"] + r["still_coming"] + 1e-6)
        r["mismatch"] = bool(r["problems"]) and r["status"] != "void" and not r["waiting"]
        should_be = min(r["qty_billed"], r["billable"]) * min(r["unit_cost_billed"], r["unit_cost"])
        r["overbilled"] = r["total"] - should_be if r["mismatch"] else 0
    keep = {
        "": lambda r: True,
        "todo": lambda r: r["status"] in ("pending", "matched", "disputed"),
        "mismatch": lambda r: r["mismatch"] and r["status"] != "paid",
        "overpaid": lambda r: r["mismatch"] and r["status"] == "paid",
    }.get(status, lambda r: r["status"] == status)
    return [r for r in rows if keep(r)]


def sales_orders(con, status="", channel="", search="", page=1, size=50):
    where, args = [], {"today": today(), "limit": size, "offset": (page - 1) * size}
    if status == "active":
        where.append("o.status IN ('open', 'partial')")
    elif status == "late":
        where.append("o.status IN ('open', 'partial') AND o.promised_date < :today")
    elif status:
        where.append("o.status = :status"); args["status"] = status
    if channel:
        where.append("c.channel = :channel"); args["channel"] = channel
    if search:
        text = search.strip()[:100]
        args["number"] = text.upper().removeprefix("SO-")
        args["like"] = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(CAST(o.so_id AS TEXT) = :number OR c.name LIKE :like ESCAPE '\\')")
    clause = "WHERE " + " AND ".join(where) if where else ""
    order = "o.promised_date, o.so_id" if status == "late" else "o.so_id DESC"
    total = con.execute(f"SELECT COUNT(*) FROM sales_orders o JOIN customers c USING (customer_id) {clause}",
                        {k: v for k, v in args.items() if ":" + k in clause}).fetchone()[0]
    rows = all_rows(con, f"""
        SELECT o.*, c.name customer, c.channel, (SELECT SUM(qty) FROM sales_order_lines l WHERE l.so_id = o.so_id) units,
          (SELECT SUM(qty * unit_price) FROM sales_order_lines l WHERE l.so_id = o.so_id) total,
          (o.status IN ('open', 'partial') AND o.promised_date < :today) late
        FROM sales_orders o JOIN customers c USING (customer_id) {clause}
        ORDER BY {order} LIMIT :limit OFFSET :offset""", args)
    return rows, total


def so_lines(con, so_id):
    return all_rows(con, """
        SELECT l.*, i.name, COALESCE((SELECT SUM(s.qty) FROM shipment_lines s WHERE s.so_id = l.so_id AND s.line_no = l.line_no), 0) shipped,
          COALESCE((SELECT on_hand FROM stock_on_hand t WHERE t.item_id = l.item_id AND t.warehouse_id = 'DC'), 0) at_dc,
          COALESCE((SELECT on_hand FROM stock_on_hand t WHERE t.item_id = l.item_id AND t.warehouse_id = 'PLANT'), 0) at_plant
        FROM sales_order_lines l JOIN items i USING (item_id) WHERE l.so_id = ? ORDER BY l.line_no""", (so_id,))


def po_lines(con, po_id):
    return all_rows(con, """
        SELECT l.*, i.name, i.uom, COALESCE((SELECT SUM(qty_received) FROM receipts r WHERE r.po_id = l.po_id AND r.line_no = l.line_no), 0) received,
          COALESCE((SELECT SUM(qty_rejected) FROM receipts r WHERE r.po_id = l.po_id AND r.line_no = l.line_no), 0) rejected
        FROM purchase_order_lines l JOIN items i USING (item_id) WHERE l.po_id = ? ORDER BY l.line_no""", (po_id,))


def work_orders(con, status="", item_id="", search=""):
    where, args = [], []
    if status in ("active", "late"):
        where.append("w.status IN ('planned', 'released', 'in_progress')")
    elif status:
        where.append("w.status = ?"); args.append(status)
    if status == "late":
        where.append("w.due_date < ?"); args.append(today())
    if item_id:
        where.append("w.item_id = ?"); args.append(item_id)
    if search:
        where.append("CAST(w.wo_id AS TEXT) = ?"); args.append(search.upper().removeprefix("WO-").strip())
    clause = "WHERE " + " AND ".join(where) if where else ""
    order = "w.due_date, w.wo_id" if status in ("active", "late") else "w.wo_id DESC"
    rows = all_rows(con, f"SELECT w.*, i.name FROM work_orders w JOIN items i USING (item_id) {clause} ORDER BY {order}", args)
    for r in rows:
        r["late"] = r["status"] in ("planned", "released", "in_progress") and r["due_date"] < today()
    return rows


def wo_materials(con, w):
    """What a work order needs, including expected scrap, and what the plant has."""
    from .mrp import material_needed            # mrp imports this file, so import it only when used
    rows = all_rows(con, """
        SELECT b.*, i.item_id, i.name, i.uom, COALESCE((SELECT on_hand FROM stock_on_hand s WHERE s.item_id = i.item_id AND s.warehouse_id = 'PLANT'), 0) at_plant
        FROM bom_lines b JOIN items i ON i.item_id = b.component_item_id WHERE b.parent_item_id = ?
        ORDER BY i.item_type DESC, i.name""", (w["item_id"],))
    for r in rows:
        r["needed"] = material_needed(w["qty_planned"], r, r["uom"])
        r["at_plant"] = round(r["at_plant"], 2)
    return rows


def planned_material_use(con, except_wo=0):
    """Materials that planned work orders will need but have not taken from stock yet: {item: units}."""
    from .mrp import material_needed
    recipe, use = {}, {}
    for b in con.execute("SELECT b.*, i.uom FROM bom_lines b JOIN items i ON i.item_id = b.component_item_id"):
        recipe.setdefault(b["parent_item_id"], []).append(b)
    for w in con.execute("SELECT item_id, qty_planned FROM work_orders WHERE status = 'planned' AND wo_id <> ?", (except_wo,)):
        for b in recipe.get(w["item_id"], []):
            use[b["component_item_id"]] = use.get(b["component_item_id"], 0) + material_needed(w["qty_planned"], b, b["uom"])
    return use
