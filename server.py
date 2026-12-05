"""HTTP interface for the Satoshi Observatory dashboard and public API."""
import json
import logging
import mimetypes
import os
import threading
import time
from collections import OrderedDict
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from monitor import Store

ROOT = Path(__file__).resolve().parent
PUBLIC = ROOT / "public"
REGISTRY = ROOT / "data" / "registry.json.gz"


def outputs(db, params):
    def param(name, default):
        return params.get(name, [default])[0]

    page, limit = int(param("page", 1)), int(param("limit", 15))
    if not 1 <= page <= 100000 or not 1 <= limit <= 100:
        raise ValueError("Page must be positive and limit must be between 1 and 100")
    filters, args = [], []
    for field, allowed in (("attribution", ("genesis", "historical", "pattern")),
                           ("status", ("spent", "unknown", "unspent", "unspendable"))):
        term = param(field, "all")
        if term != "all":
            if term not in allowed:
                raise ValueError("Unknown " + field)
            filters.append(field + "=?")
            args.append(term)
    query = param("q", "").strip()
    if query:
        if len(query) > 200:
            raise ValueError("Search text is too long")
        term = query.removeprefix("#")
        if term.isascii() and term.isdigit() and len(term) <= 10:
            filters.append("height=?")
            args.append(int(term))
        else:
            # instr gives literal substring search (including % and _) and respects Base58 case.
            filters.append("(instr(address,?)>0 OR instr(txid,?)>0 OR instr(pubkey,?)>0 OR instr(blockHash,?)>0 OR instr(spendTxid,?)>0)")
            args.extend((query, query.lower(), query.lower(), query.lower(), query.lower()))
    where = (" WHERE " + " AND ".join(filters)) if filters else ""
    total = db.execute("SELECT count(*) FROM outputs" + where, args).fetchone()[0]
    rows = db.execute("SELECT * FROM outputs" + where + " ORDER BY height LIMIT ? OFFSET ?",
                      [*args, limit, (page - 1) * limit])
    return {"records": [dict(r, patoshi=bool(r["patoshi"])) for r in rows],
            "page": page, "limit": limit, "total": total}


class BalanceCache:
    def __init__(self):
        self.entries = OrderedDict()
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(4)

    def get(self, row):
        from keys import lookup_key
        with self.lock:
            cached = self.entries.get(row["height"])
            if cached and time.time() - cached["checkedAt"] < 60:
                self.entries.move_to_end(row["height"])
                return cached
        if not self.slots.acquire(blocking=False):
            raise RuntimeError("Key balance lookups are busy. Please try again shortly.")
        try:
            try:
                result = lookup_key(row)
            except Exception as error:
                logging.warning("Key balance lookup failed: %s", error)
                raise RuntimeError("Balance provider unavailable. Please retry shortly.") from error
            with self.lock:
                self.entries[row["height"]] = result
                self.entries.move_to_end(row["height"])
                if len(self.entries) > 1024:
                    self.entries.popitem(last=False)
            return result
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "SatoshiObservatory"

    def reply(self, status, content, mime, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("X-Frame-Options", "DENY")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def json(self, status, obj):
        self.reply(status, json.dumps(obj, separators=(",", ":")).encode(), "application/json; charset=utf-8")

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        try:
            request = urlsplit(self.path)
            route = unquote(request.path)
            if route in ("/api/overview", "/api/outputs", "/healthz"):
                with closing(self.server.store.connect()) as db:
                    db.execute("BEGIN")
                    if route == "/api/overview":
                        result = self.server.store.overview(db)
                    elif route == "/api/outputs":
                        result = outputs(db, parse_qs(request.query, max_num_fields=12))
                    else:
                        result = {"status": "ok"} if db.execute("SELECT 1").fetchone() else {}
                self.json(200, result)
            elif route == "/api/key":
                params = parse_qs(request.query, max_num_fields=3)
                height = int(params.get("height", ["-1"])[0])
                if not 0 <= height <= 50_000:
                    raise ValueError("Expected a tracked block height")
                with closing(self.server.store.connect()) as db:
                    row = db.execute("SELECT * FROM outputs WHERE height=?", (height,)).fetchone()
                if row is None:
                    self.json(404, {"error": "Unknown reward key"})
                else:
                    self.json(200, self.server.balances.get(row))
            elif route == "/registry.json.gz":
                self.reply(200, REGISTRY.read_bytes(), "application/gzip", "satoshi-observatory-registry.json.gz")
            else:
                file = (PUBLIC / (route.lstrip("/") or "index.html")).resolve()
                if not file.is_relative_to(PUBLIC) or not file.is_file():
                    self.json(404, {"error": "Page not found"})
                    return
                self.reply(200, file.read_bytes(), mimetypes.guess_type(file)[0] or "application/octet-stream")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except RuntimeError as error:
            self.json(503, {"error": str(error)})
        except ValueError as error:
            self.json(400, {"error": str(error)})
        except Exception:
            logging.exception("Request failed")
            self.json(500, {"error": "Request failed"})


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    directory = Path(os.getenv("DATA_DIR", ROOT / ".runtime"))
    directory.mkdir(parents=True, exist_ok=True)
    store = Store(REGISTRY, directory / "observatory.sqlite3")
    server = ThreadingHTTPServer((os.getenv("BIND", "0.0.0.0"), int(os.getenv("PORT", "8080"))), Handler)
    server.store = store
    server.balances = BalanceCache()
    for worker in (store.follow, store.bootstrap):
        threading.Thread(target=worker, name=worker.__name__, daemon=True).start()
    logging.info("Listening on %s:%s", *server.server_address)
    server.serve_forever()
