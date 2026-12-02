from math import isqrt

import pytest

from basearb.dex.pool_state import PoolStateError
from basearb.dex.swap_math import (
    compute_swap_step_exact_in,
    next_sqrt_price_from_amount0_rounding_up,
    next_sqrt_price_from_amount1_rounding_down,
)

E18 = 10**18


def enc(r1, r0):
    """Uniswap test-suite encodePriceSqrt."""
    return isqrt((r1 << 192) // r0)


# Vectors from the Uniswap v3-core SwapMath spec.
def test_exact_in_capped_at_price_target_one_for_zero():
    step = compute_swap_step_exact_in(enc(1, 1), enc(101, 100), 2 * E18, E18, 600)
    assert step.amount_in == 9975124224178055
    assert step.fee_amount == 5988667735148
    assert step.amount_out == 9925619580021728
    assert step.sqrt_price_next_x96 == enc(101, 100)


def test_exact_in_fully_spent_one_for_zero():
    step = compute_swap_step_exact_in(enc(1, 1), enc(1000, 100), 2 * E18, E18, 600)
    assert step.amount_in == 999400000000000000
    assert step.fee_amount == 600000000000000
    assert step.amount_out == 666399946655997866
    assert step.amount_in + step.fee_amount == E18  # everything consumed
    assert step.sqrt_price_next_x96 < enc(1000, 100)


def test_zero_for_one_moves_price_down_and_consumes_input():
    step = compute_swap_step_exact_in(enc(1, 1), enc(1, 1000), 2 * E18, E18, 3000)
    assert step.sqrt_price_next_x96 < enc(1, 1)
    assert step.amount_in + step.fee_amount == E18


def test_empty_range_jumps_to_target_without_trading():
    step = compute_swap_step_exact_in(enc(1, 1), enc(2, 1), 0, E18, 3000)
    assert (step.amount_in, step.amount_out, step.fee_amount) == (0, 0, 0)
    assert step.sqrt_price_next_x96 == enc(2, 1)


def test_zero_amount_does_nothing():
    step = compute_swap_step_exact_in(enc(1, 1), enc(2, 1), E18, 0, 3000)
    assert (step.amount_in, step.amount_out, step.fee_amount) == (0, 0, 0)
    assert step.sqrt_price_next_x96 == enc(1, 1)


def test_validation():
    with pytest.raises(PoolStateError):
        compute_swap_step_exact_in(enc(1, 1), enc(2, 1), E18, -1, 3000)
    with pytest.raises(PoolStateError):
        compute_swap_step_exact_in(enc(1, 1), enc(2, 1), E18, 1, 1_000_000)
    with pytest.raises(PoolStateError):
        compute_swap_step_exact_in(0, enc(2, 1), E18, 1, 3000)


def test_next_price_rounding_directions():
    price, liq = enc(1, 1), 2 * E18
    # Adding token0 pushes price down and rounds up (price stays >= exact).
    assert next_sqrt_price_from_amount0_rounding_up(price, liq, E18, True) < price
    # Adding token1 pushes price up and rounds down.
    assert next_sqrt_price_from_amount1_rounding_down(price, liq, E18, True) > price
    # Removing more output than exists must fail, not wrap.
    with pytest.raises(PoolStateError):
        next_sqrt_price_from_amount1_rounding_down(price, 1, 10**40, False)
    with pytest.raises(PoolStateError):
        next_sqrt_price_from_amount0_rounding_up(price, 1, 10**40, False)
