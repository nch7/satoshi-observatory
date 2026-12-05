# Satoshi Observatory

A public Bitcoin mainnet dashboard for early mining rewards linked to Satoshi Nakamoto. Explore the original coinbase outputs, inspect the evidence behind each attribution, and check for confirmed spends. [Open the dashboard](https://abaa.ge/satoshi/)

The registry contains all 21,953 entries in Jameson Lopp’s pinned Patoshi candidate list and the separate genesis reward. Bitcoin records keys and transactions. Attribution to an individual depends on historical testimony and statistical inference. A complete list of Satoshi’s wallets cannot be established from the chain. [Data and evidence](data/PROVENANCE.md)

| Attribution | How to interpret it |
| --- | --- |
| Genesis | The first Bitcoin block. Its nominal 50 BTC reward never entered the spendable set. |
| Historical link | The block 9 reward funded the 10 BTC test payment that Hal Finney attributed to Satoshi. Block 9 also appears in the candidate list and is counted once. |
| Patoshi pattern | A published statistical classification of early blocks attributed to a dominant miner. The identity and size of that miner’s holdings remain uncertain. |

## Running locally

Python 3.11+ with SQLite and OpenSSL RIPEMD-160 support is sufficient. All application code uses the standard library. The initial registry is included.

```sh
BIND=127.0.0.1 PORT=8080 python3 server.py
```

Open [localhost:8080](http://localhost:8080). The process writes its SQLite database to `.runtime/`. `DATA_DIR` overrides that location. Keep the service running to follow new blocks. Production uses a Docker service with a persistent volume and a Caddy HTTPS route. [Deployment instructions](ops/README.md)

## What updates

- The service polls a Bitcoin Esplora explorer for the latest confirmed block every 30 seconds. It follows consecutive blocks, validates header linkage, hashes the transactions including correct witness stripping, checks the Merkle root, and matches inputs against tracked outpoints.
- On first start, the service checks exact reward outpoints in groups of 50 against mempool.space’s indexed batch endpoint. Reported spends receive a second, individual outspend check. Bitcoin Core and Electrum are alternative historical sources. Core verifies the coinbase flag, script and value with confirmed-chain `gettxout` reads. A mempool spend alone leaves the reward unspent on the confirmed chain. The six original spends verified in the source archive are available immediately.
- Confirmed spends and the scan cursor commit in one SQLite transaction. On an ordinary chain reorganization, the monitor rewinds to a common checkpoint and rechecks affected outputs. A fork outside the retained 288-block window triggers a fresh baseline. Unknown outputs remain visible until checked.
- The overview sums original rewards, including fees. The verified-unspent metric covers the original outputs only. Open a record and check its key balances to include later change and other receipts, separately for the original public-key script and its corresponding legacy address. Anyone can pay either script.
- Reads depend on public indexers. Their view of the canonical chain is trusted. The batch source is configurable with `BATCH_ESPLORA_URL`. Setting `BITCOIN_RPC_URL` explicitly selects your preferred Core gateway first, unless you also specify a batch source. Empty strings disable those providers. The default Core gateway is [PublicNode](https://bitcoin.publicnode.com/). Use comma-separated `ESPLORA_URLS` and TLS `ELECTRUM_HOSTS` (host:port) to configure the fallback services. The browser uses the same-origin API and refreshes while visible.

## Public data API

Paths below are relative to the dashboard URL. Values are integer satoshis, and timestamps are Unix seconds in UTC.

| Path | Response |
| --- | --- |
| `api/overview` | Chain tip, indexed height, last successful provider check, verification coverage, monthly and daily mining counts, recent confirmed spends and sources. |
| `api/outputs?q=9&page=1&limit=15` | Search by block height, derived address, public key or transaction hash. Filter with `attribution` and `status`. The page size is capped at 100. |
| `api/key?height=9` | Confirmed balances for the two scripts associated with the tracked public key, checked on demand and cached for 60 seconds. |
| `registry.json.gz` | Pinned registry and provenance, including historical spends through block 50,000. Use the outputs API for current spend status. |

## Verification

```sh
python3 -m unittest discover -s tests -v
python3 scripts/build_registry.py
```

The registry generator checks the input hashes, the chain of block headers, and every transaction Merkle root through block 50,000. The test fixture is the raw block containing the Hal Finney payment. Tests also exercise SegWit transaction IDs, interrupted verification and chain reorganizations.

The application code is available under the [MIT license](LICENSE). The external research, source block classification and Bitcoin data are attributed in [registry provenance](data/PROVENANCE.md).
