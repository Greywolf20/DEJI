# Base Mainnet deployment sources

The DEX addresses in `config/dex_registry.yaml` are chain-specific.

- Aerodrome contracts repository (FactoryRegistry, PoolFactory, Router): https://github.com/aerodrome-finance/contracts
- Aerodrome FactoryRegistry contract and ABI on BaseScan: https://basescan.org/address/0x5C3F18F06CC09CA1910767A34a20F771039E37C0
- Uniswap V3 Base deployments (factory): https://developers.uniswap.org/docs/protocols/v3/deployments/v3-base-deployments
- Uniswap V4 deployments (PoolManager, StateView): https://developers.uniswap.org/docs/protocols/v4/deployments

All addresses are recorded in `config/dex_registry.yaml`, which the code loads at startup (`basearb/registry.py`).

Aerodrome Slipstream factories are deliberately not frozen as a single hardcoded address list. The scanner calls the Aerodrome FactoryRegistry on Base and obtains its current `poolFactories()` list plus `fallbackPoolFactory()`. Every returned factory is checked for deployed bytecode before logs are indexed.

A deployment address being listed in official documentation does not replace runtime verification. The scanner checks bytecode on the configured Base RPC; users should also retain the RPC chain-ID check (8453).
