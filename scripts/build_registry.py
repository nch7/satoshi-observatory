#!/usr/bin/env python3
"""Rebuild the public registry from a fixed miner classification and raw Bitcoin blocks."""

import argparse
import gzip
import hashlib
import json
import re
import struct
import tempfile
from io import BytesIO
from pathlib import Path
from urllib.request import Request, urlopen


LIST_COMMIT = "eb5b7cfe98ea846a30ffd87b04e9a4137cf3bde7"
LIST_FILE = "findPatoshiMiningStreaks.php"
LIST_URL = f"https://raw.githubusercontent.com/jlopp/bitcoin-utils/{LIST_COMMIT}/{LIST_FILE}"
LIST_SHA256 = "0063a387a4e9b29769d56bf20b5990e3a0e02f6dc37aad15a997dd4bd556ec84"
ARCHIVE_URL = "https://archive.org/download/bitcoin_bootstrap.dat/bootstrap.dat"
PREFIX_BYTES = 12_338_290
PREFIX_SHA256 = "4842437d3f9df751e5918ca9b5754d49ba25fe091b15adc2724ca91d477dada3"
CHECKPOINT_HEIGHT = 50_000
CHECKPOINT_HASH = "000000001aeae195809d120b5d66a39c83eb48792e068f8ea1fea19d84a4278a"
FINNEY_SPEND = "f4184fc596403b9d638783cf57adfe4c75c605f6356fbc91338530e9831e9e16"


def fetch_checked(path, url, checksum, limit=None):
    if path:
        with path.open("rb") as source:
            data = source.read(limit or -1)
    else:
        headers = {"Range": f"bytes=0-{limit - 1}"} if limit else {}
        with urlopen(Request(url, headers=headers), timeout=90) as response:
            data = response.read(limit or -1)
    if hashlib.sha256(data).hexdigest() != checksum:
        raise ValueError(f"Input SHA-256 mismatch for {path or url}")
    return data


def hash256(raw):
    return hashlib.sha256(hashlib.sha256(raw).digest()).digest()


def compact_size(stream):
    first = stream.read(1)[0]
    if first < 253:
        return first
    return int.from_bytes(stream.read({253: 2, 254: 4, 255: 8}[first]), "little")


def parse_legacy_tx(stream, block):
    start = stream.tell()
    stream.read(4)  # Version. All transactions in this prefix predate SegWit.
    inputs = []
    for _ in range(compact_size(stream)):
        prev_hash = stream.read(32)
        index = struct.unpack("<I", stream.read(4))[0]
        script = stream.read(compact_size(stream))
        stream.read(4)  # Sequence
        inputs.append((prev_hash, index, script))
    outputs = []
    for _ in range(compact_size(stream)):
        value = struct.unpack("<Q", stream.read(8))[0]
        script = stream.read(compact_size(stream))
        outputs.append((value, script))
    stream.read(4)  # Lock time
    return hash256(block[start:stream.tell()]), inputs, outputs


def merkle_root(tx_hashes):
    level = tx_hashes
    while len(level) > 1:
        if len(level) % 2:
            level = level + [level[-1]]
        level = [hash256(level[i] + level[i + 1]) for i in range(0, len(level), 2)]
    return level[0]


def display_address(pubkey):
    key_hash = hashlib.new("ripemd160", hashlib.sha256(pubkey).digest()).digest()
    payload = b"\x00" + key_hash
    checked = payload + hash256(payload)[:4]
    leading_zeros = len(checked) - len(checked.lstrip(b"\x00"))
    number = int.from_bytes(checked, "big")
    encoded = ""
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    while number:
        number, remainder = divmod(number, 58)
        encoded = alphabet[remainder] + encoded
    return "1" * leading_zeros + encoded


def parse_chain(data, candidates):
    archive = BytesIO(data)
    previous = bytes(32)
    watched = {}
    records = []
    for height in range(CHECKPOINT_HEIGHT + 1):
        if archive.read(4) != bytes.fromhex("f9beb4d9"):
            raise ValueError(f"Invalid Bitcoin mainnet prefix at {height}")
        length = struct.unpack("<I", archive.read(4))[0]
        block = archive.read(length)
        stream = BytesIO(block)
        header = stream.read(80)
        if header[4:36] != previous:
            raise ValueError(f"Broken header chain at {height}")
        previous = hash256(header)
        block_hash = previous[::-1].hex()
        block_time = struct.unpack_from("<I", header, 68)[0]
        tx_hashes = []
        for index in range(compact_size(stream)):
            tx_hash, inputs, outputs = parse_legacy_tx(stream, block)
            tx_hashes.append(tx_hash)
            if index == 0 and (height == 0 or height in candidates):
                if (len(inputs) != 1 or inputs[0][:2] != (bytes(32), 0xffffffff)
                        or len(outputs) != 1):
                    raise ValueError(f"Unexpected coinbase format at {height}")
                value, locking_script = outputs[0]
                if len(locking_script) != 67 or locking_script[:2] != b"\x41\x04" or locking_script[-1] != 0xac:
                    raise ValueError(f"Expected uncompressed pay-to-public-key output at {height}")
                pubkey = locking_script[1:-1]
                # These miners pushed difficulty bits then ExtraNonce in the generation input.
                coinbase_script = inputs[0][2]
                pos = 1 + coinbase_script[0]
                size = coinbase_script[pos]
                if height and (size not in (1, 2) or pos + size + 1 != len(coinbase_script)):
                    raise ValueError(f"Unrecognized ExtraNonce encoding at {height}")
                record = {
                    "height": height, "blockHash": block_hash, "time": block_time,
                    "txid": tx_hash[::-1].hex(), "vout": 0, "valueSats": value,
                    "pubkey": pubkey.hex(), "address": display_address(pubkey),
                    "extraNonce": int.from_bytes(coinbase_script[pos + 1:], "little") if height else None,
                    "attribution": {0: "genesis", 9: "historical"}.get(height, "pattern"),
                    "patoshi": height in candidates,
                }
                watched[(tx_hash, 0)] = record
                records.append(record)
            elif index:
                for prev_hash, vout, _ in inputs:
                    spent = watched.get((prev_hash, vout))
                    if spent is not None:
                        if "spendTxid" in spent or spent["height"] == 0:
                            raise ValueError(f"Invalid historical spend at {height}")
                        spent.update(spendTxid=tx_hash[::-1].hex(), spendHeight=height, spendTime=block_time)
        if len(block) != length or stream.tell() != length or merkle_root(tx_hashes) != header[36:68]:
            raise ValueError(f"Block length or transaction Merkle root mismatch at {height}")
    if archive.tell() != PREFIX_BYTES or previous[::-1].hex() != CHECKPOINT_HASH:
        raise ValueError("Mainnet checkpoint mismatch")
    if len(watched) != len(records) or len(records) != len(candidates) + 1:
        raise ValueError("Incomplete registry or duplicate outpoint")
    finney_source = next(row for row in records if row["height"] == 9)
    if finney_source.get("spendTxid") != FINNEY_SPEND or finney_source["spendHeight"] != 170:
        raise ValueError("Block 9 historical spend mismatch")
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list-file", type=Path, help="Local copy of the pinned Lopp PHP file")
    parser.add_argument("--archive", type=Path, help="Local raw bootstrap.dat or its first 12,338,290 bytes")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "data/registry.json.gz")
    args = parser.parse_args()
    listing = fetch_checked(args.list_file, LIST_URL, LIST_SHA256)
    match = re.search(rb"\$patoshiBlocks\s*=\s*array\(([\d,\s]+)\)", listing)
    if not match:
        raise ValueError("Pinned height list missing")
    heights = [int(h) for h in match[1].split(b",")]
    candidates = set(heights)
    if sorted(candidates) != heights or len(heights) != 21_953 or heights[0] != 3 or heights[-1] != 49_973:
        raise ValueError("Unexpected candidate list")
    raw = fetch_checked(args.archive, ARCHIVE_URL, PREFIX_SHA256, PREFIX_BYTES)
    records = parse_chain(raw, candidates)
    payload = {
        "schemaVersion": 1,
        "source": {
            "name": "Jameson Lopp’s published Patoshi block list",
            "url": f"https://github.com/jlopp/bitcoin-utils/blob/{LIST_COMMIT}/{LIST_FILE}",
            "commit": LIST_COMMIT, "sha256": LIST_SHA256, "candidateCount": len(heights),
            "research": "https://bitslog.com/2013/04/17/the-well-deserved-fortune-of-satoshi-nakamoto/",
            "testimony": "https://bitcointalk.org/index.php?topic=155054.0",
            "archive": ARCHIVE_URL, "archivePrefixBytes": PREFIX_BYTES, "archivePrefixSha256": PREFIX_SHA256,
            "checkpointHeight": CHECKPOINT_HEIGHT, "checkpointHash": CHECKPOINT_HASH,
        },
        "records": records,
    }
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf8")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=args.output.parent, delete=False) as tmp:
        temp_path = Path(tmp.name)
    try:
        with temp_path.open("wb") as out, gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0) as gz:
            gz.write(encoded)
        temp_path.chmod(0o644)
        temp_path.replace(args.output)
    finally:
        temp_path.unlink(missing_ok=True)
    print(f"{len(records):,} outputs written. SHA-256 of uncompressed JSON: {hashlib.sha256(encoded).hexdigest()}")


if __name__ == "__main__":
    main()
