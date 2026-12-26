"""Web tests: a real server on a spare port, with its own copy of the database."""
import contextlib
import http.client
import io
import pathlib
import os
import re
import subprocess
import sys
import shutil
import sqlite3
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.parse import unquote, urlencode

from erp import db, service, twin, web


class Web(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir, cls.original = tempfile.TemporaryDirectory(), db.WORKING
        db.WORKING = pathlib.Path(cls.dir.name) / "working.db"
        cls.fewer = mock.patch.object(twin, "RUNS", 6); cls.fewer.start()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        db.reset()
        cls.fresh = shutil.copy2(db.WORKING, cls.dir.name + "/fresh.db")

    @classmethod
    def tearDownClass(cls):
        cls.fewer.stop(); cls.server.shutdown(); cls.server.server_close()
        db.WORKING = cls.original; cls.dir.cleanup()

    def setUp(self):
        """Start from a fresh copy. It keeps the same time stamp, so the twin may reuse answers from earlier tests."""
        now, fresh = db.WORKING.stat(), os.stat(self.fresh)
        if (now.st_mtime_ns, now.st_size) != (fresh.st_mtime_ns, fresh.st_size):
            os.replace(shutil.copy2(self.fresh, self.fresh + ".copy"), db.WORKING)

    def ask(self, method, path, fields=None, **headers):
        con = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=20)
        con.request(method, path, urlencode(fields) if fields else None, headers)
        r = con.getresponse(); body = r.read().decode(); con.close()
        return r.status, body, r.headers

    def get(self, path):
        return self.ask("GET", path)

    def token(self, path="/suppliers"):                                      # every page has one; this page is quick
        return re.search(r'name="token" value="(\w+)"', self.get(path)[1])[1]

    def post(self, path, token=None, **fields):
        return self.ask("POST", path, {"token": token or self.token(), **fields})

    def flash(self, headers):
        return unquote(re.search(r"flash=([^;]*)", headers["Set-Cookie"])[1])

    def query(self, sql):
        with contextlib.closing(sqlite3.connect(db.WORKING)) as con:
            return con.execute(sql).fetchone()[0]

    def foam_po(self):
        """An approved order for foam that has not arrived."""
        return self.query("SELECT MAX(po_id) FROM purchase_orders JOIN purchase_order_lines USING (po_id) WHERE status = 'approved' AND item_id = 'RM-FOAM'")

    def test_every_screen_opens(self):
        last_wo, last_so = self.query("SELECT MAX(wo_id) FROM work_orders"), self.query("SELECT MAX(so_id) FROM sales_orders")
        for path in ("/", "/inventory", "/inventory?health=act&type=component&q=strap", "/inventory/CP-STRAP", "/inventory/PAD-THAI", "/inventory.csv",
                     "/purchasing", "/purchasing?status=late", "/purchasing?status=closed", "/purchasing?status=all&page=3", "/purchasing?status=all&page=x", "/production?status=all&page=99999", "/purchasing/new?supplier=S02", f"/purchasing/{self.foam_po()}",
                     "/invoices", "/invoices?status=mismatch", "/invoices?status=overpaid", "/suppliers", "/sales", "/sales?status=all&page=99999",
                     "/twin", "/twin?kind=demand&start=1&weeks=2&size=60&plan=overtime_leather", "/twin?kind=x&start=-5&weeks=9999&size=nan&plan=zzz", "/twin/accuracy", "/planning", "/planning/RM-LTH", "/planning/GLV-TR-14", "/production", "/production?status=late", "/production?status=all&q=WO-5", "/production/1", f"/production/{last_wo}",
                     "/sales/new", "/sales/50001", f"/sales/{last_so}", "/static/style.css", "/static/app.js"):
            with self.subTest(path):
                self.assertEqual(self.get(path)[0], 200)
        for path in ("/", "/purchasing", "/inventory.csv", "/static/app.js"):               # one of each kind; they all leave through web.send
            with self.subTest("HEAD " + path):
                self.assertEqual(self.ask("HEAD", path)[:2], (200, ""))

    def test_strange_addresses_are_not_server_errors(self):
        for path in ("/nope", "/inventory/NOPE", "/inventory/%C2%B2", "/purchasing/999999", "/sales/0", "/planning/NOPE", "/production/999999", "/static/%00", "/static/..%2fapp.py"):
            with self.subTest(path):
                self.assertEqual(self.get(path)[0], 404)

    def test_buy_receive_and_pay(self):
        status, _, h = self.post("/purchasing/new", supplier="S10", **{"qty_ROP-SPD": "2000"})
        po = h["Location"]
        self.assertEqual(status, 303)
        self.post(po + "/approve")
        _, _, h = self.post(po + "/receive", got_1="2000", bad_1="25")
        self.assertIn("1,975 added to stock, 25 rejected", self.flash(h))
        _, _, h = self.post(po + "/invoice", line="1", qty="2000", cost="4.10")
        self.assertTrue(self.flash(h).startswith("warn|"))
        v = self.query("SELECT MAX(invoice_id) FROM supplier_invoices")
        for do in ("dispute", "replace"):
            self.assertEqual(self.post(f"/invoices/{v}", do=do, back=po)[2]["Location"], po)
        self.post(f"/invoices/{v + 1}", do="pay", back=po)
        self.assertEqual(self.query(f"SELECT status || qty_billed FROM supplier_invoices WHERE invoice_id = {v + 1}"), "paid1975.0")

    def test_quantity_typed_with_a_comma_is_received_once(self):
        po = self.post("/purchasing/new", supplier="S10", **{"qty_ROP-SPD": "2,000"})[2]["Location"]
        self.post(po + "/approve")
        t = self.token()
        for _ in range(2):
            self.assertEqual(self.post(po + "/receive", t, got_1="1,000", bad_1="0")[0], 303)
        self.assertEqual(self.query("SELECT SUM(qty_received) FROM receipts WHERE po_id = (SELECT MAX(po_id) FROM purchase_orders)"), 1000)

    def test_sell_and_ship(self):
        name = self.query("SELECT name FROM customers WHERE channel = 'gym'")
        so = self.post("/sales/new", customer=name, **{"qty_ROP-SPD": "10"})[2]["Location"]
        self.assertEqual(self.post(so + "/ship", qty_1="10", carrier="Mesa LTL")[0], 303)
        self.assertEqual(self.query("SELECT status FROM sales_orders ORDER BY so_id DESC"), "shipped")

    def test_plan_to_finished_goods(self):
        page = self.get("/planning")[1]
        make = page[page.index("Start making this week"):page.index("Order this week")]
        picks = dict.fromkeys(re.findall(r'name="(pick_[^"]+)"', make), "1")
        h = self.post("/planning/accept", **picks)[2]
        self.assertIn(f"{len(picks)} work orders planned", self.flash(h))
        self.assertIn("Nothing needs to start this week", self.get("/planning")[1])
        self.assertEqual(self.post("/planning/accept", **picks)[0], 422)              # the old screen cannot be used twice
        buys = re.findall(r'name="(pick_[^"]+)"', self.get("/planning")[1])
        status, body, _ = self.post("/planning/accept", **{buys[0]: "1", "pick_GLV-TR-14_2030-01-01_5": "1"})
        self.assertEqual((status, len(re.findall(r'value="1" checked', body))), (422, 1))   # only the box that was ticked
        wo = self.query("SELECT wo_id FROM work_orders WHERE status = 'planned' AND item_id = 'SA-FC-14'")
        self.assertIn("Start production", self.get(f"/production/{wo}")[1])
        self.assertIn("started", self.flash(self.post(f"/production/{wo}/start")[2]))
        self.assertIn("good units added", self.flash(self.post(f"/production/{wo}/finish", scrapped="2")[2]))

    def test_plan_to_draft_purchase_orders(self):
        page = self.get("/planning")[1]; drafts = "SELECT COUNT(*) FROM purchase_orders WHERE status = 'draft'"
        picks = dict.fromkeys(re.findall(r'name="(pick_[^"]+)"', page[page.index("Order this week"):]), "1")
        self.assertEqual(self.post("/planning/accept", **picks)[2]["Location"], "/purchasing?status=draft")
        self.assertGreater(self.query(drafts), 1)
        self.assertIn("Nothing needs to be ordered this week", self.get("/planning")[1])

    def test_twin_sees_changes_made_in_the_erp(self):
        twin.saved_results.clear()
        with mock.patch.object(twin, "compare", wraps=twin.compare) as run:
            self.get("/twin"); self.get("/twin?plan=leather")
            self.assertEqual(run.call_count, 1)                                         # remembered
            po = self.post("/purchasing/new", supplier="S02", **{"qty_RM-LTH": "9000"})[2]["Location"]
            self.post(po + "/approve")
            self.get("/twin")
            self.assertEqual(run.call_count, 2)                                         # records changed, so run again

    def test_first_run_creates_the_history_once(self):
        source = pathlib.Path(self.dir.name) / "first.db"
        def simulate(*_, **__):
            shutil.copy2(self.fresh, source)
            return subprocess.CompletedProcess([], 0, "", "")
        with mock.patch.object(db, "SOURCE", source), mock.patch.object(db.subprocess, "run", side_effect=simulate) as run, contextlib.redirect_stdout(io.StringIO()):
            db.build_history(); db.build_history()
            self.assertEqual(run.call_count, 1)
            self.assertTrue(db.ready())                         # the saved working copy is still used
            source.unlink()
            run.side_effect = lambda *_, **__: subprocess.CompletedProcess([], 1, "", "disk full")
            with self.assertRaisesRegex(db.MissingData, "disk full"):
                db.build_history()

    def test_missing_history_never_erases_saved_work(self):
        self.post("/purchasing/new", supplier="S10", **{"qty_ROP-SPD": "2000"})
        orders = self.query("SELECT COUNT(*) FROM purchase_orders")
        nowhere = pathlib.Path(self.dir.name) / "gone.db"
        with mock.patch.object(db, "SOURCE", nowhere):
            self.assertRaises(db.MissingData, db.ready)
            self.assertRaises(db.MissingData, db.reset)
            self.assertEqual(self.ask("POST", "/reset", {"token": self.token()})[0], 422)
        self.assertFalse(nowhere.exists())
        self.assertEqual(self.query("SELECT COUNT(*) FROM purchase_orders"), orders)

    def test_reset_cut_short_is_undone_on_the_next_start(self):
        self.post("/purchasing/new", supplier="S10", **{"qty_ROP-SPD": "2000"})
        orders = self.query("SELECT COUNT(*) FROM purchase_orders")
        stopped = subprocess.run([sys.executable, "-c", (                                   # stop dead halfway through the copy
            "import os, pathlib, sqlite3, sys\n"
            "old, new = sqlite3.connect(sys.argv[1]), sqlite3.connect(sys.argv[2])\n"
            "new.execute('PRAGMA cache_size = 10')\n"
            "old.backup(new, pages=2000, progress=lambda *_: os._exit(9))"), str(db.SOURCE), str(db.WORKING)])
        self.assertEqual(stopped.returncode, 9)
        self.assertTrue(pathlib.Path(str(db.WORKING) + "-journal").exists())
        self.assertTrue(db.ready())
        self.assertEqual(self.query("SELECT COUNT(*) FROM purchase_orders"), orders)

    def test_damaged_history_is_named_and_saved_work_is_kept(self):
        bad = pathlib.Path(self.dir.name) / "bad.db"
        bad.write_bytes(b"not a database" * 100)
        with mock.patch.object(db, "SOURCE", bad):
            for action in (db.ready, db.reset):
                with self.assertRaisesRegex(db.MissingData, "breakwater.db is damaged"):
                    action()

    def test_twin_answers_that_are_ready_do_not_wait(self):
        self.get("/twin")
        with twin.running:                                                              # another simulation is running
            self.assertEqual(self.get("/twin")[0], 200)
            for _ in range(3): twin.line.acquire()
            try: self.assertEqual(self.get("/twin?kind=supplier")[0], 503)
            finally:
                for _ in range(3): twin.line.release()

    def test_every_old_order_can_be_reached(self):
        for path, pattern, sql in (("/purchasing", r'href="/purchasing/(\d+)"', "SELECT COUNT(*) FROM purchase_orders"), ("/production", r'href="/production/(\d+)"', "SELECT COUNT(*) FROM work_orders")):
            pages_ = int(re.search(r"Page 1 of (\d+)", self.get(path + "?status=all")[1])[1])
            seen = set()
            for n in range(1, pages_ + 1):
                seen.update(re.findall(pattern, self.get(f"{path}?status=all&page={n}")[1]))
            self.assertEqual(len(seen), self.query(sql))

    def test_damaged_accuracy_results(self):
        for text in ("{}", "[]", "null", "{", '{"rows": [], "events": []}'):
            with self.subTest(text), mock.patch.object(pathlib.Path, "read_text", return_value=text):
                self.assertIn("No results yet", self.get("/twin/accuracy")[1])

    def test_shipping_warns_about_other_customers(self):
        name = self.query("SELECT name FROM customers WHERE channel = 'gym'")
        so = self.post("/sales/new", customer=name, **{"qty_GLV-TR-14": "500"})[2]["Location"]
        body = self.get(so)[1]
        self.assertIn("still to ship", body); self.assertIn("other customers are waiting for", body)

    def test_corrected_invoice_leads_to_where_it_can_be_paid(self):
        wrong = self.query("SELECT invoice_id FROM supplier_invoices JOIN purchase_order_lines USING (po_id, line_no) WHERE status = 'disputed' AND unit_cost_billed > unit_cost")
        h = self.post(f"/invoices/{wrong}", do="replace", back="/invoices?status=mismatch")[2]
        self.assertEqual(h["Location"], "/invoices?status=todo")

    def test_refused_forms_keep_what_was_typed(self):
        status, body, _ = self.post("/inventory/GLV-TR-14/count", warehouse="DC", counted="", reason="my typed reason")
        self.assertEqual(status, 422); self.assertIn('value="my typed reason"', body)
        status, body, _ = self.post(f"/purchasing/{self.foam_po()}/receive", got_1="5", bad_1="9")
        self.assertEqual(status, 422); self.assertIn('value="9"', body); self.assertIn("Layered foam sheet: rejected", body)

    def test_the_same_form_is_saved_once(self):
        t = self.token(); rows = "SELECT COUNT(*) FROM inventory_transactions"
        before = self.query(rows)
        for expected in ("Count saved", "already sent"):
            self.assertIn(expected, self.flash(self.post("/inventory/GLV-TR-14/count", t, warehouse="DC", counted="1", reason="x")[2]))
        self.assertEqual(self.query(rows), before + 1)

    def test_a_failed_save_can_be_tried_again(self):
        t = self.token(); send = lambda: self.post("/inventory/GLV-TR-14/count", t, warehouse="DC", counted="1", reason="x")
        with mock.patch.object(service, "count_stock", side_effect=sqlite3.OperationalError("locked")), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(send()[0], 503)
        self.assertIn("Count saved", self.flash(send()[2]))

    def test_typed_html_is_shown_as_text(self):
        self.post("/inventory/GLV-TR-14/count", warehouse="DC", counted="1", reason="<script>alert(1)</script>")
        for path in ("/inventory/GLV-TR-14", "/inventory?q=<script>alert(1)</script>".replace("<", "%3C").replace(">", "%3E")):
            body = self.get(path)[1]
            self.assertNotIn("<script>alert", body); self.assertIn("&lt;script&gt;", body)

    def test_other_websites_cannot_send_forms(self):
        self.assertEqual(self.ask("POST", "/reset", {"token": self.token()}, Origin="http://evil.example")[0], 403)
        self.assertEqual(self.ask("GET", "/", Host="evil.example")[0], 403)

    def test_saves_during_a_reset_never_fail(self):
        results = []
        def save():
            for n in range(5):
                results.append(self.post("/inventory/GLV-TR-14/count", f"{threading.get_ident():020x}{n:012x}"[-32:], warehouse="DC", counted=str(n), reason="x")[0])
        def reset():
            for n in range(5):
                results.append(self.post("/reset", f"{n + 1:032x}")[0])
        threads = [threading.Thread(target=f) for f in (save, save, reset)]
        [t.start() for t in threads]; [t.join() for t in threads]
        self.assertEqual(set(results), {303})
        self.assertEqual(self.query("PRAGMA integrity_check"), "ok")

    def test_download_matches_the_screen(self):
        page, sheet = self.get("/inventory?health=act")[1], self.get("/inventory.csv?health=act")[1]
        self.assertEqual(sheet.strip().count("\n"), page.count('data-label="Reorder point"'))


if __name__ == "__main__":
    unittest.main()
