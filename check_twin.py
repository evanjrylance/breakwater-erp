"""Test the digital twin against what really happened, and save the results for the app to show.

1. Replay:  give the twin the real orders, deliveries and planning decisions. Does it get the real shipping results?
            This tests the factory, the warehouse and the shipping rules.
2. Predict: start from a past date, using only records from before that date. Does the real result land inside its range?
            This tests the whole twin, including its idea of luck.
3. Disruptions: start before each real disruption and tell the twin only what went wrong, how badly and for how long.
            This tests the "what if" part. It is run on this history and on ten others, because one event proves little.
"""
import json
import pathlib
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from statistics import mean

from erp import db, twin

WINDOW, RUNS = 84, 60               # look 12 weeks ahead, 60 futures for each date
OUT = pathlib.Path(__file__).parent / "data" / "twin_check.json"


# From the answer key in DATA_GUIDE.md. The twin has no setting for the 2023 foam outage, or for surges in only some products.
EVENTS = [("Freight backlog, May 2022", date(2022, 5, 1), twin.disruption("slow", 1, 17, 14)),
          ("Demand slump, April 2024", date(2024, 3, 31), twin.disruption("demand", 1, 13, -0.3)),
          ("Port congestion, September 2025", date(2025, 9, 7), twin.disruption("slow", 1, 6, 14)),
          ("Stitching breakdown, October 2026", date(2026, 10, 1), twin.disruption("stitching", 12, 3, 0.5))]
HISTORIES = range(11, 21)           # ten other simulated pasts, because one event in one past proves little


def predict(c, event=twin.NONE, days=WINDOW, count=RUNS):
    """The average and the range that holds the middle 80% of futures."""
    runs = [twin.simulate(c, twin.future(c, seed, days), event, days=days) for seed in range(count)]
    low, high = count // 10, count - 1 - count // 10
    on, built = sorted(r["on_time"] for r in runs), sorted(r["built_total"] for r in runs)
    return {"low": round(on[low], 1), "middle": round(mean(on), 1), "high": round(on[high], 1),
            "built_low": round(built[low]), "built_middle": round(mean(built)), "built_high": round(built[high])}


def really_happened(con, start, days=WINDOW):
    """Real units due, units shipped on time and units built in the days after a date."""
    a, b = (start + timedelta(days=1)).isoformat(), (start + timedelta(days=days)).isoformat()
    due = con.execute("SELECT SUM(qty) FROM sales_orders JOIN sales_order_lines USING (so_id) WHERE status <> 'cancelled' AND promised_date BETWEEN ? AND ?", (a, b)).fetchone()[0]
    kept = con.execute("SELECT SUM(x.qty) FROM shipment_lines x JOIN shipments s USING (shipment_id) JOIN sales_orders o ON o.so_id = x.so_id "
                       "WHERE o.promised_date BETWEEN ? AND ? AND s.ship_date <= o.promised_date AND s.ship_date > ? AND o.status <> 'cancelled'", (a, b, start.isoformat())).fetchone()[0]
    before = con.execute("SELECT COALESCE(SUM(x.qty), 0) FROM shipment_lines x JOIN shipments s USING (shipment_id) JOIN sales_orders o ON o.so_id = x.so_id "
                         "WHERE o.promised_date BETWEEN ? AND ? AND s.ship_date <= ? AND o.status <> 'cancelled'", (a, b, start.isoformat())).fetchone()[0]
    built = con.execute("SELECT SUM(qty_completed) FROM work_orders JOIN items USING (item_id) WHERE item_type = 'finished' AND completed_date BETWEEN ? AND ?", (a, b)).fetchone()[0]
    return {"on_time": 100 * kept / (due - before), "built": built, "due": due - before}


def real_luck(con, c, days=WINDOW):
    """The orders and deliveries that really came, and the decisions planners really made."""
    gap = lambda d: (date.fromisoformat(d) - c.start).days
    end = (c.start + timedelta(days=days)).isoformat()
    iso = c.start.isoformat()
    orders, decisions = [[] for _ in range(days + 1)], {}
    for r in con.execute("SELECT o.order_date, c.channel, l.item_id, l.qty FROM sales_orders o JOIN sales_order_lines l USING (so_id) JOIN customers c USING (customer_id) "
                         "WHERE o.status <> 'cancelled' AND o.order_date > ? AND o.order_date <= ?", (iso, end)):
        orders[gap(r["order_date"])].append((r["item_id"], r["channel"], r["qty"]))
    lines = con.execute("SELECT p.supplier_id, p.order_date, l.*, (SELECT MAX(receipt_date) FROM receipts r WHERE r.po_id = l.po_id AND r.line_no = l.line_no) came, "
                        "(SELECT SUM(qty_rejected) / SUM(qty_received) FROM receipts r WHERE r.po_id = l.po_id AND r.line_no = l.line_no) bad "
                        "FROM purchase_orders p JOIN purchase_order_lines l USING (po_id)").fetchall()
    luck = {s: [(0, 0)] * (days + 1) for s in c.suppliers}
    late = {}
    for r in lines:
        slip = gap(r["came"]) - gap(r["due_date"]) if r["came"] else 30
        late[r["supplier_id"], r["item_id"], gap(r["due_date"])] = (slip, r["bad"] or 0)
        t = gap(r["order_date"])
        if 1 <= t <= days:
            luck[r["supplier_id"]][t] = (slip, r["bad"] or 0)
            decisions.setdefault(t, ([], []))[1].append((r["supplier_id"], r["item_id"], r["qty"]))
    for r in con.execute("SELECT w.*, i.lead_time_days lead FROM work_orders w JOIN items i USING (item_id)"):
        t = gap(r["due_date"]) - r["lead"]
        if 1 <= t <= days:
            decisions.setdefault(t, ([], []))[0].append((r["item_id"], r["qty_planned"]))
    opening = []
    for supplier, item, due, _, qty in c.coming:
        slip, bad = late[supplier, item, due]
        opening.append((supplier, item, max(1, due + slip), due, qty, bad))
    return {"orders": orders, "luck": luck, "opening": opening}, decisions


def test_date(start):
    """The replay and prediction tests for one starting date."""
    con = db.connect(db.SOURCE)
    c, real = twin.Company(con, start), really_happened(con, start)
    luck, decisions = real_luck(con, c)
    replay = twin.simulate(c, luck, days=WINDOW, decisions=decisions)
    return {"start": start.isoformat(), "real": round(real["on_time"], 1), "before": round(really_happened(con, start - timedelta(days=WINDOW))["on_time"], 1), "replay": round(replay["on_time"], 1),
            "built": round(real["built"]), "built_replay": round(replay["built_total"]), **predict(c)}


def test_event(task):
    """Predict one disruption in one history, first without telling the twin and then telling it."""
    folder, (name, start, what) = task
    con, days = db.connect(pathlib.Path(folder) / "breakwater.db" if folder else db.SOURCE), min(WINDOW, (db.TODAY - start).days)
    c, real = twin.Company(con, start), really_happened(con, start, days)["on_time"]
    told = predict(c, what, days, 30 if folder else RUNS)
    return {"name": name, "real": round(real, 1), "untold": predict(c, twin.NONE, days, 30 if folder else RUNS)["middle"], "told": told["middle"],
            "low": told["low"], "high": told["high"]}


def make_history(task):
    seed, folder = task
    pathlib.Path(folder).mkdir()
    subprocess.run([sys.executable, pathlib.Path(__file__).parent / "generate_data.py", str(seed), folder], check=True, capture_output=True)
    return folder


def average(tests):
    """One disruption, over all ten histories."""
    return {"name": tests[0]["name"], **{k: round(mean(t[k] for t in tests), 1) for k in ("real", "untold", "told")},
            "miss_untold": round(mean(abs(t["untold"] - t["real"]) for t in tests), 1), "miss_told": round(mean(abs(t["told"] - t["real"]) for t in tests), 1),
            "inside": sum(t["low"] <= t["real"] <= t["high"] for t in tests), "tests": len(tests)}


def main():
    starts, day = [], date(2022, 6, 26)                      # the first date has six months of history to learn from
    while day + timedelta(days=WINDOW) <= db.TODAY:
        starts.append(day); day += timedelta(weeks=4)
    with tempfile.TemporaryDirectory() as folder, ProcessPoolExecutor(4) as pool:            # four at a time; the answers do not depend on the order
        pasts = pool.map(make_history, [(seed, f"{folder}/{seed}") for seed in HISTORIES])
        rows, events = list(pool.map(test_date, starts)), list(pool.map(test_event, [("", x) for x in EVENTS]))
        tasks = [(past, x) for past in pasts for x in EVENTS]
        tests = list(pool.map(test_event, tasks))
    histories = [average([t for t in tests if t["name"] == x[0]]) for x in EVENTS]
    for r in rows:
        print(r["start"], f"on time: real {r['real']:5} replay {r['replay']:5} predicted {r['middle']:5} ({r['low']}-{r['high']})   "
                          f"built: real {r['built']:6,} replay {r['built_replay']:6,} predicted {r['built_middle']:6,}")
    for x in events:
        print(f"{x['name']}: real {x['real']}, not told {x['untold']}, told {x['told']} ({x['low']}-{x['high']})")
    for x in histories:
        print(f"{x['tests']} histories, {x['name']}: real {x['real']}, not told {x['untold']} (misses by {x['miss_untold']}), told {x['told']} (misses by {x['miss_told']}), {x['inside']} inside the range")
    n = len(rows)
    result = {"window_days": WINDOW, "runs": RUNS, "rows": rows, "events": events, "histories": histories, "replay_miss": round(mean(abs(r["replay"] - r["real"]) for r in rows), 1),
              "predict_miss": round(mean(abs(r["middle"] - r["real"]) for r in rows), 1), "repeat_miss": round(mean(abs(r["before"] - r["real"]) for r in rows), 1), "inside": sum(r["low"] <= r["real"] <= r["high"] for r in rows),
              "built_replay_miss": round(100 * mean(abs(r["built_replay"] / r["built"] - 1) for r in rows), 1),
              "built_miss": round(100 * mean(abs(r["built_middle"] / r["built"] - 1) for r in rows), 1)}
    draft = OUT.with_suffix(".tmp")
    draft.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    draft.replace(OUT)                                      # swap it in whole, so the app never reads half a file
    print({k: v for k, v in result.items() if k not in ("rows", "events", "histories")}, "of", n)


if __name__ == "__main__":
    main()
