"""Digital twin tests: a tiny company worked out by hand, then rules that must hold for the real one."""
import datetime
import functools
import unittest
from unittest import mock

from erp import db, mrp, pages, service, twin
from tests import test_mrp
from tests.test_rules import Case

D = datetime.date


def calm(c, days):
    """A future with no surprises: nothing ordered, every delivery on time."""
    return {"orders": [[] for _ in range(days + 1)], "luck": {s: [(0, 0)] * (days + 1) for s in c.suppliers},
            "opening": [(s, i, due, due, qty, 0) for s, i, due, _, qty in c.coming]}


@functools.cache
def today():
    """The real company today, read once and shared by the tests that change no records."""
    con = db.existing(db.SOURCE, "ro"); con.row_factory = db.sqlite3.Row
    try: return twin.Company(con)
    finally: con.close()


class TinyCompany(unittest.TestCase):
    """The glove company from test_mrp: 100 gloves in stock, 2 straps per glove, one machine making 16 gloves a day.
    Day 0 is Friday, December 25, 2026."""

    def setUp(self):
        test_mrp.TinyCompany.setUp(self)
        self.con.execute("INSERT INTO channels VALUES ('online', 1, 1, 2, '')")

    def tearDown(self): self.con.close()

    def run_twin(self, orders=(), days=28, event=twin.NONE, decisions=None, rejects=0, **plan):
        c = twin.Company(self.con)
        luck = calm(c, days)
        luck["opening"] = [(*o[:5], rejects) for o in luck["opening"]]
        for t, qty in orders:
            luck["orders"][t].append(("GLOVE", "online", qty))
        return twin.simulate(c, luck, event, days=days, decisions=decisions if decisions is not None else {}, **plan)

    def test_ships_from_stock_then_runs_out(self):
        # Orders of 60 on Monday the 28th (day 3) and Tuesday. 100 are in stock, so 20 of the second order never ship on time.
        r = self.run_twin([(3, 60), (4, 60)])
        self.assertEqual((sum(r["due"]), sum(r["kept"]), r["late"], r["shipped"]), (120, 100, 20, 100))

    def test_customers_give_up(self):
        # The 20 missing gloves were due on day 6. Online customers wait 14 days, then cancel: 20 lost at $50 less the $2 of straps and no labor.
        self.con.execute("UPDATE work_centers SET labor_rate = 0")
        self.assertAlmostEqual(self.run_twin([(3, 60), (4, 60)])["lost"], 20 * 48)
        self.assertEqual(self.run_twin([(3, 60), (4, 60)], days=20)["lost"], 0)         # day 20 is exactly 14 days late

    def test_production_takes_materials_machines_and_time(self):
        # 32 gloves need 64 straps and 16 hours: 2 days of the one machine. Planned Monday (day 3), finished Tuesday, sent to the warehouse Wednesday.
        self.con.execute("INSERT INTO inventory_transactions VALUES (2, '2026-12-25', 'STRAP', 'PLANT', 'opening', 64, '')")
        r = self.run_twin([(5, 132)], decisions={3: ([("GLOVE", 32)], [])})
        self.assertEqual((r["built_total"], sum(r["kept"]), r["late"]), (32, 132, 0))
        self.con.execute("UPDATE inventory_transactions SET qty = 63 WHERE txn_id = 2")
        r = self.run_twin([(5, 132)], decisions={3: ([("GLOVE", 32)], [])})
        self.assertEqual((r["built_total"], r["late"]), (0, 32))
        self.assertGreater(r["idle"]["STRAP"], 0)

    def test_stitching_breakdown_and_overtime(self):
        self.con.execute("INSERT INTO inventory_transactions VALUES (2, '2026-12-25', 'STRAP', 'PLANT', 'opening', 9999, '')")
        plan = {3: ([("GLOVE", 80)], [])}                                               # 40 hours: 5 normal days, or 4 with 25% overtime
        built = lambda days, **k: self.run_twin(days=days, decisions=plan, **k)["built_total"]
        self.assertEqual((built(8), built(10)), (0, 80))                                # days 3 to 7 have a holiday on day 7, so it ends on day 10
        r = self.run_twin(days=6, decisions=plan, overtime=1)
        self.assertEqual((r["built_total"], r["cost"]["overtime"]), (80, 8 * 30 * 0.5)) # 2 extra hours a day for 4 days, extra half of $30

    def test_overtime_costs_only_the_hours_really_worked(self):
        # Half as efficient: 4 standard hours a day, or 5 with overtime. The fifth takes 2 hours on the clock, at an extra half of $30.
        self.con.execute("INSERT INTO inventory_transactions VALUES (2, '2026-12-25', 'STRAP', 'PLANT', 'opening', 9999, '')")
        self.con.execute("UPDATE work_centers SET efficiency = 0.5")
        run = lambda day, gloves, **k: self.run_twin(days=day, decisions={day: ([("GLOVE", gloves)], [])}, overtime=3, **k)
        cost = lambda *a, **k: (lambda r: (r["built_total"], r["cost"]["overtime"], r["spent"], r["profit"]))(run(*a, **k))
        self.assertEqual(cost(3, 10), (10, 30, 30, -30))
        self.assertEqual(cost(3, 8), (8, 0, 0, 0))                                      # fits in a normal day, so overtime costs nothing
        # Without a disruption it runs 42 days from day 3, so day 42 (Friday, February 5) has it and day 45 does not.
        self.assertEqual((cost(42, 10)[:2], cost(45, 10)[:2]), ((10, 30), (0, 0)))
        self.assertEqual(cost(45, 10, event=twin.disruption("stitching", 3, 1, 0))[:2], (10, 30))      # counted from the end of a disruption

    def test_rejected_units_never_enter_stock(self):
        self.con.execute("INSERT INTO purchase_orders VALUES (1, 'S1', '2026-12-01', 'approved')")
        self.con.execute("INSERT INTO purchase_order_lines VALUES (1, 1, 'STRAP', 64, 1, '2026-12-28')")   # day 3; half of it is bad
        built = lambda gloves, bad: self.run_twin(days=10, decisions={3: ([("GLOVE", gloves)], [])}, rejects=bad)["built_total"]
        self.assertEqual((built(32, 0), built(32, 0.5), built(16, 0.5), built(17, 0.5)), (32, 0, 16, 0))

    def test_scrap_is_lost(self):
        self.con.execute("INSERT INTO inventory_transactions VALUES (2, '2026-12-25', 'STRAP', 'PLANT', 'opening', 60, '')")
        self.con.execute("INSERT INTO work_orders VALUES (1, 'GLOVE', 100, 90, 10, '2026-10-01', '2026-10-08', '2026-10-08', 'completed')")    # 10% was scrapped
        r = self.run_twin([(5, 130)], decisions={3: ([("GLOVE", 30)], [])})
        self.assertEqual((r["built_total"], r["shipped"]), (27, 127))

    def test_supplier_shutdown_holds_back_what_has_not_sailed(self):
        # Goods sail 30 days before they are due. Closed days 7 to 21: due on day 40 means sailing on day 10, so it waits 11 days,
        # until day 51, a Sunday. It is unloaded on day 52, and 32 gloves take 2 days.
        self.con.execute("INSERT INTO purchase_orders VALUES (1, 'S1', '2026-12-01', 'approved')")
        self.con.execute("INSERT INTO purchase_order_lines VALUES (1, 1, 'STRAP', 64, 1, '2027-02-03')")   # day 40
        self.con.execute("UPDATE supplier_items SET lead_time_days = 70")                # ordered long before it sails
        built = lambda days, **k: self.run_twin(days=days, decisions={3: ([("GLOVE", 32)], [])}, **k)["built_total"]
        stop = twin.disruption("supplier", 7, 2)
        with mock.patch.object(twin, "MAIN", "S1"):
            self.assertEqual((built(41), built(52, event=stop), built(53, event=stop)), (32, 0, 32))
            self.assertEqual(built(41, event=twin.disruption("supplier", 11, 2)), 32)   # it sailed the day before
        self.assertEqual(built(41, event=stop), 32)                                     # another supplier is not affected

    def test_backup_leather_costs_the_difference_in_price(self):
        # Day 1: the backup takes 14 days, plus 7 until the next review. 21 days x 10 gloves x 2 straps = 420, so buy 500 at $3 instead of $1.
        self.con.execute("INSERT INTO suppliers VALUES ('S2', 'Backup', '', '', 'truck', NULL, 1, 0, '')")
        self.con.execute("INSERT INTO supplier_items VALUES ('S2', 'STRAP', 3, 14, 100, 0)")
        with mock.patch.multiple(twin, LEATHER="STRAP", MAIN="S1", BACKUP="S2"):
            r = self.run_twin(days=2, backup=1)
        self.assertEqual((r["cost"]["backup"], r["spent"], r["profit"]), (1000, 1000, -1000))

    def test_demand_jump_needs_real_stock(self):
        jump = twin.disruption("demand", 3, 1, 0.5)                                     # days 3 to 9: 40 becomes 60
        r = self.run_twin([(3, 40), (10, 40)], event=jump)
        self.assertEqual((sum(r["due"]), r["shipped"], r["late"]), (100, 100, 0))
        r = self.run_twin([(3, 80)], event=jump)
        self.assertEqual((sum(r["due"]), r["shipped"], r["late"]), (120, 100, 20))

    def test_compare_by_hand(self):
        # Four futures. Overtime when machines fail gains 30, 20, 10 and -10: 12.5 on average, but give or take 17.1, so not clear.
        # Overtime now gains 5, 15, 5 and 15: 10 on average, give or take 5.8, so clear. "Ahead" counts the futures where a plan earned more.
        gains = {None: (0, 0, 0, 0), 14: (30, 20, 10, -10), 1: (5, 15, 5, 15)}
        late, spent = {None: 1000, 14: 800, 1: 900}, {None: 0, 14: 400, 1: 100}
        c = twin.Company(self.con)
        blank = twin.simulate(c, calm(c, 7), days=7)
        def fake(company, seed, event=twin.NONE, overtime=None):
            return {**blank, "profit": 1000 * seed + gains[overtime][seed], "late": late[overtime] if event["kind"] else 400, "spent": spent[overtime]}
        with mock.patch.object(twin, "future", lambda company, seed: seed), mock.patch.object(twin, "simulate", fake):
            r = twin.compare(c, "stitching", 14, 4, 50, runs=4)
        found = {k: tuple(p[x] for x in ("gain", "ahead", "clear", "saved", "each")) for k, p in r["plans"].items()}
        self.assertEqual(found, {"none": (0, 0, False, 0, None), "overtime": (12.5, 3, False, 200, 2), "overtime_now": (10, 4, True, 100, 1)})
        self.assertEqual((r["extra"], r["value"]), (600, "overtime_now"))               # the cheapest way to get one more unit out on time

    def test_port_closure_moves_deliveries(self):
        # Closed days 10 to 24. A ship due on day 10 waits until day 24, one due on day 20 until 29. By day 38 the queue is gone.
        self.assertEqual([twin.through_port(d, 10, 24) for d in (9, 10, 20, 24, 37, 38, 50)], [9, 24, 29, 31, 38, 38, 50])
        self.con.execute("INSERT INTO purchase_orders VALUES (1, 'S1', '2026-12-01', 'approved')")
        self.con.execute("INSERT INTO purchase_order_lines VALUES (1, 1, 'STRAP', 64, 1, '2027-01-04')")   # day 10
        port = twin.disruption("port", 10, 2)
        plan = {3: ([("GLOVE", 32)], [])}
        built = lambda days, **k: self.run_twin(days=days, decisions=plan, **k)["built_total"]
        self.assertEqual((built(11), built(24, event=port), built(25, event=port)), (32, 0, 32))
        r = self.run_twin(days=18, decisions=plan, event=port, divert=True)             # 7 days late instead of 14
        self.assertEqual((r["built_total"], r["cost"]["divert"]), (32, 64 * 1 * 0.08))

    def test_slow_shipping_delays_only_ocean_deliveries_in_the_window(self):
        self.con.execute("INSERT INTO purchase_orders VALUES (1, 'S1', '2026-12-01', 'approved')")
        self.con.execute("INSERT INTO purchase_order_lines VALUES (1, 1, 'STRAP', 64, 1, '2027-01-04')")   # day 10
        built = lambda days, event: self.run_twin(days=days, decisions={3: ([("GLOVE", 32)], [])}, event=event)["built_total"]
        slow = twin.disruption("slow", 10, 2, 7)                                        # arrives day 17 instead of 10
        self.assertEqual((built(17, slow), built(18, slow)), (0, 32))
        self.assertEqual(built(11, twin.disruption("slow", 11, 2, 7)), 32)              # it docked the day before the trouble started
        self.con.execute("UPDATE suppliers SET transport_mode = 'truck'")
        self.assertEqual(built(11, slow), 32)

    def test_planner_follows_the_same_rule_as_the_erp(self):
        # Monday, day 3: gloves for 7 days to make + 7 until the next review = 140 at 10 a day, less 100 in stock.
        c = twin.Company(self.con)
        self.assertEqual(round(c.expected("GLOVE", 3, 17)), 140)
        self.con.execute("INSERT INTO inventory_transactions VALUES (2, '2026-12-25', 'STRAP', 'PLANT', 'opening', 80, '')")
        self.assertEqual(twin.simulate(c := twin.Company(self.con), calm(c, 9), days=9)["built_total"], 40)

    def test_drafts_do_not_count(self):
        self.con.execute("INSERT INTO purchase_orders VALUES (1, 'S1', '2026-12-01', 'draft')")
        self.con.execute("INSERT INTO purchase_order_lines VALUES (1, 1, 'STRAP', 64, 1, '2027-01-04')")
        self.assertEqual(twin.Company(self.con).coming, [])


class RealCompany(Case):
    def test_same_seed_same_answer_and_every_unit_accounted_for(self):
        c = today()
        f = twin.future(c, 1)
        a, b = twin.simulate(c, f), twin.simulate(c, twin.future(c, 1))
        self.assertEqual(a, b)
        ordered = sum(q for day in f["orders"] for *_, q in day) + sum(w[4] for w in c.waiting)
        made = a["built_total"] + sum(c.stock[i] for i in c.products)
        self.assertLessEqual(a["shipped"], ordered)
        self.assertGreater(made, 0)
        for r in (a, twin.simulate(c, f, twin.disruption("supplier", 7, 8))):
            self.assertTrue(all(0 <= k <= d for k, d in zip(r["kept"], r["due"])))
            self.assertTrue(all(0 <= k <= d for i in c.products for k, d in zip(r["item_kept"][i], r["item_due"][i])))
            self.assertAlmostEqual(sum(sum(x) for x in r["item_due"].values()), sum(r["due"]))

    def test_worse_disruptions_do_more_damage(self):
        c = today()
        futures = [twin.future(c, s) for s in range(12)]
        late = lambda **k: sum(twin.simulate(c, f, **k)["late"] for f in futures)
        port = [late(event=twin.disruption("port", 14, w)) for w in (0, 2, 4, 8)]
        self.assertEqual(port, sorted(port))
        self.assertEqual(port[0], late())                                               # a closure of zero weeks changes nothing
        stitching = [late(event=twin.disruption("stitching", 14, 4, s)) for s in (0, 0.25, 0.75)]
        self.assertEqual(stitching, sorted(stitching))

    def test_past_dates_use_only_what_was_known(self):
        when = D(2026, 3, 15)
        before = twin.Company(self.con, when)
        for sql in ("DELETE FROM receipts WHERE receipt_date > '2026-03-15'", "DELETE FROM inventory_transactions WHERE txn_date > '2026-03-15'"):
            self.con.execute(sql)
        self.con.execute("UPDATE purchase_order_lines SET unit_cost = 99 WHERE po_id IN (SELECT po_id FROM purchase_orders WHERE order_date > '2026-03-15')")
        self.con.execute("UPDATE sales_order_lines SET qty = qty * 9 WHERE so_id IN (SELECT so_id FROM sales_orders WHERE order_date > '2026-03-15')")
        after = twin.Company(self.con, when)
        for name in ("stock", "waiting", "coming", "jobs", "deliveries", "surprises", "lag", "scrap", "cycle", "pattern", "price"):
            self.assertEqual(getattr(before, name), getattr(after, name), name)

    def test_the_twin_agrees_with_the_erp_today(self):
        c, plan = today(), mrp.build_plan(self.con)
        for i in c.products:
            owed = sum(w[4] for w in c.waiting if w[0] == i)
            self.assertAlmostEqual(c.stock[i] - owed, plan["items"][i]["starting"], 1, i)
        service.create_work_order(self.con, "GLV-TR-14", 50)
        self.assertEqual(len(twin.Company(self.con).jobs), len(c.jobs) + 1)

    def test_every_plan_is_tested(self):
        c = today()
        for kind in twin.KINDS:
            r = twin.compare(c, kind, 14, 3, 50, runs=4)
            self.assertEqual(r["plans"]["none"]["saved"], 0)
            self.assertEqual(r["plans"]["none"]["spent"], 0)
            self.assertIn(r["best"], [None, *r["plans"]])

    def test_no_plan_is_recommended_when_nothing_is_wrong(self):
        r = twin.compare(today(), "port", 7, 0, runs=6)
        self.assertEqual((r["extra"], r["value"], r["best"], r["profit"]), (0, None, None, None))
        self.assertIn("makes little difference", pages.twin_advice(r, "port")[0])

    def test_advice_says_when_a_plan_costs_more_than_it_earns(self):
        r = twin.compare(today(), "port", 14, 4, runs=6)
        for gain, clear, words in ((-5000, True, "$5,000 lower than doing nothing"), (5000, True, "$5,000 higher"), (50, False, "too small to be sure of")):
            r["plans"][r["value"]].update(gain=gain, clear=clear)
            self.assertIn(words, " ".join(pages.twin_advice(r, "port")))

    def test_materials_at_the_wrong_site_do_not_count(self):
        n = self.con.execute("SELECT MAX(txn_id) FROM inventory_transactions").fetchone()[0]
        before = today().stock
        self.con.execute("INSERT INTO inventory_transactions VALUES (?, '2026-12-25', 'RM-LTH', 'DC', 'adjustment', 5000, ''), (?, '2026-12-25', 'WRP-180', 'PLANT', 'adjustment', 5000, '')", (n + 1, n + 2))
        after = twin.Company(self.con).stock
        self.assertEqual((after["RM-LTH"], after["WRP-180"]), (before["RM-LTH"], before["WRP-180"] + 5000))


if __name__ == "__main__":
    unittest.main()
