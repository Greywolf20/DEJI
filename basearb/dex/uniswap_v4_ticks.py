
from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass

from .abi import decode_int, decode_uint, encode_call
from .pool_state import PoolStateError
from .uniswap_v4_math import MAX_TICK, MIN_TICK

MAX_UINT256 = (1 << 256) - 1
MIN_INT16 = -(1 << 15)
MAX_INT16 = (1 << 15) - 1
MAX_INT24 = (1 << 23) - 1

MAX_BITMAP_WORDS_PER_READ = 256
MAX_INITIALIZED_TICKS_PER_READ = 4096
DEFAULT_RPC_CONCURRENCY = 8


@dataclass(frozen=True)
class UniswapV4TickData:
    block_number: int
    tick_spacing: int
    bitmaps: dict[int, int]
    ticks: dict[int, tuple[int, int]]


def _require_int(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PoolStateError(f"{name} must be an integer")


def _validate_tick_spacing(tick_spacing: int) -> None:
    _require_int("tick_spacing", tick_spacing)

    if not 1 <= tick_spacing <= MAX_INT24:
        raise PoolStateError("Invalid Uniswap V4 tick spacing")


def _validate_tick(tick: int) -> None:
    _require_int("tick", tick)

    if not MIN_TICK <= tick <= MAX_TICK:
        raise PoolStateError("Tick is outside the Uniswap V4 range")


def _validate_pool_id(pool_id: str) -> None:
    if (
        not isinstance(pool_id, str)
        or len(pool_id) != 66
        or not pool_id.startswith("0x")
    ):
        raise PoolStateError("Invalid Uniswap V4 PoolId")

    try:
        bytes.fromhex(pool_id[2:])
    except ValueError as exc:
        raise PoolStateError("Invalid Uniswap V4 PoolId") from exc


def _validate_state_view(address: str) -> None:
    if (
        not isinstance(address, str)
        or len(address) != 42
        or not address.startswith("0x")
    ):
        raise PoolStateError("Invalid StateView address")

    try:
        bytes.fromhex(address[2:])
    except ValueError as exc:
        raise PoolStateError("Invalid StateView address") from exc


def _validate_block_number(block_number: int) -> None:
    _require_int("block_number", block_number)

    if block_number < 0:
        raise PoolStateError("Block number cannot be negative")


def _validate_concurrency(max_concurrency: int) -> None:
    _require_int("max_concurrency", max_concurrency)

    if not 1 <= max_concurrency <= 64:
        raise PoolStateError("RPC concurrency must be between 1 and 64")


def _decode_rpc_words(
    result: str,
    expected_words: int,
    description: str,
) -> None:
    if (
        not isinstance(result, str)
        or not result.startswith("0x")
        or len(result) != 2 + expected_words * 64
    ):
        raise PoolStateError(
            f"Invalid {description} ABI response length"
        )

    try:
        bytes.fromhex(result[2:])
    except ValueError as exc:
        raise PoolStateError(
            f"Invalid hexadecimal {description} response"
        ) from exc


def tick_to_bitmap_position(
    tick: int,
    tick_spacing: int,
) -> tuple[int, int]:
    """
    Convert a tick into its bitmap word position and bit position.
    """
    _validate_tick(tick)
    _validate_tick_spacing(tick_spacing)

    compressed = tick // tick_spacing
    word_position = compressed >> 8
    bit_position = compressed & 0xFF

    if not MIN_INT16 <= word_position <= MAX_INT16:
        raise PoolStateError("Bitmap word position exceeds int16")

    return word_position, bit_position


def encode_signed_int_arg(
    value: int,
    bits: int,
) -> str:
    """
    ABI-encode a signed integer as a 256-bit sign-extended word.
    """
    _require_int("value", value)
    _require_int("bits", bits)

    if not 1 <= bits <= 256:
        raise PoolStateError("Invalid signed integer bit width")

    minimum = -(1 << (bits - 1))
    maximum = (1 << (bits - 1)) - 1

    if not minimum <= value <= maximum:
        raise PoolStateError(
            f"Value does not fit signed int{bits}"
        )

    return format(value % (1 << 256), "064x")


def initialized_ticks_from_bitmap(
    word_position: int,
    bitmap: int,
    tick_spacing: int,
) -> tuple[int, ...]:
    """
    Decode initialized tick indices from one bitmap word.
    """
    _require_int("word_position", word_position)
    _require_int("bitmap", bitmap)
    _validate_tick_spacing(tick_spacing)

    if not MIN_INT16 <= word_position <= MAX_INT16:
        raise PoolStateError("Bitmap word position exceeds int16")

    if not 0 <= bitmap <= MAX_UINT256:
        raise PoolStateError("Bitmap must fit uint256")

    ticks = []
    remaining = bitmap

    while remaining:
        least_significant_bit = remaining & -remaining
        bit_position = least_significant_bit.bit_length() - 1

        compressed = (word_position << 8) + bit_position
        tick = compressed * tick_spacing

        if MIN_TICK <= tick <= MAX_TICK:
            ticks.append(tick)

        remaining ^= least_significant_bit

    return tuple(ticks)


async def read_uniswap_v4_tick_bitmaps(
    rpc,
    state_view_address: str,
    pool_id: str,
    word_positions: Iterable[int],
    block_number: int,
    max_concurrency: int = DEFAULT_RPC_CONCURRENCY,
) -> dict[int, int]:
    """
    Read selected V4 tick bitmap words at one exact block.

    StateView:
        getTickBitmap(bytes32,int16) -> uint256
    """
    _validate_state_view(state_view_address)
    _validate_pool_id(pool_id)
    _validate_block_number(block_number)
    _validate_concurrency(max_concurrency)

    positions = list(word_positions)

    for position in positions:
        _require_int("word_position", position)

        if not MIN_INT16 <= position <= MAX_INT16:
            raise PoolStateError(
                "Bitmap word position exceeds int16"
            )

    positions = sorted(set(positions))

    if len(positions) > MAX_BITMAP_WORDS_PER_READ:
        raise PoolStateError(
            "Too many bitmap words requested in one read"
        )

    semaphore = asyncio.Semaphore(max_concurrency)
    block_tag = hex(block_number)

    async def read_one(position: int) -> tuple[int, int]:
        calldata = encode_call(
            "getTickBitmap(bytes32,int16)",
            pool_id[2:],
            encode_signed_int_arg(position, 16),
        )

        async with semaphore:
            result = await rpc.call(
                "eth_call",
                [
                    {
                        "to": state_view_address,
                        "data": calldata,
                    },
                    block_tag,
                ],
            )

        _decode_rpc_words(
            result,
            1,
            "getTickBitmap",
        )

        bitmap = decode_uint(result, 0)

        if bitmap > MAX_UINT256:
            raise PoolStateError(
                "StateView bitmap exceeds uint256"
            )

        return position, bitmap

    results = await asyncio.gather(
        *(read_one(position) for position in positions)
    )

    return dict(results)


async def read_uniswap_v4_tick_liquidity(
    rpc,
    state_view_address: str,
    pool_id: str,
    ticks: Iterable[int],
    tick_spacing: int,
    block_number: int,
    max_concurrency: int = DEFAULT_RPC_CONCURRENCY,
) -> dict[int, tuple[int, int]]:
    """
    Read initialized tick liquidity at one exact block.

    StateView:
        getTickLiquidity(bytes32,int24)
        -> (uint128 liquidityGross, int128 liquidityNet)
    """
    _validate_state_view(state_view_address)
    _validate_pool_id(pool_id)
    _validate_block_number(block_number)
    _validate_tick_spacing(tick_spacing)
    _validate_concurrency(max_concurrency)

    requested_ticks = list(ticks)

    for tick in requested_ticks:
        _validate_tick(tick)

        if tick % tick_spacing != 0:
            raise PoolStateError(
                "Tick is not aligned to the pool tick spacing"
            )

    requested_ticks = sorted(set(requested_ticks))

    if len(requested_ticks) > MAX_INITIALIZED_TICKS_PER_READ:
        raise PoolStateError(
            "Too many initialized ticks requested in one read"
        )

    semaphore = asyncio.Semaphore(max_concurrency)
    block_tag = hex(block_number)

    async def read_one(tick: int) -> tuple[int, tuple[int, int]]:
        calldata = encode_call(
            "getTickLiquidity(bytes32,int24)",
            pool_id[2:],
            encode_signed_int_arg(tick, 24),
        )

        async with semaphore:
            result = await rpc.call(
                "eth_call",
                [
                    {
                        "to": state_view_address,
                        "data": calldata,
                    },
                    block_tag,
                ],
            )

        _decode_rpc_words(
            result,
            2,
            "getTickLiquidity",
        )

        liquidity_gross = decode_uint(result, 0)
        liquidity_net = decode_int(result, 1, 128)

        if not 0 < liquidity_gross < (1 << 128):
            raise PoolStateError(
                "Invalid initialized tick liquidityGross"
            )

        if abs(liquidity_net) > liquidity_gross:
            raise PoolStateError(
                "Tick liquidityNet exceeds liquidityGross"
            )

        return tick, (liquidity_gross, liquidity_net)

    results = await asyncio.gather(
        *(read_one(tick) for tick in requested_ticks)
    )

    return dict(results)


async def read_uniswap_v4_tick_data(
    rpc,
    state_view_address: str,
    pool_id: str,
    word_positions: Iterable[int],
    tick_spacing: int,
    block_number: int,
    max_concurrency: int = DEFAULT_RPC_CONCURRENCY,
) -> UniswapV4TickData:
    """
    Read bitmap words and their initialized tick liquidity.

    All RPC calls use the same explicit block tag.
    """
    _validate_tick_spacing(tick_spacing)

    bitmaps = await read_uniswap_v4_tick_bitmaps(
        rpc=rpc,
        state_view_address=state_view_address,
        pool_id=pool_id,
        word_positions=word_positions,
        block_number=block_number,
        max_concurrency=max_concurrency,
    )

    initialized_ticks = []

    for word_position, bitmap in bitmaps.items():
        initialized_ticks.extend(
            initialized_ticks_from_bitmap(
                word_position,
                bitmap,
                tick_spacing,
            )
        )

    initialized_ticks = sorted(set(initialized_ticks))

    if len(initialized_ticks) > MAX_INITIALIZED_TICKS_PER_READ:
        raise PoolStateError(
            "Bitmap response contains too many initialized ticks"
        )

    tick_liquidity = await read_uniswap_v4_tick_liquidity(
        rpc=rpc,
        state_view_address=state_view_address,
        pool_id=pool_id,
        ticks=initialized_ticks,
        tick_spacing=tick_spacing,
        block_number=block_number,
        max_concurrency=max_concurrency,
    )

    return UniswapV4TickData(
        block_number=block_number,
        tick_spacing=tick_spacing,
        bitmaps=bitmaps,
        ticks=tick_liquidity,
    )
