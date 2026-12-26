"""Simulate five years of Breakwater Boxing Co. day by day and save it to breakwater.db.

Everything is fictional. The same SEED always produces the same company history.
Each day: receive goods -> run the plant -> take orders -> ship. Each Monday: plan and buy.
"""
import csv, math, pathlib, random, sqlite3, sys
from bisect import bisect
from collections import defaultdict
from datetime import date, timedelta
from itertools import accumulate

SEED = int(sys.argv[1]) if len(sys.argv) > 1 else 5   # python3 generate_data.py SEED FOLDER makes a different history elsewhere
START, END = date(2022, 1, 1), date(2026, 12, 25)   # END is "today" in the demo
ROOT = pathlib.Path(__file__).parent
OUTPUT = pathlib.Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT
DB = OUTPUT / "breakwater.db"
DRAFT = OUTPUT / "breakwater.tmp"                    # renamed at the end, so a run that is stopped never leaves half a history
rng = random.Random(SEED)
N = (END - START).days + 1
HORIZON = N + 260                                    # planners look past END
day = lambda t: START + timedelta(t)
iso = lambda t: day(t).isoformat()
T = lambda y, m, d: (date(y, m, d) - START).days

# ---------- Events hidden in the data (see DATA_GUIDE.md) ----------
SLOW_SEA = (T(2022, 5, 2), T(2022, 8, 26))           # ocean freight backlog: every ship 10-18 days late
FOAM_OUT = (T(2023, 4, 10), T(2023, 5, 12))          # fire at the only foam supplier: no deliveries
SLUMP, SLUMP_SIZE = (T(2024, 4, 1), T(2024, 6, 30)), 0.7        # customers buy 30% less than forecast
CHAIN = (T(2024, 9, 9), T(2024, 10, 4))              # a gym chain opens many locations and orders every workday
CHAIN_ORDER = {"GLV-TR-16": 60, "GLV-BAG": 60, "HDG-TR": 30, "MIT-FOC": 20, "BAG-HVY-100": 20}
PORT_JAM = (T(2025, 9, 8), T(2025, 10, 17))          # ocean arrivals slip 10-20 days
BAD_LEATHER = (T(2026, 3, 1), T(2026, 4, 5))         # main supplier quality failure
SPIKE = (T(2026, 6, 8), T(2026, 7, 5))               # viral demand nobody forecast
SPIKE_ITEMS = {"GLV-BAG": 2.4, "WRP-180": 1.9, "ROP-SPD": 1.7}
SEW_DOWN = (T(2026, 10, 12), T(2026, 10, 30))        # stitching machines fail
LEATHER_PRICE = {2021: 2.62, 2022: 2.62, 2023: 2.74, 2024: 2.82, 2025: 2.90, 2026: 3.074}    # main supplier, by year ordered; 2026 is 6% more
LEAN, FALL_BUILD, BUFFER = 7, 12, 0.4              # days of finished stock, extra days before January, share of safety stock really held
GROWTH = {2022: 0.83, 2023: 0.87, 2024: 0.92, 2025: 0.97, 2026: 1.06, 2027: 1.12}
HOLIDAYS = {(1, 1), (7, 4), (12, 25)}

def workday(t):
    d = day(t)
    thanksgiving = d.month == 11 and d.weekday() == 3 and 22 <= d.day <= 28
    return d.weekday() < 5 and (d.month, d.day) not in HOLIDAYS and not thanksgiving
def next_workday(t):
    while not workday(t): t += 1
    return t
def within(t, w): return w[0] <= t <= w[1]
def poisson(m):
    if m > 40: return max(0, round(rng.gauss(m, math.sqrt(m))))
    limit, k, p = math.exp(-m), 0, rng.random()
    while p > limit: k += 1; p *= rng.random()
    return k

# ---------- Master data ----------
DRAFT.unlink(missing_ok=True)
con = sqlite3.connect(DRAFT)
con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
def insert(table, rows):
    rows = list(rows)
    if rows: con.executemany(f"INSERT INTO {table} VALUES ({','.join('?' * len(rows[0]))})", rows)
M = {}
for t in ["warehouses", "items", "suppliers", "supplier_items", "bom_lines", "work_centers",
          "routing_steps", "channels", "seasonality"]:
    M[t] = list(csv.DictReader(open(ROOT / "data" / f"{t}.csv", encoding="utf-8")))
    insert(t, [[v or None for v in r.values()] for r in M[t]])
item = {r["item_id"]: r for r in M["items"]}
FG = [i for i, r in item.items() if r["item_type"] == "finished"]
FG_MAKE = [i for i in FG if item[i]["source"] == "make"]
SA = [i for i, r in item.items() if r["item_type"] == "subassembly"]
BUY = [i for i, r in item.items() if r["source"] == "buy"]
sup = {r["supplier_id"]: r for r in M["suppliers"]}
offer = {(r["supplier_id"], r["item_id"]): r for r in M["supplier_items"]}
primary = {r["item_id"]: r["supplier_id"] for r in M["supplier_items"] if r["is_primary"] == "1"}
bom = defaultdict(list)
for r in M["bom_lines"]: bom[r["parent_item_id"]].append((r["component_item_id"], float(r["qty_per"]), float(r["scrap_rate"])))
route = defaultdict(list)
for r in M["routing_steps"]: route[r["item_id"]].append((r["work_center_id"], float(r["hours_per_unit"])))
season = {int(r["month"]): float(r["demand_index"]) for r in M["seasonality"]}
chan = {r["channel"]: r for r in M["channels"]}

# ---------- Demand and forecast (cumulative by day) ----------
def base_demand(i, t):
    d = day(t)
    return float(item[i]["annual_units"]) / 365 * season[d.month] * GROWTH.get(d.year, 1.12)
forecast_rows, cum_fc = [], {}
first_monday = -START.weekday()
for i in FG:
    drift, daily = rng.gauss(0, 0.06), [0.0] * HORIZON
    for w in range(first_monday, HORIZON, 7):
        drift = 0.9 * drift + rng.gauss(0, 0.045)    # forecast errors last for weeks, as in real life
        noise = max(0.65, 1 + drift + rng.gauss(0, 0.05))
        vals = [base_demand(i, t) * noise for t in range(w, w + 7)]
        for k, v in enumerate(vals):
            if 0 <= w + k < HORIZON: daily[w + k] = v
        if w < N + 182: forecast_rows.append((i, iso(w), round(sum(vals))))
    cum_fc[i] = [0.0] + list(accumulate(daily))
def fc(i, a, b):
    c = cum_fc[i]; hi = len(c) - 1
    return c[min(max(b, 0), hi)] - c[min(max(a, 0), hi)]
def cover(t):
    """Days of finished stock planned; it rises in the fall to prepare for January."""
    d = day(t); md = (d.month, d.day)
    if (9, 1) <= md < (12, 1): return LEAN + FALL_BUILD * (d - date(d.year, 9, 1)).days / 91
    if md >= (12, 1): return LEAN + FALL_BUILD * (1 - 0.3 * d.day / 31)
    if md < (2, 15): return LEAN + 0.7 * FALL_BUILD * (1 - (d - date(d.year, 1, 1)).days / 45)
    return LEAN
parents = defaultdict(list)                          # component -> [(finished good, qty)]
def walk(fg, i, k):
    for c, q, s in bom[i]:
        parents[c].append((fg, k * q * (1 + s))); walk(fg, c, k * q * (1 + s))
for i in FG_MAKE: walk(i, i, 1.0)
def usage(i, a, b):
    """Expected consumption of an item between two days."""
    if i in FG: return fc(i, a, b)
    ca, cb = int(a + cover(a)), int(b + cover(b))
    return sum(q * fc(fg, ca, cb) for fg, q in parents[i])

# ---------- Customers ----------
CITY = [("Los Angeles","CA"),("San Diego","CA"),("Sacramento","CA"),("Phoenix","AZ"),("Las Vegas","NV"),
        ("Salt Lake City","UT"),("Denver","CO"),("Dallas","TX"),("Houston","TX"),("Austin","TX"),("Chicago","IL"),
        ("Detroit","MI"),("Philadelphia","PA"),("Brooklyn","NY"),("Newark","NJ"),("Boston","MA"),("Atlanta","GA"),
        ("Miami","FL"),("Tampa","FL"),("Charlotte","NC"),("Seattle","WA"),("Portland","OR")]
WEST = {"CA", "AZ", "NV", "UT", "OR"}
customers, by_channel, where = [], defaultdict(list), {}
def add_customer(name, ch):
    c = len(customers) + 1; city = rng.choice(CITY)
    customers.append((c, name, ch, *city)); by_channel[ch].append(c); where[c] = city[1]
def names(first, last, n):
    return rng.sample([f"{a} {b}" for a in first for b in last], n)
for n in names(["Summit","Canyon","Lakeside","Redwood","Prairie","Granite","Harborview"],
               ["Sporting Supply","Athletic Outfitters","Sports Depot","Fitness Wholesale","Team Sales"], 24): add_customer(n, "wholesale")
for n in names(["Iron Bell","Southside","Old Mill","Uptown","Eastgate","Riverbend","Copper Street","Union","Northpoint","Fifth Round","Blue Corner","Cedar"],
               ["Boxing Club","Boxing Gym","Fight Club","Combat Fitness","Boxing Academy","Athletic Club","Martial Arts","Training Hall"], 90): add_customer(n, "gym")
add_customer("Granite Fist Gyms", "gym"); chain = len(customers)
for n in range(1, 18001): add_customer(f"Online Customer {n:05d}", "online")
cust_weight = {"wholesale": [rng.paretovariate(1.6) for _ in by_channel["wholesale"]],
               "gym": [rng.paretovariate(2.2) for _ in by_channel["gym"]], "online": None}
def tilt(ch):  # cap so that no customer dominates
    return [min(w, 6) for w in cust_weight[ch]]
cum_weight = {ch: list(accumulate(tilt(ch))) for ch in ("wholesale", "gym")}

# ---------- State ----------
stock = defaultdict(float)                           # (item, warehouse) -> qty
txns = []
def move(t, i, wh, kind, qty, ref):
    qty = round(qty, 2)
    if not qty: return
    stock[i, wh] = round(stock[i, wh] + qty, 2)
    assert stock[i, wh] >= -1e-6, (iso(t), i, wh, kind, stock[i, wh])
    txns.append((len(txns) + 1, iso(t), i, wh, kind, qty, ref))
home = {i: "DC" if i in FG else "PLANT" for i in item}

pos, po_lines, receipts, invoices = {}, {}, [], []
arrivals, on_order = defaultdict(list), defaultdict(float)
def place_po(t, s, lines, on_time_boost=0):
    po = 1001 + len(pos); pos[po] = [s, t, "approved"]
    mode, rate = sup[s]["transport_mode"], float(sup[s]["on_time_rate"]) + on_time_boost
    late = rng.random() > rate
    slip = (rng.randint(4, 21) if mode == "ocean" else rng.randint(1, 6)) if late else -rng.randint(0, 4 if mode == "ocean" else 1)
    for n, (i, qty) in enumerate(lines, 1):
        o = offer[s, i]; cost = float(o["unit_cost"])
        if s == "S01": cost = LEATHER_PRICE[day(t).year]
        due = t + int(o["lead_time_days"])
        po_lines[po, n] = dict(item=i, qty=qty, cost=round(cost, 3), due=due, got=0)
        on_order[i] += qty
        eta = due + slip
        if mode == "ocean" and within(eta, PORT_JAM): eta += rng.randint(10, 20)
        if mode == "ocean" and within(eta, SLOW_SEA): eta += rng.randint(10, 18)
        if s == "S05" and within(eta, FOAM_OUT): eta = FOAM_OUT[1] + rng.randint(1, 7)
        eta = next_workday(max(eta, 0))
        if rng.random() < 0.07:                      # split delivery
            first = round(qty * rng.uniform(0.5, 0.8))
            arrivals[eta].append((po, n, first)); arrivals[next_workday(eta + rng.randint(3, 9))].append((po, n, qty - first))
        else: arrivals[eta].append((po, n, qty))
def receive(t):
    for po, n, qty in arrivals.pop(t, []):
        s, L = pos[po][0], po_lines[po, n]; i = L["item"]
        rate = float(sup[s]["defect_rate"])
        rate = rng.uniform(0.15, 0.24) if s == "S01" and within(t, BAD_LEATHER) else min(0.12, rng.expovariate(1 / rate))
        bad = round(qty * rate); good = qty - bad
        rid = 1 + len(receipts); receipts.append((rid, po, n, home[i], iso(t), qty, bad))
        move(t, i, home[i], "po_receipt", good, f"PO-{po}")
        on_order[i] -= qty; L["got"] += qty
        done = all(l["got"] >= l["qty"] for (p, _), l in po_lines.items() if p == po) if pos[po][2] != "received" else True
        pos[po][2] = "received" if done else "partial"
        billed, cost, x = good, L["cost"], rng.random()
        if x < 0.025: cost = round(cost * rng.uniform(1.03, 1.12), 3)          # overcharged
        elif x < 0.045 and bad: billed = qty                                    # billed for rejects
        wrong = billed != good or cost != L["cost"]
        bill = t + rng.randint(1, 8)
        if bill < N:
            age = N - bill
            status = ("paid" if age > 365 or age > 75 and rng.random() < .7 else "disputed") if wrong else "paid" if age > 35 else "matched" if age > 5 else "pending"
            invoices.append((po, n, iso(bill), billed, cost, status))

# ---------- Plant ----------
wos, wo_open = {}, defaultdict(float)
active = []
CAP = {r["work_center_id"]: int(r["stations"]) * float(r["hours_per_day"]) * float(r["efficiency"]) for r in M["work_centers"]}
def make(t, i, qty):
    size = 800 if i in SA else 100 if i == "BAG-HVY-100" else 300
    while qty > 0:
        lot = min(size, qty) if qty - size > 40 or qty <= size else qty
        w = 1 + len(wos)
        wos[w] = dict(item=i, qty=lot, done=0, scrap=0, start=None, due=t + int(item[i]["lead_time_days"]), end=None, status="planned", step=0, left=0)
        wo_open[i] += lot; active.append(w); qty -= lot
def run_plant(t):
    urgency = lambda w: (wos[w]["due"], w)
    for w in sorted((w for w in active if wos[w]["status"] == "planned"), key=urgency):
        o = wos[w]; need = [(c, q * o["qty"], s) for c, q, s in bom[o["item"]]]
        if all(stock[c, "PLANT"] >= n * (1 + s) for c, n, s in need):
            for c, n, s in need:
                real = n * (1 + s * rng.uniform(0.6, 1.4))
                move(t, c, "PLANT", "wo_issue", -min(stock[c, "PLANT"], round(real) if n >= 50 else round(real, 2)), f"WO-{w}")
            o.update(status="released", start=t, step=0, left=route[o["item"]][0][1] * o["qty"])
    for wc, hours in CAP.items():
        hours *= rng.uniform(0.93, 1.05)
        if wc == "WC-SEW" and within(t, SEW_DOWN): hours *= 0.5
        for w in sorted((w for w in active if wos[w]["status"] in ("released", "in_progress")), key=urgency):
            o = wos[w]
            if hours <= 0: break
            if o["step"] >= len(route[o["item"]]) or route[o["item"]][o["step"]][0] != wc or o.get("touched") == t: continue
            use = min(hours, o["left"]); hours -= use; o["left"] -= use; o["status"] = "in_progress"
            if o["left"] <= 1e-9:
                o["step"] += 1; o["touched"] = t
                if o["step"] < len(route[o["item"]]): o["left"] = route[o["item"]][o["step"]][1] * o["qty"]
                else:
                    o["scrap"] = min(o["qty"], poisson(o["qty"] * 0.012)); o["done"] = o["qty"] - o["scrap"]
                    o.update(status="completed", end=t); wo_open[o["item"]] -= o["qty"]
                    move(t, o["item"], "PLANT", "wo_completion", o["done"], f"WO-{w}")
    active[:] = [w for w in active if wos[w]["status"] != "completed"]
def truck_to_dc(t):
    for i in FG_MAKE:
        q = stock[i, "PLANT"]
        if q > 0:
            move(t, i, "PLANT", "transfer", -q, "PLANT-DC"); move(t, i, "DC", "transfer", q, "PLANT-DC")

# ---------- Customers ----------
orders, so_lines, shipments, ship_lines = {}, {}, [], []
open_so, backlog = [], defaultdict(float)
units = [float(item[i]["annual_units"]) for i in FG]
ORDER_SIZE = {"wholesale": (260, 20), "gym": (26, 4), "online": (1.45, 1)}   # avg units, units per pick
WEEKDAY = {"wholesale": [1.4]*5 + [0, 0], "gym": [1.3]*5 + [.3, .2], "online": [1.05, 1, .95, .95, .95, 1, 1.1]}
total_share = float(sum(units)) / 365
def place_order(t, ch, c, q):
    so = 50001 + len(orders); lag = {"wholesale": 3, "gym": 1, "online": 0}[ch]
    orders[so] = dict(c=c, ch=ch, t=t, due=t + int(chan[ch]["promised_days"]), ready=t + lag, status="open", lines=[])
    for n, (i, k) in enumerate(q.items(), 1):
        price = float(item[i]["list_price"]) * float(chan[ch]["price_vs_list"])
        so_lines[so, n] = dict(item=i, qty=k, price=round(price, 2), sent=0)
        orders[so]["lines"].append(n); backlog[i] += k
    if rng.random() < 0.012: close(so, "cancelled")
    else: open_so.append(so)
def take_orders(t):
    d = day(t)
    level = season[d.month] * GROWTH[d.year] * (SLUMP_SIZE if within(t, SLUMP) else 1)
    hot = [u * (SPIKE_ITEMS.get(i, 1) if within(t, SPIKE) else 1) for i, u in zip(FG, units)]
    cum = list(accumulate(hot)); lift = cum[-1] / sum(units)
    for ch in ORDER_SIZE:
        avg, pick = ORDER_SIZE[ch]
        for _ in range(poisson(total_share * float(chan[ch]["share_of_units"]) * level * lift * WEEKDAY[ch][d.weekday()] / avg)):
            if ch == "online":
                c = rng.choice(by_channel[ch]); picks = 1 + (rng.random() < .33) + (rng.random() < .12)
            else:
                cw = cum_weight[ch]; c = by_channel[ch][bisect(cw, rng.random() * cw[-1])]
                picks = max(1, round(avg / pick * rng.lognormvariate(-0.08, 0.4)))
            q = defaultdict(int)
            for _ in range(picks): q[FG[bisect(cum, rng.random() * cum[-1])]] += pick
            place_order(t, ch, c, q)
    if within(t, CHAIN) and workday(t): place_order(t, "gym", chain, CHAIN_ORDER)
def close(so, status):
    orders[so]["status"] = status
    for n in orders[so]["lines"]:
        L = so_lines[so, n]; backlog[L["item"]] -= L["qty"] - L["sent"]
def ship(t):
    left = []
    for so in sorted(open_so, key=lambda s: (orders[s]["due"], s)):
        o = orders[so]; L = [(n, so_lines[so, n]) for n in o["lines"]]
        if o["ready"] > t: left.append(so); continue
        rem = sum(l["qty"] - l["sent"] for _, l in L)
        can = [(n, l, min(l["qty"] - l["sent"], int(stock[l["item"], "DC"]))) for n, l in L]
        got = sum(k for *_, k in can)
        ok = got == rem or (o["ch"] != "online" and got >= 0.35 * rem and t >= o["due"] - 2)
        if not ok:
            if t - o["due"] > 10 and o["status"] == "open" and rng.random() < {"online": .10, "gym": .02, "wholesale": .01}[o["ch"]]: close(so, "cancelled")
            else: left.append(so)
            continue
        sid = 1 + len(shipments); far = 1 if where[o["c"]] in WEST else 1.5
        freight = {"online": 6.5 + 1.2 * got, "gym": 14 + 0.9 * got, "wholesale": 95 + 0.38 * got}[o["ch"]] * far * rng.uniform(.9, 1.15)
        carrier = rng.choice(["Pacific Freight Lines", "Mesa LTL"] if o["ch"] == "wholesale" else ["SwiftBox Parcel", "Coastline Express"])
        shipments.append((sid, so, "DC", iso(t), carrier, round(freight, 2)))
        for n, l, k in can:
            if k:
                move(t, l["item"], "DC", "so_shipment", -k, f"SO-{so}")
                ship_lines.append((sid, so, n, k)); l["sent"] += k; backlog[l["item"]] -= k
        if got == rem: o["status"] = "shipped"
        else: o["status"] = "partial"; left.append(so)
    open_so[:] = left

# ---------- Weekly planning ----------
def plan(t, week):
    for i in FG_MAKE:
        have = stock[i, "DC"] + stock[i, "PLANT"] + wo_open[i] - backlog[i]
        short = fc(i, t, int(t + 7 + cover(t))) - have
        if short >= 40: make(t, i, math.ceil(short / 20) * 20)
    for i in SA:
        waiting = sum(wos[w]["qty"] * q for w in active if wos[w]["status"] == "planned" for c, q, _ in bom[wos[w]["item"]] if c == i)
        short = waiting + usage(i, t, t + 10) - stock[i, "PLANT"] - wo_open[i]
        if short >= 50: make(t, i, math.ceil(short / 50) * 50)
    buys = defaultdict(list)
    for i in BUY:
        s = primary[i]; ocean = sup[s]["transport_mode"] == "ocean"
        if ocean and week % 2: continue
        o = offer[s, i]; review = 14 if ocean else 7
        waiting = sum(wos[w]["qty"] * q * (1 + sc) for w in active if wos[w]["status"] == "planned" for c, q, sc in bom[wos[w]["item"]] if c == i) if i not in FG else backlog[i]
        have = stock[i, home[i]] + on_order[i] - waiting
        want = usage(i, t, t + int(o["lead_time_days"]) + review + round(BUFFER * int(item[i]["safety_stock_days"]))) - have
        if want > 0: buys[s].append((i, max(int(o["min_order_qty"]), math.ceil(want / 50) * 50)))
    for s, lines in buys.items(): place_po(t, s, lines)
    # Emergency buy: main leather is running out and no delivery is close
    rate = usage("RM-LTH", t, t + 28) / 28
    coming = sum(q for a, L in arrivals.items() if a <= t + 21 for p, n, q in L if po_lines[p, n]["item"] == "RM-LTH")
    if (stock["RM-LTH", "PLANT"] + coming) < rate * 14:
        place_po(t, "S02", [("RM-LTH", math.ceil(max(2000, rate * 14) / 100) * 100)])
def count_stock(t):
    for (i, wh), q in list(stock.items()):
        if q > 20 and rng.random() < 0.6: move(t, i, wh, "adjustment", round(max(-q, q * rng.gauss(-0.003, 0.006))), "CYCLE-COUNT")

# ---------- Opening position: stock plus purchase orders already on the way ----------
for i in item:
    if i in FG_MAKE: q = fc(i, 0, 30)
    elif i in SA: q = usage(i, 0, 7)
    else: q = usage(i, 0, int(item[i]["safety_stock_days"]) + 14)
    move(0, i, home[i], "opening", round(q), "OPENING")
for s in sup:
    mine = [i for i in BUY if primary[i] == s]
    if not mine: continue
    lead, step = int(offer[s, mine[0]]["lead_time_days"]), 14 if sup[s]["transport_mode"] == "ocean" else 7
    for back in range(lead - 1, 0, -step):
        arrive = lead - back
        place_po(-back, s, [(i, max(int(offer[s, i]["min_order_qty"]), math.ceil(usage(i, arrive + step, arrive + 2 * step) / 50) * 50)) for i in mine], 0.05)

week = 0
for t in range(N):
    if workday(t): receive(t); truck_to_dc(t)
    if day(t).weekday() == 0: plan(t, week); week += 1
    if workday(t): run_plant(t)
    take_orders(t)
    if workday(t): ship(t)
    if day(t).day == 28 and day(t).month % 3 == 0: count_stock(t)

# ---------- Save ----------
opt = lambda t: None if t is None else iso(t)
insert("customers", customers)
insert("sales_orders", [(s, o["c"], iso(o["t"]), iso(o["due"]), o["status"]) for s, o in orders.items()])
insert("sales_order_lines", [(s, n, l["item"], l["qty"], l["price"]) for (s, n), l in so_lines.items()])
insert("shipments", shipments); insert("shipment_lines", ship_lines)
insert("purchase_orders", [(p, s, iso(t), st) for p, (s, t, st) in pos.items()])
insert("purchase_order_lines", [(p, n, l["item"], l["qty"], l["cost"], iso(l["due"])) for (p, n), l in po_lines.items()])
insert("receipts", receipts)
insert("supplier_invoices", [(k, *r, None) for k, r in enumerate(sorted(invoices, key=lambda r: r[2]), 1)])
insert("forecasts", forecast_rows)
insert("work_orders", [(w, o["item"], o["qty"], o["done"], o["scrap"], opt(o["start"]), iso(o["due"]), opt(o["end"]), o["status"]) for w, o in wos.items()])
insert("inventory_transactions", txns)
con.commit(); con.execute("VACUUM")
OUT = OUTPUT / "csv_export"; OUT.mkdir(exist_ok=True)  # the same records as spreadsheets
for t in ["customers", "sales_orders", "sales_order_lines", "shipments", "shipment_lines", "purchase_orders",
          "purchase_order_lines", "receipts", "supplier_invoices", "forecasts", "work_orders", "inventory_transactions"]:
    cur = con.execute(f"SELECT * FROM {t}")
    with open(OUT / f"{t}.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f); w.writerow([c[0] for c in cur.description]); w.writerows(cur)
con.close()
DRAFT.replace(DB)
print("saved", DB.name, f"{DB.stat().st_size / 1e6:.1f} MB")
