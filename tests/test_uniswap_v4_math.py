
import pytest

from basearb.dex.pool_state import PoolStateError
from basearb.dex.uniswap_v4_math import (
    MAX_SQRT_PRICE,
    MAX_TICK,
    MIN_SQRT_PRICE,
    MIN_TICK,
    Q96,
    div_rounding_up,
    get_amount0_delta,
    get_amount1_delta,
    get_sqrt_price_at_tick,
    get_tick_at_sqrt_price,
    mul_div,
    mul_div_rounding_up,
)

# =========================================================
# TICK MATH
# =========================================================

def test_tick_zero_returns_q96():
    assert get_sqrt_price_at_tick(0) == Q96


@pytest.mark.parametrize(
    ("tick", "expected"),
    [
        (1, 79232123823359799118286999568),
        (-1, 79224201403219477170569942574),
        (0, Q96),
        (MIN_TICK, MIN_SQRT_PRICE),
        (MAX_TICK, MAX_SQRT_PRICE),
    ],
)
def test_tick_math_reference_vectors(tick, expected):
    assert get_sqrt_price_at_tick(tick) == expected


@pytest.mark.parametrize(
    "tick",
    [
        MIN_TICK,
        -500000,
        -100,
        -1,
        0,
        1,
        100,
        500000,
    ],
)
def test_tick_round_trip(tick):
    sqrt_price = get_sqrt_price_at_tick(tick)

    assert get_tick_at_sqrt_price(sqrt_price) == tick


def test_max_tick_sqrt_price_is_rejected_by_inverse():
    assert get_sqrt_price_at_tick(MAX_TICK) == MAX_SQRT_PRICE

    with pytest.raises(PoolStateError):
        get_tick_at_sqrt_price(MAX_SQRT_PRICE)


def test_tick_lookup_returns_lower_tick_between_boundaries():
    price_at_zero = get_sqrt_price_at_tick(0)

    assert get_tick_at_sqrt_price(price_at_zero + 1) == 0


@pytest.mark.parametrize(
    "tick",
    [MIN_TICK - 1, MAX_TICK + 1],
)
def test_rejects_out_of_range_tick(tick):
    with pytest.raises(PoolStateError):
        get_sqrt_price_at_tick(tick)


@pytest.mark.parametrize(
    "sqrt_price",
    [
        MIN_SQRT_PRICE - 1,
        MAX_SQRT_PRICE,
        0,
        -1,
    ],
)
def test_rejects_invalid_sqrt_price_for_tick_lookup(sqrt_price):
    with pytest.raises(PoolStateError):
        get_tick_at_sqrt_price(sqrt_price)


# =========================================================
# TOKEN0 AMOUNT DELTAS
# =========================================================

def test_amount0_delta_at_simple_prices():
    amount = get_amount0_delta(
        Q96,
        2 * Q96,
        1_000_000,
        False,
    )

    assert amount == 500_000


def test_amount0_delta_rounding_up():
    amount = get_amount0_delta(
        Q96,
        2 * Q96,
        1,
        True,
    )

    assert amount == 1


def test_amount0_delta_rounding_down():
    amount = get_amount0_delta(
        Q96,
        2 * Q96,
        1,
        False,
    )

    assert amount == 0


# =========================================================
# TOKEN1 AMOUNT DELTAS
# =========================================================

def test_amount1_delta_at_simple_prices():
    amount = get_amount1_delta(
        Q96,
        2 * Q96,
        1_000_000,
        False,
    )

    assert amount == 1_000_000


def test_amount1_delta_rounding_up():
    amount = get_amount1_delta(
        Q96,
        Q96 + 1,
        1,
        True,
    )

    assert amount == 1


def test_amount1_delta_rounding_down():
    amount = get_amount1_delta(
        Q96,
        Q96 + 1,
        1,
        False,
    )

    assert amount == 0


# =========================================================
# AMOUNT DELTA VALIDATION
# =========================================================

def test_amount_delta_is_independent_of_price_order():
    forward = get_amount1_delta(
        Q96,
        2 * Q96,
        1000,
        False,
    )

    reverse = get_amount1_delta(
        2 * Q96,
        Q96,
        1000,
        False,
    )

    assert forward == reverse


def test_zero_liquidity_returns_zero():
    assert get_amount0_delta(Q96, 2 * Q96, 0, True) == 0
    assert get_amount1_delta(Q96, 2 * Q96, 0, True) == 0


def test_equal_prices_return_zero():
    assert get_amount0_delta(Q96, Q96, 1000, True) == 0
    assert get_amount1_delta(Q96, Q96, 1000, True) == 0


@pytest.mark.parametrize(
    "liquidity",
    [-1, 1 << 128],
)
def test_rejects_invalid_liquidity(liquidity):
    with pytest.raises(PoolStateError):
        get_amount0_delta(Q96, 2 * Q96, liquidity, True)


def test_rejects_non_boolean_rounding_flag():
    with pytest.raises(PoolStateError):
        get_amount0_delta(Q96, 2 * Q96, 1000, 1)


# =========================================================
# FULL PRECISION INTEGER MATH
# =========================================================

def test_mul_div():
    assert mul_div(10, 10, 3) == 33


def test_mul_div_rounding_up():
    assert mul_div_rounding_up(10, 10, 3) == 34


def test_div_rounding_up():
    assert div_rounding_up(10, 3) == 4


def test_integer_math_handles_large_values():
    a = (1 << 200) + 123
    b = (1 << 180) + 456
    denominator = (1 << 100) + 789

    assert mul_div(a, b, denominator) == (
        a * b // denominator
    )


@pytest.mark.parametrize(
    ("function", "args"),
    [
        (mul_div, (1, 1, 0)),
        (mul_div_rounding_up, (1, 1, 0)),
        (div_rounding_up, (1, 0)),
    ],
)
def test_rejects_zero_denominator(function, args):
    with pytest.raises(PoolStateError):
        function(*args)
