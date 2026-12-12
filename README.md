# BASE ARBITRAGE PRO

Base Mainnet DEX discovery and market-data foundation (v0.4.0). **Paper trading only. Live execution is disabled.**

## Safety boundary
- Read-only JSON-RPC only: `eth_call`, `eth_getLogs`, `eth_getCode`, block reads and receipts (enforced by an allowlist in `basearb/rpc.py`).
- No private keys, wallet signing, token approvals, flash-loan requests, transaction submission or live execution.
- `LIVE_EXECUTION_ENABLED=true` is rejected by configuration validation.

## What it does today
| Stage | Command | Output |
| --- | --- | --- |
| Health check | `basearb doctor`, `head`, `watch`, `report` | chain ID / head checks, block observations |
| Pool discovery | `basearb discover` | `reports/dex_pools.{json,csv}` |
| Pool state monitor | `basearb monitor-pools` | `reports/pool_activity.{json,csv}` (all pools read at one block) |
| Arbitrage search (snapshot) | `basearb scan-arb` | `reports/arbitrage_candidates.{json,csv}` |
| Continuous arbitrage scan | `basearb watch-arb` | continuously refreshed candidate reports |

Supported protocols:

| Protocol | Discovery | State monitor |
| --- | --- | --- |
| Aerodrome classic (volatile/stable) | `PoolCreated` | reserves, balances, fee, activity |
| Aerodrome Slipstream (CL) | `PoolCreated` (factories from `FactoryRegistry`) | `slot0`, liquidity, fee, balances, tick window |
| Uniswap V3 | `PoolCreated` | `slot0`, liquidity, fee, balances, tick window |
| Uniswap V4 | `PoolManager.Initialize` (PoolId re-derived and checked) | StateView `slot0`/liquidity, bounded tick-bitmap sample |

## Quoting and arbitrage search (paper only)
`basearb/quote.py` computes exact-input swap results offline from a monitor report:

- **Uniswap V3, Slipstream, Uniswap V4 (static fee, no hooks):** an integer port of the pool swap loop, including fees and crossing initialized ticks. The step math reproduces the Uniswap v3-core `SwapMath` test vectors exactly. V4 protocol fees are compounded with the LP fee.
- **Aerodrome classic:** volatile (`x*y=k`) and stable (`x³y+xy³=k`) curves, with the fee taken from the input as in `Pool.getAmountOut`.
- A quote stops and reports `INSUFFICIENT_TICK_COVERAGE` at the edge of the tick window that was read instead of guessing liquidity beyond it. Only `COMPLETE` fills are used for arbitrage. Pools with hooks, dynamic fees, failed reads or missing tick data are skipped, and the reason is counted.

`basearb scan-arb` finds cycles (2 to 4 hops) from a start token, prunes cycles whose spot rate product is <= 1, then sizes each remaining cycle with exact quotes (geometric grid plus ternary refinement) and ranks by net profit:

```powershell
python -m basearb.cli monitor-pools --input reports/dex_pools.json
python -m basearb.cli scan-arb --start-token 0xYourWETHAddress --max-amount-in 5 --gas-cost 0.0001
```
`--start-token` also accepts a symbol, but refuses ambiguous ones (copycat tokens are common); pass the address when in doubt. Amounts are whole tokens.

**What a result means:** a profitable line is a quote against one block's snapshot. It is gross of competing searchers, any price movement after that block, failed transactions and MEV, and of gas unless you pass `--gas-cost`. It is not an executable trade and the project contains no execution code. Native-ETH V4 pools are not bridged to WETH pools, and flash-loan funding is not modelled.

### Continuous scanner

`watch-arb` continuously discovers newly created pools, refreshes saved pool states and tick windows, then rescans cycles from one selected start token. The first run needs an initial block; later runs resume from the saved discovery cursor:

```powershell
python -m basearb.cli watch-arb --from-block 45000000 --start-token WETH --max-amount-in 5 --gas-cost 0.0001 --duration-hours 12
```

It refreshes state every 60 seconds and pool discovery every hour by default. The default tick-word radius is zero to reduce bitmap reads; trades that leave that narrow known window are marked incomplete. Set `--interval`, `--discovery-interval`, and `--tick-word-radius` to adjust the tradeoff. Static token metadata and pool identity calls are cached for one hour, duplicate concurrent metadata reads are coalesced, and `RPC_MAX_CONCURRENCY` caps in-flight requests. Each cycle reports request counts by method and writes `reports/scanner_status.json` with its block, duration, candidate count, and any scan or discovery errors, so an old candidate file is clearly identified after a failed cycle. The latest snapshot and candidates overwrite `reports/pool_activity.json` and `reports/arbitrage_candidates.{json,csv}`. `--max-amount-in` and `--gas-cost` use whole units of the selected start token. Gas cost defaults to zero, so specify a realistic estimate when evaluating net profit. The command remains read-only and paper-only; it does not execute trades.

> Slipstream state reading follows the published Slipstream interfaces but has only been tested against mocks in this repo. Run it against a live RPC and compare with BaseScan before relying on it.

## Requirements
- Python 3.11+
- A Base Mainnet HTTP RPC endpoint (Alchemy HTTP recommended)
- Optional WebSocket endpoint for the `watch` head monitor

## Quick start (Windows PowerShell)
```powershell
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
Copy-Item .env.example .env
# Edit .env: set BASE_RPC_HTTP, and MAX_LOG_RANGE to your provider's eth_getLogs limit.
python -m basearb.cli doctor
```

## Configuration
Environment variables (see `.env.example`), read when `Settings()` is created:

| Variable | Default | Meaning |
| --- | --- | --- |
| `BASE_RPC_HTTP` | `https://mainnet.base.org` | HTTP RPC endpoint |
| `MAX_LOG_RANGE` | `10` | Max blocks per `eth_getLogs` request (Alchemy free tier = 10) |
| `DISCOVERY_CONCURRENCY` | `4` | Discovery requests in flight (one budget shared by all factory scans) |
| `DATA_DIR` | `./data` | Discovery cursor |
| `REPORT_DIR` | `./reports` | JSON/CSV reports |
| `LOG_LEVEL` | `INFO` | Python log level (discovery progress is logged at INFO) |

Contract addresses are **not** in code: they live in `config/dex_registry.yaml`, loaded by `basearb/registry.py`. Set `BASEARB_CONFIG_DIR` to use a different config directory. `config/token_registry.yaml` is a placeholder (all entries unverified) and is not read yet.

## Discover pools
```powershell
# First scan: a bounded range.
python -m basearb.cli discover --from-block 45000000 --to-block 45005000 --skip-token-metadata

# Later: continue from the saved cursor (re-scans a small overlap to correct shallow reorgs).
python -m basearb.cli discover --resume
```
- All factories and chunks are scanned concurrently under one shared request budget (`DISCOVERY_CONCURRENCY`); output order is deterministic. Keep it modest on free-tier endpoints: the client backs off on rate limits.
- If a provider rejects a range as too large, that range is automatically split in half and retried, with no gaps or duplicates.
- `--chunk-size` defaults to `MAX_LOG_RANGE` and may not exceed it.
- With `--to-block latest` the scan stops `--confirmations` (default 20) blocks behind the head.
- `--resume` loads `data/discovery_cursor.json`, restarts `--reorg-overlap` (default 64) blocks before it, drops previously recorded pools in that window, and merges the fresh results. The cursor is saved only after the reports are written.
- Registered Aerodrome factories are accepted as Slipstream only if they answer `tickSpacings()`; unknown factories are logged and skipped rather than guessed.

Fee units: Aerodrome classic in basis points, Uniswap V3/V4 and Slipstream in pips (1/1,000,000).

## Monitor pools
```powershell
python -m basearb.cli monitor-pools --input reports/dex_pools.json
python -m basearb.cli monitor-pools --no-tick-data --concurrency 8      # faster, state only
python -m basearb.cli monitor-pools --tick-word-radius 2                # wider tick window
```
For V3, Slipstream and V4 pools the monitor reads a bounded window of tick-bitmap words around the current tick (`--tick-word-radius`, default 1 = 3 words) and records exactly which tick range is known. The window is never presented as the full tick map. V4 tick data covers static-fee, zero-hook pools only; hooked and dynamic-fee V4 pools need hook-aware simulation and are never treated as ordinary fee-tier pools.

## Known limitations
- The quote engine has been validated against Uniswap's published step vectors, closed-form constant-product results and chained-swap consistency, but **not yet against on-chain quoter calls**. Before trusting a number for real money, compare it with `eth_call` to the Uniswap Quoter / Aerodrome `getAmountOut` at the same block.
- Slipstream and Aerodrome-stable behavior follows the published contract logic but is only tested offline here.
- Cycle search is limited to 4 hops and a start token; it does not combine split routes or model gas per hop type.
- The tick window is bounded (`--tick-word-radius`); a trade large enough to leave it is reported incomplete rather than quoted.
- Aerodrome's registry is read at the current block; a fully historical registry needs `Approve`/`Unapprove` event replay.
- `rust-core/` is a placeholder crate and is not used by the Python code.

## Layout
```
basearb/            library + CLI (config, rpc, registry, dex/*)
config/             deployment addresses and network settings
scripts/            one-off live verification / diagnostic scripts (run from the repo root)
tests/              offline unit tests (mock RPC)
rust-core/          placeholder
```

## Tests
```powershell
pytest          # full suite, offline
ruff check .
```
CI (`.github/workflows/ci.yml`) runs both on Python 3.11 and 3.12.
