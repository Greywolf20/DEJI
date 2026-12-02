
import asyncio

import pytest

from basearb.dex.abi import encode_call
from basearb.dex.pool_state import PoolStateError
from basearb.dex.uniswap_v4_ticks import (
    encode_signed_int_arg,
    read_uniswap_v4_tick_bitmaps,
    read_uniswap_v4_tick_data,
    read_uniswap_v4_tick_liquidity,
)

POOL_ID = "0x" + "11" * 32
STATE_VIEW = "0x" + "22" * 20
BLOCK_NUMBER = 123456


def abi_word(value):
    return format(value, "064x")


def signed_word(value):
    return format(value % (1 << 256), "064x")


class MockRpc:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []
        self.active = 0
        self.max_active = 0

    async def call(self, method, params):
        assert method == "eth_call"

        self.calls.append(params)

        self.active += 1
        self.max_active = max(self.max_active, self.active)

        try:
            await asyncio.sleep(0.001)
            data = params[0]["data"]
            return self.responses[data]
        finally:
            self.active -= 1


@pytest.mark.asyncio
async def test_bitmap_reader_encodes_negative_word_and_exact_block():
    calldata = encode_call(
        "getTickBitmap(bytes32,int16)",
        POOL_ID[2:],
        encode_signed_int_arg(-1, 16),
    )

    rpc = MockRpc({
        calldata: "0x" + abi_word(1 << 255),
    })

    result = await read_uniswap_v4_tick_bitmaps(
        rpc,
        STATE_VIEW,
        POOL_ID,
        [-1],
        BLOCK_NUMBER,
    )

    assert result == {-1: 1 << 255}
    assert len(rpc.calls) == 1
    assert rpc.calls[0][1] == hex(BLOCK_NUMBER)
    assert rpc.calls[0][0]["to"] == STATE_VIEW
    assert rpc.calls[0][0]["data"][-64:] == signed_word(-1)


@pytest.mark.asyncio
async def test_tick_liquidity_decodes_negative_liquidity_net():
    calldata = encode_call(
        "getTickLiquidity(bytes32,int24)",
        POOL_ID[2:],
        encode_signed_int_arg(-60, 24),
    )

    rpc = MockRpc({
        calldata: "0x" + abi_word(100) + signed_word(-3),
    })

    result = await read_uniswap_v4_tick_liquidity(
        rpc,
        STATE_VIEW,
        POOL_ID,
        [-60],
        60,
        BLOCK_NUMBER,
    )

    assert result == {-60: (100, -3)}
    assert rpc.calls[0][1] == hex(BLOCK_NUMBER)
    assert rpc.calls[0][0]["data"][-64:] == signed_word(-60)


@pytest.mark.asyncio
async def test_combined_reader_fetches_bitmap_and_tick_liquidity():
    bitmap_call = encode_call(
        "getTickBitmap(bytes32,int16)",
        POOL_ID[2:],
        encode_signed_int_arg(-1, 16),
    )

    liquidity_call = encode_call(
        "getTickLiquidity(bytes32,int24)",
        POOL_ID[2:],
        encode_signed_int_arg(-60, 24),
    )

    rpc = MockRpc({
        bitmap_call: "0x" + abi_word(1 << 255),
        liquidity_call: "0x" + abi_word(100) + signed_word(-3),
    })

    result = await read_uniswap_v4_tick_data(
        rpc,
        STATE_VIEW,
        POOL_ID,
        [-1],
        60,
        BLOCK_NUMBER,
    )

    assert result.block_number == BLOCK_NUMBER
    assert result.tick_spacing == 60
    assert result.bitmaps == {-1: 1 << 255}
    assert result.ticks == {-60: (100, -3)}

    assert len(rpc.calls) == 2

    for call in rpc.calls:
        assert call[1] == hex(BLOCK_NUMBER)


@pytest.mark.asyncio
async def test_bitmap_reader_respects_concurrency_limit():
    positions = [0, 1, 2, 3]

    responses = {}

    for position in positions:
        calldata = encode_call(
            "getTickBitmap(bytes32,int16)",
            POOL_ID[2:],
            encode_signed_int_arg(position, 16),
        )
        responses[calldata] = "0x" + abi_word(0)

    rpc = MockRpc(responses)

    result = await read_uniswap_v4_tick_bitmaps(
        rpc,
        STATE_VIEW,
        POOL_ID,
        positions,
        BLOCK_NUMBER,
        max_concurrency=2,
    )

    assert result == {0: 0, 1: 0, 2: 0, 3: 0}
    assert rpc.max_active <= 2
    assert len(rpc.calls) == 4


@pytest.mark.asyncio
async def test_liquidity_reader_rejects_zero_gross_liquidity():
    calldata = encode_call(
        "getTickLiquidity(bytes32,int24)",
        POOL_ID[2:],
        encode_signed_int_arg(0, 24),
    )

    rpc = MockRpc({
        calldata: "0x" + abi_word(0) + signed_word(0),
    })

    with pytest.raises(PoolStateError):
        await read_uniswap_v4_tick_liquidity(
            rpc,
            STATE_VIEW,
            POOL_ID,
            [0],
            60,
            BLOCK_NUMBER,
        )


@pytest.mark.asyncio
async def test_liquidity_reader_rejects_malformed_abi_response():
    calldata = encode_call(
        "getTickLiquidity(bytes32,int24)",
        POOL_ID[2:],
        encode_signed_int_arg(0, 24),
    )

    rpc = MockRpc({
        calldata: "0x" + abi_word(100),
    })

    with pytest.raises(PoolStateError):
        await read_uniswap_v4_tick_liquidity(
            rpc,
            STATE_VIEW,
            POOL_ID,
            [0],
            60,
            BLOCK_NUMBER,
        )


@pytest.mark.asyncio
async def test_reader_rejects_unaligned_tick():
    rpc = MockRpc({})

    with pytest.raises(PoolStateError):
        await read_uniswap_v4_tick_liquidity(
            rpc,
            STATE_VIEW,
            POOL_ID,
            [61],
            60,
            BLOCK_NUMBER,
        )
