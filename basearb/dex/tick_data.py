"""Tick-map reader for address-based concentrated-liquidity pools.

Works for Uniswap V3 and Aerodrome Slipstream pools, which expose:

    tickBitmap(int16) -> uint256
    ticks(int24)      -> (uint128 liquidityGross, int128 liquidityNet, ...)

Only the first two return words are used; Slipstream's ``ticks()`` returns more
words than Uniswap V3's, so extra words are tolerated. (Uniswap V4 uses the
StateView reader in ``uniswap_v4_ticks``.) All calls share one block tag.

The result is a *bounded window* of bitmap words around the current tick, never
presented as the full tick map; ``coverage`` says exactly which ticks are known.
"""
from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass

from .abi import decode_int, decode_uint, encode_call
from .pool_state import PoolStateError, _validate_block_number, _validate_pool_address
from .uniswap_v4_ticks import (
    MAX_BITMAP_WORDS_PER_READ,
    MAX_INITIALIZED_TICKS_PER_READ,
    MAX_UINT256,
    _validate_concurrency,
    _validate_tick_spacing,
    encode_signed_int_arg,
    initialized_ticks_from_bitmap,
)


@dataclass(frozen=True)
class PoolTickWindow:
    block_number: int
    tick_spacing: int
    bitmaps: dict[int, int]
    ticks: dict[int, tuple[int, int]]  # tick -> (liquidity_gross, liquidity_net)

    @property
    def coverage(self) -> tuple[int, int] | None:
        """Inclusive (min_tick, max_tick) within which ``ticks`` is complete."""
        if not self.bitmaps:
            return None

        low = min(self.bitmaps) * 256 * self.tick_spacing
        high = ((max(self.bitmaps) + 1) * 256 - 1) * self.tick_spacing
        return low, high


def _require_words(result: str, minimum_words: int, label: str) -> None:
    if (
        not isinstance(result, str)
        or not result.startswith("0x")
        or len(result) < 2 + minimum_words * 64
        or (len(result) - 2) % 64 != 0
    ):
        raise PoolStateError(f"Invalid {label} ABI response length")

    try:
        bytes.fromhex(result[2:])
    except ValueError as exc:
        raise PoolStateError(f"Invalid hexadecimal {label} response") from exc


async def read_pool_tick_window(
    rpc,
    pool_address: str,
    word_positions: Iterable[int],
    tick_spacing: int,
    block_number: int,
    max_concurrency: int = 8,
) -> PoolTickWindow:
    """Read selected bitmap words and every initialized tick inside them."""
    _validate_pool_address(pool_address)
    _validate_tick_spacing(tick_spacing)
    _validate_block_number(block_number)
    _validate_concurrency(max_concurrency)

    positions = sorted(set(word_positions))

    if len(positions) > MAX_BITMAP_WORDS_PER_READ:
        raise PoolStateError("Too many bitmap words requested in one read")

    block_tag = hex(block_number)
    semaphore = asyncio.Semaphore(max_concurrency)

    async def call(data: str) -> str:
        async with semaphore:
            return await rpc.call(
                "eth_call",
                [{"to": pool_address, "data": data}, block_tag],
            )

    async def read_bitmap(position: int) -> tuple[int, int]:
        result = await call(
            encode_call("tickBitmap(int16)", encode_signed_int_arg(position, 16))
        )
        _require_words(result, 1, "tickBitmap")
        bitmap = decode_uint(result, 0)

        if bitmap > MAX_UINT256:
            raise PoolStateError("tickBitmap exceeds uint256")

        return position, bitmap

    bitmaps = dict(await asyncio.gather(*(read_bitmap(p) for p in positions)))

    initialized: list[int] = []

    for position, bitmap in bitmaps.items():
        initialized.extend(initialized_ticks_from_bitmap(position, bitmap, tick_spacing))

    initialized = sorted(set(initialized))

    if len(initialized) > MAX_INITIALIZED_TICKS_PER_READ:
        raise PoolStateError("Bitmap response contains too many initialized ticks")

    async def read_tick(tick: int) -> tuple[int, tuple[int, int]]:
        result = await call(encode_call("ticks(int24)", encode_signed_int_arg(tick, 24)))
        _require_words(result, 2, "ticks")

        gross = decode_uint(result, 0)
        net = decode_int(result, 1, 128)

        if not 0 < gross < (1 << 128):
            raise PoolStateError("Invalid initialized tick liquidityGross")

        if abs(net) > gross:
            raise PoolStateError("Tick liquidityNet exceeds liquidityGross")

        return tick, (gross, net)

    ticks = dict(await asyncio.gather(*(read_tick(t) for t in initialized)))

    return PoolTickWindow(
        block_number=block_number,
        tick_spacing=tick_spacing,
        bitmaps=bitmaps,
        ticks=ticks,
    )
