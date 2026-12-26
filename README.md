# Breakwater ERP

A working ERP for a fictional boxing gear manufacturer. It covers planning (MRP), production, inventory, purchasing, supplier invoices and sales. A **digital twin** of the company tests how to respond to disruptions such as a port closure. Everything runs on five years of simulated history: 126,000 customer orders and 214,000 inventory movements.

![The dashboard: items to act on, late orders, invoices to question, and five-year trends](docs/dashboard.png)

**The business problem:** Breakwater makes gloves in California from leather with a 70-day lead time. Buyers need to know what will run out, which suppliers are late, and which invoices are wrong before they are paid.

## Run it
You need Python 3.12 or newer. There is nothing else to install.

```bash
python3 app.py
```

Then open http://localhost:8765. The first run takes a few extra seconds, because it simulates the five years of history (about 150 MB on disk).

Start with **Try it in five minutes** on the dashboard. "Reset demo data" in the menu restores the original history.

## An example: what if the port closes for a month?
The Port of Long Beach closes in two weeks, for four weeks. The twin plays out 100 possible futures for each response:

| Response | On time | Cost | Profit vs. doing nothing |
|---|---|---|---|
| Do nothing | 74% | | |
| Buy backup leather now | 80% | $15,519 | +$18,676 |
| **Send ships to another port** | 83% | $15,007 | **+$25,280** |
| Another port and overtime | **91%** | $36,771 | +$16,969 |

Sending ships to another port earns the most. Adding overtime gives the best service, but earned more than doing nothing in only 45 of the 100 futures.

![The digital twin comparing six responses to a port closure](docs/twin.png)

**How far to trust it:** in 56 tests against the simulated history, its 12-week on-time predictions missed by 4.2 points on average. Assuming the last 12 weeks would repeat missed by 6.1. It is too gloomy in winter and cannot see surprises coming, so it is better for comparing plans than for promising a number. This page in the app shows every test, good and bad:

![How accurate the twin was, for ten other histories and for this one](docs/accuracy.png)

## What it does

| Area | Features |
|---|---|
| Dashboard | Items to act on, late orders, overbilling, supplier concentration, on-time and sales trends |
| Planning (MRP) | A 16-week plan of what to make and buy, shortages it cannot fix, capacity by work center, one click to create orders |
| Digital twin | Plays out the next 26 weeks from today's records, in 100 possible futures for each plan. Compares responses to five disruptions: a port closure, slow ocean shipping, a leather supplier stop, a stitching breakdown or a demand jump |
| Production | Work orders that take materials from stock, record scrap and return finished goods |
| Inventory | Available stock, days left, reorder points, movement history, stock counts, moves between sites, Excel download |
| Purchasing | Draft, approve, receive with rejects, close early, supplier scorecard |
| Supplier invoices | Three-way match, disputes, corrected invoices, payment status |
| Sales | Orders priced by customer type, partial shipments, warnings when stock is promised to someone else |

![The planning screen: what will run short, when, and what to do about it](docs/planning.png)

## Three rules the code protects
1. Stock never goes negative.
2. Stock only changes by adding a row to the inventory ledger.
3. An action either finishes completely or changes nothing.

## How it is organized

| File | Job |
|---|---|
| `erp/service.py` | Business rules, the only code that changes data |
| `erp/mrp.py` | The planning calculation |
| `erp/twin.py` | The digital twin |
| `erp/reports.py` | Questions the screens ask the database |
| `erp/pages.py`, `erp/ui.py` | The screens |
| `erp/web.py` | The web server |
| `schema.sql` | The 23 tables |
| `generate_data.py` | The five-year simulation |
| `check_twin.py` | Tests the twin against the simulated history |

Run the 117 tests, and the 12 checks of the simulated records, with:

```bash
python3 -m unittest discover -s tests -t .
python3 check_data.py
```

GitHub runs both after every change.

See [DESIGN.md](DESIGN.md) for the company and database design, and [DATA_GUIDE.md](DATA_GUIDE.md) for SQL questions to try and the problems hidden in the data.

## Limits
- The company, customers, suppliers and results are fictional.
- This is a demonstration that runs on one computer. It has no logins, so do not put it on the public internet.
- The demo date never moves, so finishing a work order today does not advance the calendar.
- MRP assumes unlimited capacity. The app shows which weeks are overloaded but does not reschedule them.
- The twin's odds come from simulated records, and some of its costs are assumptions. They are listed on its page.
- Accounting, customer invoicing and returns are not built.

## How AI was used
Built with Claude Code, which wrote the code, tests and simulated data. Separate AI agents then tested and reviewed the work in several rounds.
