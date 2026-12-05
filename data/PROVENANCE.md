# Registry provenance

The registry identifies **21,953 candidate coinbase outputs** in Jameson Lopp’s published list, spanning Bitcoin mainnet blocks 3 through 49,973. Block 9 appears once and carries the historical attribution. The genesis record brings the total to 21,954. All 21,954 keys and outpoints are distinct. [Pinned candidate list](https://github.com/jlopp/bitcoin-utils/blob/eb5b7cfe98ea846a30ffd87b04e9a4137cf3bde7/findPatoshiMiningStreaks.php)

Sergio Demián Lerner identified patterns in the coinbase ExtraNonce field consistent with one early miner. The link to Satoshi remains an inference, and published classifications disagree. Hal Finney separately identified Satoshi as the sender of the first 10 BTC test payment. Its input spent the block 9 coinbase in block 170. [Lerner’s research](https://bitslog.com/2013/04/17/the-well-deserved-fortune-of-satoshi-nakamoto/) · [BitMEX’s independent analysis](https://www.bitmex.com/en/blog/satoshis-1-million-bitcoin) · [Finney’s account](https://bitcointalk.org/index.php?topic=155054.0) · [Payment transaction](https://mempool.space/tx/f4184fc596403b9d638783cf57adfe4c75c605f6356fbc91338530e9831e9e16)

## Reproduction

Run `python3 scripts/build_registry.py` from the project root. It needs Python 3.8+ with RIPEMD-160 available through OpenSSL. The generator reads the pinned candidate list and the first 12,338,290 bytes of the public bootstrap archive. It verifies the SHA-256 of both inputs, parses all transactions in blocks 0 through 50,000, checks every transaction Merkle root and header link, and requires the known mainnet hash at height 50,000. It then writes `data/registry.json.gz`. Local copies can be supplied with `--list-file` and `--archive`. [Raw block archive](https://archive.org/details/bitcoin_bootstrap.dat) · [Checkpoint on Blockstream](https://blockstream.info/block/000000001aeae195809d120b5d66a39c83eb48792e068f8ea1fea19d84a4278a)

The SHA-256 of the uncompressed UTF-8 JSON is `3c3ddd2b289b83a5b07c0946ab591533b6a28f61036541aaf02b755373648a95`. An independent comparison matched all 21,953 candidates on block height, output index, public key and amount. [Comparison CSV](https://github.com/bensig/patoshi-addresses/blob/414637ce52aa4819926bf1934b2235ed182a0280/patoshi_pubkeys_COMPLETE.csv)

## Reading the records

- `txid` and `vout` identify the original coinbase output. `pubkey` is its actual uncompressed public key. `address` is a conventional Base58Check P2PKH address derived from that key for display and search. The original output locked funds directly to the public key (P2PK).
- `valueSats` records the exact amount in satoshis. The 21,953 list members received 1,097,650 BTC of subsidies plus 2.49 BTC of fees. Bitcoin Core excludes the separate genesis reward of 50 BTC from the spendable set. [Bitcoin Core genesis implementation](https://github.com/bitcoin/bitcoin/blob/master/src/kernel/chainparams.cpp)
- `height`, `blockHash` and `time` identify the containing block and its Unix timestamp. `extraNonce` is the second data push in the coinbase input, interpreted as little-endian. The registry leaves the special genesis entry empty.
- `attribution` is `genesis`, `historical` (block 9), or `pattern`. `patoshi` records membership of the pinned list, including block 9.
- `spendTxid`, `spendHeight` and `spendTime` record spends observed through block 50,000. Six monitored outputs had already been spent in five transactions by that checkpoint. Missing spend fields require a newer chain lookup to determine present status.

Registry amounts cover original rewards. Other transactions can pay those keys or their derived addresses, including payments from third parties. For example, later transactions spent block 9’s change and returned 18 BTC to the same key at block 248. That separate output is outside the original reward total. [Block 248 change output](https://mempool.space/tx/828ef3b079f9c23829c56fe86e85b4a69d9e06e5b54ea597eef5fb3ffef509fe)
