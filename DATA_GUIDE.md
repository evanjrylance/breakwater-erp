# Breakwater Boxing Co. data guide

Five years of **simulated** operations, January 1, 2022 to December 25, 2026. A few purchase orders are dated late 2021, because goods were already on the way when the history starts. No real company, customer or supplier is represented.

`generate_data.py` runs the company day by day: receive goods, run the plant, take orders, ship. Planning and buying happen on Mondays. Problems spread the way they would in a real business, so a late boat can delay production and then customers.

## What's in it

| Record | Rows |
|---|---|
| Customers | 18,115 |
| Sales orders / lines | 126,402 / 194,620 |
| Shipments | 126,504 |
| Purchase orders / lines | 1,387 / 1,734 |
| Receipts / supplier invoices | 1,836 / 1,828 |
| Work orders | 2,778 |
| Weekly forecasts | 3,444 |
| Inventory movements | 214,402 |

| Year | Orders | Booked revenue | Shipped on time |
|---|---|---|---|
| 2022 | 22,421 | $4.11M | 91.5% |
| 2023 | 23,649 | $4.24M | 95.7% |
| 2024 | 23,369 | $4.34M | 93.5% |
| 2025 | 26,214 | $4.62M | 92.7% |
| 2026, to December 25 | 29,051 | $5.10M | 94.2% |

The yearly figures leave out cancelled orders. On time counts orders whose promised date has passed. Of these, 95% are small online orders. By customer type, 94% of online orders shipped complete and on time, 83% of gym orders and 71% of wholesale orders. Counted in units, 94% shipped on time.

The `mrp_runs` and `planned_orders` tables start empty. The app fills them in its working copy each time you accept MRP suggestions.

## Try these first
Try answering each one before reading the next section. Open the database with a free tool such as DB Browser for SQLite.

**1. Which months had the worst on-time shipping?**
```sql
SELECT substr(order_date, 1, 7) AS month,
       ROUND(100.0 * AVG(status = 'shipped' AND last_ship <= promised_date), 1) AS on_time_pct
FROM (SELECT o.*, MAX(s.ship_date) AS last_ship
      FROM sales_orders o LEFT JOIN shipments s USING (so_id)
      WHERE o.status <> 'cancelled' AND o.promised_date <= '2026-12-25'
      GROUP BY o.so_id)
GROUP BY month ORDER BY on_time_pct LIMIT 6;
```

**2. Which suppliers deliver late or send bad material?**
```sql
SELECT name, receipts, ROUND(100 * v.on_time_rate) AS on_time_pct,
       ROUND(100 * reject_rate, 1) AS reject_pct
FROM supplier_on_time v JOIN suppliers USING (supplier_id)
ORDER BY v.on_time_rate;
```

**3. When did the main leather supplier's quality slip?**
```sql
SELECT substr(receipt_date, 1, 7) AS month,
       ROUND(100.0 * SUM(qty_rejected) / SUM(qty_received), 1) AS reject_pct
FROM receipts JOIN purchase_orders USING (po_id)
WHERE supplier_id = 'S01' GROUP BY month ORDER BY reject_pct DESC LIMIT 5;
```

**4. How long do gloves take to make each month?**
```sql
SELECT substr(start_date, 1, 7) AS month,
       ROUND(AVG(julianday(completed_date) - julianday(start_date)), 1) AS days_to_make
FROM work_orders
WHERE completed_date IS NOT NULL AND item_id LIKE 'GLV%'
GROUP BY month ORDER BY days_to_make DESC LIMIT 5;
```

**5. Which invoices charge more than the agreed price?**
```sql
SELECT invoice_id, po_id, unit_cost AS agreed, unit_cost_billed AS billed, status
FROM supplier_invoices JOIN purchase_order_lines USING (po_id, line_no)
WHERE unit_cost_billed > unit_cost ORDER BY invoice_date;
```

## Answer key: problems built into the data

"On time" is the share of a month's orders that shipped by the promised date. Outside the months named in this table it averaged about 96%.

| When | What happened | What you can see |
|---|---|---|
| May-Aug 2022 | Ocean freight backlog | Ocean deliveries due in these months averaged 14 days late. On time fell to 77% in June, 67% in July and 61% in August |
| Apr-May 2023 | Fire at the only foam supplier | No foam arrived from April 6 to May 14. No foam cores were started from April 18 to May 14. On time fell to 89% in May, and to 82% for orders that included a product with foam |
| Apr-Jun 2024 | Customers bought about 30% less than forecast | Revenue for the quarter was $0.66M, against $0.84M a year before and $1.02M a year after. On time stayed above 99% |
| Sep-Oct 2024 | A gym chain, Granite Fist Gyms, opened many locations | 20 orders in four weeks for 3,800 units, worth $255,900. Only 1 of the 20 was on time. Other customers waited too: on time fell to 75% in October |
| Sep-Oct 2025 | Port congestion | Ocean deliveries due in September averaged 14 days late. On time fell to 77% in September |
| Each January from 2023 | Main leather price rises | $2.62 per sq ft in 2022, then $2.74, $2.82, $2.90 and $3.074. The last rise, in January 2026, is 6% |
| Mar 2026 | Bad leather from the main supplier | 24% of the leather received in March was rejected. The next worst month was 8%. The effect on customers was small: one work order for 80 focus mitts waited a week for leather |
| Jun-Jul 2026 | Viral demand spike nobody forecast | From June 8 to July 5, customers ordered 2.2 times the forecast for bag gloves, 2.0 for hand wraps and 1.8 for jump ropes. Hand wraps were out of stock, or nearly, from July 29 to August 12. On time fell to 91% in July and 83% in August |
| Oct 2026 | Half of stitching capacity lost from October 12 to 30 | Gloves started in October took 13 days to make, and 16 in November. The year before it was 9 to 10. On time fell to 87% in November |
| Throughout | Supplier billing errors | 51 invoices charge more than the agreed price, and 33 bill for units that were rejected. 77 of these were paid, overpaying $17,255. The other 7 are disputed and overbill $1,269 |

Some problems were **not** scripted. They came out of the simulation, so finding the cause is a real investigation.
- **Leather:** stock fell below 100 sq ft in nine different months. It reached zero on February 6, 2023 and November 30, 2026.
- **Slow gloves:** the slowest month was December 2024, at 18 days, when the gym chain's backlog met the usual build-up for January. On time was still only 88% in January 2025.
- **Other weak months:** on time was 91% in February 2023, 90% in December 2023, 91% in July 2025 and 88% in August 2025. In August 2025, mouthguards were out of stock from August 7 to 25 because one order came 21 days late.

## How realistic is it?
- **Seed selection:** This history, seed 5, was chosen from 96 random ones made with the same settings. The rule had two parts. First, all six problems that slow deliveries had to be visible, with on time below 92% in at least one month of each, and no unrelated month below 85%. Four histories passed. Second, December 25, 2026 had to be a useful starting point: a late supplier order that matters, a leather shortage the backup supplier can fix, a bought product running low, unpaid overbilled invoices, and between 1 and 50 late customer orders. Nine passed. Only seed 5 passed both.
- **So the problems are easier to see here than in most histories.** Describe it as a demonstration dataset, not as evidence about real supply chains.
- **The problems are not luck.** Averaged over all 96 histories, on time was 95% in quiet months. In the worst month of each problem it fell to 87% in the freight backlog, 74% in the foam outage, 69% after the gym chain's orders, 86% in the port congestion, 84% in the demand spike and 85% in the stitching breakdown. The bad leather had only a small effect.
- **The 2022 freight backlog hit harder here than usual.** On time in August 2022 was 61% here, against 90% on average over the 96.
- **Capacity:** the number of machines never changes. Stitching was about 62% busy in 2022 and 79% in 2026, and reached about 100% in its busiest months.
- **Simplified:** customer prices and most supplier prices never change. Only main leather has a price history. The customer list is the same size all five years. Old billing errors are always paid after a year.
- Demand, prices and supplier performance are invented. There are no customer returns, no overhead costs and no air freight.

## Files
- `breakwater.db`: the original database, which the ERP copies. It is created the first time you run the app
- `csv_export/`: the 12 tables of simulated records as spreadsheets. Items, suppliers and other fixed lists are in `data/`
- `generate_data.py`: creates the database and spreadsheets, with the same records each time
- `check_data.py`: 12 audit checks plus a business summary

The app never changes `breakwater.db`. It works on a copy called `working.db`.
