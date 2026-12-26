# Breakwater Boxing Co. ERP: design

Breakwater Boxing Co. is a **fictional** company. Every supplier, price, volume and rate here is an invented assumption, not industry data.

## The company
Breakwater makes boxing gear in Santa Ana, CA and ships from a distribution center in Fontana, CA. Sales grew from $4.1M in 2022 to $5.1M in 2026, through three channels:

| Channel | Share of units | Price vs. list | Promised delivery |
|---|---|---|---|
| Wholesale | 45% | 55% | 10 days |
| Gyms | 25% | 75% | 5 days |
| Online | 30% | 100% | 2 days |

Demand peaks in January at 145% of an average month.

## Products
Cost is materials plus direct labor. It leaves out overhead and inbound freight, so margins look better than a real company's would. It uses the 2025 leather price of $2.90 per sq ft. Units/year is the base plan: the simulation runs at 83% of it in 2022 and 106% in 2026.

| Item | Product | Source | Cost | List price | Units/year |
|---|---|---|---|---|---|
| GLV-TR-12 | Leather training gloves 12 oz | Make | $35.21 | $89 | 9,000 |
| GLV-TR-14 | Leather training gloves 14 oz | Make | $37.35 | $94 | 11,000 |
| GLV-TR-16 | Leather training gloves 16 oz | Make | $39.74 | $99 | 12,000 |
| GLV-PRO-10 | Pro lace-up fight gloves 10 oz | Make | $46.99 | $159 | 2,500 |
| GLV-BAG | Synthetic bag gloves | Make | $23.31 | $54 | 10,000 |
| MIT-FOC | Leather focus mitts | Make | $29.11 | $79 | 5,000 |
| PAD-THAI | Thai pads | Make | $42.47 | $129 | 2,000 |
| BAG-HVY-100 | Heavy bag 100 lb | Make | $79.13 | $189 | 3,000 |
| HDG-TR | Training headgear | Make | $29.62 | $84 | 4,000 |
| WRP-180 | Hand wraps 180 in | Buy | $2.60 | $14 | 40,000 |
| MTH-GRD | Mouthguard with case | Buy | $2.90 | $19 | 15,000 |
| ROP-SPD | Speed jump rope | Buy | $4.10 | $22 | 12,000 |

There are also 4 foam core subassemblies and 12 purchased components in `data/items.csv`.

## Suppliers

The on-time column is the assumption fed into the simulation. The app's supplier scorecard shows the actual results. They are lower for every supplier except the backup, which has made only one delivery. The main causes are the ocean delays in 2022 and 2025, the 2023 foam outage and split deliveries.

| Supplier | Location | Supplies | Lead time | On time (assumed) |
|---|---|---|---|---|
| Chenab Leather Works | Sialkot, Pakistan | Leather, $2.90/sq ft in 2025, $3.074 in 2026 | 70 days | 82% |
| Curtiduria Tres Robles | Leon, Mexico | Backup leather, $3.75/sq ft | 21 days | 94% |
| Jade Harbor Synthetics | Taichung, Taiwan | Synthetic leather | 45 days | 92% |
| Ningbo Brightlink Hardware | Ningbo, China | Straps, laces, labels, chains | 50 days | 88% |
| SoCal Foam & Fabrication | Vernon, CA | Foam | 10 days | 96% |
| Piedmont Textile Supply | Gastonia, NC | Lining, thread | 14 days | 95% |
| Inland Box & Carton | Ontario, CA | Packaging | 7 days | 98% |
| ReThread Fill Co. | Los Angeles, CA | Heavy bag fill | 7 days | 93% |
| Ravi Sports Textiles | Lahore, Pakistan | Hand wraps | 60 days | 85% |
| Xiamen Active Goods | Xiamen, China | Mouthguards, jump ropes | 50 days | 90% |

Leather is 45% of purchased spend, and 73% of spend arrives through the Port of Long Beach. That concentration is the main weakness the digital twin tests.

## How the ERP fits together
The database has 23 tables covering three business processes and one shared inventory ledger.

```mermaid
flowchart LR
  SO[Sales orders] --> MRP[MRP run]
  FC[Forecasts] --> MRP
  BOM[Bills of materials] --> MRP
  STK[(Inventory ledger)] --> MRP
  MRP --> PO[Purchase orders]
  MRP --> WO[Work orders]
  PO -->|receipts| STK
  WO -->|parts out, goods in| STK
  STK -->|shipments| SO
```

| Area | Tables |
|---|---|
| Master data | warehouses, items, suppliers, supplier_items, bom_lines, work_centers, routing_steps, channels, seasonality, customers |
| Order to cash | sales_orders, sales_order_lines, shipments, shipment_lines |
| Procure to pay | purchase_orders, purchase_order_lines, receipts, supplier_invoices |
| Plan to produce | forecasts, mrp_runs, planned_orders, work_orders |
| Inventory | inventory_transactions |

### Four design choices to be able to explain
1. **Stock is never typed in.** Each receipt, issue and shipment is a row, and stock is the sum of those rows. Every stock number can be traced.
2. **Bills of materials have two levels.** Gloves need foam cores, and foam cores need foam. MRP has to work through both.
3. **MRP suggests and people approve.** The plan is recalculated from live data each time it opens. When someone accepts suggestions, the plan is saved in `planned_orders` with the order each one became.
4. **Invoices use a three-way match.** Pay only when the purchase order, receipt and invoice agree. A wrong invoice is voided and replaced, never edited, so the original amount stays on file.

## MRP by hand: 1,000 pairs of 14 oz gloves due December 29
This is the logic behind the Planning screen.

1. **What do we need?** 5.5 sq ft of leather per pair, plus 8% scrap: 1,000 x 5.5 x 1.08 = **5,940 sq ft**.
2. **What do we have?** Suppose 2,000 sq ft is available after safety stock. We are short **3,940**.
3. **What can we order?** The supplier's minimum is 5,000, so we order **5,000**.
4. **When?** Gloves take 7 days, so production starts December 22. Leather takes 70 days, so we order by **October 13**.

A December order depends on a decision made in early October. That is why planners exist.

## Does the company make sense?
`check_design.py` tests the base plan, before any history is simulated. Findings:

- **Capacity:** Stitching runs at 78% on average, but January demand would need 114%. The plant must build stock ahead of the peak.
- **Port closure:** At peak build rate, leather safety stock lasts about 10 days of a 21-day closure. The gap means roughly 1,960 leather products not built and $66,000 of gross margin at risk.
- **The trade-off:** Covering that gap with Mexican leather costs about $9,400 extra at 2025 prices. It takes 21 days to arrive and safety stock lasts about 10, so it must be ordered before the port closes.

The closure figures are a rough estimate made before the twin existed. They look only at leather, and assume none is in transit and no finished stock.

**The digital twin showed that this first estimate looked at too little.** Straps, synthetic leather, hand wraps and jump ropes use the same port. Take a closure that starts in two weeks and lasts four. The twin expects 74% of units on time, against 84% with no closure. Backup leather wins back about 60% of the extra late units, for $15,500. Sending ships to another port wins back about 92%, for $15,000, and leaves profit about $25,000 higher than doing nothing. Other dates and lengths give other answers.

## How the digital twin works
It tests five disruptions: the port closes, ocean shipping slows down, the main leather supplier stops, stitching machines break down, or demand jumps.

1. **Copy the company.** Read today's stock, open orders and work in progress from the ERP.
2. **Learn from its history.** Measure how late each supplier runs, how many units are rejected and how wrong the forecast tends to be.
3. **Play the days forward.** Each day: receive, produce, take orders, ship. Each Monday: plan with a simplified version of the Planning screen's approach.
4. **Repeat with different luck.** 100 futures for each plan, and the same 100 for every plan, so the comparison is fair.
5. **Check it against the simulated history.** `check_twin.py` starts the twin on past dates and compares its answers with what happened next. The results, including the misses, are on the accuracy page.

## Left out of version 1
General ledger accounting, payroll, sales tax, customer invoicing, returns, lot tracking and user logins.

## Build order
1. Done: generate five years of orders, receipts and production, with realistic problems included
2. Done: inventory, purchasing and sales screens
3. Done: MRP and work orders
4. Done: dashboard
5. Done: digital twin
6. Next: publish to GitHub

SQLite is the starting database because it needs no setup. PostgreSQL is a possible later upgrade.
