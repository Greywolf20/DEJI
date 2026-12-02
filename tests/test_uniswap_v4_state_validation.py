
from types import SimpleNamespace

import pytest

from basearb.dex.abi import encode_call
from basearb.dex.pool_state import PoolStateError
from basearb.dex.uniswap_v4_pool_id import compute_pool_id
from basearb.dex.uniswap_v4_state import (
    BASE_V4_POOL_MANAGER,
    BASE_V4_STATE_VIEW,
    DYNAMIC_FEE_FLAG,
    read_uniswap_v4_state,
)

TOKEN0 = "0x" + "3" * 40
TOKEN1 = "0x" + "4" * 40
HOOKS = "0x" + "0" * 40

BLOCK = 45_850_485


def abi_word(value):
    return format(value % (1 << 256), "064x")


def abi_string(value):
    encoded = value.encode("utf-8").hex()
    padding = (64 - len(encoded) % 64) % 64

    return (
        abi_word(32)
        + abi_word(len(value.encode("utf-8")))
        + encoded
        + ("0" * padding)
    )


def make_pool(fee=3000):
    return SimpleNamespace(
        protocol="Uniswap",
        pool_type="uniswap_v4",
        pool_address=None,
        factory_or_manager=BASE_V4_POOL_MANAGER,
        token0=TOKEN0,
        token1=TOKEN1,
        pool_id=compute_pool_id(
            TOKEN0,
            TOKEN1,
            fee,
            60,
            HOOKS,
        ),
        fee=fee,
        tick_spacing=60,
        hooks=HOOKS,
    )


class ValidationMockRpc:
    def __init__(
        self,
        *,
        code="0x60006000",
        slot0=None,
        liquidity=None,
        lp_fee=3000,
    ):
        self.calls = []

        self.code = code
        self.lp_fee = lp_fee

        self.slot0 = slot0 or (
            "0x"
            + abi_word(1 << 96)
            + abi_word(-120)
            + abi_word(0)
            + abi_word(lp_fee)
        )

        self.liquidity = (
            liquidity
            if liquidity is not None
            else "0x" + abi_word(987654321)
        )

        self.pool_id = None

    async def call(self, method, params):
        self.calls.append((method, params))

        if method == "eth_getCode":
            assert params[0].lower() == BASE_V4_STATE_VIEW
            return self.code

        assert method == "eth_call"

        target = params[0]["to"].lower()
        data = params[0]["data"]

        if target == BASE_V4_STATE_VIEW.lower():

            if data == encode_call(
                "getSlot0(bytes32)",
                self.pool_id[2:],
            ):
                return self.slot0

            if data == encode_call(
                "getLiquidity(bytes32)",
                self.pool_id[2:],
            ):
                return self.liquidity

        if target in (TOKEN0.lower(), TOKEN1.lower()):

            if data == encode_call("symbol()"):
                symbol = "TOKEN0" if target == TOKEN0.lower() else "TOKEN1"
                return "0x" + abi_string(symbol)

            if data == encode_call("decimals()"):
                decimals = 6 if target == TOKEN0.lower() else 18
                return "0x" + abi_word(decimals)

        raise AssertionError(
            f"Unexpected RPC call: {method} {params}"
        )


def make_rpc(pool, **kwargs):
    rpc = ValidationMockRpc(**kwargs)
    rpc.pool_id = pool.pool_id
    return rpc


@pytest.mark.asyncio
async def test_dynamic_fee_pool_uses_current_state_fee():
    pool = make_pool(fee=DYNAMIC_FEE_FLAG)

    rpc = make_rpc(
        pool,
        lp_fee=1250,
    )

    result = await read_uniswap_v4_state(
        rpc,
        pool,
        BLOCK,
    )

    assert result.dynamic_fee is True
    assert result.fee == 1250
    assert result.lp_fee == 1250

    assert (
        result.fee_model
        == "DYNAMIC_HOOK_AFFECTED_CURRENT_STATE"
    )


@pytest.mark.asyncio
async def test_rejects_empty_state_view_bytecode():
    pool = make_pool()
    rpc = make_rpc(pool, code="0x")

    with pytest.raises(PoolStateError):
        await read_uniswap_v4_state(
            rpc,
            pool,
            BLOCK,
        )


@pytest.mark.asyncio
async def test_rejects_invalid_state_view_bytecode():
    pool = make_pool()
    rpc = make_rpc(pool, code="0xnothex")

    with pytest.raises(PoolStateError):
        await read_uniswap_v4_state(
            rpc,
            pool,
            BLOCK,
        )


@pytest.mark.asyncio
async def test_rejects_malformed_slot0_response():
    pool = make_pool()

    rpc = make_rpc(
        pool,
        slot0="0x1234",
    )

    with pytest.raises(PoolStateError):
        await read_uniswap_v4_state(
            rpc,
            pool,
            BLOCK,
        )


@pytest.mark.asyncio
async def test_rejects_malformed_liquidity_response():
    pool = make_pool()

    rpc = make_rpc(
        pool,
        liquidity="0x1234",
    )

    with pytest.raises(PoolStateError):
        await read_uniswap_v4_state(
            rpc,
            pool,
            BLOCK,
        )


@pytest.mark.asyncio
async def test_rejects_liquidity_exceeding_uint128():
    pool = make_pool()

    rpc = make_rpc(
        pool,
        liquidity="0x" + abi_word(1 << 128),
    )

    with pytest.raises(
        PoolStateError,
        match="liquidity exceeds uint128",
    ):
        await read_uniswap_v4_state(
            rpc,
            pool,
            BLOCK,
        )


@pytest.mark.asyncio
async def test_rejects_static_fee_mismatch():
    pool = make_pool(fee=3000)

    rpc = make_rpc(
        pool,
        lp_fee=5000,
    )

    with pytest.raises(
        PoolStateError,
        match="static fee does not match",
    ):
        await read_uniswap_v4_state(
            rpc,
            pool,
            BLOCK,
        )
