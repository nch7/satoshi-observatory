"""Persistent confirmed-chain cursor and historical UTXO bootstrap."""
import gzip
import hashlib
import json
import logging
import sqlite3
import struct
import threading
import time
from collections import Counter, defaultdict
from contextlib import closing, nullcontext
from datetime import datetime, timezone

from chain import BATCH_EXPLORER, CORE_URL, ELECTRUM_HOSTS, EXPLORERS, BatchOutspends, CoreUTXO, Electrum, fetch, scan_block

LOG = logging.getLogger("monitor")


class Store:
    def __init__(self, registry, database):
        self.database = database
        with gzip.open(registry, "rb") as file:
            dataset = json.load(file)
        if dataset["schemaVersion"] != 1:
            raise ValueError("Unsupported registry format")
        rows = dataset["records"]
        fingerprint = hashlib.sha256(registry.read_bytes()).hexdigest()
        self.watched = {}
        months = defaultdict(lambda: {"count": 0, "issuedSats": 0, "days": [0] * 31})
        for row in rows:
            outpoint = bytes.fromhex(row["txid"])[::-1] + struct.pack("<I", row["vout"])
            if outpoint in self.watched:
                raise ValueError("Duplicate registry outpoint")
            self.watched[outpoint] = row["height"]
            date = datetime.fromtimestamp(row["time"], tz=timezone.utc)
            month = months[date.strftime("%Y-%m")]
            month["count"] += 1
            month["issuedSats"] += row["valueSats"]
            month["days"][date.day - 1] += 1
        self.months = [dict(month=k, **v) for k, v in sorted(months.items())]
        self.sources = [
            {"name": "Patoshi mining research · Sergio Demián Lerner", "url": "https://bitslog.com/2013/04/17/the-well-deserved-fortune-of-satoshi-nakamoto/"},
            {"name": "Published candidate list · Jameson Lopp", "url": dataset["source"]["url"]},
            {"name": "Hal Finney’s first-person account", "url": "https://bitcointalk.org/index.php?topic=155054.0"},
            {"name": "Independent attribution analysis · BitMEX Research", "url": "https://www.bitmex.com/en/blog/satoshis-1-million-bitcoin"},
        ]
        self.tip = {}
        self.lock = threading.Lock()
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS outputs (
                    height INTEGER PRIMARY KEY, txid TEXT NOT NULL, vout INTEGER NOT NULL,
                    address TEXT NOT NULL, pubkey TEXT NOT NULL, valueSats INTEGER NOT NULL,
                    time INTEGER NOT NULL, attribution TEXT NOT NULL, patoshi INTEGER NOT NULL,
                    extraNonce INTEGER, blockHash TEXT, status TEXT NOT NULL, spendTxid TEXT,
                    spendHeight INTEGER, spendTime INTEGER);
                CREATE INDEX IF NOT EXISTS outputs_status_height ON outputs(status,height);
                CREATE TABLE IF NOT EXISTS blocks (height INTEGER PRIMARY KEY, hash TEXT NOT NULL, time INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)
            old = db.execute("SELECT value FROM meta WHERE key='registry'").fetchone()
            if old is None or old[0] != fingerprint:
                # Changing the watched set requires establishing a new baseline for all new outpoints.
                db.execute("DELETE FROM blocks")
                db.execute("DELETE FROM outputs")
                db.execute("DELETE FROM meta")
                db.executemany("INSERT INTO outputs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                    (r["height"], r["txid"], r["vout"], r["address"], r["pubkey"], r["valueSats"],
                     r["time"], r["attribution"], int(r["patoshi"]), r.get("extraNonce"), r.get("blockHash"),
                     "unspendable" if r["height"] == 0 else "spent" if r.get("spendTxid") else "unknown",
                     r.get("spendTxid"), r.get("spendHeight"), r.get("spendTime")) for r in rows
                ))
                db.execute("INSERT INTO meta VALUES ('registry',?)", (fingerprint,))
            previous = db.execute("SELECT value FROM meta WHERE key='tip'").fetchone()
            if previous:
                self.tip = json.loads(previous[0])

    def connect(self):
        db = sqlite3.connect(self.database, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    def overview(self, db):
        with self.lock:
            tip = dict(self.tip)
        cursor = db.execute("SELECT max(height) FROM blocks").fetchone()[0]
        checked = tip.get("checkedAt")
        if not checked:
            state = "starting"
        elif time.time() - checked > 120:
            state = "stale"
        elif cursor != tip["tipHeight"]:
            state = "syncing"
        else:
            state = "live"
        network = {"tipHeight": None, "tipHash": None, "tipTime": None, "checkedAt": None,
                   **tip, "indexedHeight": cursor, "state": state}
        totals = Counter()
        balances = Counter()
        for row in db.execute("SELECT status,attribution,count(*) AS n,sum(valueSats) AS value FROM outputs GROUP BY status,attribution"):
            totals[row["status"]] += row["n"]
            totals[row["attribution"]] += row["n"]
            totals["outputs"] += row["n"]
            totals["issuedSats"] += row["value"]
            balances[row["status"]] += row["value"]
        totals = {k: totals[k] for k in ("outputs","pattern","historical","genesis","issuedSats","spent","unspent","unknown","unspendable")}
        totals["unspentSats"] = balances["unspent"] if totals["unspent"] or not totals["unknown"] else None
        activity = db.execute("SELECT height,txid,address,attribution,valueSats,spendTxid,spendHeight,spendTime FROM outputs WHERE status='spent' ORDER BY spendHeight DESC,height DESC LIMIT 50")
        return {"network": network, "totals": totals, "activity": [dict(r) for r in activity],
                "months": self.months, "sources": self.sources}

    def sync(self, base):
        latest = fetch(base, "/blocks")
        tip = latest[0]
        meta = {"tipHeight": tip["height"], "tipHash": tip["id"], "tipTime": tip["timestamp"], "checkedAt": int(time.time())}
        recent = {b["height"]: b["id"] for b in latest}
        with closing(self.connect()) as db:
            last = db.execute("SELECT height,hash FROM blocks ORDER BY height DESC LIMIT 1").fetchone()
            if last and last["height"] > tip["height"]:
                # An upstream behind our cursor must catch up before it can supersede that cursor.
                raise ValueError("Explorer tip behind local cursor")
            with db:
                if last:
                    height = last["height"]
                    canonical = recent.get(height) or fetch(base, f"/block-height/{height}", "text")
                    if canonical != last["hash"]:
                        # Find a retained common ancestor before mutating any durable state.
                        ancestor = None
                        for checkpoint in db.execute("SELECT height,hash FROM blocks WHERE height<? ORDER BY height DESC", (height,)):
                            h = checkpoint["height"]
                            if (recent.get(h) or fetch(base, f"/block-height/{h}", "text")) == checkpoint["hash"]:
                                ancestor = h
                                break
                        if ancestor is None:
                            db.execute("DELETE FROM blocks")
                            db.execute("UPDATE outputs SET status='unknown',spendTxid=NULL,spendHeight=NULL,spendTime=NULL WHERE height>0")
                            last = None
                        else:
                            db.execute("DELETE FROM blocks WHERE height>?", (ancestor,))
                            db.execute("UPDATE outputs SET status='unknown',spendTxid=NULL,spendHeight=NULL,spendTime=NULL WHERE spendHeight>?", (ancestor,))
                            last = db.execute("SELECT height,hash FROM blocks WHERE height=?", (ancestor,)).fetchone()
                if not last:
                    # Starting at the current tip is safe because all historical outputs are bootstrapped separately.
                    db.execute("INSERT INTO blocks VALUES (?,?,?)", (tip["height"], tip["id"], tip["timestamp"]))
                db.execute("INSERT OR REPLACE INTO meta VALUES ('tip',?)", (json.dumps(meta),))
            with self.lock:
                self.tip = meta
            if not last:
                return False
            parent = last["hash"]
            for h in range(last["height"] + 1, min(tip["height"], last["height"] + 24) + 1):
                block_hash = recent.get(h) or fetch(base, f"/block-height/{h}", "text")
                raw = fetch(base, f"/block/{block_hash}/raw", "raw")
                timestamp, spends = scan_block(raw, block_hash, parent, self.watched)
                with db:
                    db.executemany("UPDATE outputs SET status='spent',spendTxid=?,spendHeight=?,spendTime=? WHERE height=?",
                                   ((spender, h, timestamp, reward) for spender, reward in spends))
                    db.execute("INSERT INTO blocks VALUES (?,?,?)", (h, block_hash, timestamp))
                    db.execute("DELETE FROM blocks WHERE height<?", (h - 288,))
                parent = block_hash
            return tip["height"] - last["height"] > 24

    def follow(self):
        current = 0
        while True:
            try:
                catching_up = self.sync(EXPLORERS[current])
                if not catching_up:
                    time.sleep(30)
            except Exception as error:
                LOG.warning("Chain poll failed (%s): %s", EXPLORERS[current], error)
                current = (current + 1) % len(EXPLORERS)
                time.sleep(5)

    def bootstrap_rows(self, db, rows, verifier, base, anchor):
        confirmed_unspent = verifier.unspent_heights(rows) if verifier else set()
        if len(confirmed_unspent) != len(rows):
            h = anchor["height"]
            if fetch(base, f"/block-height/{h}", "text") != anchor["hash"]:
                raise ValueError("Explorer is not on the indexed chain")
        updates = [(r["height"],) for r in rows if r["height"] in confirmed_unspent]
        spent = []
        for r in rows:
            if r["height"] in confirmed_unspent:
                continue
            result = fetch(base, f"/tx/{r['txid']}/outspend/{r['vout']}")
            if result["spent"] and result["status"]["confirmed"]:
                status = result["status"]
                if status["block_height"] > anchor["height"]:
                    # The forward scanner will reach this spend on the canonical chain.
                    continue
                spent.append((result["txid"], status["block_height"], status["block_time"], r["height"]))
            else:
                updates.append((r["height"],))
        with db:
            # Recheck inside the write transaction. A reorg or a concurrent forward scan wins.
            db.execute("BEGIN IMMEDIATE")
            checkpoint = db.execute("SELECT hash FROM blocks WHERE height=?", (anchor["height"],)).fetchone()
            if not checkpoint or checkpoint[0] != anchor["hash"]:
                return
            db.executemany("UPDATE outputs SET status='unspent' WHERE height=? AND status='unknown'", updates)
            db.executemany("UPDATE outputs SET status='spent',spendTxid=?,spendHeight=?,spendTime=? WHERE height=? AND status='unknown'", spent)

    def bootstrap(self):
        endpoints = []
        if BATCH_EXPLORER:
            endpoints.append(("batch", BATCH_EXPLORER, 50))
        if CORE_URL:
            endpoints.append(("core", CORE_URL, 64))
        for host in filter(None, ELECTRUM_HOSTS):
            endpoints.append(("electrum", host, 20 if host.startswith("electrum.blockstream.info:") else 64))
        if not endpoints:
            endpoints.append(("explorer", "", 3))
        index = failures = 0
        with closing(self.connect()) as db:
            while True:
                anchor = db.execute("SELECT height,hash FROM blocks ORDER BY height DESC LIMIT 1").fetchone()
                if not anchor or not db.execute("SELECT 1 FROM outputs WHERE status='unknown' LIMIT 1").fetchone():
                    time.sleep(5 if not anchor else 30)
                    continue
                kind, endpoint, batch_size = endpoints[index % len(endpoints)]
                try:
                    if kind == "batch":
                        provider = nullcontext(BatchOutspends(endpoint, anchor))
                    elif kind == "core":
                        provider = nullcontext(CoreUTXO(endpoint, anchor))
                    elif kind == "electrum":
                        provider = Electrum(endpoint)
                    else:
                        provider = nullcontext(None)
                    with provider as peer:
                        if kind == "electrum":
                            peer.check_chain(anchor["height"], anchor["hash"])
                        for _ in range(50):
                            rows = db.execute("SELECT * FROM outputs WHERE status='unknown' ORDER BY height LIMIT ?", (batch_size,)).fetchall()
                            if not rows:
                                break
                            self.bootstrap_rows(db, rows, peer, EXPLORERS[index % len(EXPLORERS)], anchor)
                            time.sleep(0.65)
                    failures = 0
                except Exception as error:
                    LOG.warning("Historical %s verification failed: %s", kind, error)
                    failures += 1
                    index += 1
                    if failures >= len(endpoints):
                        try:
                            # An HTTPS-only deployment can still establish a complete baseline.
                            rows = db.execute("SELECT * FROM outputs WHERE status='unknown' ORDER BY height LIMIT 3").fetchall()
                            self.bootstrap_rows(db, rows, None, EXPLORERS[index % len(EXPLORERS)], anchor)
                        except Exception as fallback:
                            LOG.warning("Explorer verification failed: %s", fallback)
                    time.sleep(3)
