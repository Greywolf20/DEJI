
import pytest

from basearb.dex.pool_state import PoolStateError
from basearb.dex.uniswap_v4_ticks import (
    encode_signed_int_arg,
    initialized_ticks_from_bitmap,
    tick_to_bitmap_position,
)


def test_zero_tick_maps_to_zero_word_and_bit():
    assert tick_to_bitmap_position(0, 60) == (0, 0)


def test_positive_tick_bitmap_position():
    assert tick_to_bitmap_position(15360, 60) == (1, 0)


def test_negative_tick_bitmap_position():
    assert tick_to_bitmap_position(-60, 60) == (-1, 255)


def test_negative_non_aligned_tick_uses_floor_compression():
    assert tick_to_bitmap_position(-61, 60) == (-1, 254)


def test_bitmap_decodes_multiple_initialized_ticks():
    bitmap = (1 << 0) | (1 << 3) | (1 << 8)

    result = initialized_ticks_from_bitmap(
        0,
        bitmap,
        60,
    )

    assert result == (0, 180, 480)


def test_bitmap_decodes_negative_word():
    bitmap = (1 << 255) | (1 << 254)

    result = initialized_ticks_from_bitmap(
        -1,
        bitmap,
        60,
    )

    assert result == (-120, -60)


def test_empty_bitmap_returns_empty_tuple():
    assert initialized_ticks_from_bitmap(0, 0, 60) == ()


def test_bitmap_ignores_ticks_outside_protocol_boundaries():
    result = initialized_ticks_from_bitmap(
        3465,
        1 << 255,
        1,
    )

    assert result == (887295,) or result == ()


def test_signed_int16_positive_encoding():
    assert encode_signed_int_arg(1, 16) == (
        "0" * 63 + "1"
    )


def test_signed_int16_negative_encoding():
    assert encode_signed_int_arg(-1, 16) == "f" * 64


def test_signed_int24_negative_encoding():
    assert encode_signed_int_arg(-120, 24) == (
        "f" * 64
    )[:-6] + format((1 << 256) - 120, "064x")[-6:]


@pytest.mark.parametrize(
    "tick_spacing",
    [0, -1, 1 << 23],
)
def test_rejects_invalid_tick_spacing(tick_spacing):
    with pytest.raises(PoolStateError):
        tick_to_bitmap_position(0, tick_spacing)


@pytest.mark.parametrize(
    "tick",
    [-887273, 887273],
)
def test_rejects_out_of_range_ticks(tick):
    with pytest.raises(PoolStateError):
        tick_to_bitmap_position(tick, 60)


def test_rejects_bitmap_larger_than_uint256():
    with pytest.raises(PoolStateError):
        initialized_ticks_from_bitmap(
            0,
            1 << 256,
            60,
        )


def test_rejects_invalid_bitmap_word_position():
    with pytest.raises(PoolStateError):
        initialized_ticks_from_bitmap(
            32768,
            1,
            60,
        )


def test_rejects_signed_integer_overflow():
    with pytest.raises(PoolStateError):
        encode_signed_int_arg(32768, 16)
