"""Build erp_draft.db from schema.sql and data/*.csv, then test that the company makes sense."""
import csv, pathlib, sqlite3
from collections import defaultdict
ROOT = pathlib.Path(__file__).parent
DB = ROOT / "erp_draft.db"
DB.unlink(missing_ok=True)
con = sqlite3.connect(DB)
con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
for t in ["warehouses","items","suppliers","supplier_items","bom_lines","work_centers",
          "routing_steps","channels","seasonality"]:
    rows = list(csv.DictReader(open(ROOT / "data" / f"{t}.csv", encoding="utf-8")))
    cols = list(rows[0])
    con.executemany(f"INSERT INTO {t} ({','.join(cols)}) VALUES ({','.join('?'*len(cols))})",
                    [[r[c] or None for c in cols] for r in rows])
con.commit()
q = lambda s, *a: con.execute(s, a).fetchall()
items = {r[0]: r for r in q("SELECT item_id,source,buy_cost,list_price,annual_units,item_type FROM items")}
bom = defaultdict(list)
for p, c, n, s in q("SELECT * FROM bom_lines"): bom[p].append((c, n * (1 + s)))
labor = defaultdict(float); hours = defaultdict(dict)
for i, w, h, rate in q("SELECT item_id,work_center_id,hours_per_unit,labor_rate FROM routing_steps JOIN work_centers USING(work_center_id)"):
    labor[i] += h * rate; hours[i][w] = h
def cost(i): return items[i][2] if items[i][1] == "buy" else labor[i] + sum(n * cost(c) for c, n in bom[i])
def explode(i, n, out):
    out[i] += n
    for c, k in bom[i]: explode(c, n * k, out)
price = {c: p for c, p in q("SELECT channel, price_vs_list FROM channels")}
net = q("SELECT SUM(share_of_units*price_vs_list) FROM channels")[0][0]

# Integrity
assert not q("PRAGMA foreign_key_check")
for i, r in items.items():
    assert (r[1] == "make") == bool(bom[i]) == bool(hours[i]), f"BOM/routing mismatch: {i}"
    if r[1] == "buy":
        p = q("SELECT unit_cost,lead_time_days FROM supplier_items WHERE item_id=? AND is_primary=1", i)
        assert len(p) == 1 and p[0][0] == r[2], f"primary supplier problem: {i}"
        assert p[0][1] == q("SELECT lead_time_days FROM items WHERE item_id=?", i)[0][0], i
assert abs(q("SELECT SUM(demand_index) FROM seasonality")[0][0] - 12) < 1e-9
assert abs(q("SELECT SUM(share_of_units) FROM channels")[0][0] - 1) < 1e-9

print(f"{'item':<13}{'cost':>8}{'list':>6}{'blended margin':>16}{'wholesale margin':>18}")
rev = cogs = 0; use = defaultdict(float)
for i, r in items.items():
    if r[5] != "finished": continue
    c = cost(i); rev += r[4]*r[3]*net; cogs += r[4]*c; explode(i, r[4], use)
    print(f"{i:<13}{c:8.2f}{r[3]:6.0f}{1-c/(r[3]*net):16.0%}{1-c/(r[3]*price['wholesale']):18.0%}")
print(f"\nrevenue ${rev:,.0f}  gross margin {1-cogs/rev:.0%}")
peak = q("SELECT MAX(demand_index) FROM seasonality")[0][0]
print("\nload vs capacity (21 working days a month): average / if January demand were built in-month")
for w, st, h, e in q("SELECT work_center_id,stations,hours_per_day,efficiency FROM work_centers"):
    avg = sum(use[i]*hours[i].get(w, 0) for i in hours) / 12
    print(f"  {w:<8}{avg/(st*h*e*21):6.0%}{avg*peak/(st*h*e*21):8.0%}")
print("\nannual component spend")
sp = sorted(((use[i]*items[i][2], i) for i in items if items[i][1]=="buy"), reverse=True); tot = sum(s for s,_ in sp)
for s, i in sp[:6]: print(f"  {i:<9}${s:>9,.0f}{s/tot:6.0%}")
lb = {i for (i,) in q("SELECT item_id FROM supplier_items JOIN suppliers USING(supplier_id) WHERE is_primary=1 AND port_of_entry='Long Beach'")}
print(f"  arrives through Long Beach: {sum(s for s,i in sp if i in lb)/tot:.0%}")

print("\nleather, 3-week port closure in the December build for January")
day = use["RM-LTH"]/365; build = day*peak; ss = 14*day
cover = ss/build; gap = 21-cover; need = gap*build
print(f"  average use {day:,.0f} sqft/day, build-rate use {build:,.0f}; safety stock {ss:,.0f} lasts {cover:.1f} days; short {gap:.1f} days = {need:,.0f} sqft")
lost = 0; rl = 0
for i, r in items.items():
    k = sum(n for c, n in bom[i] if c == "RM-LTH")
    if k: u = r[4]/365*peak*gap; lost += u; rl += u*(r[3]*net-cost(i))
print(f"  leather goods not built {lost:,.0f}; gross margin at risk ${rl:,.0f}; extra cost of Mexican leather for gap ${need*(3.75-2.90):,.0f}")

print("\nMRP example: 1,000 pairs of GLV-TR-14")
x = defaultdict(float); explode("GLV-TR-14", 1000, x)
for i, n in x.items(): print(f"  {i:<10}{n:10,.1f}")
print("\ntables:", q("SELECT COUNT(*) FROM sqlite_master WHERE type='table'")[0][0], " all checks passed")
