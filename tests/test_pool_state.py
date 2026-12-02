
from decimal import Decimal
from types import SimpleNamespace

import pytest

from basearb.dex.abi import encode_address_arg, encode_call
from basearb.dex.pool_state import (
    PoolStateError,
    read_aerodrome_v2_state,
    read_uniswap_v3_state,
)
from basearb.dex.uniswap_v4_pool_id import compute_pool_id
from basearb.dex.uniswap_v4_state import read_uniswap_v4_state


def abi_word(value):
    return format(value % (1 << 256), "064x")


def abi_address(address):
    return address[2:].lower().rjust(64, "0")


def abi_string(value):
    encoded = value.encode("utf-8").hex()
    padding = (64 - len(encoded) % 64) % 64
    return (
        abi_word(32)
        + abi_word(len(value.encode("utf-8")))
        + encoded
        + ("0" * padding)
    )


POOL_ADDRESS = "0x" + "1" * 40
FACTORY_ADDRESS = "0x" + "2" * 40
TOKEN0_ADDRESS = "0x" + "3" * 40
TOKEN1_ADDRESS = "0x" + "4" * 40

V3_POOL_ADDRESS = "0x" + "5" * 40
V3_TOKEN0_ADDRESS = "0x" + "6" * 40
V3_TOKEN1_ADDRESS = "0x" + "7" * 40

V4_POOL_MANAGER = "0x498581ff718922c3f8e6a244956af099b2652b2b"
V4_STATE_VIEW = "0xa3c0c9b65bad0b08107aa264b0f3db444b867a71"
V4_ZERO_HOOKS = "0x" + "0" * 40

TEST_BLOCK = 45_850_485


# =========================================================
# AERODROME V2 MOCK RPC
# =========================================================

class MockRpc:
    def __init__(self, fail_metadata=False):
        self.calls = []
        self.fail_metadata = fail_metadata

        self.reserve0 = 1_000_000
        self.reserve1 = 2_000_000
        self.reserve_timestamp = 1_700_000_000

        self.token0_balance = 1_000_000
        self.token1_balance = 2_000_000

    async def call(self, method, params):
        self.calls.append((method, params))

        target = params[0]["to"].lower()
        data = params[0]["data"]

        assert method == "eth_call"

        if target == POOL_ADDRESS.lower():

            if data == encode_call("getReserves()"):
                return "0x" + (
                    abi_word(self.reserve0)
                    + abi_word(self.reserve1)
                    + abi_word(self.reserve_timestamp)
                )

            if data == encode_call("token0()"):
                return "0x" + abi_address(TOKEN0_ADDRESS)

            if data == encode_call("token1()"):
                return "0x" + abi_address(TOKEN1_ADDRESS)

        if target == FACTORY_ADDRESS.lower():
            return "0x" + abi_word(30)

        if target in (
            TOKEN0_ADDRESS.lower(),
            TOKEN1_ADDRESS.lower(),
        ):

            if data == encode_call(
                "balanceOf(address)",
                encode_address_arg(POOL_ADDRESS),
            ):
                balance = (
                    self.token0_balance
                    if target == TOKEN0_ADDRESS.lower()
                    else self.token1_balance
                )
                return "0x" + abi_word(balance)

            if self.fail_metadata:
                raise RuntimeError("Mock metadata failure")

            if data == encode_call("symbol()"):
                symbol = (
                    "TKN0"
                    if target == TOKEN0_ADDRESS.lower()
                    else "TKN1"
                )
                return "0x" + abi_string(symbol)

            if data == encode_call("decimals()"):
                decimals = (
                    6
                    if target == TOKEN0_ADDRESS.lower()
                    else 18
                )
                return "0x" + abi_word(decimals)

        raise AssertionError(
            f"Unexpected RPC call: {target} {data}"
        )


# =========================================================
# UNISWAP V3 MOCK RPC
# =========================================================

class MockV3Rpc:
    def __init__(self, fail_metadata=False):
        self.calls = []
        self.fail_metadata = fail_metadata

        self.sqrt_price_x96 = 1 << 96
        self.tick = -120
        self.active_liquidity = 5_000_000

        self.token0_balance = 10_000_000
        self.token1_balance = 20_000_000

    async def call(self, method, params):
        self.calls.append((method, params))

        assert method == "eth_call"

        target = params[0]["to"].lower()
        data = params[0]["data"]

        if target == V3_POOL_ADDRESS.lower():

            if data == encode_call("slot0()"):
                return "0x" + (
                    abi_word(self.sqrt_price_x96)
                    + abi_word(self.tick)
                    + abi_word(0)
                    + abi_word(1)
                    + abi_word(1)
                    + abi_word(0)
                    + abi_word(1)
                )

            if data == encode_call("liquidity()"):
                return "0x" + abi_word(
                    self.active_liquidity
                )

            if data == encode_call("token0()"):
                return "0x" + abi_address(
                    V3_TOKEN0_ADDRESS
                )

            if data == encode_call("token1()"):
                return "0x" + abi_address(
                    V3_TOKEN1_ADDRESS
                )

            if data == encode_call("fee()"):
                return "0x" + abi_word(3000)

        if target in (
            V3_TOKEN0_ADDRESS.lower(),
            V3_TOKEN1_ADDRESS.lower(),
        ):

            if data == encode_call(
                "balanceOf(address)",
                encode_address_arg(V3_POOL_ADDRESS),
            ):
                balance = (
                    self.token0_balance
                    if target == V3_TOKEN0_ADDRESS.lower()
                    else self.token1_balance
                )
                return "0x" + abi_word(balance)

            if self.fail_metadata:
                raise RuntimeError("Mock metadata failure")

            if data == encode_call("symbol()"):
                symbol = (
                    "V3TKN0"
                    if target == V3_TOKEN0_ADDRESS.lower()
                    else "V3TKN1"
                )
                return "0x" + abi_string(symbol)

            if data == encode_call("decimals()"):
                decimals = (
                    6
                    if target == V3_TOKEN0_ADDRESS.lower()
                    else 18
                )
                return "0x" + abi_word(decimals)

        raise AssertionError(
            f"Unexpected V3 RPC call: {target} {data}"
        )


# =========================================================
# UNISWAP V4 MOCK RPC
# =========================================================

class MockV4Rpc:
    def __init__(self, fail_metadata=False):
        self.calls = []
        self.fail_metadata = fail_metadata

        self.sqrt_price_x96 = 1 << 96
        self.tick = -120
        self.protocol_fee = 0
        self.lp_fee = 3000
        self.active_liquidity = 987654321

        self.pool_id = compute_pool_id(
            TOKEN0_ADDRESS,
            TOKEN1_ADDRESS,
            3000,
            60,
            V4_ZERO_HOOKS,
        )

    async def call(self, method, params):
        self.calls.append((method, params))

        # StateView deployed bytecode check.
        if method == "eth_getCode":
            assert params[0].lower() == V4_STATE_VIEW
            return "0x60006000"

        if method != "eth_call":
            raise AssertionError(
                f"Unexpected V4 RPC method: {method}"
            )

        target = params[0]["to"].lower()
        data = params[0]["data"]

        if target == V4_STATE_VIEW:

            if data == encode_call(
                "getSlot0(bytes32)",
                self.pool_id[2:],
            ):
                return "0x" + (
                    abi_word(self.sqrt_price_x96)
                    + abi_word(self.tick)
                    + abi_word(self.protocol_fee)
                    + abi_word(self.lp_fee)
                )

            if data == encode_call(
                "getLiquidity(bytes32)",
                self.pool_id[2:],
            ):
                return "0x" + abi_word(
                    self.active_liquidity
                )

        if target in (
            TOKEN0_ADDRESS.lower(),
            TOKEN1_ADDRESS.lower(),
        ):

            if self.fail_metadata:
                raise RuntimeError("Mock metadata failure")

            if data == encode_call("symbol()"):
                symbol = (
                    "V4TKN0"
                    if target == TOKEN0_ADDRESS.lower()
                    else "V4TKN1"
                )
                return "0x" + abi_string(symbol)

            if data == encode_call("decimals()"):
                decimals = (
                    6
                    if target == TOKEN0_ADDRESS.lower()
                    else 18
                )
                return "0x" + abi_word(decimals)

        raise AssertionError(
            f"Unexpected V4 RPC call: {target} {data}"
        )


# =========================================================
# POOL FIXTURES
# =========================================================

def make_pool(**overrides):
    values = {
        "protocol": "Aerodrome",
        "pool_type": "aerodrome_v2",
        "pool_address": POOL_ADDRESS,
        "factory_or_manager": FACTORY_ADDRESS,
        "token0": TOKEN0_ADDRESS,
        "token1": TOKEN1_ADDRESS,
        "stable": False,
    }

    values.update(overrides)
    return SimpleNamespace(**values)


def make_v3_pool(**overrides):
    values = {
        "protocol": "Uniswap",
        "pool_type": "uniswap_v3",
        "pool_address": V3_POOL_ADDRESS,
        "factory_or_manager": FACTORY_ADDRESS,
        "token0": V3_TOKEN0_ADDRESS,
        "token1": V3_TOKEN1_ADDRESS,
        "fee": 3000,
    }

    values.update(overrides)
    return SimpleNamespace(**values)


def make_v4_pool(**overrides):
    token0 = TOKEN0_ADDRESS
    token1 = TOKEN1_ADDRESS
    fee = 3000
    tick_spacing = 60
    hooks = V4_ZERO_HOOKS

    values = {
        "protocol": "Uniswap",
        "pool_type": "uniswap_v4",
        "pool_address": None,
        "factory_or_manager": V4_POOL_MANAGER,
        "token0": token0,
        "token1": token1,
        "pool_id": compute_pool_id(
            token0,
            token1,
            fee,
            tick_spacing,
            hooks,
        ),
        "fee": fee,
        "tick_spacing": tick_spacing,
        "hooks": hooks,
    }

    values.update(overrides)
    return SimpleNamespace(**values)


# =========================================================
# AERODROME V2 TESTS
# =========================================================

@pytest.mark.asyncio
async def test_reads_reserves_balances_fee_and_metadata_at_same_block():
    rpc = MockRpc()

    result = await read_aerodrome_v2_state(
        rpc,
        make_pool(),
        TEST_BLOCK,
    )

    assert result.reserve0 == 1_000_000
    assert result.reserve1 == 2_000_000
    assert result.reserve_timestamp == 1_700_000_000

    assert result.token0_balance == 1_000_000
    assert result.token1_balance == 2_000_000

    assert result.fee == 30
    assert result.fee_unit == "bps"

    assert result.token0 == TOKEN0_ADDRESS
    assert result.token1 == TOKEN1_ADDRESS

    assert result.token0_symbol == "TKN0"
    assert result.token0_decimals == 6
    assert result.token1_symbol == "TKN1"
    assert result.token1_decimals == 18

    assert result.reserve0_display == Decimal(1)
    assert result.reserve1_display == Decimal("0.000000000002")

    assert result.token0_balance_display == Decimal(1)
    assert result.token1_balance_display == Decimal("0.000000000002")

    assert result.block_number == TEST_BLOCK

    assert len(rpc.calls) == 10

    for method, params in rpc.calls:
        assert method == "eth_call"
        assert params[1] == hex(TEST_BLOCK)


@pytest.mark.asyncio
async def test_records_actual_balances_separately_from_reserves():
    rpc = MockRpc()

    rpc.reserve0 = 0
    rpc.reserve1 = 0

    rpc.token0_balance = 5_000_000
    rpc.token1_balance = 7_000_000

    result = await read_aerodrome_v2_state(
        rpc,
        make_pool(),
        TEST_BLOCK,
    )

    assert result.reserve0 == 0
    assert result.reserve1 == 0

    assert result.token0_balance == 5_000_000
    assert result.token1_balance == 7_000_000

    assert result.reserve0_display == Decimal(0)
    assert result.reserve1_display == Decimal(0)

    assert result.token0_balance_display == Decimal(5)
    assert result.token1_balance_display == Decimal("0.000000000007")


@pytest.mark.asyncio
async def test_preserves_raw_reserves_and_balances_when_metadata_fails():
    rpc = MockRpc(fail_metadata=True)

    result = await read_aerodrome_v2_state(
        rpc,
        make_pool(),
        100,
    )

    assert result.reserve0 == 1_000_000
    assert result.reserve1 == 2_000_000

    assert result.token0_balance == 1_000_000
    assert result.token1_balance == 2_000_000

    assert result.token0_symbol is None
    assert result.token0_decimals is None
    assert result.token1_symbol is None
    assert result.token1_decimals is None

    assert result.reserve0_display is None
    assert result.reserve1_display is None

    assert result.token0_balance_display is None
    assert result.token1_balance_display is None


@pytest.mark.asyncio
async def test_rejects_unsupported_pool_type():
    rpc = MockRpc()

    with pytest.raises(PoolStateError):
        await read_aerodrome_v2_state(
            rpc,
            make_pool(pool_type="aerodrome_slipstream"),
            100,
        )

    assert rpc.calls == []


@pytest.mark.asyncio
async def test_rejects_missing_pool_address():
    rpc = MockRpc()

    with pytest.raises(PoolStateError):
        await read_aerodrome_v2_state(
            rpc,
            make_pool(pool_address=None),
            100,
        )

    assert rpc.calls == []


@pytest.mark.asyncio
async def test_rejects_unknown_stable_type():
    rpc = MockRpc()

    with pytest.raises(PoolStateError):
        await read_aerodrome_v2_state(
            rpc,
            make_pool(stable=None),
            100,
        )

    assert rpc.calls == []


@pytest.mark.asyncio
async def test_rejects_negative_block_number():
    rpc = MockRpc()

    with pytest.raises(PoolStateError):
        await read_aerodrome_v2_state(
            rpc,
            make_pool(),
            -1,
        )

    assert rpc.calls == []


@pytest.mark.asyncio
async def test_rejects_boolean_block_number():
    rpc = MockRpc()

    with pytest.raises(PoolStateError):
        await read_aerodrome_v2_state(
            rpc,
            make_pool(),
            True,
        )

    assert rpc.calls == []


# =========================================================
# UNISWAP V3 TESTS
# =========================================================

@pytest.mark.asyncio
async def test_reads_uniswap_v3_state_at_same_block():
    rpc = MockV3Rpc()

    result = await read_uniswap_v3_state(
        rpc,
        make_v3_pool(),
        TEST_BLOCK,
    )

    assert result.sqrt_price_x96 == 1 << 96
    assert result.tick == -120
    assert result.active_liquidity == 5_000_000

    assert result.fee == 3000
    assert result.fee_unit == "pips_1e6"

    assert result.token0 == V3_TOKEN0_ADDRESS
    assert result.token1 == V3_TOKEN1_ADDRESS

    assert result.token0_symbol == "V3TKN0"
    assert result.token1_symbol == "V3TKN1"

    assert result.token0_decimals == 6
    assert result.token1_decimals == 18

    assert result.token0_balance == 10_000_000
    assert result.token1_balance == 20_000_000

    assert result.token0_balance_display == Decimal(10)
    assert result.token1_balance_display == Decimal("0.00000000002")

    assert result.token1_per_token0 == Decimal("1E-12")
    assert result.token0_per_token1 == Decimal("1E+12")

    assert result.reserve0 is None
    assert result.reserve1 is None
    assert result.reserve_timestamp is None

    assert result.block_number == TEST_BLOCK

    assert len(rpc.calls) == 11

    for method, params in rpc.calls:
        assert method == "eth_call"
        assert params[1] == hex(TEST_BLOCK)


@pytest.mark.asyncio
async def test_uniswap_v3_preserves_state_when_metadata_fails():
    rpc = MockV3Rpc(fail_metadata=True)

    result = await read_uniswap_v3_state(
        rpc,
        make_v3_pool(),
        TEST_BLOCK,
    )

    assert result.sqrt_price_x96 == 1 << 96
    assert result.tick == -120
    assert result.active_liquidity == 5_000_000

    assert result.token0_balance == 10_000_000
    assert result.token1_balance == 20_000_000

    assert result.token0_symbol is None
    assert result.token1_symbol is None

    assert result.token0_decimals is None
    assert result.token1_decimals is None

    assert result.token0_balance_display is None
    assert result.token1_balance_display is None

    assert result.token1_per_token0 is None
    assert result.token0_per_token1 is None


@pytest.mark.asyncio
async def test_uniswap_v3_rejects_unsupported_pool_type():
    rpc = MockV3Rpc()

    with pytest.raises(PoolStateError):
        await read_uniswap_v3_state(
            rpc,
            make_v3_pool(pool_type="uniswap_v4"),
            TEST_BLOCK,
        )

    assert rpc.calls == []


@pytest.mark.asyncio
async def test_uniswap_v3_rejects_missing_pool_address():
    rpc = MockV3Rpc()

    with pytest.raises(PoolStateError):
        await read_uniswap_v3_state(
            rpc,
            make_v3_pool(pool_address=None),
            TEST_BLOCK,
        )

    assert rpc.calls == []


@pytest.mark.asyncio
async def test_uniswap_v3_rejects_discovered_token_mismatch():
    rpc = MockV3Rpc()

    with pytest.raises(PoolStateError):
        await read_uniswap_v3_state(
            rpc,
            make_v3_pool(token0="0x" + "8" * 40),
            TEST_BLOCK,
        )

    assert len(rpc.calls) == 5

    for method, params in rpc.calls:
        assert method == "eth_call"
        assert params[1] == hex(TEST_BLOCK)


@pytest.mark.asyncio
async def test_uniswap_v3_rejects_discovered_fee_mismatch():
    rpc = MockV3Rpc()

    with pytest.raises(PoolStateError):
        await read_uniswap_v3_state(
            rpc,
            make_v3_pool(fee=500),
            TEST_BLOCK,
        )

    assert len(rpc.calls) == 5

    for method, params in rpc.calls:
        assert method == "eth_call"
        assert params[1] == hex(TEST_BLOCK)


# =========================================================
# UNISWAP V4 TESTS
# =========================================================

@pytest.mark.asyncio
async def test_reads_uniswap_v4_state_at_same_block():
    rpc = MockV4Rpc()
    pool = make_v4_pool()

    result = await read_uniswap_v4_state(
        rpc,
        pool,
        TEST_BLOCK,
    )

    # Pool identity
    assert result.protocol == "Uniswap"
    assert result.pool_type == "uniswap_v4"
    assert result.pool_address is None
    assert result.pool_id == pool.pool_id
    assert result.factory_or_manager == V4_POOL_MANAGER

    # Token addresses and metadata
    assert result.token0 == TOKEN0_ADDRESS
    assert result.token1 == TOKEN1_ADDRESS

    assert result.token0_symbol == "V4TKN0"
    assert result.token1_symbol == "V4TKN1"

    assert result.token0_decimals == 6
    assert result.token1_decimals == 18

    # Slot0 state
    assert result.sqrt_price_x96 == 1 << 96
    assert result.tick == -120

    # Liquidity
    assert result.active_liquidity == 987654321

    # Fee information
    assert result.fee == 3000
    assert result.lp_fee == 3000
    assert result.protocol_fee == 0
    assert result.fee_unit == "pips_1e6_current_state"
    assert result.dynamic_fee is False
    assert result.fee_model == "STATIC"

    # Price calculation
    assert result.token1_per_token0 == Decimal("1E-12")
    assert result.token0_per_token1 == Decimal("1E+12")

    # V4 has no individual pool reserve values.
    assert result.reserve0 is None
    assert result.reserve1 is None
    assert result.reserve_timestamp is None
    assert result.stable is None

    # PoolKey metadata
    assert result.tick_spacing == 60
    assert result.hooks == V4_ZERO_HOOKS

    # Block consistency
    assert result.block_number == TEST_BLOCK

    # Three initial reads plus four token metadata reads.
    assert len(rpc.calls) == 7

    for method, params in rpc.calls:
        assert method in ("eth_getCode", "eth_call")
        assert params[1] == hex(TEST_BLOCK)

    # Exactly one bytecode read.
    assert sum(
        method == "eth_getCode"
        for method, params in rpc.calls
    ) == 1

    # Two StateView calls and four token metadata calls.
    assert sum(
        method == "eth_call"
        for method, params in rpc.calls
    ) == 6


@pytest.mark.asyncio
async def test_uniswap_v4_preserves_state_when_metadata_fails():
    rpc = MockV4Rpc(fail_metadata=True)
    pool = make_v4_pool()

    result = await read_uniswap_v4_state(
        rpc,
        pool,
        TEST_BLOCK,
    )

    assert result.pool_id == pool.pool_id
    assert result.sqrt_price_x96 == 1 << 96
    assert result.tick == -120
    assert result.active_liquidity == 987654321

    assert result.lp_fee == 3000
    assert result.protocol_fee == 0

    assert result.token0_symbol is None
    assert result.token1_symbol is None

    assert result.token0_decimals is None
    assert result.token1_decimals is None

    assert result.token1_per_token0 is None
    assert result.token0_per_token1 is None


@pytest.mark.asyncio
async def test_uniswap_v4_rejects_pool_id_mismatch_before_rpc():
    rpc = MockV4Rpc()

    pool = make_v4_pool(
        pool_id="0x" + "ab" * 32,
    )

    with pytest.raises(PoolStateError):
        await read_uniswap_v4_state(
            rpc,
            pool,
            TEST_BLOCK,
        )

    # A PoolId mismatch must be rejected before any RPC call.
    assert rpc.calls == []
