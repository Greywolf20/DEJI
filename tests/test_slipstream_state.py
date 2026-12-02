import json
from types import SimpleNamespace

import pytest

from basearb.dex.pool_monitor import monitor_pools
from basearb.dex.pool_state import PoolStateError
from basearb.dex.slipstream_state import read_slipstream_state

from .conftest import SelectorRpc, addr_word, word

POOL = "0x" + "aa" * 20
TOKEN0 = "0x" + "11" * 20
TOKEN1 = "0x" + "22" * 20


def make_rpc(slot0_words=6, liquidity=10**18, spacing=100, fee=500, sqrt=1 << 96):
    rpc = SelectorRpc()
    slot0 = "0x" + word(sqrt) + word(-5) + word(0) + word(1) + word(1) + word(1)
    if slot0_words != 6:
        slot0 = "0x" + word(sqrt) * slot0_words
    rpc.on(POOL, "slot0()", slot0)
    rpc.on(POOL, "liquidity()", "0x" + word(liquidity))
    rpc.on(POOL, "token0()", "0x" + addr_word(TOKEN0))
    rpc.on(POOL, "token1()", "0x" + addr_word(TOKEN1))
    rpc.on(POOL, "tickSpacing()", "0x" + word(spacing))
    rpc.on(POOL, "fee()", "0x" + word(fee))
    for token, sym in ((TOKEN0, "AAA"), (TOKEN1, "BBB")):
        rpc.on(token, "balanceOf(address)", "0x" + word(5 * 10**18))
        rpc.on(token, "decimals()", "0x" + word(18))
        # ABI string: offset, length, padded data
        rpc.on(token, "symbol()", "0x" + word(32) + word(3) + sym.encode().hex().ljust(64, "0"))
    return rpc


def pool(**kw):
    values = dict(
        protocol="Aerodrome", pool_type="aerodrome_slipstream", pool_address=POOL,
        token0=TOKEN0, token1=TOKEN1, tick_spacing=100,
    )
    values.update(kw)
    return SimpleNamespace(**values)


@pytest.mark.asyncio
async def test_reads_slipstream_state():
    snap = await read_slipstream_state(make_rpc(), pool(), 1000)
    assert snap.pool_type == "aerodrome_slipstream"
    assert snap.fee == 500 and snap.fee_unit == "pips_1e6"
    assert snap.tick == -5
    assert snap.active_liquidity == 10**18
    assert snap.token0_symbol == "AAA"
    assert snap.token1_per_token0 == 1  # sqrtPrice 2**96, equal decimals
    assert snap.token0_balance == 5 * 10**18


@pytest.mark.asyncio
async def test_all_calls_pinned_to_one_block():
    rpc = make_rpc()
    await read_slipstream_state(rpc, pool(), 1234)
    tags = {params[1] for method, params in rpc.calls if method == "eth_call"}
    assert tags == {hex(1234)}


@pytest.mark.asyncio
async def test_rejects_wrong_pool_type_without_rpc_calls():
    rpc = make_rpc()
    with pytest.raises(PoolStateError):
        await read_slipstream_state(rpc, pool(pool_type="uniswap_v3"), 1)
    assert rpc.calls == []


@pytest.mark.asyncio
async def test_rejects_uniswap_v3_shaped_slot0():
    with pytest.raises(PoolStateError, match="slot0"):
        await read_slipstream_state(make_rpc(slot0_words=7), pool(), 1)


@pytest.mark.asyncio
async def test_rejects_tick_spacing_mismatch():
    with pytest.raises(PoolStateError, match="tick spacing"):
        await read_slipstream_state(make_rpc(spacing=200), pool(), 1)


@pytest.mark.asyncio
async def test_rejects_token_mismatch_and_zero_price():
    with pytest.raises(PoolStateError, match="token0"):
        await read_slipstream_state(make_rpc(), pool(token0="0x" + "99" * 20), 1)
    with pytest.raises(PoolStateError, match="sqrtPriceX96"):
        await read_slipstream_state(make_rpc(sqrt=0), pool(), 1)


@pytest.mark.asyncio
async def test_monitor_includes_slipstream_pools(tmp_path):
    record = dict(
        protocol="Aerodrome", pool_type="aerodrome_slipstream", pool_address=POOL,
        token0=TOKEN0, token1=TOKEN1, tick_spacing=100,
    )
    inp = tmp_path / "pools.json"
    inp.write_text(json.dumps([record]))
    rpc = make_rpc()
    report = await monitor_pools(rpc, str(inp), str(tmp_path / "out"))
    assert report["supported_aerodrome_slipstream_pools"] == 1
    assert report["unsupported_pools_skipped"] == 0
    assert report["activity_counts"] == {"STATE_AVAILABLE": 1}
    assert report["pools"][0]["fee"] == 500


@pytest.mark.asyncio
async def test_monitor_flags_no_active_liquidity(tmp_path):
    record = dict(
        protocol="Aerodrome", pool_type="aerodrome_slipstream", pool_address=POOL,
        token0=TOKEN0, token1=TOKEN1, tick_spacing=100,
    )
    inp = tmp_path / "pools.json"
    inp.write_text(json.dumps([record]))
    report = await monitor_pools(make_rpc(liquidity=0), str(inp), str(tmp_path / "out"))
    assert report["activity_counts"] == {"NO_ACTIVE_LIQUIDITY": 1}
