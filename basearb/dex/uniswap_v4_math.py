
from __future__ import annotations

from .pool_state import PoolStateError

# Uniswap V4 fixed-point constants.
Q96 = 1 << 96
Q128 = 1 << 128
Q192 = 1 << 192

MIN_TICK = -887272
MAX_TICK = 887272

MIN_SQRT_PRICE = 4295128739
MAX_SQRT_PRICE = 1461446703485210103287273052203988822378723970342

MAX_UINT128 = (1 << 128) - 1
MAX_UINT160 = (1 << 160) - 1


# Q128.128 multipliers from Uniswap V4 TickMath.
_TICK_MULTIPLIERS = (
    0xfffcb933bd6fad37aa2d162d1a594001,
    0xfff97272373d413259a46990580e213a,
    0xfff2e50f5f656932ef12357cf3c7fdcc,
    0xffe5caca7e10e4e61c3624eaa0941cd0,
    0xffcb9843d60f6159c9db58835c926644,
    0xff973b41fa98c081472e6896dfb254c0,
    0xff2ea16466c96a3843ec78b326b52861,
    0xfe5dee046a99a2a811c461f1969c3053,
    0xfcbe86c7900a88aedcffc83b479aa3a4,
    0xf987a7253ac413176f2b074cf7815e54,
    0xf3392b0822b70005940c7a398e4b70f3,
    0xe7159475a2c29b7443b29c7fa6e889d9,
    0xd097f3bdfd2022b8845ad8f792aa5825,
    0xa9f746462d870fdf8a65dc1f90e061e5,
    0x70d869a156d2a1b890bb3df62baf32f7,
    0x31be135f97d08fd981231505542fcfa6,
    0x9aa508b5b7a84e1c677de54f3e99bc9,
    0x5d6af8dedb81196699c329225ee604,
    0x2216e584f5fa1ea926041bedfe98,
    0x48a170391f7dc42444e8fa2,
)


def _require_int(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PoolStateError(f"{name} must be an integer")


def mul_div(a: int, b: int, denominator: int) -> int:
    """Return floor(a * b / denominator) using arbitrary-precision integers."""
    _require_int("a", a)
    _require_int("b", b)
    _require_int("denominator", denominator)

    if a < 0 or b < 0:
        raise PoolStateError("Multiplication inputs cannot be negative")

    if denominator <= 0:
        raise PoolStateError("Denominator must be positive")

    return (a * b) // denominator


def mul_div_rounding_up(a: int, b: int, denominator: int) -> int:
    """Return ceil(a * b / denominator)."""
    _require_int("a", a)
    _require_int("b", b)
    _require_int("denominator", denominator)

    if a < 0 or b < 0:
        raise PoolStateError("Multiplication inputs cannot be negative")

    if denominator <= 0:
        raise PoolStateError("Denominator must be positive")

    product = a * b
    return (product + denominator - 1) // denominator


def div_rounding_up(numerator: int, denominator: int) -> int:
    """Return ceil(numerator / denominator)."""
    _require_int("numerator", numerator)
    _require_int("denominator", denominator)

    if numerator < 0:
        raise PoolStateError("Numerator cannot be negative")

    if denominator <= 0:
        raise PoolStateError("Denominator must be positive")

    return (numerator + denominator - 1) // denominator


def get_sqrt_price_at_tick(tick: int) -> int:
    """
    Return sqrt(1.0001 ** tick) as a Q64.96 integer.

    Uses the integer multiplier algorithm from Uniswap V4 TickMath.
    The final Q128.128 -> Q128.96 conversion rounds upward.
    """
    _require_int("tick", tick)

    if not MIN_TICK <= tick <= MAX_TICK:
        raise PoolStateError("Tick is outside the Uniswap V4 range")

    abs_tick = abs(tick)

    ratio = (
        _TICK_MULTIPLIERS[0]
        if abs_tick & 1
        else Q128
    )

    for bit in range(1, len(_TICK_MULTIPLIERS)):
        if abs_tick & (1 << bit):
            ratio = (ratio * _TICK_MULTIPLIERS[bit]) >> 128

    if tick > 0:
        ratio = ((1 << 256) - 1) // ratio

    # Round up when shifting from Q128.128 to Q64.96.
    sqrt_price_x96 = (ratio >> 32) + (
        1 if ratio & ((1 << 32) - 1) else 0
    )

    if not 0 < sqrt_price_x96 <= MAX_UINT160:
        raise PoolStateError("Calculated sqrt price exceeds uint160")

    return sqrt_price_x96


def get_tick_at_sqrt_price(sqrt_price_x96: int) -> int:
    """
    Return the greatest tick whose sqrt price is <= the supplied price.

    Binary search preserves the exact integer boundary behavior of
    Uniswap TickMath without floating-point logarithms.
    """
    _require_int("sqrt_price_x96", sqrt_price_x96)

    if not MIN_SQRT_PRICE <= sqrt_price_x96 < MAX_SQRT_PRICE:
        raise PoolStateError("Sqrt price is outside the Uniswap V4 range")

    low = MIN_TICK
    high = MAX_TICK

    while low < high:
        mid = (low + high + 1) // 2

        if get_sqrt_price_at_tick(mid) <= sqrt_price_x96:
            low = mid
        else:
            high = mid - 1

    return low


def _validate_amount_inputs(
    sqrt_price_a_x96: int,
    sqrt_price_b_x96: int,
    liquidity: int,
) -> tuple[int, int, int]:
    _require_int("sqrt_price_a_x96", sqrt_price_a_x96)
    _require_int("sqrt_price_b_x96", sqrt_price_b_x96)
    _require_int("liquidity", liquidity)

    if not 0 < sqrt_price_a_x96 <= MAX_UINT160:
        raise PoolStateError("First sqrt price is outside uint160 range")

    if not 0 < sqrt_price_b_x96 <= MAX_UINT160:
        raise PoolStateError("Second sqrt price is outside uint160 range")

    if not 0 <= liquidity <= MAX_UINT128:
        raise PoolStateError("Liquidity is outside uint128 range")

    if sqrt_price_a_x96 > sqrt_price_b_x96:
        sqrt_price_a_x96, sqrt_price_b_x96 = (
            sqrt_price_b_x96,
            sqrt_price_a_x96,
        )

    return sqrt_price_a_x96, sqrt_price_b_x96, liquidity


def get_amount0_delta(
    sqrt_price_a_x96: int,
    sqrt_price_b_x96: int,
    liquidity: int,
    round_up: bool,
) -> int:
    """
    Calculate token0 delta between two Q64.96 prices.

    round_up=True follows the conservative input-side rounding.
    round_up=False follows the output-side rounding.
    """
    if not isinstance(round_up, bool):
        raise PoolStateError("round_up must be a boolean")

    sqrt_a, sqrt_b, liquidity = _validate_amount_inputs(
        sqrt_price_a_x96,
        sqrt_price_b_x96,
        liquidity,
    )

    if liquidity == 0 or sqrt_a == sqrt_b:
        return 0

    numerator1 = liquidity << 96
    numerator2 = sqrt_b - sqrt_a

    if round_up:
        intermediate = mul_div_rounding_up(
            numerator1,
            numerator2,
            sqrt_b,
        )
        return div_rounding_up(intermediate, sqrt_a)

    intermediate = mul_div(
        numerator1,
        numerator2,
        sqrt_b,
    )
    return intermediate // sqrt_a


def get_amount1_delta(
    sqrt_price_a_x96: int,
    sqrt_price_b_x96: int,
    liquidity: int,
    round_up: bool,
) -> int:
    """
    Calculate token1 delta between two Q64.96 prices.

    round_up=True rounds the required amount upward.
    round_up=False rounds the amount downward.
    """
    if not isinstance(round_up, bool):
        raise PoolStateError("round_up must be a boolean")

    sqrt_a, sqrt_b, liquidity = _validate_amount_inputs(
        sqrt_price_a_x96,
        sqrt_price_b_x96,
        liquidity,
    )

    if liquidity == 0 or sqrt_a == sqrt_b:
        return 0

    numerator = liquidity * (sqrt_b - sqrt_a)

    if round_up:
        return mul_div_rounding_up(
            liquidity,
            sqrt_b - sqrt_a,
            Q96,
        )

    return numerator // Q96
