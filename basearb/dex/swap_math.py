"""Exact integer swap-step math for Uniswap V3 / V4 style concentrated liquidity.

Ports the semantics of Uniswap's ``SqrtPriceMath.getNextSqrtPriceFrom*`` and
``SwapMath.computeSwapStep`` (exact-input only). Aerodrome Slipstream uses the
same step math. Python integers are unbounded, so the places where Solidity
checks for uint256 overflow are emulated explicitly to keep identical rounding.

Everything is pure and offline: no RPC, no signing.
"""
from __future__ import annotations

from dataclasses import dataclass

from .pool_state import PoolStateError
from .uniswap_v4_math import (
    MAX_UINT128,
    MAX_UINT160,
    Q96,
    div_rounding_up,
    get_amount0_delta,
    get_amount1_delta,
    mul_div,
    mul_div_rounding_up,
)

MAX_UINT256 = (1 << 256) - 1
PIPS_DENOMINATOR = 1_000_000


@dataclass(frozen=True)
class SwapStep:
    sqrt_price_next_x96: int
    amount_in: int
    amount_out: int
    fee_amount: int


def _check_price_and_liquidity(sqrt_price_x96: int, liquidity: int) -> None:
    if not 0 < sqrt_price_x96 <= MAX_UINT160:
        raise PoolStateError("sqrt price must be in (0, 2**160)")

    if not 0 < liquidity <= MAX_UINT128:
        raise PoolStateError("liquidity must be in (0, 2**128)")


def next_sqrt_price_from_amount0_rounding_up(
    sqrt_price_x96: int,
    liquidity: int,
    amount: int,
    add: bool,
) -> int:
    """Price after adding/removing ``amount`` of token0, rounded up."""
    if amount == 0:
        return sqrt_price_x96

    numerator1 = liquidity << 96

    if add:
        product = amount * sqrt_price_x96

        if product <= MAX_UINT256:
            denominator = numerator1 + product

            if denominator <= MAX_UINT256 and denominator >= numerator1:
                return mul_div_rounding_up(numerator1, sqrt_price_x96, denominator)

        return div_rounding_up(numerator1, numerator1 // sqrt_price_x96 + amount)

    product = amount * sqrt_price_x96

    if product > MAX_UINT256 or numerator1 <= product:
        raise PoolStateError("insufficient liquidity for requested token0 output")

    return mul_div_rounding_up(numerator1, sqrt_price_x96, numerator1 - product)


def next_sqrt_price_from_amount1_rounding_down(
    sqrt_price_x96: int,
    liquidity: int,
    amount: int,
    add: bool,
) -> int:
    """Price after adding/removing ``amount`` of token1, rounded down."""
    if add:
        if amount <= MAX_UINT160:
            quotient = (amount << 96) // liquidity
        else:
            quotient = mul_div(amount, Q96, liquidity)

        return sqrt_price_x96 + quotient

    if amount <= MAX_UINT160:
        quotient = div_rounding_up(amount << 96, liquidity)
    else:
        quotient = mul_div_rounding_up(amount, Q96, liquidity)

    if sqrt_price_x96 <= quotient:
        raise PoolStateError("insufficient liquidity for requested token1 output")

    return sqrt_price_x96 - quotient


def next_sqrt_price_from_input(
    sqrt_price_x96: int,
    liquidity: int,
    amount_in: int,
    zero_for_one: bool,
) -> int:
    _check_price_and_liquidity(sqrt_price_x96, liquidity)

    if zero_for_one:
        return next_sqrt_price_from_amount0_rounding_up(
            sqrt_price_x96, liquidity, amount_in, True
        )

    return next_sqrt_price_from_amount1_rounding_down(
        sqrt_price_x96, liquidity, amount_in, True
    )


def compute_swap_step_exact_in(
    sqrt_price_current_x96: int,
    sqrt_price_target_x96: int,
    liquidity: int,
    amount_remaining: int,
    fee_pips: int,
) -> SwapStep:
    """One swap step toward ``sqrt_price_target_x96`` with exact-input semantics.

    ``liquidity`` may be zero (an empty price range): the price then jumps to
    the target with nothing traded, exactly as the pool contract behaves.
    """
    if amount_remaining < 0:
        raise PoolStateError("amount_remaining must be non-negative (exact input)")

    if not 0 <= fee_pips < PIPS_DENOMINATOR:
        raise PoolStateError("fee must be in [0, 1_000_000)")

    if not 0 < sqrt_price_current_x96 <= MAX_UINT160:
        raise PoolStateError("current sqrt price out of range")

    if not 0 < sqrt_price_target_x96 <= MAX_UINT160:
        raise PoolStateError("target sqrt price out of range")

    if not 0 <= liquidity <= MAX_UINT128:
        raise PoolStateError("liquidity out of range")

    zero_for_one = sqrt_price_current_x96 >= sqrt_price_target_x96

    if liquidity == 0:
        return SwapStep(sqrt_price_target_x96, 0, 0, 0)

    amount_remaining_less_fee = mul_div(
        amount_remaining, PIPS_DENOMINATOR - fee_pips, PIPS_DENOMINATOR
    )

    if zero_for_one:
        amount_in = get_amount0_delta(
            sqrt_price_target_x96, sqrt_price_current_x96, liquidity, True
        )
    else:
        amount_in = get_amount1_delta(
            sqrt_price_current_x96, sqrt_price_target_x96, liquidity, True
        )

    if amount_remaining_less_fee >= amount_in:
        sqrt_price_next = sqrt_price_target_x96
    else:
        sqrt_price_next = next_sqrt_price_from_input(
            sqrt_price_current_x96, liquidity, amount_remaining_less_fee, zero_for_one
        )

    reached_target = sqrt_price_next == sqrt_price_target_x96

    if zero_for_one:
        if not reached_target:
            amount_in = get_amount0_delta(
                sqrt_price_next, sqrt_price_current_x96, liquidity, True
            )

        amount_out = get_amount1_delta(
            sqrt_price_next, sqrt_price_current_x96, liquidity, False
        )
    else:
        if not reached_target:
            amount_in = get_amount1_delta(
                sqrt_price_current_x96, sqrt_price_next, liquidity, True
            )

        amount_out = get_amount0_delta(
            sqrt_price_current_x96, sqrt_price_next, liquidity, False
        )

    if not reached_target:
        # Target not reached: all remaining input is consumed; the part that
        # is not swapped input is the fee.
        fee_amount = amount_remaining - amount_in
    else:
        fee_amount = mul_div_rounding_up(
            amount_in, fee_pips, PIPS_DENOMINATOR - fee_pips
        )

    return SwapStep(sqrt_price_next, amount_in, amount_out, fee_amount)
