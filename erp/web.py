"""A small web server using only Python's standard library."""
import errno
import mimetypes
import re
import sqlite3
import sys
import threading
import traceback
from collections import OrderedDict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, quote, unquote, urlsplit

from . import db, pages, reports, service, twin
from .service import RuleError
from .ui import e, link

MAX_BODY = 100_000
NAV = [("/", "Dashboard"), ("/planning", "Planning"), ("/twin", "Digital twin"), ("/inventory", "Inventory"), ("/production", "Work orders"), ("/purchasing", "Purchase orders"), ("/invoices", "Supplier invoices"), ("/suppliers", "Suppliers"), ("/sales", "Sales orders")]
used_tokens, token_lock = OrderedDict(), threading.Lock()
write_lock = threading.Lock()        # one change at a time, so a reset can never overlap a save


def claim(token):
    """True the first time a form is sent, False if the same form is sent again."""
    if not re.fullmatch(r"[0-9a-f]{32}", token or ""):
        raise RuleError("This form has expired. Reload the page and try again.")
    with token_lock:
        if token in used_tokens:
            return False
        used_tokens[token] = True
        while len(used_tokens) > 5000:
            used_tokens.popitem(last=False)
        return True


def release(token):
    with token_lock:
        used_tokens.pop(token, None)


def match(pattern, path):
    """The parts of a web address that fit a route, with record numbers turned into numbers."""
    m = re.fullmatch(pattern, path, re.ASCII)
    return m and [int(g) if g.isdecimal() else g for g in m.groups()]


def parent(path):
    """The screen a form was on: /purchasing/1575/receive -> /purchasing/1575"""
    return path if path.endswith("/new") else path.rsplit("/", 1)[0] or "/"


def message(text, tone):
    return f'<p class="banner {tone}" role="{"alert" if tone == "bad" else "status"}">{e(text)}</p>' if text else ""


def layout(title, body, path, flash=""):
    def current(url):
        return path == url if url == "/" else path == url or path.startswith(url + "/")
    nav = "".join(f'<a href="{u}"{" aria-current=page" if current(u) else ""}>{e(t)}</a>' for u, t in NAV)
    restart = pages.button("/reset", "Reset demo data", "quiet", "Reset the demo? Every change made in the app will be erased.")
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)} | Breakwater ERP</title><link rel="stylesheet" href="/static/style.css"><link rel="icon" href="/static/icon.svg"><script src="/static/app.js" defer></script></head>
<body><a class="skip" href="#main">Skip to content</a><aside><a class="brand" href="/">Breakwater<small>Boxing Co. ERP</small></a><nav aria-label="Main">{nav}</nav>
<div class="demo"><p>Fictional demo company.<br>Today is {pages.day(db.today())}.</p>{restart}</div></aside><main id="main">{flash}{body}</main></body></html>"""


GET = [
    (r"/", pages.dashboard), (r"/inventory", pages.inventory), (r"/inventory/([\w-]+)", pages.item),
    (r"/twin", pages.twin_page), (r"/twin/accuracy", pages.twin_accuracy),
    (r"/planning", pages.planning), (r"/planning/([\w-]+)", pages.planning_item), (r"/production", pages.production), (r"/production/(\d{1,9})", pages.work_order),
    (r"/purchasing", pages.purchasing), (r"/purchasing/new", pages.purchase_new), (r"/purchasing/(\d{1,9})", pages.purchase),
    (r"/invoices", pages.invoices), (r"/suppliers", pages.suppliers),
    (r"/sales", pages.sales), (r"/sales/new", pages.sales_new), (r"/sales/(\d{1,9})", pages.sale),
]


def quantities(f):
    return [(k[4:], v) for k, v in f.items() if k.startswith("qty_") and v.strip() not in ("", "0")]


def numbered(f, prefix):
    return [(int(k[len(prefix):]), v) for k, v in f.items() if re.fullmatch(prefix + r"\d{1,4}", k, re.ASCII)]


# Each action returns (page to show next, confirmation message) and optionally the message's tone
def do_count(con, f, item_id):
    change = service.count_stock(con, item_id, f.get("warehouse"), f.get("counted", ""), f.get("reason"))
    return f"/inventory/{item_id}", f"Count saved. Stock changed by {change:+,g}." if change else "Count saved. It matched, so nothing changed."


def do_move(con, f, item_id):
    target = service.move_stock(con, item_id, f.get("origin"), f.get("qty", ""))
    return f"/inventory/{item_id}", f"Moved {f['qty'].strip()} to {'the distribution center' if target == 'DC' else 'the plant'}."


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def do_accept_plan(con, f):
    picks = set()
    for name in f:
        m = re.fullmatch(r"pick_([\w-]+)_(\d{4}-\d\d-\d\d)_(\d{1,9})", name, re.ASCII)
        if m:
            picks.add((m[1], m[2], int(m[3])))
    works, buys = service.accept_plan(con, picks)
    if buys:
        return f"/purchasing/{buys[0]}" if len(buys) == 1 else "/purchasing?status=draft", f"{plural(len(buys), 'draft purchase order')} created. Approve to place the order."
    return "/production?status=planned", f"{plural(len(works), 'work order')} planned. Open one to check its materials and start it."


def do_make(con, f, item_id):
    wo = service.create_work_order(con, item_id, f.get("make_qty", ""))
    return f"/production/{wo}", f"WO-{wo} planned."


def do_start_wo(con, f, wo):
    service.start_work_order(con, wo)
    return f"/production/{wo}", f"WO-{wo} started. Its materials were taken out of stock."


def do_finish_wo(con, f, wo):
    good = service.finish_work_order(con, wo, f.get("scrapped"))
    return f"/production/{wo}", f"WO-{wo} finished. {good:,g} good units added to stock at the plant."


def do_cancel_wo(con, f, wo):
    service.cancel_work_order(con, wo)
    return f"/production/{wo}", f"WO-{wo} cancelled."


def do_new_po(con, f):
    po = service.create_po(con, f.get("supplier"), quantities(f))
    return f"/purchasing/{po}", f"Draft PO-{po} created. Approve it to place the order."


def do_approve(con, f, po):
    service.approve_po(con, po)
    return f"/purchasing/{po}", f"PO-{po} approved."


def do_cancel_po(con, f, po):
    service.cancel_po(con, po)
    return f"/purchasing/{po}", f"PO-{po} cancelled."


def do_close_po(con, f, po):
    service.close_po(con, po)
    return f"/purchasing/{po}", f"PO-{po} closed. The rest is no longer expected."


def do_receive(con, f, po):
    got, bad = dict(numbered(f, "got_")), dict(numbered(f, "bad_"))
    added, rejected = service.receive(con, po, [(n, got.get(n), bad.get(n)) for n in sorted({*got, *bad})])
    return f"/purchasing/{po}", f"{added:,.10g} added to stock" + (f", {rejected:,.10g} rejected." if rejected else ".")


def do_record_invoice(con, f, po):
    v = service.record_invoice(con, po, service.number(f.get("line"), "Order line", whole=True), f.get("qty"), f.get("cost"))
    bill = reports.invoices(con, invoice_id=v)[0]
    problems = bill["problems"]
    if bill["waiting"]:
        return f"/purchasing/{po}", f"INV-{v} saved. It can be approved when the goods arrive."
    if problems:
        return f"/purchasing/{po}", f"INV-{v} saved, but it does not match: {'; '.join(problems)}. Dispute it before paying.", "warn"
    return f"/purchasing/{po}", f"INV-{v} saved. It matches the order and delivery."


def do_invoice(con, f, invoice_id):
    action, back = f.get("do", ""), invoice_screen(f)
    if action == "replace":
        new = service.replace_invoice(con, invoice_id)
        if back.startswith("/invoices"):
            back = "/invoices?status=todo"        # the corrected invoice is waiting to be paid there
        return back, f"INV-{invoice_id} is void. INV-{new} replaces it with the corrected amount and is approved to pay."
    service.set_invoice(con, invoice_id, action)
    done = {"approve": "approved to pay", "dispute": "marked as disputed", "pay": "paid", "void": "voided"}[action]
    return back, f"INV-{invoice_id} {done}."


def invoice_screen(f):
    """Invoice buttons appear on two screens. Go back to the one that was used."""
    back = f.get("back", "")
    return back if re.fullmatch(r"/purchasing/\d{1,9}|/invoices\?status=[a-z]+", back) else "/invoices"


def do_new_so(con, f):
    so = service.create_so(con, f.get("customer"), quantities(f))
    return f"/sales/{so}", f"SO-{so} created."


def do_ship(con, f, so):
    service.ship(con, so, numbered(f, "qty_"), f.get("carrier"), f.get("freight"))
    return f"/sales/{so}", "Shipment recorded and stock updated."


def do_close_so(con, f, so):
    service.close_so(con, so)
    return f"/sales/{so}", f"SO-{so} closed. The rest will not ship."


def do_cancel_so(con, f, so):
    service.cancel_so(con, so)
    return f"/sales/{so}", f"SO-{so} cancelled."


POST = [
    (r"/inventory/([\w-]+)/count", do_count), (r"/inventory/([\w-]+)/move", do_move), (r"/inventory/([\w-]+)/make", do_make), (r"/planning/accept", do_accept_plan),
    (r"/production/(\d{1,9})/start", do_start_wo), (r"/production/(\d{1,9})/finish", do_finish_wo), (r"/production/(\d{1,9})/cancel", do_cancel_wo), (r"/purchasing/new", do_new_po), (r"/purchasing/(\d{1,9})/approve", do_approve),
    (r"/purchasing/(\d{1,9})/cancel", do_cancel_po), (r"/purchasing/(\d{1,9})/close", do_close_po), (r"/purchasing/(\d{1,9})/receive", do_receive), (r"/purchasing/(\d{1,9})/invoice", do_record_invoice),
    (r"/invoices/(\d{1,9})", do_invoice), (r"/sales/new", do_new_so), (r"/sales/(\d{1,9})/ship", do_ship), (r"/sales/(\d{1,9})/close", do_close_so), (r"/sales/(\d{1,9})/cancel", do_cancel_so),
]


def raise_page(handler):
    traceback.print_exc()
    handler.page("Something went wrong", "<h1>Something went wrong</h1><p>The error was printed in the terminal. Nothing was saved.</p>", 500)


class Handler(BaseHTTPRequestHandler):
    server_version = "BreakwaterERP"
    sys_version = ""
    timeout = 30

    def do_GET(self):
        self.guard(self.show)

    do_HEAD = do_GET

    def do_POST(self):
        self.guard(self.act)

    def guard(self, fn):
        try:
            host = self.headers.get("Host", "").rsplit(":", 1)[0]
            if host not in ("localhost", "127.0.0.1"):
                return self.send("Unknown host", 403)
            try:
                urlsplit(self.path), urlsplit(self.headers.get("Origin", ""))
            except ValueError:
                return self.send("That address is not valid.", 400)
            fn()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except twin.Busy as x:
            self.page("Busy", f"<h1>The twin is busy</h1><p>{e(x)}</p>", 503)
        except sqlite3.OperationalError as x:
            if "locked" not in str(x) and "busy" not in str(x):
                raise_page(self)
            else:
                self.page("Busy", "<h1>The database is busy</h1><p>Another program is using it. Nothing was saved. Wait a few seconds and try again.</p>", 503)
        except Exception:
            raise_page(self)

    def show(self):
        url = urlsplit(self.path); path = unquote(url.path)
        if path.startswith("/static/"):
            return self.static(path[8:])
        if path != "/": path = path.rstrip("/")
        q = dict(parse_qsl(url.query))
        con = db.connect()
        try:
            if path == "/inventory.csv":
                return self.send(pages.inventory_csv(con, q), 200, "text/csv; charset=utf-8", {"Content-Disposition": "attachment; filename=inventory.csv"})
            result = self.screen(con, path, q)
            if result:
                tone, _, text = self.flash().partition("|")
                return self.page(*result, path=path, flash=message(text, tone if tone in ("good", "warn") else "good"))
            if path == "/reset" or any(match(pattern, path) is not None for pattern, _ in POST):
                return self.redirect("/invoices" if path.startswith("/invoices/") else parent(path), "")   # reloaded after a form error
        finally:
            con.close()
        self.page("Not found", '<h1>Page not found</h1><p>Check the address, or go back to the <a href="/">dashboard</a>.</p>', 404)

    def act(self):
        path = urlsplit(self.path).path
        origin = self.headers.get("Origin")
        if origin is not None and urlsplit(origin).netloc != self.headers.get("Host"):
            return self.send("This form came from another site.", 403)
        try: size = int(self.headers.get("Content-Length", "0"))
        except ValueError: size = -1
        if not 0 <= size <= MAX_BODY:
            self.close_connection = True
            return self.send("That form is too large.", 413)
        f = dict(parse_qsl(self.rfile.read(size).decode("utf-8", "replace"), keep_blank_values=True))
        action = db.reset if path == "/reset" else None
        for pattern, fn in POST:
            parts = match(pattern, path)
            if parts is not None:
                action = lambda: fn(con, f, *parts)
                break
        if action is None:
            return self.page("Not found", "<h1>Page not found</h1>", 404)
        token = f.get("token")
        try:
            if not claim(token):
                return self.redirect(invoice_screen(f) if path.startswith("/invoices/") else parent(path), "That form was already sent, so it was not repeated.")
        except RuleError as x:
            return self.page("Form expired", f"<h1>This form has expired</h1><p>Nothing was saved. {link(parent(path), 'Open the page again')} and enter it once more.</p>", 400)
        con = db.connect()
        try:
            with write_lock:
                done = action()
        except (RuleError, db.MissingData) as x:
            release(token)
            return self.refused(con, path, f, message(str(x), "bad"))
        except Exception:
            release(token)          # nothing was saved, so the same form may be sent again
            raise
        finally:
            con.close()
        self.redirect(*(done or ("/", "Demo data reset.")))

    def screen(self, con, path, q):
        for pattern, fn in GET:
            parts = match(pattern, path)
            if parts is not None:
                return fn(con, *parts, q)
        return None

    def refused(self, con, path, f, error):
        """Show the same screen again with the reason, keeping what was typed."""
        if path.startswith("/invoices/"):
            back, _, status = invoice_screen(f).partition("?status=")
            f = {"status": status} if status else {}
        else:
            back = parent(path)
        result = self.screen(con, back, f)
        if result:
            return self.page(*result, status=422, path=back, flash=error)
        self.page("Not found", error, 404)

    # ---- sending responses ----
    def flash(self):
        m = re.search(r"(?:^|;\s*)flash=([^;]*)", self.headers.get("Cookie", ""))
        return unquote(m[1]) if m else ""

    def page(self, title, body, status=200, path="", flash=""):
        self.send(layout(title, body, path, flash), status, "text/html; charset=utf-8", {"Set-Cookie": "flash=; Max-Age=0; Path=/"} if flash else {})

    def redirect(self, url, text, tone="good"):
        self.send("", 303, extra={"Location": url, "Set-Cookie": f"flash={quote(tone + "|" + text)}; Path=/; Max-Age=30; HttpOnly; SameSite=Strict"})

    def static(self, name):
        if "\0" in name:
            return self.send("Not found", 404)
        file = (db.ROOT / "static" / name).resolve()
        if file.parent != db.ROOT / "static" or not file.is_file():
            return self.send("Not found", 404)
        self.send(file.read_bytes(), 200, mimetypes.guess_type(file.name)[0] or "application/octet-stream")

    def send(self, body, status=200, kind="text/plain; charset=utf-8", extra=None):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(HTTPStatus(status))
        for k, v in {"Content-Type": kind, "Content-Length": str(len(data)), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                     "Content-Security-Policy": "default-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'", **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def log_message(self, fmt, *args):
        if args and str(args[1] if len(args) > 1 else "").startswith("5"):
            sys.stderr.write(fmt % args + "\n")


def serve(port):
    try:
        db.build_history()
        if not db.ready():
            db.reset()
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except db.MissingData as x:
        raise SystemExit(str(x))
    except sqlite3.Error as x:
        damaged = isinstance(x, sqlite3.DatabaseError) and not isinstance(x, sqlite3.OperationalError)
        raise SystemExit("working.db is damaged. Move it somewhere else and start again to get a fresh copy of the demo." if damaged else
                         f"Could not open working.db ({x}). Check that no other program is using it and that this folder can be written to.")
    except OSError as x:
        if x.errno == errno.EADDRINUSE:
            raise SystemExit(f"Port {port} is already in use. The app may already be running, or try another: python3 app.py {port + 1 if port < 65535 else 8765}")
        raise SystemExit(f"Could not start: {x.strerror or x}")
    port = server.server_port
    print(f"Breakwater ERP is running at http://localhost:{port}  (press Control-C to stop)", flush=True)
    threading.Thread(target=warm_up, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


def warm_up():
    """Run the twin's first scenario in the background, so its page opens quickly."""
    try:
        con = db.connect()
        pages.twin_page(con, {})
        con.close()
    except Exception:
        pass                    # the page will show any problem when someone opens it
