
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from .abi import (
    ZERO_ADDRESS,
    decode_address,
    decode_int,
    decode_uint,
    encode_address_arg,
    encode_call,
    encode_uint_arg,
)

Q192 = 1 << 192


class PoolStateError(RuntimeError):
    """Raised when pool state cannot be read or validated."""


@dataclass
class PoolStateSnapshot:
    protocol: str
    pool_type: str
    pool_address: str

    token0: str
    token1: str

    reserve0: int | None
    reserve1: int | None

    stable: bool | None
    fee: int | None
    fee_unit: str | None

    reserve_timestamp: int | None
    block_number: int
    observed_at: datetime

    token0_symbol: str | None = None
    token0_decimals: int | None = None
    token1_symbol: str | None = None
    token1_decimals: int | None = None

    reserve0_display: Decimal | None = None
    reserve1_display: Decimal | None = None

    sqrt_price_x96: int | None = None
    tick: int | None = None
    active_liquidity: int | None = None

    token0_balance: int | None = None
    token1_balance: int | None = None

    token0_balance_display: Decimal | None = None
    token1_balance_display: Decimal | None = None

    token1_per_token0: Decimal | None = None
    token0_per_token1: Decimal | None = None


def _validate_block_number(block_number: int) -> None:
    if (
        isinstance(block_number, bool)
        or not isinstance(block_number, int)
        or block_number < 0
    ):
        raise PoolStateError(
            f"Invalid block number: {block_number}"
        )


def _validate_pool_address(address: str | None) -> None:
    if (
        not isinstance(address, str)
        or len(address) != 42
        or not address.startswith("0x")
    ):
        raise PoolStateError(
            f"Invalid pool address: {address}"
        )

    try:
        int(address[2:], 16)
    except ValueError as exc:
        raise PoolStateError(
            f"Invalid pool address: {address}"
        ) from exc

    if address.lower() == ZERO_ADDRESS.lower():
        raise PoolStateError("Pool address cannot be zero")


def _validate_tokens(token0: str, token1: str) -> None:
    if token0.lower() == ZERO_ADDRESS.lower():
        raise PoolStateError("Token0 cannot be zero address")

    if token1.lower() == ZERO_ADDRESS.lower():
        raise PoolStateError("Token1 cannot be zero address")

    if token0.lower() == token1.lower():
        raise PoolStateError("Pool tokens cannot be identical")


def _verify_discovered_tokens(
    pool,
    token0: str,
    token1: str,
) -> None:
    discovered_token0 = getattr(pool, "token0", None)
    discovered_token1 = getattr(pool, "token1", None)

    if discovered_token0 and (
        discovered_token0.lower() != token0.lower()
    ):
        raise PoolStateError(
            "On-chain token0 does not match discovered pool token0"
        )

    if discovered_token1 and (
        discovered_token1.lower() != token1.lower()
    ):
        raise PoolStateError(
            "On-chain token1 does not match discovered pool token1"
        )


async def _token_metadata(
    rpc,
    token: str,
    block_tag: str,
) -> tuple[str | None, int | None]:

    async def read_symbol():
        result = await rpc.call(
            "eth_call",
            [
                {
                    "to": token,
                    "data": encode_call("symbol()"),
                },
                block_tag,
            ],
        )

        from .abi import decode_string
        return decode_string(result)

    async def read_decimals():
        result = await rpc.call(
            "eth_call",
            [
                {
                    "to": token,
                    "data": encode_call("decimals()"),
                },
                block_tag,
            ],
        )

        value = decode_uint(result)

        if value > 255:
            raise ValueError("Invalid token decimals")

        return value

    try:
        symbol, decimals = await asyncio.gather(
            read_symbol(),
            read_decimals(),
        )

        return symbol, decimals

    except Exception:
        return None, None


def _display_reserve(
    raw_amount: int | None,
    decimals: int | None,
) -> Decimal | None:

    if raw_amount is None or decimals is None:
        return None

    if decimals < 0 or decimals > 255:
        return None

    return Decimal(raw_amount) / (Decimal(10) ** decimals)


async def _read_token_balance(
    rpc,
    token: str,
    owner: str,
    block_tag: str,
) -> int:
    """Read an ERC-20 balance at an exact block."""

    call_data = encode_call(
        "balanceOf(address)",
        encode_address_arg(owner),
    )

    result = await rpc.call(
        "eth_call",
        [
            {
                "to": token,
                "data": call_data,
            },
            block_tag,
        ],
    )

    return decode_uint(result)


async def read_aerodrome_v2_state(
    rpc,
    pool,
    block_number: int,
) -> PoolStateSnapshot:
    """
    Read Aerodrome V2 pool state at one exact block.

    Reads:
    - getReserves()
    - factory getFee()
    - token0()
    - token1()
    - ERC-20 balanceOf(pool) for both tokens
    - token metadata

    All calls use the same block tag.

    Recorded reserves and actual ERC-20 balances are
    deliberately kept as separate measurements.
    """

    if pool.pool_type != "aerodrome_v2":
        raise PoolStateError(
            f"Unsupported pool type: {pool.pool_type}"
        )

    _validate_pool_address(pool.pool_address)
    _validate_pool_address(pool.factory_or_manager)
    _validate_block_number(block_number)

    if not isinstance(pool.stable, bool):
        raise PoolStateError(
            "Aerodrome V2 stable flag must be boolean"
        )

    block_tag = hex(block_number)
    address = pool.pool_address

    reserves_call = encode_call("getReserves()")
    token0_call = encode_call("token0()")
    token1_call = encode_call("token1()")

    (
        reserves_result,
        fee_result,
        token0_result,
        token1_result,
    ) = await asyncio.gather(
        rpc.call(
            "eth_call",
            [
                {
                    "to": address,
                    "data": reserves_call,
                },
                block_tag,
            ],
        ),
        rpc.call(
            "eth_call",
            [
                {
                    "to": pool.factory_or_manager,
                    "data": encode_call(
                        "getFee(address,bool)",
                        encode_address_arg(address),
                        encode_uint_arg(int(pool.stable)),
                    ),
                },
                block_tag,
            ],
        ),
        rpc.call(
            "eth_call",
            [
                {
                    "to": address,
                    "data": token0_call,
                },
                block_tag,
            ],
        ),
        rpc.call(
            "eth_call",
            [
                {
                    "to": address,
                    "data": token1_call,
                },
                block_tag,
            ],
        ),
    )

    reserve0 = decode_uint(reserves_result, 0)
    reserve1 = decode_uint(reserves_result, 1)
    reserve_timestamp = decode_uint(reserves_result, 2)

    fee = decode_uint(fee_result)

    token0 = decode_address(token0_result)
    token1 = decode_address(token1_result)

    _validate_tokens(token0, token1)
    _verify_discovered_tokens(pool, token0, token1)

    # Read actual token balances independently from getReserves().
    # A failed balance read must not be interpreted as zero.
    balance0, balance1 = await asyncio.gather(
        _read_token_balance(
            rpc,
            token0,
            address,
            block_tag,
        ),
        _read_token_balance(
            rpc,
            token1,
            address,
            block_tag,
        ),
    )

    metadata0, metadata1 = await asyncio.gather(
        _token_metadata(rpc, token0, block_tag),
        _token_metadata(rpc, token1, block_tag),
    )

    symbol0, decimals0 = metadata0
    symbol1, decimals1 = metadata1

    return PoolStateSnapshot(
        protocol=pool.protocol,
        pool_type=pool.pool_type,
        pool_address=address,
        token0=token0,
        token1=token1,
        reserve0=reserve0,
        reserve1=reserve1,
        stable=pool.stable,
        fee=fee,
        fee_unit="bps",
        reserve_timestamp=reserve_timestamp,
        block_number=block_number,
        observed_at=datetime.now(UTC),
        token0_symbol=symbol0,
        token0_decimals=decimals0,
        token1_symbol=symbol1,
        token1_decimals=decimals1,
        reserve0_display=_display_reserve(
            reserve0,
            decimals0,
        ),
        reserve1_display=_display_reserve(
            reserve1,
            decimals1,
        ),
        token0_balance=balance0,
        token1_balance=balance1,
        token0_balance_display=_display_reserve(
            balance0,
            decimals0,
        ),
        token1_balance_display=_display_reserve(
            balance1,
            decimals1,
        ),
    )


async def read_uniswap_v3_state(
    rpc,
    pool,
    block_number: int,
) -> PoolStateSnapshot:
    """
    Read Uniswap V3 pool state at one exact block.

    Reads:
    - slot0()
    - liquidity()
    - token0()
    - token1()
    - fee()
    - ERC-20 token balances held by the pool

    Token balances are NOT V2-style reserves.
    Active liquidity is reported separately.
    """

    if pool.pool_type != "uniswap_v3":
        raise PoolStateError(
            f"Unsupported pool type: {pool.pool_type}"
        )

    _validate_pool_address(pool.pool_address)
    _validate_block_number(block_number)

    block_tag = hex(block_number)
    address = pool.pool_address

    (
        slot0_result,
        liquidity_result,
        token0_result,
        token1_result,
        fee_result,
    ) = await asyncio.gather(
        rpc.call(
            "eth_call",
            [
                {
                    "to": address,
                    "data": encode_call("slot0()"),
                },
                block_tag,
            ],
        ),
        rpc.call(
            "eth_call",
            [
                {
                    "to": address,
                    "data": encode_call("liquidity()"),
                },
                block_tag,
            ],
        ),
        rpc.call(
            "eth_call",
            [
                {
                    "to": address,
                    "data": encode_call("token0()"),
                },
                block_tag,
            ],
        ),
        rpc.call(
            "eth_call",
            [
                {
                    "to": address,
                    "data": encode_call("token1()"),
                },
                block_tag,
            ],
        ),
        rpc.call(
            "eth_call",
            [
                {
                    "to": address,
                    "data": encode_call("fee()"),
                },
                block_tag,
            ],
        ),
    )

    raw_slot0 = (
        slot0_result.removeprefix("0x")
    )

    if len(raw_slot0) != 7 * 64:
        raise PoolStateError(
            "Invalid Uniswap V3 slot0 response length"
        )

    sqrt_price_x96 = decode_uint(slot0_result, 0)
    tick = decode_int(slot0_result, 1, 24)

    if sqrt_price_x96 >= (1 << 160):
        raise PoolStateError(
            "Uniswap V3 sqrtPriceX96 exceeds uint160"
        )

    liquidity = decode_uint(liquidity_result)

    if liquidity >= (1 << 128):
        raise PoolStateError(
            "Uniswap V3 liquidity exceeds uint128"
        )

    fee = decode_uint(fee_result)

    if fee >= (1 << 24):
        raise PoolStateError(
            "Uniswap V3 fee exceeds uint24"
        )

    token0 = decode_address(token0_result)
    token1 = decode_address(token1_result)

    _validate_tokens(token0, token1)
    _verify_discovered_tokens(pool, token0, token1)

    discovered_fee = getattr(pool, "fee", None)

    if (
        discovered_fee is not None
        and discovered_fee != fee
    ):
        raise PoolStateError(
            "On-chain fee does not match discovered pool fee"
        )

    balance0, balance1 = await asyncio.gather(
        _read_token_balance(
            rpc,
            token0,
            address,
            block_tag,
        ),
        _read_token_balance(
            rpc,
            token1,
            address,
            block_tag,
        ),
    )

    metadata0, metadata1 = await asyncio.gather(
        _token_metadata(rpc, token0, block_tag),
        _token_metadata(rpc, token1, block_tag),
    )

    symbol0, decimals0 = metadata0
    symbol1, decimals1 = metadata1

    balance0_display = _display_reserve(
        balance0,
        decimals0,
    )

    balance1_display = _display_reserve(
        balance1,
        decimals1,
    )

    token1_per_token0 = None
    token0_per_token1 = None

    if (
        sqrt_price_x96 > 0
        and decimals0 is not None
        and decimals1 is not None
    ):
        raw_price = (
            Decimal(sqrt_price_x96) ** 2
            / Decimal(Q192)
        )

        decimal_adjustment = (
            Decimal(10) ** (decimals0 - decimals1)
        )

        token1_per_token0 = (
            raw_price * decimal_adjustment
        )

        if token1_per_token0 > 0:
            token0_per_token1 = (
                Decimal(1) / token1_per_token0
            )

    return PoolStateSnapshot(
        protocol=pool.protocol,
        pool_type=pool.pool_type,
        pool_address=address,
        token0=token0,
        token1=token1,
        reserve0=None,
        reserve1=None,
        stable=None,
        fee=fee,
        fee_unit="pips_1e6",
        reserve_timestamp=None,
        block_number=block_number,
        observed_at=datetime.now(UTC),
        token0_symbol=symbol0,
        token0_decimals=decimals0,
        token1_symbol=symbol1,
        token1_decimals=decimals1,
        sqrt_price_x96=sqrt_price_x96,
        tick=tick,
        active_liquidity=liquidity,
        token0_balance=balance0,
        token1_balance=balance1,
        token0_balance_display=balance0_display,
        token1_balance_display=balance1_display,
        token1_per_token0=token1_per_token0,
        token0_per_token1=token0_per_token1,
    )
