"""Read-only state reader for Aerodrome Slipstream (concentrated-liquidity) pools.

Slipstream pools are Uniswap-V3-style: price comes from ``slot0`` and the
in-range liquidity from ``liquidity()``. Differences handled here:

* ``slot0()`` returns 6 words (no ``feeProtocol``), not Uniswap V3's 7.
* The swap fee is read from the pool (``fee()``, pips of 1e6) rather than
  being part of the creation event.

NOTE: the ABI shapes follow the Slipstream interfaces but have only been
exercised against mocks in this repository; run ``check_live_pool_state``
style verification against a live Base RPC before relying on them.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

from .abi import decode_address, decode_int, decode_uint, encode_call
from .pool_state import (
    Q192,
    PoolStateError,
    PoolStateSnapshot,
    _display_reserve,
    _read_token_balance,
    _token_metadata,
    _validate_block_number,
    _validate_pool_address,
    _validate_tokens,
    _verify_discovered_tokens,
)

SLIPSTREAM_SLOT0_WORDS = 6


async def _call(rpc, to: str, signature: str, block_tag: str) -> str:
    return await rpc.call(
        "eth_call",
        [{"to": to, "data": encode_call(signature)}, block_tag],
    )


async def read_slipstream_state(
    rpc,
    pool,
    block_number: int,
) -> PoolStateSnapshot:
    """Read Aerodrome Slipstream pool state at one exact block."""

    if getattr(pool, "pool_type", None) != "aerodrome_slipstream":
        raise PoolStateError(
            f"Unsupported pool type: {getattr(pool, 'pool_type', None)}"
        )

    address = getattr(pool, "pool_address", None)
    _validate_pool_address(address)
    _validate_block_number(block_number)

    block_tag = hex(block_number)

    (
        slot0_result,
        liquidity_result,
        token0_result,
        token1_result,
        spacing_result,
        fee_result,
    ) = await asyncio.gather(
        _call(rpc, address, "slot0()", block_tag),
        _call(rpc, address, "liquidity()", block_tag),
        _call(rpc, address, "token0()", block_tag),
        _call(rpc, address, "token1()", block_tag),
        _call(rpc, address, "tickSpacing()", block_tag),
        _call(rpc, address, "fee()", block_tag),
    )

    raw_slot0 = slot0_result.removeprefix("0x")

    if len(raw_slot0) != SLIPSTREAM_SLOT0_WORDS * 64:
        raise PoolStateError("Invalid Slipstream slot0 response length")

    sqrt_price_x96 = decode_uint(slot0_result, 0)
    tick = decode_int(slot0_result, 1, 24)

    if not 0 < sqrt_price_x96 < (1 << 160):
        raise PoolStateError("Slipstream sqrtPriceX96 is outside uint160 range")

    liquidity = decode_uint(liquidity_result)

    if liquidity >= (1 << 128):
        raise PoolStateError("Slipstream liquidity exceeds uint128")

    fee = decode_uint(fee_result)

    if fee >= (1 << 24):
        raise PoolStateError("Slipstream fee exceeds uint24")

    tick_spacing = decode_int(spacing_result, 0, 24)

    if tick_spacing <= 0:
        raise PoolStateError("Slipstream tick spacing must be positive")

    discovered_spacing = getattr(pool, "tick_spacing", None)

    if discovered_spacing is not None and discovered_spacing != tick_spacing:
        raise PoolStateError(
            "On-chain tick spacing does not match discovered pool tick spacing"
        )

    token0 = decode_address(token0_result)
    token1 = decode_address(token1_result)

    _validate_tokens(token0, token1)
    _verify_discovered_tokens(pool, token0, token1)

    balance0, balance1 = await asyncio.gather(
        _read_token_balance(rpc, token0, address, block_tag),
        _read_token_balance(rpc, token1, address, block_tag),
    )

    (symbol0, decimals0), (symbol1, decimals1) = await asyncio.gather(
        _token_metadata(rpc, token0, block_tag),
        _token_metadata(rpc, token1, block_tag),
    )

    token1_per_token0 = None
    token0_per_token1 = None

    if decimals0 is not None and decimals1 is not None:
        raw_price = Decimal(sqrt_price_x96) ** 2 / Decimal(Q192)
        token1_per_token0 = raw_price * Decimal(10) ** (decimals0 - decimals1)

        if token1_per_token0 > 0:
            token0_per_token1 = Decimal(1) / token1_per_token0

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
        token0_balance_display=_display_reserve(balance0, decimals0),
        token1_balance_display=_display_reserve(balance1, decimals1),
        token1_per_token0=token1_per_token0,
        token0_per_token1=token0_per_token1,
    )
