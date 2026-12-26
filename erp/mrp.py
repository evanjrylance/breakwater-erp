"""Material requirements planning (MRP): what to make or buy, how much, and when to start.

For each item, week by week:

    ending stock = starting stock + deliveries already on order - what is needed

When ending stock would fall below safety stock, MRP plans a new order. It then counts back by the
lead time to find the start date. An order to make something creates a need for its materials, so
products are planned first, then subassemblies, then materials.

The plan is worked out fresh from the database each time. Nothing changes until a person approves it.
"""
import math
from datetime import date, timedelta

from . import reports
from .db import TODAY

WEEKS = 16                  # long enough for leather: 70 days to arrive, then foam cores and gloves
ROUND_TO = 10               # order in tens
ACT_WITHIN = 7              # days: orders that must start this soon are shown as "do now"
FIRST_MONDAY = TODAY + timedelta(days=7 - TODAY.weekday())
LEVELS = ("finished", "subassembly", "component")
WHOLE_UNITS = ("pair", "each", "set", "kit")


def week_of(day):
    """Which planning week a day is in. Week 0 runs from today through the end of next week."""
    return max(0, (day - FIRST_MONDAY).days // 7)


def week_start(week):
    return TODAY if week == 0 else FIRST_MONDAY + timedelta(weeks=week)


def material_needed(qty, line, uom):
    """Material to issue for an order, including expected scrap. Straps and boxes are whole units."""
    need = round(qty * line["qty_per"] * (1 + line["scrap_rate"]), 6)
    return math.ceil(need) if uom in WHOLE_UNITS else round(need, 2)


def open_supply(con):
    """Everything already on order: {item: [{ref, kind, number, qty, due}]}. Drafts count, so nothing is suggested twice."""
    supply = {}
    for r in con.execute(f"SELECT p.po_id number, p.status, l.item_id, l.qty - {reports.RECEIVED} qty, l.due_date due FROM purchase_orders p "
                         f"JOIN purchase_order_lines l USING (po_id) WHERE p.status IN ('draft', 'approved', 'partial') AND l.qty > {reports.RECEIVED}"):
        supply.setdefault(r["item_id"], []).append({**dict(r), "kind": "PO"})
    for r in con.execute("SELECT wo_id number, status, item_id, qty_planned qty, due_date due FROM work_orders "
                         "WHERE status IN ('planned', 'released', 'in_progress')"):
        supply.setdefault(r["item_id"], []).append({**dict(r), "kind": "WO"})
    for orders in supply.values():
        for o in orders:
            o["due"] = date.fromisoformat(o["due"])
            o["late"] = o["due"] < TODAY
    return supply


def build_plan(con):
    """Returns {"items": {item_id: plan}, "orders": [...], "problems": [...], "load": {work center: hours per week}}."""
    items = {r["item_id"]: dict(r) for r in con.execute("SELECT * FROM items")}
    bom = {}
    for line in con.execute("SELECT * FROM bom_lines"):
        bom.setdefault(line["parent_item_id"], []).append(dict(line))
    offers = {}
    for o in con.execute("SELECT o.*, s.name FROM supplier_items o JOIN suppliers s USING (supplier_id) ORDER BY is_primary DESC, lead_time_days"):
        offers.setdefault(o["item_id"], []).append(dict(o))
    # Products count at both sites. Materials count only at the plant, because that is where they are used.
    stock = reports.by_item(con, "SELECT item_id, SUM(on_hand) FROM stock_on_hand JOIN items USING (item_id) "
                                 "WHERE item_type = 'finished' OR warehouse_id = 'PLANT' GROUP BY item_id")
    promised = reports.promised(con)
    forecast, supply = reports.daily_forecast(con), open_supply(con)

    needs = {i: [0.0] * WEEKS for i in items}           # item -> units needed each week
    sources = {i: {} for i in items}                    # item -> {what needs it: units}

    def need(item_id, day, qty, source):
        if week_of(day) < WEEKS:
            needs[item_id][week_of(day)] += qty
            sources[item_id][source] = sources[item_id].get(source, 0) + qty

    def need_materials(parent, qty, day):
        for line in bom.get(parent, []):
            part = line["component_item_id"]
            need(part, day, material_needed(qty, line, items[part]["uom"]), parent)

    for i, demand in forecast.items():
        for n, qty in enumerate(demand):
            need(i, TODAY + timedelta(days=n + 1), qty, "forecast")
    for r in con.execute("SELECT * FROM work_orders WHERE status = 'planned'"):     # materials not yet taken from stock
        need_materials(r["item_id"], r["qty_planned"], max(TODAY, date.fromisoformat(r["start_date"] or TODAY.isoformat())))

    plans, orders = {}, []
    for level in LEVELS:
        for i, item in items.items():
            if item["item_type"] != level:
                continue
            offer = offers.get(i, [None])[0] if item["source"] == "buy" else None
            plan = plan_item(item, offer, needs[i], round(stock.get(i, 0) - promised.get(i, 0), 2) + 0.0, supply.get(i, []))
            plan["sources"] = sources[i]
            plans[i] = plan
            for o in plan["orders"]:
                orders.append(o)
                if o["type"] == "make":
                    need_materials(i, o["qty"], o["start"])
    return {"items": plans, "orders": sorted(orders, key=lambda o: (o["start"], o["item_id"])),
            "problems": find_problems(plans, offers), "load": workload(con, orders)}


def plan_item(item, offer, needs, starting, supply):
    """The week-by-week table for one item, and the new orders it calls for."""
    days = (week_start(WEEKS) - TODAY).days
    safety = sum(needs) / days * item["safety_stock_days"]
    lead = timedelta(days=offer["lead_time_days"] if offer else item["lead_time_days"])
    minimum = offer["min_order_qty"] if offer else 0
    earliest = TODAY + lead                             # a new order cannot arrive before this
    arriving = [0.0] * WEEKS
    for s in supply:
        if week_of(s["due"]) < WEEKS:                   # late orders are assumed to arrive now, and flagged
            arriving[week_of(s["due"])] += s["qty"]
    weeks, orders, balance = [], [], starting
    for w in range(WEEKS):
        balance += arriving[w] - needs[w]
        planned = 0
        if balance < safety - 0.005 and w >= week_of(earliest):
            due = max(week_start(w), earliest)
            planned = max(math.ceil(round(safety - balance, 2) / ROUND_TO) * ROUND_TO, minimum)
            balance += planned
            orders.append({"item_id": item["item_id"], "name": item["name"], "type": item["source"], "qty": planned, "due": due, "start": due - lead,
                           "supplier": offer and offer["supplier_id"], "now": (due - lead - TODAY).days <= ACT_WITHIN})
        weeks.append({"start": week_start(w), "needed": needs[w], "arriving": arriving[w], "planned": planned, "ending": round(balance, 2)})
    return {"item": item, "starting": starting, "safety": safety, "earliest": earliest, "weeks": weeks, "orders": orders, "supply": supply}


def shortage(weeks, without=()):
    """The first and worst week that stock runs out, or None. `without` leaves out orders that may not arrive."""
    short = []
    for n, w in enumerate(weeks):
        ending = w["ending"] - sum(s["qty"] for s in without if week_of(s["due"]) <= n)
        if ending < 0:
            short.append((n, -ending))
    if not short:
        return None
    worst = max(short, key=lambda s: s[1])
    return {"week": short[0][0], "units": short[0][1], "worst_week": worst[0], "worst": worst[1]}


def find_problems(plans, offers):
    """What a planner has to sort out: shortages, late orders the plan counts on, and drafts waiting for approval."""
    problems = []
    for i, p in plans.items():
        weeks = p["weeks"]
        late = [s for s in p["supply"] if s["late"]]
        drafts = [s for s in p["supply"] if s["status"] == "draft"]
        short = shortage(weeks)
        if_late, if_draft = shortage(weeks, late), shortage(weeks, drafts)
        problem = {"item": p["item"], "backlog": max(0, -p["starting"]), "short": short,
                   "late": late, "if_late": if_late if if_late != short else None,
                   "drafts": drafts, "if_draft": if_draft if if_draft != short else None,
                   "backup": backup_order(p, offers.get(i, [])) if short else None,
                   "sooner": [s for s in p["supply"] if short and s["kind"] == "PO" and s["status"] != "draft" and week_of(s["due"]) > short["week"]]}
        if problem["backlog"] or short or problem["if_late"] or problem["if_draft"]:
            problems.append(problem)
    first = lambda p: min((p[k]["week"] for k in ("short", "if_late", "if_draft") if p[k]), default=0)
    return sorted(problems, key=lambda p: (not p["short"], first(p)))


def backup_order(p, offers):
    """How much to buy from a faster supplier. Only weeks after its delivery could arrive are counted."""
    for o in offers[1:]:
        arrives = TODAY + timedelta(days=o["lead_time_days"])
        if arrives >= p["earliest"]:
            continue
        units = max((-w["ending"] for n, w in enumerate(p["weeks"]) if n >= week_of(arrives)), default=0)
        if units > 0:
            return {"offer": o, "arrives": arrives, "qty": max(int(o["min_order_qty"]), math.ceil(units / 100) * 100)}
    return None


def workload(con, orders):
    """Hours of work per week at each work center, compared with the hours available.

    Work already on the floor is kept separate, because the data does not record how far along it is.
    """
    steps, centers = {}, {}
    for r in con.execute("SELECT * FROM routing_steps"):
        steps.setdefault(r["item_id"], []).append(r)
    for r in con.execute("SELECT * FROM work_centers"):
        centers[r["work_center_id"]] = {"name": r["name"], "capacity": r["stations"] * r["hours_per_day"] * r["efficiency"] * 5, "hours": [0.0] * WEEKS, "on_floor": 0.0}
    jobs = [(o["item_id"], o["qty"], o["start"]) for o in orders if o["type"] == "make"]
    for r in con.execute("SELECT * FROM work_orders WHERE status IN ('planned', 'released', 'in_progress')"):
        if r["status"] == "planned":
            jobs.append((r["item_id"], r["qty_planned"], max(TODAY, date.fromisoformat(r["start_date"] or TODAY.isoformat()))))
        else:
            for s in steps.get(r["item_id"], []):
                centers[s["work_center_id"]]["on_floor"] += r["qty_planned"] * s["hours_per_unit"]
    for item_id, qty, start in jobs:
        if week_of(start) < WEEKS:
            for s in steps.get(item_id, []):
                centers[s["work_center_id"]]["hours"][week_of(start)] += qty * s["hours_per_unit"]
    return centers
