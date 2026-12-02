
from types import SimpleNamespace

import pytest

from basearb.dex.abi import encode_call
from basearb.dex.uniswap_v4_pool_id import compute_pool_id
from basearb.dex.uniswap_v4_state import (
    BASE_V4_POOL_MANAGER,
    BASE_V4_STATE_VIEW,
    ZERO_ADDRESS,
    read_uniswap_v4_state,
)

TOKEN1 = "0x" + "1" * 40
HOOKS = ZERO_ADDRESS
TEST_BLOCK = 45_850_485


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


class MockNativeEthV4Rpc:
    def __init__(self):
        self.calls = []

        self.pool_id = compute_pool_id(
            ZERO_ADDRESS,
            TOKEN1,
            3000,
            60,
            HOOKS,
        )

    async def call(self, method, params):
        self.calls.append((method, params))

        if method == "eth_getCode":
            assert params[0].lower() == BASE_V4_STATE_VIEW.lower()
            return "0x60006000"

        if method != "eth_call":
            raise AssertionError(f"Unexpected RPC method: {method}")

        target = params[0]["to"].lower()
        data = params[0]["data"]

        if target == BASE_V4_STATE_VIEW.lower():
            if data == encode_call(
                "getSlot0(bytes32)",
                self.pool_id[2:],
            ):
                return "0x" + (
                    abi_word(1 << 96)
                    + abi_word(-120)
                    + abi_word(0)
                    + abi_word(3000)
                )

            if data == encode_call(
                "getLiquidity(bytes32)",
                self.pool_id[2:],
            ):
                return "0x" + abi_word(987654321)

        if target == TOKEN1.lower():
            if data == encode_call("symbol()"):
                return "0x" + abi_string("TEST")

            if data == encode_call("decimals()"):
                return "0x" + abi_word(6)

        if target == ZERO_ADDRESS.lower():
            raise AssertionError(
                "Native ETH must not receive ERC-20 metadata calls"
            )

        raise AssertionError(
            f"Unexpected V4 RPC call: {target} {data}"
        )


@pytest.mark.asyncio
async def test_uniswap_v4_native_eth_uses_eth_metadata_without_rpc_call():
    rpc = MockNativeEthV4Rpc()

    pool = SimpleNamespace(
        protocol="Uniswap",
        pool_type="uniswap_v4",
        pool_address=None,
        factory_or_manager=BASE_V4_POOL_MANAGER,
        token0=ZERO_ADDRESS,
        token1=TOKEN1,
        pool_id=rpc.pool_id,
        fee=3000,
        tick_spacing=60,
        hooks=HOOKS,
    )

    result = await read_uniswap_v4_state(
        rpc,
        pool,
        TEST_BLOCK,
    )

    assert result.token0 == ZERO_ADDRESS
    assert result.token0_symbol == "ETH"
    assert result.token0_decimals == 18

    assert result.token1 == TOKEN1
    assert result.token1_symbol == "TEST"
    assert result.token1_decimals == 6

    assert result.pool_id == rpc.pool_id
    assert result.active_liquidity == 987654321

    # No ERC-20 metadata call should ever target native ETH.
    zero_address_calls = [
        call
        for call in rpc.calls
        if (
            call[0] == "eth_call"
            and call[1][0]["to"].lower() == ZERO_ADDRESS.lower()
        )
    ]

    assert zero_address_calls == []
