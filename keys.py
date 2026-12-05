"""Confirmed balances for the two script types associated with a registry key."""
import hashlib
import json
import time
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from chain import EXPLORERS


def lookup_key(row):
    """Look up one trusted registry row. Both balances come from the same Esplora server."""
    pubkey = bytes.fromhex(row["pubkey"])
    if len(pubkey) != 65 or pubkey[0] != 4:
        raise ValueError("Expected an uncompressed registry public key")
    pubkey_hash = hashlib.new("ripemd160", hashlib.sha256(pubkey).digest()).digest()
    scripts = (b"\x41" + pubkey + b"\xac", b"\x76\xa9\x14" + pubkey_hash + b"\x88\xac")
    # Esplora displays SHA-256 in digest order. Electrum RPC reverses the same digest.
    hashes = [hashlib.sha256(script).hexdigest() for script in scripts]
    deadline = time.monotonic() + 12
    last_error = None
    for base in EXPLORERS[:2]:
        if time.monotonic() >= deadline:
            break
        try:
            balances = []
            for index, script_hash in enumerate(hashes):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Key lookup deadline exceeded")
                req = Request(f"{base.rstrip('/')}/scripthash/{script_hash}",
                              headers={"User-Agent": "SatoshiObservatory/1.0"})
                with urlopen(req, timeout=min(4, remaining)) as response:
                    body = response.read(8193)
                if len(body) > 8192:
                    raise ValueError("Oversized script statistics response")
                result = json.loads(body)
                if result["scripthash"] != script_hash:
                    raise ValueError("Unexpected script hash")
                stats = result["chain_stats"]
                funded, spent = stats["funded_txo_sum"], stats["spent_txo_sum"]
                if type(funded) is not int or type(spent) is not int or not 0 <= spent <= funded:
                    raise ValueError("Invalid confirmed script totals")
                if index == 0 and funded < row["valueSats"]:
                    raise ValueError("Script index is missing the original coinbase")
                balance = funded - spent
                if index == 0 and row["height"] == 0:
                    # Esplora indexes the genesis tx. Bitcoin Core skips its coinbase
                    # when building the UTXO set. Later outputs to this key still count.
                    balance -= row["valueSats"]
                if balance < 0:
                    raise ValueError("Invalid confirmed balance")
                balances.append(balance)
            return {"checkedAt": int(time.time()), "p2pkSats": balances[0],
                    "p2pkhSats": balances[1], "source": urlsplit(base).hostname}
        except (URLError, OSError, ValueError, KeyError, TypeError) as error:
            last_error = error
    raise RuntimeError("Confirmed key balances are temporarily unavailable") from last_error
