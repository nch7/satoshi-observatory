"""Read confirmed Bitcoin blocks and obtain exact P2PK coinbase UTXO statuses."""
import hashlib
import json
import os
import socket
import ssl
import struct
import time
import urllib.request
from decimal import Decimal

EXPLORERS = os.getenv("ESPLORA_URLS", "https://blockstream.info/api,https://mempool.space/api").split(",")
ELECTRUM_HOSTS = os.getenv("ELECTRUM_HOSTS", "electrum.acinq.co:50002,electrum.blockstream.info:50002").split(",")
CORE_URL = os.getenv("BITCOIN_RPC_URL", "https://bitcoin-rpc.publicnode.com")
BATCH_EXPLORER = os.getenv("BATCH_ESPLORA_URL", "" if "BITCOIN_RPC_URL" in os.environ or "ESPLORA_URLS" in os.environ else "https://mempool.space/api")
GENESIS_HASH = "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f"


def double_sha(data):
    return hashlib.sha256(hashlib.sha256(data).digest()).digest()


def fetch(base, path, kind="json"):
    request = urllib.request.Request(base.rstrip("/") + path, headers={"User-Agent": "SatoshiObservatory/1.0"})
    with urllib.request.urlopen(request, timeout=25) as response:
        body = response.read(5_000_001)
    if len(body) > 5_000_000:
        raise ValueError("Oversized explorer response")
    if kind == "raw":
        return body
    if kind == "text":
        return body.decode().strip()
    return json.loads(body)


class BlockReader:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def read(self, n):
        start = self.pos
        self.pos += n
        if self.pos > len(self.data):
            raise ValueError("Truncated Bitcoin block")
        return self.data[start:self.pos]

    def size(self):
        prefix = self.read(1)[0]
        if prefix < 253:
            return prefix
        return int.from_bytes(self.read({253: 2, 254: 4, 255: 8}[prefix]), "little")


def scan_block(raw, block_hash, parent_hash, watched):
    """Match inputs by raw outpoint, checking the header hash and transaction Merkle root."""
    reader = BlockReader(raw)
    header = reader.read(80)
    if double_sha(header)[::-1].hex() != block_hash or header[4:36][::-1].hex() != parent_hash:
        raise ValueError("Block header does not match the requested chain")
    block_time = struct.unpack_from("<I", header, 68)[0]
    txids, spends = [], []
    for _ in range(reader.size()):
        start = reader.pos
        version = reader.read(4)
        witness = raw[reader.pos:reader.pos + 2] == b"\x00\x01"
        if witness:
            reader.read(2)
        inputs_start = reader.pos
        inputs = reader.size()
        matches = []
        for _ in range(inputs):
            outpoint = reader.read(36)
            if outpoint in watched:
                matches.append(watched[outpoint])
            reader.read(reader.size())
            reader.read(4)
        for _ in range(reader.size()):
            reader.read(8)
            reader.read(reader.size())
        outputs_end = reader.pos
        if witness:
            for _ in range(inputs):
                for _ in range(reader.size()):
                    reader.read(reader.size())
        locktime = reader.read(4)
        tx = version + raw[inputs_start:outputs_end] + locktime if witness else raw[start:reader.pos]
        txid = double_sha(tx)
        txids.append(txid)
        spends.extend((txid[::-1].hex(), height) for height in matches)
    if reader.pos != len(raw) or not txids:
        raise ValueError("Invalid Bitcoin block length or transaction count")
    while len(txids) > 1:
        if len(txids) % 2:
            txids.append(txids[-1])
        txids = [double_sha(a + b) for a, b in zip(txids[::2], txids[1::2])]
    if txids[0] != header[36:68]:
        raise ValueError("Transaction tree does not match the block header")
    return block_time, spends


class BatchOutspends:
    """mempool's indexed outspend endpoint accepts up to 50 transaction IDs per read."""
    def __init__(self, url, anchor):
        self.url = url
        if fetch(url, f"/block-height/{anchor['height']}", "text") != anchor["hash"]:
            raise ValueError("Batch explorer and indexed checkpoints differ")

    def unspent_heights(self, rows):
        txids = ",".join(row["txid"] for row in rows)
        result = fetch(self.url, "/txs/outspends?txids=" + txids)
        if not isinstance(result, list) or len(rows) != len(result):
            raise ValueError("Incomplete batch of transaction outputs")
        unspent = set()
        for row, outputs in zip(rows, result):
            # All registry transactions have one output, verified by the archive builder.
            if not isinstance(outputs, list) or len(outputs) != 1:
                raise ValueError("Unrecognized transaction output count")
            state = outputs[row["vout"]]["spent"]
            if state is False:
                unspent.add(row["height"])
            elif state is not True:
                raise ValueError("Invalid outspend flag")
        return unspent


class CoreUTXO:
    """Direct confirmed UTXO reads from Bitcoin Core, matched to the indexed chain."""
    def __init__(self, url, anchor):
        self.url = url
        self.anchor = anchor

    def unspent_heights(self, rows):
        calls = [{"jsonrpc": "2.0", "id": -1, "method": "getblockhash", "params": [self.anchor["height"]]}]
        calls.extend({"jsonrpc": "2.0", "id": r["height"], "method": "gettxout",
                      "params": [r["txid"], r["vout"], False]} for r in rows)
        req = urllib.request.Request(self.url, data=json.dumps(calls).encode(),
                                    headers={"Content-Type": "application/json", "User-Agent": "SatoshiObservatory/1.0"})
        with urllib.request.urlopen(req, timeout=15) as response:
            body = response.read(512_001)
        if len(body) > 512_000:
            raise ValueError("Oversized Bitcoin Core response")
        results = json.loads(body, parse_float=Decimal)
        if not isinstance(results, list) or any(item.get("error") for item in results):
            raise ValueError("Bitcoin Core declined the UTXO batch")
        by_id = {item["id"]: item["result"] for item in results}
        if by_id.get(-1) != self.anchor["hash"] or len(by_id) != len(calls):
            raise ValueError("Bitcoin Core checkpoint or response count mismatch")
        unspent = set()
        for row in rows:
            coin = by_id[row["height"]]
            if coin is None:
                continue
            tip = row["height"] + coin["confirmations"] - 1
            if (coin["coinbase"] is not True or coin["value"] * 100_000_000 != row["valueSats"]
                    or coin["scriptPubKey"]["hex"] != "41" + row["pubkey"] + "ac"
                    or tip < self.anchor["height"]
                    or tip == self.anchor["height"] and coin["bestblock"] != self.anchor["hash"]):
                raise ValueError("Bitcoin Core UTXO does not match the indexed reward")
            unspent.add(row["height"])
        return unspent


class Electrum:
    """A batch client restricted to the watched scripts and public read methods."""
    def __init__(self, endpoint):
        self.host, port = endpoint.rsplit(":", 1)
        self.port = int(port)

    def __enter__(self):
        tcp = socket.create_connection((self.host, self.port), timeout=15)
        try:
            self.sock = ssl.create_default_context().wrap_socket(tcp, server_hostname=self.host)
        except BaseException:
            tcp.close()
            raise
        self.stream = self.sock.makefile("rwb")
        try:
            self.batch([("server.version", ["SatoshiObservatory", "1.4"])])
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *args):
        self.stream.close()
        self.sock.close()

    def batch(self, calls):
        requests = [{"jsonrpc": "2.0", "id": i, "method": name, "params": params}
                    for i, (name, params) in enumerate(calls)]
        self.stream.write(json.dumps(requests).encode() + b"\n")
        self.stream.flush()
        results = {}
        deadline = time.monotonic() + 30
        while len(results) < len(calls):
            if time.monotonic() > deadline:
                raise TimeoutError("Electrum batch timed out")
            line = self.stream.readline(4_000_000)
            if not line:
                raise ConnectionError("Electrum peer closed the batch connection")
            payload = json.loads(line)
            for item in payload if isinstance(payload, list) else [payload]:
                if item.get("id") is None:
                    continue
                if item.get("error"):
                    raise ValueError("Electrum rejected a read request: " + str(item["error"])[:200])
                results[item["id"]] = item["result"]
        return [results[i] for i in range(len(calls))]

    def check_chain(self, height, checkpoint):
        genesis, header = self.batch([("blockchain.block.header", [0]), ("blockchain.block.header", [height])])
        if double_sha(bytes.fromhex(genesis))[::-1].hex() != GENESIS_HASH:
            raise ValueError("Electrum peer is not serving Bitcoin mainnet")
        if double_sha(bytes.fromhex(header))[::-1].hex() != checkpoint:
            raise ValueError("Electrum and confirmed-block checkpoints differ")

    def unspent_heights(self, rows):
        calls = []
        for row in rows:
            pubkey = bytes.fromhex(row["pubkey"])
            script = bytes([len(pubkey)]) + pubkey + b"\xac"
            scripthash = hashlib.sha256(script).digest()[::-1].hex()
            calls.append(("blockchain.scripthash.listunspent", [scripthash]))
        results = self.batch(calls)
        return {r["height"] for r, utxos in zip(rows, results)
                if any(u["tx_hash"] == r["txid"] and u["tx_pos"] == r["vout"]
                       and u["value"] == r["valueSats"] and u["height"] == r["height"] for u in utxos)}
