"""Exercise the real _scan_factory path (regression: logging name shadowing)."""
import pytest

from basearb.dex.discovery import EVENTS, DexDiscovery

from .conftest import SelectorRpc


class LogRpc(SelectorRpc):
    async def call(self, method, params=None):
        if method == "eth_getLogs":
            self.calls.append((method, params))
            return []
        return await super().call(method, params)


@pytest.mark.asyncio
async def test_scan_factory_runs_and_chunks_requests():
    rpc = LogRpc()
    d = DexDiscovery(rpc, max_log_range=10)
    out = await d._scan_factory("Uniswap", "uniswap_v3", "0x" + "11" * 20, 100, 124, 10)
    assert out == []
    ranges = [(p[0]["fromBlock"], p[0]["toBlock"]) for m, p in rpc.calls if m == "eth_getLogs"]
    assert ranges == [(hex(100), hex(109)), (hex(110), hex(119)), (hex(120), hex(124))]
    assert rpc.calls[0][1][0]["topics"] == [EVENTS["uniswap_v3"]]


# ---------------------------------------------------------------------------
# Concurrency, ordering and adaptive range splitting
# ---------------------------------------------------------------------------
import asyncio  # noqa: E402

from basearb.rpc import RpcError  # noqa: E402

from .conftest import addr_word, word  # noqa: E402

FACTORY = "0x" + "11" * 20


def v3_log(block):
    token0, token1, pool = "0x" + "33" * 20, "0x" + "44" * 20, "0x" + "55" * 20
    return {
        "topics": [EVENTS["uniswap_v3"], "0x" + addr_word(token0), "0x" + addr_word(token1), "0x" + word(3000)],
        "data": "0x" + word(60) + addr_word(pool),
        "blockNumber": hex(block),
        "logIndex": hex(0),
        "transactionHash": "0x" + "ab" * 32,
    }


class ChunkRpc(SelectorRpc):
    """One v3 PoolCreated log per range start; tracks concurrent requests."""

    def __init__(self, reject_wider_than=None, delays=None):
        super().__init__()
        self.in_flight = 0
        self.max_in_flight = 0
        self.reject_wider_than = reject_wider_than
        self.delays = delays or {}
        self.requested: list[tuple[int, int]] = []

    async def call(self, method, params=None):
        if method != "eth_getLogs":
            return await super().call(method, params)
        start, end = int(params[0]["fromBlock"], 16), int(params[0]["toBlock"], 16)
        self.requested.append((start, end))
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(self.delays.get(start, 0.001))
            if self.reject_wider_than is not None and end - start + 1 > self.reject_wider_than:
                raise RpcError("eth_getLogs failed: block range too large, max 4")
            return [v3_log(b) for b in range(start, end + 1) if b % 5 == 0]
        finally:
            self.in_flight -= 1


@pytest.mark.asyncio
async def test_scan_respects_concurrency_limit_and_actually_parallelises():
    rpc = ChunkRpc()
    d = DexDiscovery(rpc, max_log_range=10, concurrency=3)
    await d._scan_factory("Uniswap", "uniswap_v3", FACTORY, 0, 199, 10)
    assert 1 < rpc.max_in_flight <= 3


@pytest.mark.asyncio
async def test_shared_budget_holds_across_concurrent_scans():
    rpc = ChunkRpc()
    d = DexDiscovery(rpc, max_log_range=10, concurrency=2)
    await asyncio.gather(
        d._scan_factory("Uniswap", "uniswap_v3", FACTORY, 0, 99, 10),
        d._scan_factory("Uniswap", "uniswap_v3", FACTORY, 100, 199, 10),
        d._scan_factory("Uniswap", "uniswap_v3", FACTORY, 200, 299, 10),
    )
    assert rpc.max_in_flight <= 2


@pytest.mark.asyncio
async def test_results_are_ordered_regardless_of_completion_order():
    # Earlier chunks finish last.
    delays = {0: 0.05, 10: 0.03, 20: 0.01}
    rpc = ChunkRpc(delays=delays)
    d = DexDiscovery(rpc, max_log_range=10, concurrency=8)
    out = await d._scan_factory("Uniswap", "uniswap_v3", FACTORY, 0, 29, 10)
    blocks = [r.block_number for r in out]
    assert blocks == sorted(blocks) == [0, 5, 10, 15, 20, 25]


@pytest.mark.asyncio
async def test_range_rejected_by_provider_is_split_without_gaps_or_duplicates():
    rpc = ChunkRpc(reject_wider_than=4)
    d = DexDiscovery(rpc, max_log_range=10, concurrency=4)
    out = await d._scan_factory("Uniswap", "uniswap_v3", FACTORY, 0, 19, 10)

    assert d.range_splits > 0
    assert [r.block_number for r in out] == [0, 5, 10, 15]  # every log exactly once

    accepted = sorted(rng for rng in rpc.requested if rng[1] - rng[0] + 1 <= 4)
    covered = [b for lo, hi in accepted for b in range(lo, hi + 1)]
    assert covered == list(range(20))  # accepted sub-ranges tile the range exactly


@pytest.mark.asyncio
async def test_single_block_range_error_is_not_split_forever():
    rpc = ChunkRpc(reject_wider_than=0)  # rejects everything, even 1 block
    d = DexDiscovery(rpc, max_log_range=2, concurrency=2)
    with pytest.raises(RpcError, match="block range"):
        await d._scan_factory("Uniswap", "uniswap_v3", FACTORY, 0, 1, 2)


@pytest.mark.asyncio
async def test_non_range_errors_propagate_without_splitting():
    class Boom(ChunkRpc):
        async def call(self, method, params=None):
            raise RpcError("eth_getLogs failed: execution reverted")

    d = DexDiscovery(Boom(), max_log_range=10)
    with pytest.raises(RpcError, match="reverted"):
        await d._scan_factory("Uniswap", "uniswap_v3", FACTORY, 0, 9, 10)
    assert d.range_splits == 0


def test_concurrency_validation_and_setting(monkeypatch):
    from basearb.config import Settings

    with pytest.raises(ValueError):
        DexDiscovery(SelectorRpc(), concurrency=0)
    with pytest.raises(ValueError):
        DexDiscovery(SelectorRpc(), concurrency=65)
    monkeypatch.setenv("DISCOVERY_CONCURRENCY", "8")
    assert Settings().discovery_concurrency == 8
    with pytest.raises(ValueError, match="DISCOVERY_CONCURRENCY"):
        Settings(discovery_concurrency=0).validate()
