-- Breakwater Boxing Co. ERP: database design (fictional company)
-- Written for SQLite; dates are ISO text (YYYY-MM-DD).
PRAGMA foreign_keys = ON;
PRAGMA user_version = 4;   -- raise this when the tables change, so the app rebuilds its working copy

-- ========== 1. MASTER DATA: things that rarely change ==========
CREATE TABLE warehouses (
  warehouse_id TEXT PRIMARY KEY, name TEXT NOT NULL, city TEXT, purpose TEXT);

CREATE TABLE items (               -- everything we buy, make or sell
  item_id TEXT PRIMARY KEY, name TEXT NOT NULL,
  item_type TEXT NOT NULL CHECK (item_type IN ('finished','subassembly','component')),
  source TEXT NOT NULL CHECK (source IN ('make','buy')),
  uom TEXT NOT NULL, list_price REAL, buy_cost REAL,
  lead_time_days INTEGER NOT NULL, safety_stock_days INTEGER NOT NULL,
  annual_units INTEGER);           -- demo demand assumption, finished goods only

CREATE TABLE suppliers (
  supplier_id TEXT PRIMARY KEY, name TEXT NOT NULL, city TEXT, country TEXT,
  transport_mode TEXT CHECK (transport_mode IN ('ocean','truck','air')),
  port_of_entry TEXT, on_time_rate REAL, defect_rate REAL, role_in_story TEXT);

CREATE TABLE supplier_items (      -- who sells what, at what price and lead time
  supplier_id TEXT REFERENCES suppliers, item_id TEXT REFERENCES items,
  unit_cost REAL NOT NULL, lead_time_days INTEGER NOT NULL,
  min_order_qty REAL NOT NULL, is_primary INTEGER NOT NULL,
  PRIMARY KEY (supplier_id, item_id));

CREATE TABLE bom_lines (           -- the recipe for each item we make
  parent_item_id TEXT REFERENCES items, component_item_id TEXT REFERENCES items,
  qty_per REAL NOT NULL CHECK (qty_per > 0), scrap_rate REAL NOT NULL DEFAULT 0,
  PRIMARY KEY (parent_item_id, component_item_id),
  CHECK (parent_item_id <> component_item_id));

CREATE TABLE work_centers (
  work_center_id TEXT PRIMARY KEY, name TEXT NOT NULL, stations INTEGER,
  hours_per_day REAL, efficiency REAL, labor_rate REAL);

CREATE TABLE routing_steps (       -- the labor steps for each item we make
  item_id TEXT REFERENCES items, step_no INTEGER,
  work_center_id TEXT REFERENCES work_centers, hours_per_unit REAL NOT NULL,
  PRIMARY KEY (item_id, step_no));

CREATE TABLE channels (
  channel TEXT PRIMARY KEY, share_of_units REAL, price_vs_list REAL,
  promised_days INTEGER, example_customer TEXT);

CREATE TABLE seasonality (month INTEGER PRIMARY KEY, demand_index REAL NOT NULL);

CREATE TABLE customers (
  customer_id INTEGER PRIMARY KEY, name TEXT NOT NULL,
  channel TEXT REFERENCES channels, city TEXT, state TEXT);

-- ========== 2. ORDER TO CASH: selling ==========
CREATE TABLE sales_orders (
  so_id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers,
  order_date TEXT NOT NULL, promised_date TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('open','partial','shipped','closed','cancelled')));

CREATE TABLE sales_order_lines (
  so_id INTEGER REFERENCES sales_orders, line_no INTEGER,
  item_id TEXT NOT NULL REFERENCES items, qty REAL NOT NULL CHECK (qty > 0),
  unit_price REAL NOT NULL, PRIMARY KEY (so_id, line_no));

CREATE TABLE shipments (
  shipment_id INTEGER PRIMARY KEY, so_id INTEGER NOT NULL REFERENCES sales_orders,
  warehouse_id TEXT NOT NULL REFERENCES warehouses, ship_date TEXT NOT NULL,
  carrier TEXT, freight_cost REAL);

CREATE TABLE shipment_lines (
  shipment_id INTEGER REFERENCES shipments, so_id INTEGER, line_no INTEGER,
  qty REAL NOT NULL CHECK (qty > 0), PRIMARY KEY (shipment_id, line_no),
  FOREIGN KEY (so_id, line_no) REFERENCES sales_order_lines (so_id, line_no));

-- ========== 3. PROCURE TO PAY: buying ==========
CREATE TABLE purchase_orders (
  po_id INTEGER PRIMARY KEY, supplier_id TEXT NOT NULL REFERENCES suppliers,
  order_date TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('draft','approved','partial','received','closed','cancelled')));

CREATE TABLE purchase_order_lines (
  po_id INTEGER REFERENCES purchase_orders, line_no INTEGER,
  item_id TEXT NOT NULL REFERENCES items, qty REAL NOT NULL CHECK (qty > 0),
  unit_cost REAL NOT NULL, due_date TEXT NOT NULL, PRIMARY KEY (po_id, line_no));

CREATE TABLE receipts (            -- comparing this with due_date gives on-time rate
  receipt_id INTEGER PRIMARY KEY, po_id INTEGER, line_no INTEGER,
  warehouse_id TEXT NOT NULL REFERENCES warehouses, receipt_date TEXT NOT NULL,
  qty_received REAL NOT NULL, qty_rejected REAL NOT NULL DEFAULT 0,
  FOREIGN KEY (po_id, line_no) REFERENCES purchase_order_lines (po_id, line_no));

CREATE TABLE supplier_invoices (   -- three-way match: PO vs receipt vs invoice
  invoice_id INTEGER PRIMARY KEY, po_id INTEGER NOT NULL, line_no INTEGER NOT NULL,
  invoice_date TEXT NOT NULL, qty_billed REAL NOT NULL, unit_cost_billed REAL NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending','matched','disputed','paid','void')),
  replaces_id INTEGER REFERENCES supplier_invoices,  -- a corrected invoice points to the one it replaced
  FOREIGN KEY (po_id, line_no) REFERENCES purchase_order_lines (po_id, line_no));

-- ========== 4. PLAN TO PRODUCE: planning and making ==========
CREATE TABLE forecasts (
  item_id TEXT REFERENCES items, week_start TEXT, qty REAL NOT NULL,
  PRIMARY KEY (item_id, week_start));

CREATE TABLE mrp_runs (mrp_run_id INTEGER PRIMARY KEY, run_date TEXT NOT NULL, horizon_weeks INTEGER);

CREATE TABLE planned_orders (      -- what MRP suggested each time a person turned suggestions into orders
  planned_order_id INTEGER PRIMARY KEY, mrp_run_id INTEGER NOT NULL REFERENCES mrp_runs,
  item_id TEXT NOT NULL REFERENCES items, order_type TEXT CHECK (order_type IN ('make','buy')),
  qty REAL NOT NULL, release_date TEXT NOT NULL, due_date TEXT NOT NULL,
  converted_to TEXT);              -- the order it became, for example WO-1113; empty if not acted on

CREATE TABLE work_orders (
  wo_id INTEGER PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items,
  qty_planned REAL NOT NULL, qty_completed REAL NOT NULL DEFAULT 0,
  qty_scrapped REAL NOT NULL DEFAULT 0, start_date TEXT, due_date TEXT, completed_date TEXT,
  status TEXT NOT NULL CHECK (status IN ('planned','released','in_progress','completed','cancelled')));

-- ========== 5. INVENTORY LEDGER: the heart of the system ==========
-- Never edit a stock number. Every movement is a row; stock is the sum of the rows.
CREATE TABLE inventory_transactions (
  txn_id INTEGER PRIMARY KEY, txn_date TEXT NOT NULL,
  item_id TEXT NOT NULL REFERENCES items, warehouse_id TEXT NOT NULL REFERENCES warehouses,
  txn_type TEXT NOT NULL CHECK (txn_type IN
    ('opening','po_receipt','wo_issue','wo_completion','transfer','so_shipment','adjustment')),
  qty REAL NOT NULL CHECK (qty <> 0),      -- positive = in, negative = out
  reference TEXT);                         -- for example PO-1042 or WO-311

CREATE INDEX ix_txn_item ON inventory_transactions (item_id, warehouse_id, txn_date);

CREATE INDEX ix_so_status ON sales_orders (status);
CREATE INDEX ix_so_date ON sales_orders (order_date);
CREATE INDEX ix_so_customer ON sales_orders (customer_id);
CREATE INDEX ix_sol_item ON sales_order_lines (item_id);
CREATE INDEX ix_shipments_so ON shipments (so_id);
CREATE INDEX ix_shipment_lines_so ON shipment_lines (so_id, line_no);
CREATE INDEX ix_pol_item ON purchase_order_lines (item_id);
CREATE INDEX ix_receipts_po ON receipts (po_id, line_no);
CREATE INDEX ix_invoices_po ON supplier_invoices (po_id, line_no);

CREATE VIEW stock_on_hand AS
  SELECT item_id, warehouse_id, ROUND(SUM(qty), 2) + 0.0 AS on_hand
  FROM inventory_transactions GROUP BY item_id, warehouse_id;

CREATE VIEW supplier_on_time AS
  SELECT p.supplier_id, COUNT(*) AS receipts,
         AVG(r.receipt_date <= l.due_date) AS on_time_rate,
         SUM(r.qty_rejected) / SUM(r.qty_received) AS reject_rate
  FROM receipts r JOIN purchase_order_lines l USING (po_id, line_no)
  JOIN purchase_orders p USING (po_id) GROUP BY p.supplier_id;
