"""monitor_pools -> pool_activity.json -> scan-arb, with only the RPC mocked.

Guards against key-name or shape drift between the monitor and the quote engine,
which unit tests built from hand-written records cannot catch.
"""
import json

import pytest

from basearb.dex.pool_monitor import monitor_pools
from basearb.dex.uniswap_v4_math import get_sqrt_price_at_tick
from basearb.scan import run_scan

from .conftest import addr_word, word
from .test_tick_data import TickRpc

T0, T1 = "0x" + "11" * 20, "0x" + "22" * 20
CHEAP, DEAR = "0x" + "a1" * 20, "0x" + "a2" * 20


class TwoPoolRpc(TickRpc):
    def __init__(self):
        super().__init__({0: 1 << 1}, {10: (10**18, 10**18)}, pools=(CHEAP, DEAR))
        # Same pair; DEAR prices token0 ~3% higher (tick 300 ~ +3.05%).
        for pool, tick, fee in ((CHEAP, 0, 500), (DEAR, 300, 500)):
            self.on(pool, "slot0()", "0x" + word(get_sqrt_price_at_tick(tick)) + word(tick) + word(0) * 5)
            self.on(pool, "liquidity()", "0x" + word(10**22))
            self.on(pool, "token0()", "0x" + addr_word(T0))
            self.on(pool, "token1()", "0x" + addr_word(T1))
            self.on(pool, "fee()", "0x" + word(fee))
            self.on(pool, "tickSpacing()", "0x" + word(10))
        for token, sym in ((T0, "AAA"), (T1, "BBB")):
            self.on(token, "balanceOf(address)", "0x" + word(10**22))
            self.on(token, "decimals()", "0x" + word(18))
            self.on(token, "symbol()", "0x" + word(32) + word(3) + sym.encode().hex().ljust(64, "0"))


@pytest.mark.asyncio
async def test_monitor_output_feeds_arbitrage_scan(tmp_path):
    records = [
        dict(protocol="Uniswap", pool_type="uniswap_v3", pool_address=a, token0=T0, token1=T1,
             fee=500, tick_spacing=10)
        for a in (CHEAP, DEAR)
    ]
    discovery = tmp_path / "dex_pools.json"
    discovery.write_text(json.dumps(records))

    await monitor_pools(TwoPoolRpc(), str(discovery), str(tmp_path / "out"))
    report = json.loads((tmp_path / "out" / "pool_activity.json").read_text())

    assert {p["tick_data_status"] for p in report["pools"]} == {"READ_OK"}
    assert {p["activity_status"] for p in report["pools"]} == {"STATE_AVAILABLE"}

    payload, pools = run_scan(report, "AAA", "10")

    assert len(pools) == 2 and payload["pools_skipped"] == {}
    top = payload["opportunities"][0]
    # token0 is dearer on DEAR: sell AAA there, buy it back on CHEAP.
    assert [h["pool_key"] for h in top["hops"]] == [DEAR, CHEAP]
    assert top["route"] == "AAA -> BBB -> AAA"
    assert top["net_profit"] > 0 and top["amount_in"] <= 10 * 10**18
    # ~3% gap less two 0.05% fees: profit must be a sensible fraction of the input.
    assert 100 < top["profit_bps"] < 300
    # Equal depth and fees => the pools meet near the midpoint (~tick 150).
    # DEAR only falls 300 -> ~150 and never reaches the mocked tick at 10, while
    # CHEAP rises 0 -> ~150 and crosses it once. So tick data produced by the
    # monitor is genuinely used by the quote engine on the second hop.
    assert [h["ticks_crossed"] for h in top["hops"]] == [0, 1]
