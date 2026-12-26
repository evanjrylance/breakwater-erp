"""MRP tests. The first group uses a tiny company whose plan was worked out by hand."""
import datetime
import pathlib
import unittest

from erp import db, mrp, reports, service
from tests.test_rules import Case

ROOT = pathlib.Path(__file__).resolve().parent.parent
D = datetime.date


class TinyCompany(unittest.TestCase):
    """One glove sells 10 a day. It takes 7 days to make and uses 2 straps, which take 21 days to buy, 500 at a time.
    Today is Friday, December 25, 2026. Week 0 runs through Sunday, January 3."""

    def setUp(self):
        self.con = con = db.connect(":memory:")
        con.executescript((ROOT / "schema.sql").read_text())
        con.execute("INSERT INTO warehouses VALUES ('PLANT', 'Plant', '', ''), ('DC', 'DC', '', '')")
        con.execute("INSERT INTO items VALUES ('GLOVE', 'Glove', 'finished', 'make', 'pair', 50, NULL, 7, 0, 3650), ('STRAP', 'Strap', 'component', 'buy', 'each', NULL, 1, 21, 0, NULL)")
        con.execute("INSERT INTO suppliers VALUES ('S1', 'Main', '', '', 'ocean', NULL, 1, 0, '')")
        con.execute("INSERT INTO supplier_items VALUES ('S1', 'STRAP', 1, 21, 500, 1)")
        con.execute("INSERT INTO bom_lines VALUES ('GLOVE', 'STRAP', 2, 0)")
        con.execute("INSERT INTO work_centers VALUES ('SEW', 'Sewing', 1, 8, 1, 30)")
        con.execute("INSERT INTO routing_steps VALUES ('GLOVE', 10, 'SEW', 0.5)")
        for w in range(30):
            con.execute("INSERT INTO forecasts VALUES ('GLOVE', ?, 70)", ((D(2026, 12, 21) + datetime.timedelta(weeks=w)).isoformat(),))
        con.execute("INSERT INTO inventory_transactions VALUES (1, '2026-12-25', 'GLOVE', 'DC', 'opening', 100, '')")

    def tearDown(self): self.con.close()
    def plan(self, item): return mrp.build_plan(self.con)["items"][item]
    def ending(self, item, n): return [w["ending"] for w in self.plan(item)["weeks"][:n]]
    def orders(self, item, n): return [(o["qty"], o["start"], o["due"]) for o in self.plan(item)["orders"][:n]]

    def test_gloves(self):
        # Week 0: 100 - 9 days x 10 = 10 left. Week 1 needs 70, so make 60, starting 7 days earlier.
        self.assertEqual(self.orders("GLOVE", 2), [(60, D(2026, 12, 28), D(2027, 1, 4)), (70, D(2027, 1, 4), D(2027, 1, 11))])
        self.assertEqual(self.ending("GLOVE", 3), [10, 0, 0])

    def test_straps(self):
        # Glove orders start with 60, 70, 70... so straps needed are 120, 140, 140...
        # The first delivery can only arrive January 15, in week 2. By then 400 are owed: 500 - 400 = 100 left.
        self.assertEqual(self.ending("STRAP", 4), [-120, -260, 100, 460])
        self.assertEqual(self.orders("STRAP", 2), [(500, D(2026, 12, 25), D(2027, 1, 15)), (500, D(2026, 12, 28), D(2027, 1, 18))])

    def test_shortage_is_reported(self):
        p = mrp.build_plan(self.con)["problems"]
        self.assertEqual([(x["item"]["item_id"], x["short"]) for x in p], [("STRAP", {"week": 0, "units": 120, "worst_week": 1, "worst": 260})])

    def test_backup_supplier_is_only_offered_for_weeks_it_can_help(self):
        # A 14-day supplier delivers January 8, in week 1. Week 0 is already lost, so only week 1's 260 can be covered.
        self.con.execute("INSERT INTO suppliers VALUES ('S2', 'Backup', '', '', 'truck', NULL, 1, 0, '')")
        self.con.execute("INSERT INTO supplier_items VALUES ('S2', 'STRAP', 2, 14, 100, 0)")
        backup = lambda: mrp.build_plan(self.con)["problems"][0]["backup"]
        self.assertEqual((backup()["qty"], backup()["arrives"]), (300, D(2027, 1, 8)))
        self.con.execute("INSERT INTO purchase_orders VALUES (1, 'S2', '2026-12-25', 'approved')")
        self.con.execute("INSERT INTO purchase_order_lines VALUES (1, 1, 'STRAP', 300, 2, '2027-01-08')")
        self.assertIsNone(backup())                                     # the advice does not repeat

    def test_workload(self):
        sew = mrp.build_plan(self.con)["load"]["SEW"]
        self.assertEqual((sew["capacity"], sew["hours"][:2]), (40, [30, 35]))       # 60 and 70 gloves at half an hour each

    def test_work_on_the_floor_is_counted_apart(self):
        self.con.execute("INSERT INTO work_orders (item_id, qty_planned, start_date, due_date, status) VALUES ('GLOVE', 80, '2026-12-20', '2026-12-30', 'released'), "
                         "('GLOVE', 20, '2026-12-20', '2026-12-30', 'in_progress'), ('GLOVE', 10, '2026-12-28', '2027-01-04', 'planned')")
        sew = mrp.build_plan(self.con)["load"]["SEW"]
        self.assertEqual((sew["on_floor"], sew["hours"][0]), (50, 5))                # 100 started gloves; week 0 needs only the 10 planned ones

    def test_do_now_means_starting_within_seven_days(self):
        for lead, start, now in ((3, D(2027, 1, 1), True), (2, D(2027, 1, 2), False)):       # due Monday, January 4: 7 and 8 days from today
            self.con.execute("UPDATE items SET lead_time_days = ? WHERE item_id = 'GLOVE'", (lead,))
            first = self.plan("GLOVE")["orders"][0]
            self.assertEqual((first["start"], first["now"]), (start, now))

    def test_whole_units_are_rounded_up(self):
        self.con.execute("UPDATE bom_lines SET scrap_rate = 0.02")                   # 60 gloves x 2 straps x 1.02 = 122.4
        self.assertEqual(self.ending("STRAP", 1), [-123])
        self.con.execute("UPDATE items SET uom = 'sq ft' WHERE item_id = 'STRAP'")
        self.assertEqual(self.ending("STRAP", 1), [-122.4])

    def test_promised_orders_and_open_orders_count(self):
        self.con.execute("INSERT INTO work_orders (item_id, qty_planned, start_date, due_date, status) VALUES ('GLOVE', 80, '2026-12-20', '2026-12-30', 'released')")
        self.assertEqual(self.ending("GLOVE", 2), [90, 20])

    def test_late_order_the_plan_relies_on(self):
        self.con.execute("INSERT INTO purchase_orders VALUES (1, 'S1', '2026-11-01', 'approved')")
        self.con.execute("INSERT INTO purchase_order_lines VALUES (1, 1, 'STRAP', 900, 1, '2026-12-01')")
        p = mrp.build_plan(self.con)["problems"][0]
        self.assertIsNone(p["short"])
        self.assertEqual((p["if_late"]["week"], p["if_late"]["units"], [s["number"] for s in p["late"]]), (0, 120, [1]))

    def test_late_order_is_reported_even_when_a_shortage_is_certain(self):
        self.con.execute("INSERT INTO purchase_orders VALUES (1, 'S1', '2026-11-01', 'approved')")
        self.con.execute("INSERT INTO purchase_order_lines VALUES (1, 1, 'STRAP', 130, 1, '2026-12-01')")
        p = mrp.build_plan(self.con)["problems"][0]
        self.assertEqual(((p["short"]["week"], p["short"]["units"]), (p["if_late"]["week"], p["if_late"]["units"])), ((1, 130), (0, 120)))

    def test_draft_order_is_flagged_until_approved(self):
        self.con.execute("INSERT INTO purchase_orders VALUES (1, 'S1', '2026-12-25', 'draft')")
        self.con.execute("INSERT INTO purchase_order_lines VALUES (1, 1, 'STRAP', 900, 1, '2026-12-28')")
        self.assertEqual(mrp.build_plan(self.con)["problems"][0]["if_draft"]["units"], 120)
        self.con.execute("UPDATE purchase_orders SET status = 'approved'")
        self.assertEqual(mrp.build_plan(self.con)["problems"], [])

    def test_materials_at_the_wrong_site_do_not_count(self):
        self.con.execute("INSERT INTO inventory_transactions VALUES (2, '2026-12-25', 'STRAP', 'DC', 'opening', 9999, '')")
        self.assertEqual(self.ending("STRAP", 1), [-120])


class RealCompany(Case):
    def picks(self, kind=None):
        return {(o["item_id"], o["due"].isoformat(), int(o["qty"])) for o in mrp.build_plan(self.con)["orders"] if o["now"] and kind in (None, o["type"])}

    def test_stock_adds_up_every_week(self):
        for i, p in mrp.build_plan(self.con)["items"].items():
            balance = p["starting"]
            for w in p["weeks"]:
                balance += w["arriving"] + w["planned"] - w["needed"]
                self.assertAlmostEqual(w["ending"], balance, 1, i)
            for o in p["orders"]:
                self.assertGreaterEqual(o["start"], db.TODAY)
                self.assertFalse([w for w in p["weeks"] if w["start"] > o["due"] and w["ending"] < p["safety"] - 0.01], i)

    def test_accepting_everything_leaves_nothing_to_do(self):
        before = mrp.build_plan(self.con)
        works, buys = service.accept_plan(self.con, self.picks())
        self.assertTrue(works and buys)
        self.assertEqual(self.picks(), set())
        later = lambda plan: [(o["item_id"], o["qty"], o["start"]) for o in plan["orders"] if o["type"] == "make" and not o["now"]]
        self.assertEqual(later(before), later(mrp.build_plan(self.con)))        # the rest of the production plan did not move
        saved = self.con.execute("SELECT COUNT(*), COUNT(converted_to) FROM planned_orders").fetchone()
        self.assertEqual(tuple(saved), (len(before["orders"]), sum(o["now"] for o in before["orders"])))

    def test_backup_supplier_fixes_the_leather_shortage(self):
        short = lambda: [p for p in mrp.build_plan(self.con)["problems"] if p["item"]["item_id"] == "RM-LTH"]
        p = short()[0]
        qty = p["backup"]["qty"]
        self.assertEqual((mrp.week_start(p["short"]["week"]), p["backup"]["offer"]["supplier_id"], qty), (D(2027, 1, 18), "S02", 6300))
        self.assertLess(p["short"]["week"], mrp.week_of(db.TODAY + datetime.timedelta(days=70)))         # too soon for a normal order
        po = service.create_po(self.con, "S02", [("RM-LTH", qty)])
        self.assertIsNone(short()[0]["short"])
        self.assertTrue(short()[0]["if_draft"])                          # still listed, because it is only a draft
        service.approve_po(self.con, po)
        self.assertEqual(short(), [])

    def test_old_screen_cannot_create_orders(self):
        self.refuse("plan has changed", service.accept_plan, {("GLV-TR-14", "2030-01-01", 10)})
        self.refuse("at least one", service.accept_plan, set())
        shown = {p for p in self.picks() if p[0] == "GLV-TR-14"}
        gym = self.con.execute("SELECT name FROM customers WHERE channel = 'gym'").fetchone()[0]
        so = service.create_so(self.con, gym, [("GLV-TR-14", 400)])
        self.refuse("plan has changed", service.accept_plan, shown)      # the quantities on screen are out of date
        service.cancel_so(self.con, so)
        picks = self.picks("make"); service.accept_plan(self.con, picks)
        self.refuse("plan has changed", service.accept_plan, picks)

    def test_start_and_finish_production(self):
        wo = service.create_work_order(self.con, "SA-FC-14", 100)
        foam, cores = self.stock("RM-FOAM", "PLANT"), self.stock("SA-FC-14", "PLANT")
        self.refuse("has been started", service.finish_work_order, wo, 0)
        service.start_work_order(self.con, wo)
        self.assertAlmostEqual(self.stock("RM-FOAM", "PLANT"), foam - 367.5, 2)       # 100 x 3.5 sq ft + 5% scrap
        self.refuse("not started", service.cancel_work_order, wo)
        self.refuse("cannot be more", service.finish_work_order, wo, 101)
        self.assertEqual(service.finish_work_order(self.con, wo, 3), 97)
        self.assertEqual(self.stock("SA-FC-14", "PLANT"), cores + 97)
        done = service.get_wo(self.con, wo)
        self.assertEqual((done["qty_completed"], done["qty_scrapped"], done["completed_date"]), (97, 3, db.today()))
        self.refuse("has been started", service.finish_work_order, wo, 0)

    def test_work_order_dates(self):
        lead = self.con.execute("SELECT lead_time_days FROM items WHERE item_id = 'SA-FC-14'").fetchone()[0]
        self.assertGreater(lead, 0)
        wo = service.create_work_order(self.con, "SA-FC-14", 10)
        dates = lambda: (service.get_wo(self.con, wo)["start_date"], service.get_wo(self.con, wo)["due_date"])
        self.assertEqual(dates(), (db.today(), db.days_from_today(lead)))
        self.con.execute("UPDATE work_orders SET start_date = ? WHERE wo_id = ?", (db.days_from_today(5), wo))      # planned for later, started today
        service.start_work_order(self.con, wo)
        self.assertEqual(dates(), (db.today(), db.days_from_today(lead)))

    def test_production_cannot_start_without_materials(self):
        wo = service.create_work_order(self.con, "GLV-TR-14", 5000)
        self.refuse("Not enough material at the plant: Foam core set 14 oz", service.start_work_order, wo)
        self.refuse("bought, not made", service.create_work_order, "RM-LTH", 5)
        service.cancel_work_order(self.con, wo)
        self.assertEqual(self.status("work_orders", "wo_id", wo), "cancelled")


if __name__ == "__main__":
    unittest.main()
