"""Business rules. Every change to the database goes through this file.

Three rules hold everywhere:
1. Stock never goes negative.
2. Stock only changes by adding a row to the inventory ledger.
3. An action either finishes completely or changes nothing.
"""
import math
import re

from . import mrp, reports
from .db import days_from_today, today, transaction

EPS = 1e-6
CARRIERS = ("Pacific Freight Lines", "Mesa LTL", "SwiftBox Parcel", "Coastline Express")


class RuleError(Exception):
    """The request breaks a business rule. The message is shown to the user."""


def plain_number(value, label):
    """Read what a person typed. Commas are fine as thousands separators, so 1,500 is allowed and 1,5 is not."""
    text = str(value).strip()
    if not re.fullmatch(r"[-+]?(\d+|\d{1,3}(,\d{3})+)?(\.\d*)?", text, re.ASCII) and not isinstance(value, (int, float)):
        raise RuleError(f"{label} must be a number, such as 1500 or 1,500.")
    try:
        return float(text.replace(",", ""))
    except ValueError:
        raise RuleError(f"{label} must be a number.") from None


def number(value, label, *, whole=False, minimum=None, above=None):
    n = plain_number(value, label)
    if not math.isfinite(n) or abs(n) > 10_000_000:
        raise RuleError(f"{label} is not a sensible number.")
    if whole and n != int(n):
        raise RuleError(f"{label} must be a whole number.")
    n = round(n, 2)                      # round first, so 0.001 cannot pass as "more than 0"
    if minimum is not None and n < minimum:
        raise RuleError(f"{label} cannot be less than {minimum:,g}.")
    if above is not None and n <= above:
        raise RuleError(f"{label} must be more than {above:,g}.")
    return n


def row(con, sql, args, missing):
    r = con.execute(sql, args).fetchone()
    if r is None:
        raise RuleError(missing)
    return r


def item_name(con, item_id):
    r = con.execute("SELECT name FROM items WHERE item_id = ?", (item_id,)).fetchone()
    return r[0] if r else item_id


def home_warehouse(item):
    """Finished goods live in the distribution center; everything else at the plant."""
    return "DC" if item["item_type"] == "finished" else "PLANT"


def on_hand(con, item_id, warehouse_id):
    return round(con.execute(
        "SELECT COALESCE(SUM(qty), 0) FROM inventory_transactions WHERE item_id = ? AND warehouse_id = ?",
        (item_id, warehouse_id)).fetchone()[0], 2)


def post_stock(con, item_id, warehouse_id, txn_type, qty, reference):
    """The only place in the app that changes stock."""
    if on_hand(con, item_id, warehouse_id) + qty < -EPS:
        raise RuleError(f"Not enough {item_name(con, item_id)} in {warehouse_id}: only {on_hand(con, item_id, warehouse_id):,g} on hand.")
    con.execute("INSERT INTO inventory_transactions (txn_date, item_id, warehouse_id, txn_type, qty, reference) "
                "VALUES (?, ?, ?, ?, ?, ?)", (today(), item_id, warehouse_id, txn_type, round(qty, 2), reference))


# ---------------------------------------------------------------- Inventory
def count_stock(con, item_id, warehouse_id, counted, reason):
    """Record a physical count. The ledger gets the difference, not a new total."""
    counted = number(counted, "Counted quantity", minimum=0)
    reason = (reason or "").strip()
    if not reason:
        raise RuleError("Give a reason, so the change can be explained later.")
    if len(reason) > 80:
        raise RuleError("Keep the reason under 80 characters.")
    with transaction(con):
        item = row(con, "SELECT * FROM items WHERE item_id = ?", (item_id,), "That item does not exist.")
        row(con, "SELECT 1 FROM warehouses WHERE warehouse_id = ?", (warehouse_id,), "That warehouse does not exist.")
        if item["uom"] in mrp.WHOLE_UNITS and counted != int(counted):
            raise RuleError(f"{item['name']} is counted in whole units.")
        if item["item_type"] != "finished" and warehouse_id != "PLANT" and counted:
            raise RuleError("Materials and parts are kept only at the plant, where they are used.")
        change = round(counted - on_hand(con, item_id, warehouse_id), 2)
        if change:
            post_stock(con, item_id, warehouse_id, "adjustment", change, f"COUNT: {reason}")
    return change


def move_stock(con, item_id, origin, qty):
    """Move finished goods between the plant and the distribution center."""
    qty = number(qty, "Quantity to move", whole=True, above=0)
    if origin not in ("PLANT", "DC"):
        raise RuleError("Choose where the stock is now.")
    target = "DC" if origin == "PLANT" else "PLANT"
    with transaction(con):
        item = row(con, "SELECT * FROM items WHERE item_id = ?", (item_id,), "That item does not exist.")
        if item["item_type"] != "finished":
            raise RuleError("Only finished goods move between warehouses.")
        post_stock(con, item_id, origin, "transfer", -qty, f"{origin}-{target}")
        post_stock(con, item_id, target, "transfer", qty, f"{origin}-{target}")
    return target


# ---------------------------------------------------------------- Purchasing
def current_cost(con, supplier_id, item_id, as_of="9999"):
    """What we last agreed to pay this supplier, or their list price if we never ordered."""
    r = con.execute(
        "SELECT l.unit_cost FROM purchase_order_lines l JOIN purchase_orders p USING (po_id) "
        "WHERE p.supplier_id = ? AND l.item_id = ? AND p.status <> 'cancelled' AND p.order_date <= ? "
        "ORDER BY p.order_date DESC, p.po_id DESC LIMIT 1", (supplier_id, item_id, as_of)).fetchone()
    if r:
        return r[0]
    return row(con, "SELECT unit_cost FROM supplier_items WHERE supplier_id = ? AND item_id = ?",
               (supplier_id, item_id), "That supplier does not sell that item.")[0]


def create_po(con, supplier_id, lines):
    """lines: [(item_id, qty)]. The order starts as a draft and must be approved."""
    lines = [(i, number(q, f"Quantity for {item_name(con, i)}", whole=True, above=0)) for i, q in lines]
    if not lines:
        raise RuleError("Enter a quantity for at least one item.")
    if len({i for i, _ in lines}) != len(lines):
        raise RuleError("Each item can appear only once on an order.")
    with transaction(con):
        return add_draft_po(con, supplier_id, lines)


def add_draft_po(con, supplier_id, lines):
    """Write a draft order. The caller has already checked the lines and opened a transaction."""
    row(con, "SELECT 1 FROM suppliers WHERE supplier_id = ?", (supplier_id,), "Choose a supplier.")
    po = con.execute("INSERT INTO purchase_orders (supplier_id, order_date, status) VALUES (?, ?, 'draft')",
                     (supplier_id, today())).lastrowid
    for n, (item_id, qty) in enumerate(lines, 1):
        offer = row(con, "SELECT * FROM supplier_items WHERE supplier_id = ? AND item_id = ?",
                    (supplier_id, item_id), f"This supplier does not sell {item_id}.")
        if qty < offer["min_order_qty"]:
            raise RuleError(f"{item_name(con, item_id)}: this supplier's minimum order is {offer['min_order_qty']:,g}.")
        con.execute("INSERT INTO purchase_order_lines VALUES (?, ?, ?, ?, ?, ?)",
                    (po, n, item_id, qty, current_cost(con, supplier_id, item_id), days_from_today(offer["lead_time_days"])))
    return po


def get_po(con, po_id):
    return row(con, "SELECT * FROM purchase_orders WHERE po_id = ?", (po_id,), "That purchase order does not exist.")


def approve_po(con, po_id):
    with transaction(con):
        if get_po(con, po_id)["status"] != "draft":
            raise RuleError("Only a draft order can be approved.")
        con.execute("UPDATE purchase_orders SET status = 'approved' WHERE po_id = ?", (po_id,))


def cancel_po(con, po_id):
    with transaction(con):
        if get_po(con, po_id)["status"] not in ("draft", "approved"):
            raise RuleError("An order cannot be cancelled after goods have arrived.")
        if con.execute("SELECT 1 FROM supplier_invoices WHERE po_id = ? AND status <> 'void'", (po_id,)).fetchone():
            raise RuleError("This order has a supplier invoice. Void the invoice first.")
        con.execute("UPDATE purchase_orders SET status = 'cancelled' WHERE po_id = ?", (po_id,))


def close_po(con, po_id):
    """Stop waiting for the rest of a partly delivered order."""
    with transaction(con):
        if get_po(con, po_id)["status"] != "partial":
            raise RuleError("Only a partly delivered order can be closed early.")
        con.execute("UPDATE purchase_orders SET status = 'closed' WHERE po_id = ?", (po_id,))


def receive(con, po_id, deliveries):
    """deliveries: [(line_no, qty_received, qty_rejected)]. Only good units enter stock.
    Returns the units added to stock and the units rejected."""
    parsed = []
    for line_no, got, bad in deliveries:
        name = con.execute("SELECT name FROM purchase_order_lines JOIN items USING (item_id) WHERE po_id = ? AND line_no = ?", (po_id, line_no)).fetchone()
        name = name[0] if name else f"Line {line_no}"
        got = number(got or 0, f"{name} received", minimum=0)
        bad = number(bad or 0, f"{name} rejected", minimum=0)
        if bad > got:
            raise RuleError(f"{name}: rejected units cannot be more than the units received.")
        if got:
            parsed.append((line_no, got, bad))
    if not parsed:
        raise RuleError("Enter a received quantity for at least one line.")
    with transaction(con):
        if get_po(con, po_id)["status"] not in ("approved", "partial"):
            raise RuleError("Goods can only be received on an approved order.")
        for line_no, got, bad in parsed:
            line = row(con, "SELECT l.*, i.item_type, i.uom FROM purchase_order_lines l JOIN items i USING (item_id) "
                            "WHERE po_id = ? AND line_no = ?", (po_id, line_no), "That order line does not exist.")
            left = round(line["qty"] - received(con, po_id, line_no), 2)
            if got > left + EPS:
                raise RuleError(f"{item_name(con, line['item_id'])}: only {left:,g} left to receive on this order.")
            if line["uom"] in mrp.WHOLE_UNITS and (got != int(got) or bad != int(bad)):
                raise RuleError(f"{item_name(con, line['item_id'])} is received in whole units.")
            warehouse = home_warehouse(line)
            con.execute("INSERT INTO receipts (po_id, line_no, warehouse_id, receipt_date, qty_received, qty_rejected) "
                        "VALUES (?, ?, ?, ?, ?, ?)", (po_id, line_no, warehouse, today(), got, bad))
            if got - bad > EPS:
                post_stock(con, line["item_id"], warehouse, "po_receipt", got - bad, f"PO-{po_id}")
        waiting = con.execute(
            "SELECT COUNT(*) FROM purchase_order_lines l WHERE po_id = ? AND qty > ? + "
            "(SELECT COALESCE(SUM(qty_received), 0) FROM receipts r WHERE r.po_id = l.po_id AND r.line_no = l.line_no)",
            (po_id, EPS)).fetchone()[0]
        con.execute("UPDATE purchase_orders SET status = ? WHERE po_id = ?", ("partial" if waiting else "received", po_id))
    return sum(got - bad for _, got, bad in parsed), sum(bad for _, _, bad in parsed)


def received(con, po_id, line_no):
    return con.execute("SELECT COALESCE(SUM(qty_received), 0) FROM receipts WHERE po_id = ? AND line_no = ?",
                       (po_id, line_no)).fetchone()[0]


# ---------------------------------------------------------------- Planning and production
def accept_plan(con, picks):
    """Turn chosen MRP suggestions into work orders and draft purchase orders.

    picks: {(item_id, due date, quantity)}, exactly as shown on screen. The plan is worked out again first,
    and anything that no longer matches is refused, so nobody creates an order they did not see.
    The whole plan is saved with what each suggestion became. Returns (work order numbers, purchase order numbers).
    """
    if not picks:
        raise RuleError("Tick at least one suggestion.")
    with transaction(con):
        plan = mrp.build_plan(con)
        chosen = [o for o in plan["orders"] if o["now"] and (o["item_id"], o["due"].isoformat(), int(o["qty"])) in picks]
        if len(chosen) != len(picks):
            raise RuleError("The plan has changed since this page was opened. Check the new suggestions and try again.")
        became, by_supplier, works, buys = {}, {}, [], []
        for o in chosen:
            if o["type"] == "make":
                wo = add_work_order(con, o["item_id"], o["qty"], o["start"].isoformat(), o["due"].isoformat())
                works.append(wo)
                became[id(o)] = f"WO-{wo}"
            else:
                by_supplier.setdefault(o["supplier"], []).append(o)
        for supplier, orders in by_supplier.items():
            totals = {}
            for o in orders:
                totals[o["item_id"]] = totals.get(o["item_id"], 0) + o["qty"]
            po = add_draft_po(con, supplier, list(totals.items()))
            buys.append(po)
            became.update({id(o): f"PO-{po}" for o in orders})
        run = con.execute("INSERT INTO mrp_runs (run_date, horizon_weeks) VALUES (?, ?)", (today(), mrp.WEEKS)).lastrowid
        con.executemany("INSERT INTO planned_orders (mrp_run_id, item_id, order_type, qty, release_date, due_date, converted_to) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        [(run, o["item_id"], o["type"], o["qty"], o["start"].isoformat(), o["due"].isoformat(), became.get(id(o))) for o in plan["orders"]])
    return works, buys


def add_work_order(con, item_id, qty, start, due):
    return con.execute("INSERT INTO work_orders (item_id, qty_planned, start_date, due_date, status) VALUES (?, ?, ?, ?, 'planned')",
                       (item_id, qty, start, due)).lastrowid


def create_work_order(con, item_id, qty):
    """Plan production by hand, starting today."""
    qty = number(qty, "Quantity to make", whole=True, above=0)
    with transaction(con):
        item = row(con, "SELECT * FROM items WHERE item_id = ?", (item_id,), "That item does not exist.")
        if item["source"] != "make":
            raise RuleError(f"{item['name']} is bought, not made.")
        return add_work_order(con, item_id, qty, today(), days_from_today(item["lead_time_days"]))


def get_wo(con, wo_id):
    return row(con, "SELECT w.*, i.name, i.uom, i.item_type FROM work_orders w JOIN items i USING (item_id) WHERE wo_id = ?", (wo_id,),
               "That work order does not exist.")


def start_work_order(con, wo_id):
    """Take the materials out of stock and send the order to the floor. Every material must be there."""
    with transaction(con):
        w = get_wo(con, wo_id)
        if w["status"] != "planned":
            raise RuleError("Only a planned work order can be started.")
        materials = reports.wo_materials(con, w)
        short = [f"{m['name']} (need {m['needed']:,g}, have {m['at_plant']:,g})" for m in materials if m["needed"] > m["at_plant"] + EPS]
        if short:
            raise RuleError("Not enough material at the plant: " + "; ".join(short) + ".")
        for m in materials:
            post_stock(con, m["item_id"], "PLANT", "wo_issue", -m["needed"], f"WO-{wo_id}")
        con.execute("UPDATE work_orders SET status = 'released', start_date = ? WHERE wo_id = ?", (today(), wo_id))


def finish_work_order(con, wo_id, scrapped):
    """Record the result. Good units go into stock at the plant."""
    scrapped = number(scrapped or 0, "Scrapped units", whole=True, minimum=0)
    with transaction(con):
        w = get_wo(con, wo_id)
        if w["status"] not in ("released", "in_progress"):
            raise RuleError("Only a work order that has been started can be finished.")
        if scrapped > w["qty_planned"]:
            raise RuleError(f"Scrapped units cannot be more than the {w['qty_planned']:,g} on this order.")
        good = w["qty_planned"] - scrapped
        if good:
            post_stock(con, w["item_id"], "PLANT", "wo_completion", good, f"WO-{wo_id}")
        con.execute("UPDATE work_orders SET status = 'completed', qty_completed = ?, qty_scrapped = ?, completed_date = ? WHERE wo_id = ?",
                    (good, scrapped, today(), wo_id))
    return good


def cancel_work_order(con, wo_id):
    with transaction(con):
        if get_wo(con, wo_id)["status"] != "planned":
            raise RuleError("Only a work order that has not started can be cancelled.")
        con.execute("UPDATE work_orders SET status = 'cancelled' WHERE wo_id = ?", (wo_id,))


# ---------------------------------------------------------------- Supplier invoices
def match_invoice(con, invoice_id):
    """Three-way match. Returns the list of problems; an empty list means it is safe to pay."""
    found = reports.invoices(con, invoice_id=invoice_id)
    if not found:
        raise RuleError("That invoice does not exist.")
    return found[0]["problems"]


def billable(con, po_id, line_no):
    """Accepted units that no live invoice has billed yet. Disputed and void invoices do not count."""
    good = con.execute("SELECT COALESCE(SUM(qty_received - qty_rejected), 0) FROM receipts WHERE po_id = ? AND line_no = ?",
                       (po_id, line_no)).fetchone()[0]
    billed = con.execute("SELECT COALESCE(SUM(qty_billed), 0) FROM supplier_invoices WHERE po_id = ? AND line_no = ? "
                         "AND status NOT IN ('disputed', 'void')", (po_id, line_no)).fetchone()[0]
    return round(good - billed, 2)


def record_invoice(con, po_id, line_no, qty, cost):
    qty = number(qty, "Billed quantity", above=0)
    cost = round(plain_number(str(cost).strip().removeprefix("$"), "Billed price"), 3)
    if not 0 < cost < 1_000_000:
        raise RuleError("Billed price must be more than zero.")
    with transaction(con):
        if get_po(con, po_id)["status"] in ("draft", "cancelled"):
            raise RuleError("Invoices can only be recorded against an approved order.")
        row(con, "SELECT 1 FROM purchase_order_lines WHERE po_id = ? AND line_no = ?", (po_id, line_no),
            "That order line does not exist.")
        return con.execute("INSERT INTO supplier_invoices (po_id, line_no, invoice_date, qty_billed, unit_cost_billed, status) "
                           "VALUES (?, ?, ?, ?, ?, 'pending')", (po_id, line_no, today(), qty, cost)).lastrowid


INVOICE_STEPS = {  # action -> (statuses it can start from, status it ends in)
    "approve": (("pending",), "matched"),
    "pay": (("matched",), "paid"),
    "dispute": (("pending", "matched"), "disputed"),
    "void": (("pending", "matched", "disputed"), "void"),
}


def set_invoice(con, invoice_id, action):
    """Move an invoice to its next status. Approving and paying need a clean three-way match."""
    if action not in INVOICE_STEPS:
        raise RuleError("Unknown invoice action.")
    start, end = INVOICE_STEPS[action]
    with transaction(con):
        v = row(con, "SELECT * FROM supplier_invoices WHERE invoice_id = ?", (invoice_id,), "That invoice does not exist.")
        if action == "pay" and v["status"] == "pending":
            raise RuleError("Approve this invoice first, then pay it.")
        if v["status"] not in start:
            raise RuleError(f"An invoice that is {v['status']} cannot be changed that way.")
        problems = match_invoice(con, invoice_id) if action in ("approve", "pay") else []
        if problems:
            raise RuleError("This invoice does not match: " + "; ".join(problems) + ".")
        con.execute("UPDATE supplier_invoices SET status = ? WHERE invoice_id = ?", (end, invoice_id))


def replace_invoice(con, invoice_id):
    """The supplier agreed to fix a disputed invoice. Void it and record the corrected one,
    so the original amount stays on file. Returns the new invoice number."""
    with transaction(con):
        v = row(con, "SELECT v.*, l.unit_cost FROM supplier_invoices v JOIN purchase_order_lines l USING (po_id, line_no) "
                     "WHERE invoice_id = ?", (invoice_id,), "That invoice does not exist.")
        if v["status"] != "disputed":
            raise RuleError("Only a disputed invoice can be replaced.")
        qty = min(v["qty_billed"], billable(con, v["po_id"], v["line_no"]))
        if qty <= 0:
            raise RuleError("There is nothing left to bill on this line. Void this invoice instead.")
        con.execute("UPDATE supplier_invoices SET status = 'void' WHERE invoice_id = ?", (invoice_id,))
        return con.execute(
            "INSERT INTO supplier_invoices (po_id, line_no, invoice_date, qty_billed, unit_cost_billed, status, replaces_id) "
            "VALUES (?, ?, ?, ?, ?, 'matched', ?)",
            (v["po_id"], v["line_no"], today(), qty, min(v["unit_cost_billed"], v["unit_cost"]), invoice_id)).lastrowid


# ---------------------------------------------------------------- Sales
def get_so(con, so_id):
    return row(con, "SELECT o.*, c.name, c.channel, c.city, c.state FROM sales_orders o JOIN customers c USING (customer_id) "
                    "WHERE so_id = ?", (so_id,), "That sales order does not exist.")


def create_so(con, customer_name, lines):
    """lines: [(item_id, qty)]. Price and promised date come from the customer's channel."""
    lines = [(i, number(q, f"Quantity for {item_name(con, i)}", whole=True, above=0)) for i, q in lines]
    if not lines:
        raise RuleError("Enter a quantity for at least one product.")
    if len({i for i, _ in lines}) != len(lines):
        raise RuleError("Each product can appear only once on an order.")
    with transaction(con):
        c = row(con, "SELECT c.*, h.price_vs_list, h.promised_days FROM customers c JOIN channels h USING (channel) "
                     "WHERE name = ? COLLATE NOCASE", ((customer_name or "").strip(),),
                "No customer has that name. Choose one from the list.")
        so = con.execute("INSERT INTO sales_orders (customer_id, order_date, promised_date, status) VALUES (?, ?, ?, 'open')",
                         (c["customer_id"], today(), days_from_today(c["promised_days"]))).lastrowid
        for n, (item_id, qty) in enumerate(lines, 1):
            item = row(con, "SELECT * FROM items WHERE item_id = ? AND item_type = 'finished'", (item_id,),
                       f"{item_id} is not a product we sell.")
            con.execute("INSERT INTO sales_order_lines VALUES (?, ?, ?, ?, ?)",
                        (so, n, item_id, qty, round(item["list_price"] * c["price_vs_list"], 2)))
    return so


def ship(con, so_id, quantities, carrier, freight=None):
    """quantities: [(line_no, qty)]. Ships from the distribution center."""
    parsed = [(n, number(q or 0, f"Line {n} quantity", whole=True, minimum=0)) for n, q in quantities]
    parsed = [(n, q) for n, q in parsed if q]
    if not parsed:
        raise RuleError("Enter a quantity to ship for at least one line.")
    if len({n for n, _ in parsed}) != len(parsed):
        raise RuleError("Each line can be shipped only once per shipment.")
    if carrier not in CARRIERS:
        raise RuleError("Choose a carrier.")
    freight = None if freight in (None, "") else number(freight, "Freight cost", minimum=0)
    with transaction(con):
        if get_so(con, so_id)["status"] not in ("open", "partial"):
            raise RuleError("This order is already closed.")
        sid = con.execute("INSERT INTO shipments (so_id, warehouse_id, ship_date, carrier, freight_cost) VALUES (?, 'DC', ?, ?, ?)",
                          (so_id, today(), carrier, freight)).lastrowid
        for line_no, qty in parsed:
            line = row(con, "SELECT * FROM sales_order_lines WHERE so_id = ? AND line_no = ?", (so_id, line_no),
                       "That order line does not exist.")
            left = round(line["qty"] - shipped(con, so_id, line_no), 2)
            if qty > left + EPS:
                raise RuleError(f"{item_name(con, line['item_id'])}: only {left:,g} left to ship on this order.")
            post_stock(con, line["item_id"], "DC", "so_shipment", -qty, f"SO-{so_id}")
            con.execute("INSERT INTO shipment_lines VALUES (?, ?, ?, ?)", (sid, so_id, line_no, qty))
        waiting = con.execute(
            "SELECT COUNT(*) FROM sales_order_lines l WHERE so_id = ? AND qty > ? + (SELECT COALESCE(SUM(qty), 0) "
            "FROM shipment_lines s WHERE s.so_id = l.so_id AND s.line_no = l.line_no)", (so_id, EPS)).fetchone()[0]
        con.execute("UPDATE sales_orders SET status = ? WHERE so_id = ?", ("partial" if waiting else "shipped", so_id))
    return sid


def shipped(con, so_id, line_no):
    return con.execute("SELECT COALESCE(SUM(qty), 0) FROM shipment_lines WHERE so_id = ? AND line_no = ?",
                       (so_id, line_no)).fetchone()[0]


def cancel_so(con, so_id):
    with transaction(con):
        if get_so(con, so_id)["status"] != "open":
            raise RuleError("Only an order with nothing shipped can be cancelled.")
        con.execute("UPDATE sales_orders SET status = 'cancelled' WHERE so_id = ?", (so_id,))


def close_so(con, so_id):
    """The customer no longer wants the rest of a partly shipped order."""
    with transaction(con):
        if get_so(con, so_id)["status"] != "partial":
            raise RuleError("Only a partly shipped order can be closed early.")
        con.execute("UPDATE sales_orders SET status = 'closed' WHERE so_id = ?", (so_id,))
