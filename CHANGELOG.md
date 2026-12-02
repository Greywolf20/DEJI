# Changelog

## 0.4.0
### Added
- `basearb/quote.py` and `basearb/dex/swap_math.py`: exact-input quoting with fees and tick crossing for Uniswap V3 / Slipstream / Uniswap V4 (static fee, no hooks), plus Aerodrome volatile and stable curves. Verified against Uniswap v3-core `SwapMath` vectors; chained-swap and closed-form property tests.
- `basearb/dex/tick_data.py`: tick-bitmap window reader for V3 and Slipstream pools; the monitor now records tick windows for all concentrated-liquidity pools (`--no-tick-data`, `--tick-word-radius`, `--concurrency`).
- `basearb/arbitrage.py`, `basearb/scan.py` and `basearb scan-arb`: paper-only cycle search (2-4 hops) with spot-rate pruning and exact-quote trade sizing.
- Concurrent discovery: all factories and chunks scan in parallel under one shared request budget (`DISCOVERY_CONCURRENCY`), deterministic output order, automatic range splitting when a provider rejects a range as too large.
- Integration test: mock RPC -> `monitor_pools` -> `scan-arb`.

### Changed
- Quotes stop with `INSUFFICIENT_TICK_COVERAGE` at the edge of the known tick window instead of guessing.

## 0.3.0
### Added
- Aerodrome Slipstream pool-state reader and monitor support.
- Resumable discovery: `discover --resume`, saved cursor, reorg overlap and `--confirmations` safety margin; atomic cursor writes.
- `MAX_LOG_RANGE` setting (the 10-block cap was previously hardcoded for Alchemy's free tier).
- RPC retry with exponential backoff for HTTP 429/502/503/504, `Retry-After`, and provider rate-limit errors.
- `basearb/registry.py`: addresses loaded from `config/dex_registry.yaml` (single source of truth; adds the V4 StateView address).
- Tests for the CLI, discovery scanning/cursor, RPC backoff, registry, settings and Slipstream.
- CI workflow (ruff + pytest on 3.11/3.12, cargo test).

### Changed
- Registered Aerodrome factories are classified by probing `tickSpacings()` instead of assuming "not the fallback" means Slipstream; unknown factories are skipped with a warning.
- `monitor_aerodrome_v2_pools` renamed `monitor_pools` (old name kept as an alias).
- `Settings` reads the environment when instantiated, not at import time.
- Discovery progress uses `logging` instead of `print`.
- Replaced the `str`-subclass pool adapter with a plain namespace.
- One-off `check_*` / `verify_*` scripts moved to `scripts/`; UTF-8 BOMs removed; ruff rules pinned in `pyproject.toml`.
- README, `.env.example` and version brought in line with the code.

### Fixed
- `tests/test_pool_monitor.py` depended on an uncommitted `.pyc`; replaced with real source tests.

## 0.2.0 — Phase 2
- Read-only Aerodrome classic and Slipstream pool discovery, Uniswap V3 and V4 indexing.
- Dynamic Aerodrome factory registry discovery and runtime bytecode checks.
- Best-effort ERC-20 metadata enrichment, JSON/CSV reports, offline tests.
- Paper trading mandatory; live execution hard-disabled.
