import json

import pytest

from basearb.dex.pool_monitor import monitor_pools
from basearb.dex.pool_state import PoolStateError
from basearb.dex.tick_data import read_pool_tick_window
from basearb.keccak import selector

from .conftest import SelectorRpc, addr_word, word

POOL = "0x" + "aa" * 20
TOKEN0, TOKEN1 = "0x" + "11" * 20, "0x" + "22" * 20


def signed(value):
    return int(word(value), 16)


class TickRpc(SelectorRpc):
    """Answers tickBitmap(int16)/ticks(int24) from dictionaries, by argument."""

    def __init__(self, bitmaps, ticks, extra_words=0, pools=(POOL,)):
        super().__init__()
        self.bitmaps, self.ticks, self.extra_words = bitmaps, ticks, extra_words
        self.pool_addresses = {p.lower() for p in pools}

    async def call(self, method, params=None):
        if method == "eth_call" and params[0]["to"].lower() in self.pool_addresses:
            data = params[0]["data"]
            sel, arg = data[:10], data[10:]
            if sel in (selector("tickBitmap(int16)"), selector("ticks(int24)")):
                raw = int(arg, 16)
                value = raw - (1 << 256) if raw >= 1 << 255 else raw
                self.calls.append((method, params))
                if sel == selector("tickBitmap(int16)"):
                    return "0x" + word(self.bitmaps.get(value, 0))
                gross, net = self.ticks[value]
                return "0x" + word(gross) + word(net) + word(0) * (6 + self.extra_words)
        return await super().call(method, params)


@pytest.mark.asyncio
async def test_reads_bitmap_words_and_initialized_ticks():
    spacing = 60
    # word 0 has bits 0 and 3 set -> ticks 0 and 180; word -1 bit 255 -> tick -60
    rpc = TickRpc(
        bitmaps={0: (1 << 0) | (1 << 3), -1: 1 << 255},
        ticks={0: (10, 10), 180: (10, -10), -60: (7, -3)},
    )
    window = await read_pool_tick_window(rpc, POOL, [-1, 0, 1], spacing, 1234)

    assert window.ticks == {0: (10, 10), 180: (10, -10), -60: (7, -3)}
    assert window.coverage == (-1 * 256 * spacing, (2 * 256 - 1) * spacing)
    tags = {p[1] for m, p in rpc.calls if m == "eth_call"}
    assert tags == {hex(1234)}  # one block for every call


@pytest.mark.asyncio
async def test_tolerates_slipstream_extra_return_words():
    rpc = TickRpc({0: 1}, {0: (5, 5)}, extra_words=4)
    window = await read_pool_tick_window(rpc, POOL, [0], 10, 1)
    assert window.ticks == {0: (5, 5)}


@pytest.mark.asyncio
async def test_rejects_inconsistent_tick_data():
    with pytest.raises(PoolStateError, match="liquidityNet exceeds"):
        await read_pool_tick_window(TickRpc({0: 1}, {0: (5, 9)}), POOL, [0], 10, 1)
    with pytest.raises(PoolStateError, match="liquidityGross"):
        await read_pool_tick_window(TickRpc({0: 1}, {0: (0, 0)}), POOL, [0], 10, 1)
    with pytest.raises(PoolStateError):
        await read_pool_tick_window(TickRpc({}, {}), "not-an-address", [0], 10, 1)


@pytest.mark.asyncio
async def test_empty_window_has_no_ticks_but_known_coverage():
    window = await read_pool_tick_window(TickRpc({}, {}), POOL, [0], 10, 1)
    assert window.ticks == {} and window.coverage == (0, 255 * 10)


class V3Rpc(TickRpc):
    """TickRpc plus the pool-state calls read_uniswap_v3_state needs."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.on(POOL, "slot0()", "0x" + word(1 << 96) + word(0) + word(0) * 5)
        self.on(POOL, "liquidity()", "0x" + word(10**18))
        self.on(POOL, "token0()", "0x" + addr_word(TOKEN0))
        self.on(POOL, "token1()", "0x" + addr_word(TOKEN1))
        self.on(POOL, "fee()", "0x" + word(500))
        self.on(POOL, "tickSpacing()", "0x" + word(10))
        for token, sym in ((TOKEN0, "AAA"), (TOKEN1, "BBB")):
            self.on(token, "balanceOf(address)", "0x" + word(10**18))
            self.on(token, "decimals()", "0x" + word(18))
            self.on(token, "symbol()", "0x" + word(32) + word(3) + sym.encode().hex().ljust(64, "0"))


@pytest.mark.asyncio
async def test_monitor_attaches_tick_window_to_v3_pools(tmp_path):
    record = dict(protocol="Uniswap", pool_type="uniswap_v3", pool_address=POOL,
                  token0=TOKEN0, token1=TOKEN1, fee=500, tick_spacing=10)
    inp = tmp_path / "pools.json"
    inp.write_text(json.dumps([record]))
    rpc = V3Rpc({0: 1 << 1}, {10: (4, 4)})

    report = await monitor_pools(rpc, str(inp), str(tmp_path / "out"))
    pool = report["pools"][0]

    assert pool["tick_data_status"] == "READ_OK"
    assert pool["tick_initialized_ticks"] == [{"tick": 10, "liquidity_gross": 4, "liquidity_net": 4}]
    assert pool["tick_coverage_min_tick"] is not None
    assert report["tick_data_counts"] == {"READ_OK": 1}


@pytest.mark.asyncio
async def test_monitor_can_disable_tick_reads(tmp_path):
    record = dict(protocol="Uniswap", pool_type="uniswap_v3", pool_address=POOL,
                  token0=TOKEN0, token1=TOKEN1, fee=500, tick_spacing=10)
    inp = tmp_path / "pools.json"
    inp.write_text(json.dumps([record]))
    rpc = V3Rpc({}, {})
    report = await monitor_pools(rpc, str(inp), str(tmp_path / "out"), include_tick_data=False)
    assert report["pools"][0]["tick_data_status"] == "DISABLED"
    tick_selectors = (selector("tickBitmap(int16)"), selector("ticks(int24)"))
    sent = [params[0]["data"][:10] for method, params in rpc.calls if method == "eth_call"]
    assert sent and not any(sel in tick_selectors for sel in sent)


@pytest.mark.asyncio
async def test_tick_read_failure_is_reported_not_fatal(tmp_path):
    record = dict(protocol="Uniswap", pool_type="uniswap_v3", pool_address=POOL,
                  token0=TOKEN0, token1=TOKEN1, fee=500, tick_spacing=10)
    inp = tmp_path / "pools.json"
    inp.write_text(json.dumps([record]))
    rpc = V3Rpc({0: 1 << 1}, {10: (4, 9)})  # net > gross => invalid
    report = await monitor_pools(rpc, str(inp), str(tmp_path / "out"))
    pool = report["pools"][0]
    assert pool["tick_data_status"] == "TICK_READ_ERROR"
    assert pool["activity_status"] == "STATE_AVAILABLE"  # price state still usable
