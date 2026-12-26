"""Business-rule tests. Each test gets its own fresh copy of the demo database, in memory because that is faster."""
import functools
import pathlib
import sqlite3
import tempfile
import threading
import unittest

from erp import db, mrp, reports, service
from erp.service import RuleError

ROOT = pathlib.Path(__file__).resolve().parent.parent


@functools.cache
def original(): return (ROOT / "breakwater.db").read_bytes()


class Case(unittest.TestCase):
    def setUp(self):
        self.con = db.connect(":memory:")
        self.con.deserialize(original())
        self.last_txn = self.con.execute("SELECT MAX(txn_id) FROM inventory_transactions").fetchone()[0]

    def tearDown(self):
        # Checking every row of five years takes longer than most tests, so StartingData does that once.
        # Here, SQLite must have been enforcing the links, and only stock that moved is added up again.
        self.assertEqual(self.con.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        for item, wh in self.con.execute("SELECT DISTINCT item_id, warehouse_id FROM inventory_transactions WHERE txn_id > ?", (self.last_txn,)).fetchall():
            self.assertGreaterEqual(self.stock(item, wh), -0.01, (item, wh))
        self.con.close()

    def snapshot(self):
        """Row counts, stock total and every status: enough to notice any half-finished action."""
        tables = [r[0] for r in self.con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        counts = [(t, self.con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) for t in tables]
        status = [tuple(r) for t in ("sales_orders", "purchase_orders", "supplier_invoices")
                  for r in self.con.execute(f"SELECT status, COUNT(*) FROM {t} GROUP BY 1")]
        return counts, status, self.con.execute("SELECT ROUND(SUM(qty), 2) FROM inventory_transactions").fetchone()[0]

    def refuse(self, text, fn, *args):
        """The action must fail with this message and leave the database unchanged."""
        before = self.snapshot()
        with self.assertRaises(RuleError) as e:
            fn(self.con, *args)
        self.assertIn(text, str(e.exception))
        self.assertEqual(before, self.snapshot())

    def stock(self, item, wh): return service.on_hand(self.con, item, wh)
    def status(self, table, key, n): return self.con.execute(f"SELECT status FROM {table} WHERE {key} = ?", (n,)).fetchone()[0]


class StartingData(Case):
    def test_every_link_is_valid_and_no_stock_is_negative(self):
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM pragma_foreign_key_check").fetchone()[0], 0)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM stock_on_hand WHERE on_hand < -0.01").fetchone()[0], 0)


class Inventory(Case):
    def test_count_posts_only_the_difference(self):
        start = self.stock("GLV-TR-14", "DC")
        self.assertEqual(service.count_stock(self.con, "GLV-TR-14", "DC", start - 3, "Shelf count"), -3)
        self.assertEqual(self.stock("GLV-TR-14", "DC"), start - 3)
        last = self.con.execute("SELECT * FROM inventory_transactions ORDER BY txn_id DESC").fetchone()
        self.assertEqual((last["txn_type"], last["qty"], last["reference"]), ("adjustment", -3, "COUNT: Shelf count"))

    def test_bad_counts_are_refused(self):
        for value in ("-1", "abc", "nan", "inf", ""):
            self.refuse("Counted quantity", service.count_stock, "GLV-TR-14", "DC", value, "x")
        self.refuse("whole units", service.count_stock, "GLV-TR-14", "DC", "1.5", "x")
        self.refuse("reason", service.count_stock, "GLV-TR-14", "DC", "5", " ")
        self.refuse("item does not exist", service.count_stock, "NOPE", "DC", "5", "x")

    def test_typed_numbers(self):
        for text, n in (("1,500", 1500), ("1500", 1500), (" 2.5 ", 2.5), ("1,234,567.25", 1234567.25), (7, 7)):
            self.assertEqual(service.number(text, "It"), n)
        for text in ("1,5", "15,00", "1_000", "", ".", "abc", "1e3", "nan", "²"):
            self.refuse("must be a number", lambda con, t: service.number(t, "It"), text)

    def test_materials_are_counted_at_the_plant_in_sensible_units(self):
        self.refuse("only at the plant", service.count_stock, "RM-LTH", "DC", "50", "x")
        self.refuse("whole units", service.count_stock, "CP-STRAP", "PLANT", "1000.5", "x")
        service.count_stock(self.con, "RM-LTH", "PLANT", "1000.5", "x")

    def test_many_small_deliveries_finish_a_line(self):
        po = service.create_po(self.con, "S06", [("RM-LIN", 500), ("RM-THR", 50)]); service.approve_po(self.con, po)
        for q in ("9.7", "1.53", "5.36", "33.41"):
            service.receive(self.con, po, [(2, q, 0)])                      # adds up to 49.99999999999999 in floating point
        self.assertNotIn(po, [s["number"] for s in mrp.open_supply(self.con).get("RM-THR", [])])

    def test_emptying_a_bin_leaves_exactly_zero(self):
        service.count_stock(self.con, "RM-THR", "PLANT", 0, "empty")
        plan = mrp.build_plan(self.con)
        self.assertEqual(plan["items"]["RM-THR"]["starting"], 0)
        self.assertFalse([p for p in plan["problems"] if p["item"]["item_id"] == "RM-THR" and p["backlog"]])

    def test_invoice_that_arrives_before_the_goods(self):
        before = len(reports.invoices(self.con, "mismatch"))
        po = service.create_po(self.con, "S01", [("RM-LTH", 5000)]); service.approve_po(self.con, po)
        cost = self.con.execute("SELECT unit_cost FROM purchase_order_lines WHERE po_id = ?", (po,)).fetchone()[0]
        v = service.record_invoice(self.con, po, 1, 5000, cost)
        self.assertEqual((reports.invoices(self.con, invoice_id=v)[0]["waiting"], len(reports.invoices(self.con, "mismatch"))), (True, before))
        self.refuse("does not match", service.set_invoice, v, "approve")    # still cannot be paid early
        again = service.record_invoice(self.con, po, 1, 5000, cost)         # the same goods billed twice
        self.assertTrue(reports.invoices(self.con, invoice_id=again)[0]["mismatch"])
        service.set_invoice(self.con, again, "void")
        service.receive(self.con, po, [(1, 5000, 100)])
        self.assertTrue(reports.invoices(self.con, invoice_id=v)[0]["mismatch"])    # billed for the 100 rejects

    def test_inventory_report_matches_the_ledger(self):
        rows = {r["item_id"]: r for r in reports.inventory(self.con)}
        self.assertEqual(len(rows), 28)
        for i, q in self.con.execute("SELECT item_id, SUM(qty) FROM inventory_transactions GROUP BY 1"):
            self.assertAlmostEqual(rows[i]["on_hand"], q, 2)
        self.assertAlmostEqual(rows["GLV-TR-14"]["cost"], 37.35, 2)

    def test_promised_stock_reduces_available(self):
        get = lambda: next(r for r in reports.inventory(self.con) if r["item_id"] == "ROP-SPD")
        a = get(); service.create_so(self.con, self.gym(), [("ROP-SPD", 10)]); b = get()
        self.assertEqual((b["on_hand"], b["available"]), (a["on_hand"], a["available"] - 10))

    def test_move_stock_between_sites(self):
        item = self.con.execute("SELECT item_id FROM stock_on_hand JOIN items USING (item_id) WHERE item_type = 'finished' AND warehouse_id = 'PLANT' ORDER BY on_hand DESC").fetchone()[0]
        plant, dc = self.stock(item, "PLANT"), self.stock(item, "DC")
        service.move_stock(self.con, item, "PLANT", 100)
        self.assertEqual((self.stock(item, "PLANT"), self.stock(item, "DC")), (plant - 100, dc + 100))
        self.refuse("Not enough", service.move_stock, item, "PLANT", 100000)
        self.refuse("Only finished goods", service.move_stock, "RM-LTH", "PLANT", 1)

    def test_days_covered_by_hand(self):
        self.assertEqual(reports.days_covered(25, [10, 10, 10]), 2.5)
        self.assertEqual(reports.days_covered(0, [10]), 0)
        self.assertEqual(reports.days_covered(99, [10, 10]), 2)

    def test_item_that_runs_out_before_its_delivery_is_flagged(self):
        health = {r["item_id"]: r["health"] for r in reports.inventory(self.con)}
        self.assertEqual((health["RM-PU"], health["GLV-PRO-10"], health["ROP-SPD"], health["CP-STRAP"]), ("expedite", "out", "reorder", "ok"))

    def test_runs_out_first_starts_exactly_at_the_next_delivery(self):
        item = {"source": "buy", "available": 100, "on_order": 50, "suggested": 0, "safety_stock": 0, "lead_time_days": 30, "next_due": db.days_from_today(10)}
        health = lambda days, **k: reports.health({**item, "days_left": days, **k})
        self.assertEqual((health(9.9), health(10), health(12)), ("expedite", "ok", "ok"))
        self.assertEqual((health(29.9, next_due=None), health(30, next_due=None)), ("expedite", "ok"))     # every delivery is late: count a full lead time

    def test_planned_work_orders_are_incoming(self):
        incoming = lambda: next(r for r in reports.inventory(self.con) if r["item_id"] == "SA-FC-14")["on_order"]
        before, wo = incoming(), service.create_work_order(self.con, "SA-FC-14", 100)
        self.assertEqual(incoming(), before + 100)
        service.cancel_work_order(self.con, wo)
        self.assertEqual(incoming(), before)

    def gym(self): return self.con.execute("SELECT name FROM customers WHERE channel = 'gym'").fetchone()[0]


class Purchasing(Case):
    def order(self, qty=5000):
        return service.create_po(self.con, "S01", [("RM-LTH", qty)])

    def test_draft_approve_receive(self):
        po, before = self.order(), self.stock("RM-LTH", "PLANT")
        self.refuse("approved order", service.receive, po, [(1, 10, 0)])
        service.approve_po(self.con, po)
        service.receive(self.con, po, [(1, 2000, 100)])
        self.assertEqual(self.status("purchase_orders", "po_id", po), "partial")
        self.assertEqual(self.stock("RM-LTH", "PLANT"), before + 1900)
        self.refuse("only 3,000 left", service.receive, po, [(1, 3001, 0)])
        self.refuse("after goods have arrived", service.cancel_po, po)
        service.receive(self.con, po, [(1, 3000, 0)])
        self.assertEqual(self.status("purchase_orders", "po_id", po), "received")
        self.refuse("approved order", service.receive, po, [(1, 1, 0)])

    def test_new_order_uses_the_current_price_and_lead_time(self):
        line = self.con.execute("SELECT * FROM purchase_order_lines WHERE po_id = ?", (self.order(),)).fetchone()
        self.assertEqual((line["unit_cost"], line["due_date"]), (3.074, "2027-03-05"))

    def test_bad_orders_are_refused(self):
        self.refuse("minimum order is 5,000", service.create_po, "S01", [("RM-LTH", 4999)])
        self.refuse("does not sell", service.create_po, "S01", [("RM-FOAM", 5000)])
        self.refuse("at least one", service.create_po, "S01", [])
        self.refuse("whole number", service.create_po, "S01", [("RM-LTH", "5000.5")])
        self.refuse("only once", service.create_po, "S01", [("RM-LTH", 5000), ("RM-LTH", 5000)])

    def test_rejects_cannot_exceed_received(self):
        po = self.order(); service.approve_po(self.con, po)
        self.refuse("rejected units", service.receive, po, [(1, 10, 11)])

    def test_fully_rejected_delivery_adds_no_stock(self):
        po, before = self.order(), self.stock("RM-LTH", "PLANT")
        service.approve_po(self.con, po); service.receive(self.con, po, [(1, 100, 100)])
        self.assertEqual(self.stock("RM-LTH", "PLANT"), before)

    def test_three_way_match(self):
        po = self.order(); service.approve_po(self.con, po); service.receive(self.con, po, [(1, 5000, 500)])
        good = service.record_invoice(self.con, po, 1, 4500, 3.074)
        service.set_invoice(self.con, good, "approve"); service.set_invoice(self.con, good, "pay")
        self.assertEqual(self.status("supplier_invoices", "invoice_id", good), "paid")
        again = service.record_invoice(self.con, po, 1, 500, 3.074)      # billing for the rejects
        self.refuse("does not match", service.set_invoice, again, "approve")
        self.refuse("cannot be changed", service.set_invoice, good, "void")                 # the money has left

    def test_invoice_needs_an_approved_order(self):
        po = self.order()
        self.refuse("approved order", service.record_invoice, po, 1, 5000, 3.074)
        service.cancel_po(self.con, po)
        self.refuse("approved order", service.record_invoice, po, 1, 5000, 3.074)

    def test_finished_goods_arrive_in_whole_units(self):
        po, before = service.create_po(self.con, "S10", [("ROP-SPD", 2000)]), self.stock("ROP-SPD", "DC")
        service.approve_po(self.con, po)
        self.refuse("whole units", service.receive, po, [(1, 10.5, 0)])
        self.refuse("whole units", service.receive, po, [(1, 10, 0.5)])
        service.receive(self.con, po, [(1, 10, 1)])
        self.assertEqual(self.stock("ROP-SPD", "DC"), before + 9)

    def test_cancelled_order_does_not_set_the_price(self):
        price = lambda: service.current_cost(self.con, "S01", "RM-LTH")
        before, po = price(), self.order()
        self.con.execute("UPDATE purchase_order_lines SET unit_cost = 9.99 WHERE po_id = ?", (po,))
        self.assertEqual(price(), 9.99)
        service.cancel_po(self.con, po)
        self.assertEqual(price(), before)

    def test_replacement_keeps_a_lower_billed_price(self):
        po = self.order(); service.approve_po(self.con, po); service.receive(self.con, po, [(1, 5000, 500)])
        v = service.record_invoice(self.con, po, 1, 5000, 3.00); service.set_invoice(self.con, v, "dispute")     # cheaper, but billed for the rejects
        new = reports.invoices(self.con, invoice_id=service.replace_invoice(self.con, v))[0]
        self.assertEqual((new["qty_billed"], new["unit_cost_billed"]), (4500, 3.00))

    def test_overbilled_amount_counts_price_and_quantity(self):
        po = self.order(); service.approve_po(self.con, po); service.receive(self.con, po, [(1, 5000, 500)])
        over = lambda qty, cost: reports.invoices(self.con, invoice_id=service.record_invoice(self.con, po, 1, qty, cost))[0]["overbilled"]
        self.assertAlmostEqual(over(5000, 3.574), 5000 * 3.574 - 4500 * 3.074, 2)           # 500 rejects, and 50 cents too much on the rest
        self.con.execute("DELETE FROM supplier_invoices WHERE po_id = ?", (po,))
        self.assertAlmostEqual(over(5000, 3.074), 500 * 3.074, 2)                           # the right price, but 500 too many

    def test_overpriced_invoice_must_be_corrected_before_payment(self):
        po = self.order(); service.approve_po(self.con, po); service.receive(self.con, po, [(1, 5000, 0)])
        v = service.record_invoice(self.con, po, 1, 5000, 3.50)
        self.refuse("does not match", service.set_invoice, v, "approve")
        service.set_invoice(self.con, v, "dispute")
        self.refuse("cannot be changed", service.set_invoice, v, "pay")
        new = service.replace_invoice(self.con, v)
        old, fixed = (reports.invoices(self.con, invoice_id=n)[0] for n in (v, new))
        self.assertEqual((old["status"], old["unit_cost_billed"]), ("void", 3.5))          # the original stays on file
        self.assertEqual((fixed["unit_cost_billed"], fixed["replaces_id"]), (3.074, v))
        service.set_invoice(self.con, new, "pay")

    def test_disputed_invoice_does_not_block_the_right_one(self):
        po = self.order(); service.approve_po(self.con, po); service.receive(self.con, po, [(1, 5000, 0)])
        wrong = service.record_invoice(self.con, po, 1, 5000, 3.50); service.set_invoice(self.con, wrong, "dispute")
        right = service.record_invoice(self.con, po, 1, 5000, 3.074)
        service.set_invoice(self.con, right, "approve"); service.set_invoice(self.con, right, "pay")
        self.refuse("nothing left to bill", service.replace_invoice, wrong)                 # never pay twice
        service.set_invoice(self.con, wrong, "void")

    def test_tiny_invoice_is_refused(self):
        po = self.order(); service.approve_po(self.con, po)
        self.refuse("more than 0", service.record_invoice, po, 1, "0.001", 3)

    def test_early_invoice_can_be_voided_so_the_order_can_be_cancelled(self):
        po = self.order(); service.approve_po(self.con, po)
        v = service.record_invoice(self.con, po, 1, 5000, 3.074)
        self.refuse("Void the invoice first", service.cancel_po, po)
        service.set_invoice(self.con, v, "void"); service.cancel_po(self.con, po)

    def test_closing_a_partial_order_stops_expecting_the_rest(self):
        incoming = lambda: next(r for r in reports.inventory(self.con) if r["item_id"] == "RM-LTH")["on_order"]
        before, po = incoming(), self.order()
        self.refuse("partly delivered", service.close_po, po)
        service.approve_po(self.con, po); service.receive(self.con, po, [(1, 1000, 0)])
        self.assertEqual(incoming(), before + 4000)
        service.close_po(self.con, po); self.assertEqual(incoming(), before)

    def test_closed_order_counts_only_what_arrived_as_spend(self):
        spend = lambda: next(r for r in reports.supplier_scorecard(self.con) if r["supplier_id"] == "S01")["spend"]
        before, po = spend(), self.order()
        service.approve_po(self.con, po); service.receive(self.con, po, [(1, 1000, 0)]); service.close_po(self.con, po)
        self.assertAlmostEqual(spend() - before, 1000 * 3.074, 2)

    def test_drafts_and_cancelled_orders_are_not_spend(self):
        spend = lambda: next(r for r in reports.supplier_scorecard(self.con) if r["supplier_id"] == "S01")["spend"]
        before, po = spend(), self.order()
        self.assertAlmostEqual(spend(), before, 2)
        service.approve_po(self.con, po); self.assertAlmostEqual(spend() - before, 5000 * 3.074, 2)
        service.cancel_po(self.con, po); self.assertAlmostEqual(spend(), before, 2)

    def test_odd_decimals_can_be_fully_received(self):
        po = service.create_po(self.con, "S06", [("RM-THR", 50)]); service.approve_po(self.con, po)
        for q in (9.7, 1.53, 5.36, 33.41): service.receive(self.con, po, [(1, q, 0)])
        self.assertEqual(self.status("purchase_orders", "po_id", po), "received")


class Sales(Case):
    def order(self, qty=20, channel="gym"):
        name = self.con.execute("SELECT name FROM customers WHERE channel = ?", (channel,)).fetchone()[0]
        return service.create_so(self.con, name, [("GLV-TR-14", qty), ("ROP-SPD", 5)])

    def test_channel_sets_price_and_promise(self):
        for channel, price, due in (("wholesale", 51.7, "2027-01-04"), ("gym", 70.5, "2026-12-30"), ("online", 94, "2026-12-27")):
            so = self.order(channel=channel)
            self.assertEqual(self.con.execute("SELECT unit_price FROM sales_order_lines WHERE so_id = ? AND line_no = 1", (so,)).fetchone()[0], price)
            self.assertEqual(service.get_so(self.con, so)["promised_date"], due)

    def test_partial_then_full_shipment(self):
        so, before = self.order(), self.stock("GLV-TR-14", "DC")
        service.ship(self.con, so, [(1, 8), (2, 0)], "Mesa LTL")
        self.assertEqual(self.status("sales_orders", "so_id", so), "partial")
        self.refuse("nothing shipped", service.cancel_so, so)
        self.refuse("only 12 left", service.ship, so, [(1, 13)], "Mesa LTL")
        service.ship(self.con, so, [(1, 12), (2, 5)], "Mesa LTL", "42.50")
        self.assertEqual(self.status("sales_orders", "so_id", so), "shipped")
        self.assertEqual(self.stock("GLV-TR-14", "DC"), before - 20)
        self.refuse("already closed", service.ship, so, [(1, 1)], "Mesa LTL")

    def test_cannot_ship_stock_we_do_not_have(self):
        so = self.order(qty=100000)
        self.refuse("Not enough Leather training gloves 14 oz", service.ship, so, [(2, 5), (1, 100000)], "Mesa LTL")

    def test_only_known_carriers(self):
        so = self.order()
        for carrier in ("Bob's Van", "", None):
            self.refuse("Choose a carrier", service.ship, so, [(1, 1)], carrier)

    def test_open_order_value_falls_as_units_ship(self):
        value = lambda: reports.open_sales(self.con)["value"]
        before, so = value(), self.order()
        lines = [r[0] for r in self.con.execute("SELECT unit_price FROM sales_order_lines WHERE so_id = ? ORDER BY line_no", (so,))]
        self.assertAlmostEqual(value() - before, 20 * lines[0] + 5 * lines[1], 2)
        service.ship(self.con, so, [(1, 8)], "Mesa LTL")
        self.assertAlmostEqual(value() - before, 12 * lines[0] + 5 * lines[1], 2)

    def test_monthly_sales_leave_out_cancelled_orders(self):
        month = lambda: next((r["revenue"], r["orders"]) for r in reports.revenue_by_month(self.con) if r["label"] == db.today()[:7])
        (revenue, orders), so = month(), self.order()
        self.assertEqual(month()[1], orders + 1)
        self.assertGreater(month()[0], revenue)
        service.cancel_so(self.con, so)
        self.assertEqual(month()[1], orders)
        self.assertAlmostEqual(month()[0], revenue, 2)

    def test_bad_orders_are_refused(self):
        self.refuse("No customer", service.create_so, "Nobody", [("ROP-SPD", 1)])
        gym = self.con.execute("SELECT name FROM customers WHERE channel = 'gym'").fetchone()[0]
        self.refuse("not a product we sell", service.create_so, gym, [("RM-LTH", 1)])
        self.refuse("more than 0", service.create_so, gym, [("ROP-SPD", 0)])

    def test_closing_a_partial_order_frees_the_promise(self):
        so = self.order(); before = reports.promised(self.con)["GLV-TR-14"]
        service.ship(self.con, so, [(1, 5)], "Mesa LTL"); service.close_so(self.con, so)
        self.assertEqual(reports.promised(self.con)["GLV-TR-14"], before - 20)
        self.refuse("already closed", service.ship, so, [(1, 1)], "Mesa LTL")

    def test_cancel_open_order(self):
        so = self.order(); service.cancel_so(self.con, so)
        self.assertEqual(self.status("sales_orders", "so_id", so), "cancelled")

    def test_two_people_cannot_ship_the_same_units(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        path = pathlib.Path(folder.name) / "t.db"; path.write_bytes(original())
        self.con.close(); self.con = db.connect(path)                    # two people need a database on disk
        so, results = self.order(qty=10), []
        def go():
            con = db.connect(path)
            try: service.ship(con, so, [(1, 10)], "Mesa LTL"); results.append("ok")
            except RuleError: results.append("refused")
            finally: con.close()
        ts = [threading.Thread(target=go) for _ in range(4)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(sorted(results), ["ok", "refused", "refused", "refused"])


class Reports(Case):
    def test_worst_month_matches_the_data_guide(self):
        months = {r["label"]: r["pct"] for r in reports.on_time_by_month(self.con)}
        self.assertAlmostEqual(min(months.values()), months["2022-08"])
        self.assertAlmostEqual(months["2022-08"], 60.5, 1)

    def test_51_overpriced_invoices(self):
        self.assertEqual(sum(r["over_price"] for r in reports.invoices(self.con)), 51)

    def test_late_lists_put_the_most_overdue_first(self):
        waiting = [r[0] for r in self.con.execute("SELECT po_id FROM purchase_orders WHERE status = 'approved' ORDER BY po_id DESC LIMIT 2")]
        for po, due in zip(waiting, ("2026-12-02", "2026-12-01")):       # make two more orders late, the newest one less so
            self.con.execute("UPDATE purchase_order_lines SET due_date = ? WHERE po_id = ?", (due, po))
        late = [r["po_id"] for r in reports.purchase_orders(self.con, "late")]
        self.assertEqual((late[:2], len(late)), (waiting[::-1], 3))

    def test_due_today_is_not_late(self):
        so = service.create_so(self.con, self.con.execute("SELECT name FROM customers").fetchone()[0], [("ROP-SPD", 1)])
        po = service.create_po(self.con, "S01", [("RM-LTH", 5000)]); service.approve_po(self.con, po)
        wo = service.create_work_order(self.con, "SA-FC-14", 10)
        def late(due):
            self.con.execute("UPDATE sales_orders SET promised_date = ? WHERE so_id = ?", (due, so))
            self.con.execute("UPDATE purchase_order_lines SET due_date = ? WHERE po_id = ?", (due, po))
            self.con.execute("UPDATE work_orders SET due_date = ? WHERE wo_id = ?", (due, wo))
            sales = reports.sales_orders(self.con, "late")
            return (reports.open_sales(self.con)["late"], sales[1], [o["late"] for o in reports.sales_orders(self.con, search=f"SO-{so}")[0]],
                    po in [o["po_id"] for o in reports.purchase_orders(self.con, "late")], wo in [w["wo_id"] for w in reports.work_orders(self.con, "late")],
                    [w["late"] for w in reports.work_orders(self.con, search=f"WO-{wo}")])
        n = late(db.days_from_today(1))[0]
        self.assertEqual(late(db.today()), (n, n, [0], False, False, [False]))
        self.assertEqual(late(db.days_from_today(-1)), (n + 1, n + 1, [1], True, True, [True]))

    def test_search_treats_wildcards_as_text(self):
        self.assertEqual(reports.sales_orders(self.con, search="%")[1], 0)
        self.assertEqual(reports.sales_orders(self.con, search="SO-50001")[1], 1)


if __name__ == "__main__":
    unittest.main()
