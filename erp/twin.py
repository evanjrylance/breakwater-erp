"""A digital twin: a day-by-day simulation of the company that starts from the live ERP records.

Each simulated day: deliveries arrive -> the plant works -> customers order -> orders ship. Each Monday: plan and buy.

One simulation is one possible future. The twin runs many, each with different luck in demand, deliveries and rejects.
That luck is drawn from what the ERP has recorded, not made up. Every plan is tested against the same set of futures,
so differences between plans come from the plans.
"""
import math
import random
import threading
from collections import OrderedDict
from datetime import date, timedelta
from statistics import mean, stdev

from . import db, reports, service
from .db import TODAY

DAYS = 182                      # 26 weeks, as far ahead as the forecast goes
LEATHER, MAIN, BACKUP = "RM-LTH", "S01", "S02"

# Assumptions. The ERP has no records to learn these from, so they are choices, shown on the twin's page.
GIVE_UP = {"online": 14, "gym": 30, "wholesale": 30}    # days late before a customer cancels
SEA_DAYS = 30                   # last part of an ocean order's lead time, when goods are already on the water
DIVERT_DAYS, DIVERT_COST = 7, 0.08      # sending a ship to another port: extra days, and extra cost as a share of the goods' value
OVERTIME = 0.25                 # extra hours at every work center, paid at time and a half
OVERTIME_AFTER = 42             # days overtime continues after a disruption ends
LOT = {"finished": 300, "subassembly": 800}             # largest single work order


def workday(d):
    thanksgiving = d.month == 11 and d.weekday() == 3 and 22 <= d.day <= 28
    return d.weekday() < 5 and (d.month, d.day) not in ((1, 1), (7, 4), (12, 25)) and not thanksgiving


# ---------------------------------------------------------------- What the twin knows
class Company:
    """Everything the twin needs, read from the ERP as it stood at the end of one day.

    Only records dated on or before that day are used, so a past date gives an honest test of its predictions.
    """
    def __init__(self, con, as_of=TODAY):
        self.start, iso = as_of, as_of.isoformat()
        self.items = {r["item_id"]: dict(r) for r in con.execute("SELECT * FROM items")}
        self.products = [i for i, r in self.items.items() if r["item_type"] == "finished"]
        self.made = [i for i, r in self.items.items() if r["source"] == "make"]
        self.made.sort(key=lambda i: self.items[i]["item_type"] != "finished")          # products first, then their parts
        self.bought = [i for i, r in self.items.items() if r["source"] == "buy"]
        self.suppliers = {r["supplier_id"]: dict(r) for r in con.execute("SELECT * FROM suppliers")}
        self.offers = {(r["supplier_id"], r["item_id"]): dict(r) for r in con.execute("SELECT * FROM supplier_items")}
        self.primary = {i: s for (s, i), o in self.offers.items() if o["is_primary"]}
        self.price = {k: service.current_cost(con, *k, iso) for k in self.offers}
        self.bom, self.routing = {}, {}
        for r in con.execute("SELECT * FROM bom_lines"):
            self.bom.setdefault(r["parent_item_id"], []).append((r["component_item_id"], r["qty_per"] * (1 + r["scrap_rate"])))
        for r in con.execute("SELECT * FROM routing_steps ORDER BY item_id, step_no"):
            self.routing.setdefault(r["item_id"], []).append((r["work_center_id"], r["hours_per_unit"]))
        self.centers = {r["work_center_id"]: dict(r) for r in con.execute("SELECT * FROM work_centers")}
        self.capacity = {k: c["stations"] * c["hours_per_day"] * c["efficiency"] for k, c in self.centers.items()}
        self.channels = {r["channel"]: dict(r) for r in con.execute("SELECT * FROM channels")}
        costs = reports.standard_costs(con)
        self.margin = {(i, c): self.items[i]["list_price"] * r["price_vs_list"] - costs[i] for i in self.products for c, r in self.channels.items()}
        self.used_by = {}                                                               # part -> [(product, units per product)]
        for i in self.products:
            self._explode(i, i, 1)
        self.futures = None
        self._learn(con, iso)
        self._position(con, iso)
        self._forecast(con)

    def _explode(self, product, parent, units):
        for part, per in self.bom.get(parent, []):
            self.used_by.setdefault(part, []).append((product, units * per))
            self._explode(product, part, units * per)

    def _learn(self, con, iso):
        """Turn the company's history into odds: how late, how many rejects, how wrong the forecast is."""
        by_supplier, by_mode = {}, {}
        for r in con.execute("SELECT p.supplier_id, s.transport_mode, julianday(r.receipt_date) - julianday(l.due_date) late, r.qty_rejected / r.qty_received bad "
                             "FROM receipts r JOIN purchase_order_lines l USING (po_id, line_no) JOIN purchase_orders p USING (po_id) JOIN suppliers s USING (supplier_id) "
                             "WHERE r.receipt_date <= ? AND p.order_date < ? AND r.qty_received > 0 ORDER BY r.receipt_id", (iso, iso)):   # skip demo orders placed and received today
            for group, key in ((by_supplier, r["supplier_id"]), (by_mode, r["transport_mode"])):
                group.setdefault(key, []).append((int(r["late"]), r["bad"]))
        self.deliveries = {s: by_supplier[s] if len(by_supplier.get(s, [])) >= 10 else by_mode.get(r["transport_mode"], [(0, 0)])
                           for s, r in self.suppliers.items()}                          # too few records: use the same kind of transport
        made, scrapped = con.execute("SELECT SUM(qty_planned), SUM(qty_scrapped) FROM work_orders WHERE completed_date <= ?", (iso,)).fetchone()
        self.scrap = (scrapped or 0) / made if made else 0
        recent = (self.start - timedelta(days=42)).isoformat()
        self.cycle = {r[0]: max(1, r[1]) for r in con.execute(                          # days a work order has been taking lately
            "SELECT item_type, AVG(julianday(completed_date) - julianday(start_date)) + 1 FROM work_orders JOIN items USING (item_id) "
            "WHERE completed_date > ? AND completed_date <= ? GROUP BY 1", (recent, iso))}
        self.lag = {}
        for c in self.channels:
            waits = [r[0] for r in con.execute("SELECT julianday(s.ship_date) - julianday(o.order_date) FROM shipments s JOIN sales_orders o USING (so_id) "
                                               "JOIN customers c USING (customer_id) WHERE c.channel = ? AND s.ship_date <= ? AND strftime('%w', o.order_date) IN ('1', '2') "
                                               "ORDER BY s.ship_date DESC LIMIT 2000", (c, iso))]
            self.lag[c] = int(sorted(waits)[len(waits) // 10]) if waits else 0        # days to prepare an order when nothing is missing
        first = con.execute("SELECT MIN(order_date) FROM sales_orders").fetchone()[0]
        sold, weekday = {}, {}
        for r in con.execute("SELECT l.item_id, o.order_date d, c.channel, SUM(l.qty) q FROM sales_orders o JOIN sales_order_lines l USING (so_id) JOIN customers c USING (customer_id) "
                             "WHERE o.status <> 'cancelled' AND o.order_date <= ? GROUP BY 1, 2, 3", (iso,)):
            d = date.fromisoformat(r["d"])
            week = (d - timedelta(days=d.weekday())).isoformat()
            sold[r["item_id"], week] = sold.get((r["item_id"], week), 0) + r["q"]
            weekday[r["channel"], d.weekday()] = weekday.get((r["channel"], d.weekday()), 0) + r["q"]
        total = sum(weekday.values()) or 1
        self.pattern = [[(c, weekday.get((c, n), 0) / total * 7) for c in self.channels] for n in range(7)]
        last = (self.start - timedelta(days=6)).isoformat()
        weeks = {}
        for r in con.execute("SELECT * FROM forecasts WHERE week_start >= ? AND week_start <= ? ORDER BY week_start", (first, last)):
            weeks.setdefault(r["week_start"], {})[r["item_id"]] = sold.get((r["item_id"], r["week_start"]), 0) / r["qty"] if r["qty"] else 1
        self.surprises = list(weeks.values()) or [{i: 1 for i in self.products}]        # actual sales as a share of forecast, week by week

    def _position(self, con, iso):
        """Stock, customer orders, purchase orders and work orders on the starting day."""
        self.stock = reports.by_item(con, "SELECT item_id, SUM(qty) FROM inventory_transactions JOIN items USING (item_id) WHERE txn_date <= ? "
                                         "AND (item_type = 'finished' OR warehouse_id = 'PLANT') GROUP BY item_id", iso)   # materials are only used at the plant
        gap = lambda d: (date.fromisoformat(d) - self.start).days
        self.waiting = [(r["item_id"], r["channel"], gap(r["promised_date"]), max(1, gap(r["order_date"]) + self.lag[r["channel"]]), r["left_"]) for r in con.execute(
            "SELECT * FROM (SELECT l.item_id, c.channel, o.promised_date, o.order_date, l.qty - COALESCE((SELECT SUM(x.qty) FROM shipment_lines x JOIN shipments s USING (shipment_id) "
            "WHERE x.so_id = l.so_id AND x.line_no = l.line_no AND s.ship_date <= :d), 0) left_ FROM sales_orders o JOIN sales_order_lines l USING (so_id) JOIN customers c USING (customer_id) "
            "WHERE o.order_date <= :d AND o.status NOT IN ('cancelled', 'closed')) WHERE left_ > 0", {"d": iso})]
        self.coming = [(r["supplier_id"], r["item_id"], gap(r["due_date"]), gap(r["order_date"]), r["left_"]) for r in con.execute(
            "SELECT * FROM (SELECT p.supplier_id, l.item_id, l.due_date, p.order_date, l.qty - COALESCE((SELECT SUM(r.qty_received) FROM receipts r "
            "WHERE r.po_id = l.po_id AND r.line_no = l.line_no AND r.receipt_date <= :d), 0) left_ FROM purchase_orders p JOIN purchase_order_lines l USING (po_id) "
            "WHERE p.order_date <= :d AND p.status IN ('approved', 'partial', 'received')) WHERE left_ > 0.005", {"d": iso})]
        self.jobs = []
        for r in con.execute("SELECT w.*, i.lead_time_days lead FROM work_orders w JOIN items i USING (item_id) WHERE status <> 'cancelled' "
                             "AND (completed_date IS NULL OR completed_date > ?) ORDER BY due_date, wo_id", (iso,)):
            created = date.fromisoformat(r["due_date"]) - timedelta(days=r["lead"])     # work orders do not record when they were planned
            started = r["start_date"] and r["start_date"] <= iso and r["status"] != "planned"
            if started or r["status"] == "planned" or created <= self.start:
                self.jobs.append((r["item_id"], r["qty_planned"], gap(r["due_date"]), gap(r["start_date"]) if started else None))

    def _forecast(self, con):
        """Expected units per day for each product, from the starting day on. Past the last forecast, repeat last year with the same growth."""
        week0 = self.start - timedelta(days=self.start.weekday())
        rows = {}
        for r in con.execute("SELECT * FROM forecasts"):
            rows[r["item_id"], r["week_start"]] = r["qty"]
        self.daily, self.total = {}, {}
        self.length = DAYS + 150
        for i in self.products:
            days, growth = [], 1.0
            for w in range(self.length // 7 + 2):
                monday = week0 + timedelta(weeks=w)
                qty, before = rows.get((i, monday.isoformat())), rows.get((i, (monday - timedelta(weeks=52)).isoformat()))
                if qty is None:
                    qty = (before or 0) * growth
                elif before:
                    growth += 0.1 * (qty / before - growth)
                days += [qty / 7] * 7
            self.daily[i] = days[self.start.weekday():][:self.length]                   # index 0 is the starting day
            running = [0.0]
            for q in self.daily[i]:
                running.append(running[-1] + q)
            self.total[i] = running

    def expected(self, item, a, b):
        """Forecast use of an item from day a up to day b. Parts are used three weeks before the products they become are sold."""
        top = self.length
        if item in self.total:
            t = self.total[item]
            return t[min(b, top)] - t[min(a, top)]
        a, b = min(a + 21, top), min(b + 21, top)
        return sum(per * (self.total[p][b] - self.total[p][a]) for p, per in self.used_by.get(item, []))


# ---------------------------------------------------------------- One set of luck
def future(company, seed, days=DAYS):
    """Everything outside the company's control in one possible future, drawn from its own history."""
    rng = random.Random(seed)
    history, weeks = company.surprises, []
    while len(weeks) <= days // 7 + 1:                      # eight weeks at a time, because forecast errors last for weeks
        at = rng.randrange(max(1, len(history) - 7))
        weeks += history[at:at + 8]
    orders = [[] for _ in range(days + 1)]
    monday = company.start.weekday()
    for t in range(1, days + 1):
        surprise, pattern = weeks[(t + monday) // 7], company.pattern[(t + monday) % 7]
        for i in company.products:
            level = company.daily[i][t] * surprise.get(i, 1)
            for channel, share in pattern:
                qty = int(level * share + rng.random())
                if qty:
                    orders[t].append((i, channel, qty))
    luck = {s: [rng.choice(company.deliveries[s]) for _ in range(days + 1)] for s in company.suppliers}
    opening = []
    for supplier, item, due, ordered, qty in company.coming:
        possible = [x for x in company.deliveries[supplier] if due + x[0] >= 1]         # it has not arrived yet, so rule out the past
        late, bad = rng.choice(possible) if possible else (1 - due + rng.randrange(7), 0)
        opening.append((supplier, item, due + late, due, qty, bad))
    return {"orders": orders, "luck": luck, "opening": opening}


# ---------------------------------------------------------------- What can go wrong, and what can be done
def through_port(day, start, end):
    """When a ship due on `day` is unloaded. The port closes from start to end, then clears the queue in order at twice its normal speed."""
    return max(day, end + math.ceil((day - start) / 2)) if day >= start else day


NONE = {"kind": None, "start": 0, "end": 0, "size": 0}


def disruption(kind, start, weeks, size=0):
    return {"kind": kind, "start": start, "end": start + 7 * weeks, "size": size}


def simulate(c, luck, event=NONE, *, backup=None, divert=False, overtime=None, days=DAYS, decisions=None):
    """Run one future. Returns totals and week-by-week results.

    backup:   first day the planner may buy leather from the backup supplier, knowing about the disruption
    divert:   send ships to another port while the port is closed or backed up
    overtime: first day of overtime
    decisions: {day: ([(item, qty)] to make, [(supplier, item, qty)] to buy)}, to replay what planners really did
    """
    kind, first, last, size = event["kind"], event["start"], event["end"], event["size"]
    stock = dict.fromkeys(c.items, 0.0)
    stock.update({i: q for i, q in c.stock.items()})
    arriving = {}                                           # day -> [(item, qty, share rejected)]
    on_order = dict.fromkeys(c.items, 0.0)
    expected_leather = []                                   # leather on its way: when the planner expects it, and when it really comes
    unloaded = 0                                            # the last day deliveries were put into stock
    cost = {"backup": 0.0, "divert": 0.0, "overtime": 0.0}
    ocean = {s for s, r in c.suppliers.items() if r["transport_mode"] == "ocean"}
    opened = [workday(c.start + timedelta(days=t)) for t in range(days + 1)]

    def arrival(supplier, day, ordered):
        """The delivery day after any disruption, and whether the ship was diverted."""
        if kind == "supplier" and supplier == MAIN:
            leaves = max(day - SEA_DAYS, ordered)
            if first <= leaves < last:
                day += last - leaves                        # not yet shipped, so it waits until the supplier restarts
        if kind == "port" and supplier in ocean:
            wait = through_port(day, first, last)
            if divert and wait > day + DIVERT_DAYS:
                return day + DIVERT_DAYS, True
            return wait, False
        if kind == "slow" and supplier in ocean and first <= day < last:
            return day + int(size), False
        return day, False

    def book(supplier, item, qty, eta, due, bad, ordered):
        day, diverted = arrival(supplier, eta, ordered)
        if diverted:
            cost["divert"] += qty * c.price[supplier, item] * DIVERT_COST
        day = max(day, ordered + 1, 1)
        if day <= days:
            arriving.setdefault(day, []).append((item, qty, bad))
        on_order[item] += qty
        if item == LEATHER:
            expected_leather.append([arrival(supplier, max(due, 1), ordered)[0], due, supplier, ordered, qty, day])

    def buy(t, supplier, item, qty):
        lead = c.offers[supplier, item]["lead_time_days"]
        late, bad = luck["luck"][supplier][t]
        book(supplier, item, qty, t + lead + late, t + lead, bad, t)

    for supplier, item, eta, due, qty, bad in luck["opening"]:
        book(supplier, item, qty, eta, due, bad, due - c.offers[supplier, item]["lead_time_days"])

    # Work orders: [due, number, item, qty, step, hours left, last day worked]
    planned, floor, making, number = [], [], dict.fromkeys(c.items, 0.0), 0
    for item, qty, due, begun in c.jobs:
        number += 1
        job = [due, number, item, qty, 0, c.routing[item][0][1] * qty, 0]
        making[item] += qty
        if begun is None:
            planned.append(job)
        else:                                               # the ERP does not record progress, so estimate it from days since the start
            steps = c.routing[item]
            kind_of = c.items[item]
            done = min(0.9, (1 - begun) / c.cycle.get(kind_of["item_type"], kind_of["lead_time_days"])) * sum(h for _, h in steps) * qty
            for n, (_, h) in enumerate(steps):
                if done < h * qty or n == len(steps) - 1:
                    job[4], job[5] = n, max(h * qty - done, 0.01)
                    break
                done -= h * qty
            floor.append(job)

    queue = {i: [] for i in c.products}                     # orders ready to ship: [due, channel, qty]
    ready = {}                                              # day -> [(item, due, channel, qty)]
    backlog = dict.fromkeys(c.products, 0.0)
    for item, channel, due, when, qty in c.waiting:
        ready.setdefault(when, []).append((item, due, channel, qty))
        backlog[item] += qty
    promise = {k: r["promised_days"] for k, r in c.channels.items()}
    weeks = (days - 1) // 7 + 1
    due_w, kept_w, built_w = [0.0] * weeks, [0.0] * weeks, [0.0] * weeks
    profit = lost = shipped = 0.0
    item_due = {i: [0.0] * weeks for i in c.products}
    item_kept = {i: [0.0] * weeks for i in c.products}
    idle = {}                                               # material -> days it stopped a work order from starting
    truck = []

    def make(t, item, qty):
        nonlocal number
        lot = LOT[c.items[item]["item_type"]]
        making[item] += qty
        while qty > 0:
            n = min(lot, qty)
            number += 1; qty -= n
            planned.append([t + c.items[item]["lead_time_days"], number, item, n, 0, c.routing[item][0][1] * n, 0])

    def needed_by_plan(part):
        return sum(j[3] * per for j in planned for p, per in c.bom[j[2]] if p == part)

    def buy_backup(t):
        """Buy what leather will be missing before a delivery from the main supplier could be counted on."""
        offer = c.offers[BACKUP, LEATHER]
        ahead = offer["lead_time_days"] + 7 + c.items[LEATHER]["safety_stock_days"]
        have = stock[LEATHER] + sum(x[4] for x in expected_leather if x[5] > unloaded and x[0] <= t + ahead)
        want = needed_by_plan(LEATHER) + c.expected(LEATHER, t, t + ahead) - have
        if want > 0:
            qty = max(offer["min_order_qty"], math.ceil(want / 100) * 100)
            buy(t, BACKUP, LEATHER, qty)
            cost["backup"] += qty * (c.price[BACKUP, LEATHER] - c.price[MAIN, LEATHER])

    def plan(t):
        """The same rules as the ERP's planning screen: cover the lead time, one week until the next review, and safety stock."""
        for i in c.made:
            r = c.items[i]
            if r["item_type"] == "finished":
                want = c.expected(i, t, t + r["lead_time_days"] + 7 + r["safety_stock_days"]) + backlog[i]
            else:
                want = needed_by_plan(i) + c.expected(i, t, t + 7 + r["safety_stock_days"])
            want -= stock[i] + making[i]
            if want > 0:
                make(t, i, math.ceil(want / 10) * 10)
        for i in c.bought:
            s, r = c.primary[i], c.items[i]
            o = c.offers[s, i]
            want = c.expected(i, t, t + o["lead_time_days"] + 7 + r["safety_stock_days"]) + (backlog[i] if i in backlog else needed_by_plan(i))
            want -= stock[i] + on_order[i]
            if want > 0:
                buy(t, s, i, max(o["min_order_qty"], math.ceil(want / 10) * 10))

    for t in range(1, days + 1):
        w = (t - 1) // 7
        if opened[t]:
            for item, qty in truck:                         # yesterday's production reaches the distribution center
                stock[item] += qty
            truck = []
            for back in range(t, 0, -1):                    # include deliveries that came on a weekend or holiday
                for item, qty, bad in arriving.pop(back, []):
                    stock[item] += round(qty * (1 - bad))
                    on_order[item] -= qty
                if opened[back - 1]:
                    break
            unloaded = t
        monday = (c.start + timedelta(days=t)).weekday() == 0
        if decisions is not None:
            for item, qty in decisions.get(t, ((), ()))[0]:
                make(t, item, qty)
            for supplier, item, qty in decisions.get(t, ((), ()))[1]:
                buy(t, supplier, item, qty)
        elif monday:
            plan(t)
        if backup is not None and (t == max(1, backup) or (monday and t > backup)):
            buy_backup(t)

        if opened[t]:
            blocked = set()
            if planned:
                planned.sort()
                left = []
                for job in planned:
                    need = [(p, per * job[3]) for p, per in c.bom[job[2]]]
                    short = [p for p, q in need if stock[p] < q]
                    if short:
                        blocked.update(short); left.append(job)
                    else:
                        for p, q in need:
                            stock[p] -= q
                        floor.append(job)
                planned = left
            for p in blocked:
                idle[p] = idle.get(p, 0) + 1
            floor.sort()
            extra = overtime is not None and overtime <= t < max(last, overtime) + OVERTIME_AFTER
            for center, normal in c.capacity.items():
                if kind == "stitching" and center == "WC-SEW" and first <= t < last:
                    normal *= 1 - size
                hours = normal * (1 + OVERTIME) if extra else normal
                full = hours
                for job in floor:
                    if hours <= 0:
                        break
                    steps = c.routing[job[2]]
                    if job[4] >= len(steps) or steps[job[4]][0] != center or job[6] == t:
                        continue
                    use = min(hours, job[5])
                    hours -= use; job[5] -= use
                    if job[5] <= 1e-9:
                        job[4] += 1; job[6] = t             # the next step starts tomorrow
                        if job[4] < len(steps):
                            job[5] = steps[job[4]][1] * job[3]
                if extra and full - hours > normal:         # standard cost already includes normal pay, so count only the extra half
                    cost["overtime"] += (full - hours - normal) / c.centers[center]["efficiency"] * c.centers[center]["labor_rate"] * 0.5
            for job in [j for j in floor if j[4] >= len(c.routing[j[2]])]:
                floor.remove(job)
                good = round(job[3] * (1 - c.scrap))
                making[job[2]] -= job[3]
                if job[2] in backlog:
                    truck.append((job[2], good)); built_w[w] += good
                else:
                    stock[job[2]] += good

        for item, channel, qty in luck["orders"][t]:
            if kind == "demand" and first <= t < last:
                qty = round(qty * (1 + size))
            ready.setdefault(t + c.lag[channel], []).append((item, t + promise[channel], channel, qty))
            backlog[item] += qty

        for item, due, channel, qty in ready.pop(t, ()):
            queue[item].append([due, channel, qty])
        if opened[t]:
            for item, orders in queue.items():
                if not orders:
                    continue
                have = int(stock[item])
                if have < sum(o[2] for o in orders):
                    orders.sort(key=lambda o: o[0])
                keep = []
                for o in orders:
                    due, channel, qty = o
                    send = min(have, qty)
                    if send:
                        have -= send; stock[item] -= send; backlog[item] -= send; shipped += send
                        profit += send * c.margin[item, channel]
                        if 1 <= due <= days and t <= due:
                            kept_w[(due - 1) // 7] += send; item_kept[item][(due - 1) // 7] += send
                    if send < qty:
                        o[2] = qty - send
                        if t - due > GIVE_UP[channel]:
                            backlog[item] -= o[2]; lost += o[2] * c.margin[item, channel]
                        else:
                            keep.append(o)
                queue[item] = keep
        for item, channel, qty in luck["orders"][t]:
            due = t + promise[channel]
            if due <= days:
                if kind == "demand" and first <= t < last:
                    qty = round(qty * (1 + size))
                due_w[(due - 1) // 7] += qty; item_due[item][(due - 1) // 7] += qty
    for item, channel, due, _, qty in c.waiting:
        if 1 <= due <= days:
            due_w[(due - 1) // 7] += qty; item_due[item][(due - 1) // 7] += qty
    late = sum(due_w) - sum(kept_w)
    spent = sum(cost.values())
    return {"due": due_w, "kept": kept_w, "built": built_w, "item_due": item_due, "item_kept": item_kept,
            "on_time": 100 * sum(kept_w) / max(1, sum(due_w)), "late": late, "profit": profit - spent, "lost": lost,
            "cost": cost, "spent": spent, "shipped": shipped, "built_total": sum(built_w), "idle": idle}


# ---------------------------------------------------------------- Comparing plans
RUNS = 100                      # futures for each plan
KINDS = {"port": "The Port of Long Beach closes", "slow": "Ocean shipping slows down", "supplier": "The main leather supplier stops shipping",
         "stitching": "Stitching machines break down", "demand": "Demand jumps for every product"}
SIZES = {"slow": (7, 14, 21), "stitching": (25, 50, 75), "demand": (20, 40, 60)}      # days late for shipping, percent for the others


def plans(kind, start):
    """The responses worth testing for each disruption: {key: (name, what it means, settings)}."""
    later = max(1, start)
    nothing = {"none": ("Do nothing new", "Keep planning as usual", {})}
    leather = "Leather from Mexico in 21 days instead of 70, at a higher price"
    after = {"port": "the port closes", "slow": "shipping slows", "supplier": "shipping stops"}.get(kind)
    port = f"Ships unload elsewhere and arrive {DIVERT_DAYS} days late, for {DIVERT_COST:.0%} of the goods' value"
    hours = f"{OVERTIME:.0%} more hours at every work center, at time and a half, until {OVERTIME_AFTER // 7} weeks after the disruption"
    only_overtime = ("Overtime only", f"Starts when {after}: {hours}", {"overtime": later})
    return {**nothing, **{
        "port": {"leather": ("Buy backup leather now", leather, {"backup": 1}),
                 "divert": ("Send ships to another port", port, {"divert": True}),
                 "overtime": only_overtime,
                 "divert_leather": ("Another port and backup leather", "Ships unload elsewhere, and leather also comes from Mexico", {"divert": True, "backup": 1}),
                 "divert_overtime": ("Another port and overtime", "Both, with overtime starting when the port closes", {"divert": True, "overtime": later})},
        "slow": {"leather": ("Buy backup leather now", leather, {"backup": 1}),
                 "overtime": only_overtime,
                 "leather_overtime": ("Backup leather now and overtime", "Both, with overtime starting when shipping slows", {"backup": 1, "overtime": later})},
        "supplier": {"leather_later": ("Buy backup leather when shipping stops", leather, {"backup": later}),
                     "leather": ("Buy backup leather now", leather, {"backup": 1}),
                     "overtime": only_overtime,
                     "leather_overtime": ("Backup leather now and overtime", "Both, with overtime starting when shipping stops", {"backup": 1, "overtime": later})},
        "stitching": {"overtime": ("Overtime when machines fail", hours, {"overtime": later}),
                      "overtime_now": ("Overtime starting now", "Build stock before the breakdown, then keep going", {"overtime": 1})},
        "demand": {"overtime": ("Overtime when demand jumps", hours, {"overtime": later}),
                   "overtime_leather": ("Overtime and backup leather", "Overtime as above, plus leather from Mexico as soon as demand jumps", {"overtime": later, "backup": later})},
    }[kind]}


def summary(runs):
    """Average one plan over all its futures."""
    n = len(runs)
    on = sorted(r["on_time"] for r in runs)
    share = lambda w: 100 * sum(r["kept"][w] for r in runs) / max(1, sum(r["due"][w] for r in runs))
    products = {}
    for i in runs[0]["item_due"]:
        weekly = [100 * sum(r["item_kept"][i][w] for r in runs) / max(1, sum(r["item_due"][i][w] for r in runs)) for w in range(len(runs[0]["due"]))]
        due, kept = sum(sum(r["item_due"][i]) for r in runs), sum(sum(r["item_kept"][i]) for r in runs)
        products[i] = {"on_time": 100 * kept / max(1, due), "late": (due - kept) / n, "worst": min(range(len(weekly)), key=lambda w: weekly[w]), "weekly": weekly}
    idle = {}
    for r in runs:
        for part, d in r["idle"].items():
            idle[part] = idle.get(part, 0) + d / n
    return {"on_time": mean(on), "low": on[n // 10], "high": on[n - 1 - n // 10], "late": mean(r["late"] for r in runs), "spent": mean(r["spent"] for r in runs),
            "profit": mean(r["profit"] for r in runs), "weekly": [share(w) for w in range(len(runs[0]["due"]))],
            "products": products, "idle": idle}


LITTLE = 500                    # extra units late: fewer than this in 26 weeks is under 1% of sales, too few to need a plan


def compare(company, kind, start, weeks, size=0, runs=RUNS):
    """Test every response to one disruption against the same futures."""
    event = disruption(kind, start, weeks, size if kind == "slow" else size / 100)
    if not company.futures or len(company.futures[0]) != runs:          # the same for every disruption, so keep them
        luck = [future(company, seed) for seed in range(runs)]
        company.futures = luck, [simulate(company, f) for f in luck]
    luck, normal = company.futures
    results = {key: (name, how, [simulate(company, f, event, **settings) for f in luck]) for key, (name, how, settings) in plans(kind, start).items()}
    nothing = results["none"][2]
    answer = {"runs": runs, "normal": summary(normal), "plans": {}}
    for key, (name, how, tried) in results.items():
        gains = [a["profit"] - b["profit"] for a, b in zip(tried, nothing)]             # future by future, against doing nothing
        noise = 2 * stdev(gains) / math.sqrt(runs) if runs > 1 else 0
        saved = mean(b["late"] - a["late"] for a, b in zip(tried, nothing))
        p = {"name": name, "how": how, **summary(tried), "saved": saved, "gain": mean(gains), "ahead": sum(g > 0 for g in gains), "clear": abs(mean(gains)) > noise}
        p["each"] = p["spent"] / saved if saved >= 100 and p["spent"] else None      # what it costs to get one more unit out on time
        answer["plans"][key] = p
    extra = answer["extra"] = answer["plans"]["none"]["late"] - answer["normal"]["late"]
    useful = [k for k, p in answer["plans"].items() if p["each"] and p["saved"] >= 0.1 * extra] if extra >= LITTLE else []
    answer["value"] = min(useful, key=lambda k: answer["plans"][k]["each"]) if useful else None
    earns = [k for k in useful if answer["plans"][k]["clear"] and answer["plans"][k]["gain"] > 0]
    answer["profit"] = max(earns, key=lambda k: answer["plans"][k]["gain"]) if earns else None
    answer["best"] = max(useful, key=lambda k: answer["plans"][k]["on_time"]) if useful else None
    return answer


class Busy(Exception):
    """Too many simulations are already waiting."""


saved_results, companies = OrderedDict(), {}
running, line = threading.Lock(), threading.BoundedSemaphore(3)     # one simulation at a time, and at most two more waiting


def answer(con, kind, start, weeks, size):
    """compare(), remembering recent answers until the ERP's records change."""
    def look():
        file = db.WORKING.stat()
        now = (str(db.WORKING), file.st_mtime_ns, file.st_size, RUNS)
        return now, saved_results.get((now, kind, start, weeks, size))
    found = look()[1]                                       # an answer that is ready never waits for another simulation
    if found:
        return found
    if not line.acquire(blocking=False):
        raise Busy("The twin is busy with other simulations. Wait a few seconds, then reload this page.")
    try:
        with running:
            now, found = look()
            if found:
                return found
            if now not in companies:                        # the records changed, so every earlier answer is out of date
                companies.clear(); saved_results.clear()
                companies[now] = Company(con)
            result = saved_results[now, kind, start, weeks, size] = compare(companies[now], kind, start, weeks, size, RUNS)
            while len(saved_results) > 20:
                saved_results.popitem(last=False)
            return result
    finally:
        line.release()
