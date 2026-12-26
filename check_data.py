"""Audit breakwater.db using only what is in the database, then print the business results."""
import pathlib, sqlite3
con = sqlite3.connect(pathlib.Path(__file__).parent / "breakwater.db")
q = lambda s: con.execute(s).fetchall()
one = lambda s: q(s)[0][0]
END = "2026-12-25"
checks = {
 "broken links between tables": "SELECT COUNT(*) FROM pragma_foreign_key_check",
 "days with negative stock": """SELECT COUNT(*) FROM (SELECT SUM(qty) OVER (PARTITION BY item_id,warehouse_id ORDER BY txn_id) b
     FROM inventory_transactions) WHERE b < -0.01""",
 "ledger rows out of date order": "SELECT COUNT(*) FROM (SELECT txn_date d, LAG(txn_date) OVER (ORDER BY txn_id) p FROM inventory_transactions) WHERE d < p",
 "lines shipped beyond the order": """SELECT COUNT(*) FROM (SELECT l.qty, SUM(s.qty) x FROM sales_order_lines l JOIN shipment_lines s USING(so_id,line_no)
     GROUP BY so_id,line_no) WHERE x > qty""",
 "shipments before the order date": "SELECT COUNT(*) FROM shipments JOIN sales_orders USING(so_id) WHERE ship_date < order_date",
 "order status disagrees with shipments": """SELECT COUNT(*) FROM (SELECT status, (SELECT SUM(qty) FROM sales_order_lines l WHERE l.so_id=o.so_id) q,
     (SELECT COALESCE(SUM(qty),0) FROM shipment_lines s JOIN shipments h USING(shipment_id) WHERE h.so_id=o.so_id) x FROM sales_orders o)
     WHERE (status='shipped')<>(q=x) OR (status='partial' AND x=0) OR (status='open' AND x>0)""",
 "PO status disagrees with receipts": """SELECT COUNT(*) FROM (SELECT status, (SELECT SUM(qty) FROM purchase_order_lines l WHERE l.po_id=p.po_id) q,
     (SELECT COALESCE(SUM(qty_received),0) FROM receipts r WHERE r.po_id=p.po_id) x FROM purchase_orders p)
     WHERE (status='received')<>(q=x) OR (status='approved')<>(x=0)""",
 "ledger vs shipments (units)": "SELECT ABS((SELECT SUM(-qty) FROM inventory_transactions WHERE txn_type='so_shipment')-(SELECT SUM(qty) FROM shipment_lines))",
 "ledger vs receipts (units)": "SELECT ROUND(ABS((SELECT SUM(qty) FROM inventory_transactions WHERE txn_type='po_receipt')-(SELECT SUM(qty_received-qty_rejected) FROM receipts)),1)",
 "ledger vs production (units)": "SELECT ABS((SELECT SUM(qty) FROM inventory_transactions WHERE txn_type='wo_completion')-(SELECT SUM(qty_completed) FROM work_orders))",
 "transfers that do not balance": "SELECT ROUND(ABS(SUM(qty)),1) FROM inventory_transactions WHERE txn_type='transfer'",
 "records dated after today": f"""SELECT (SELECT COUNT(*) FROM inventory_transactions WHERE txn_date>'{END}')+(SELECT COUNT(*) FROM sales_orders WHERE order_date>'{END}')
     +(SELECT COUNT(*) FROM supplier_invoices WHERE invoice_date>'{END}')""",
}
bad = 0
for name, sql in checks.items():
    v = one(sql); bad += bool(v); print(f"{'ok  ' if not v else 'FAIL'} {name}: {v}")
print("\nrows:", {t: one(f"SELECT COUNT(*) FROM {t}") for (t,) in q("SELECT name FROM sqlite_master WHERE type='table'")})
print("\nyear, orders, booked revenue"); [print(" ", *r) for r in q("""SELECT substr(order_date,1,4), COUNT(DISTINCT so_id), ROUND(SUM(qty*unit_price)) FROM sales_orders JOIN sales_order_lines USING(so_id) WHERE status<>'cancelled' GROUP BY 1""")]
OT = f"""WITH f AS (SELECT o.so_id, o.order_date, o.promised_date, o.status, c.channel, MAX(s.ship_date) last FROM sales_orders o JOIN customers c USING(customer_id)
  LEFT JOIN shipments s USING(so_id) WHERE o.promised_date<='{END}' AND o.status<>'cancelled' GROUP BY o.so_id)
  SELECT {{g}}, ROUND(100.0*AVG(status='shipped' AND last<=promised_date),1), COUNT(*) FROM f GROUP BY 1"""
print("\non-time %, by channel", q(OT.format(g="channel"))); print("on-time %, by month"); [print(" ", *r) for r in q(OT.format(g="substr(order_date,1,7)"))]
print("\norder status", q("SELECT status, COUNT(*) FROM sales_orders GROUP BY 1"))
print("PO status", q("SELECT status, COUNT(*) FROM purchase_orders GROUP BY 1")); print("WO status", q("SELECT status, COUNT(*) FROM work_orders GROUP BY 1"))
print("invoice status", q("SELECT status, COUNT(*) FROM supplier_invoices GROUP BY 1"))
print("\nsupplier: receipts, on-time, reject rate, spend"); [print(" ", *r) for r in q("""SELECT v.supplier_id, receipts, ROUND(on_time_rate,2), ROUND(reject_rate,3),
  (SELECT ROUND(SUM(qty*unit_cost)) FROM purchase_order_lines JOIN purchase_orders p USING(po_id) WHERE p.supplier_id=v.supplier_id) FROM supplier_on_time v""")]
print("\nstock now"); [print(" ", *r) for r in q("SELECT item_id, warehouse_id, ROUND(on_hand) FROM stock_on_hand WHERE on_hand<>0")]
print("\nleather on hand, 1st of month"); print(" ", [(m, round(one(f"SELECT SUM(qty) FROM inventory_transactions WHERE item_id='RM-LTH' AND txn_date<'{m}-01'") or 0)) for m in [f"{y}-{k:02d}" for y in range(2022,2027) for k in range(1,13)][1:]])
print("\nbackorder-heavy items: late units by item"); print(" ", q("""SELECT l.item_id, SUM(s.qty) FROM shipment_lines s JOIN shipments h USING(shipment_id) JOIN sales_order_lines l ON l.so_id=s.so_id AND l.line_no=s.line_no
  JOIN sales_orders o ON o.so_id=s.so_id WHERE h.ship_date>o.promised_date GROUP BY 1 ORDER BY 2 DESC"""))
raise SystemExit(f"{bad} checks failed" if bad else 0)
