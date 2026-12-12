"""Offline exact-input swap quoting for Base DEX pools.

Given a pool snapshot (from the pool monitor) this module computes what a swap
of a given size would return, including fees and, for concentrated liquidity,
crossing initialized ticks. It never touches the network.

Supported:
  * Uniswap V3, Aerodrome Slipstream, Uniswap V4 (static fee, no hooks):
    exact integer port of the pool swap loop (``swap_math``).
  * Aerodrome classic volatile (x*y=k) and stable (x^3*y + x*y^3 = k) pools.

Quotes are only as good as the snapshot: they are a prediction for the block the
state was read at, not an execution guarantee. A quote whose ``status`` is not
``COMPLETE`` must not be used as if the whole trade was filled.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Any

from .dex.swap_math import PIPS_DENOMINATOR, compute_swap_step_exact_in
from .dex.uniswap_v4_math import (
    MAX_SQRT_PRICE,
    MAX_TICK,
    MIN_SQRT_PRICE,
    MIN_TICK,
    get_sqrt_price_at_tick,
    get_tick_at_sqrt_price,
)

ZERO_ADDRESS = "0x" + "0" * 40
DYNAMIC_FEE_FLAG = 0x800000
E18 = 10**18

# Uniswap V4 ProtocolFeeLibrary.MAX_PROTOCOL_FEE (0.1%, in pips).
MAX_V4_PROTOCOL_FEE = 1_000

COMPLETE = "COMPLETE"
PRICE_LIMIT_REACHED = "PRICE_LIMIT_REACHED"
LIQUIDITY_EXHAUSTED = "LIQUIDITY_EXHAUSTED"
INSUFFICIENT_TICK_COVERAGE = "INSUFFICIENT_TICK_COVERAGE"


class QuoteError(RuntimeError):
    """The requested quote is invalid (bad input or inconsistent state)."""


class NotQuotable(QuoteError):
    """The pool snapshot cannot be quoted reliably; the message says why."""


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class QuoteResult:
    pool_key: str
    token_in: str
    token_out: str
    amount_in_requested: int
    amount_in_used: int      # input actually consumed, fee included
    amount_out: int
    fee_paid: int            # portion of amount_in_used paid as fee
    status: str
    ticks_crossed: int = 0
    steps: int = 0
    sqrt_price_after_x96: int | None = None
    tick_after: int | None = None
    liquidity_after: int | None = None

    @property
    def complete(self) -> bool:
        return self.status == COMPLETE and self.amount_in_used == self.amount_in_requested


# ---------------------------------------------------------------------------
# Concentrated liquidity (Uniswap V3 / Slipstream / Uniswap V4)
# ---------------------------------------------------------------------------

def v4_swap_fee_pips(protocol_fee: int, lp_fee: int, zero_for_one: bool) -> int:
    """Uniswap V4 swap fee: protocol fee and LP fee compounded.

    ``protocol_fee`` packs two 12-bit fees: low bits for zeroForOne, high bits
    for oneForZero (``ProtocolFeeLibrary.calculateSwapFee``). Each directional
    protocol fee is limited to ``MAX_V4_PROTOCOL_FEE``.
    """
    if (
        isinstance(protocol_fee, bool)
        or not isinstance(protocol_fee, int)
        or not 0 <= protocol_fee < (1 << 24)
    ):
        raise QuoteError("V4 protocol fee must be a valid uint24")

    fee_zero_for_one = protocol_fee & 0xFFF
    fee_one_for_zero = (protocol_fee >> 12) & 0xFFF

    if (
        fee_zero_for_one > MAX_V4_PROTOCOL_FEE
        or fee_one_for_zero > MAX_V4_PROTOCOL_FEE
    ):
        raise QuoteError("V4 directional protocol fee exceeds 1000 pips")

    direction = fee_zero_for_one if zero_for_one else fee_one_for_zero
    return direction + lp_fee - (direction * lp_fee) // PIPS_DENOMINATOR


@dataclass(frozen=True)
class ConcentratedPool:
    """Snapshot of a concentrated-liquidity pool, enough to simulate swaps.

    ``ticks`` maps each *known* initialized tick to its ``liquidityNet``.
    ``coverage_min_tick`` / ``coverage_max_tick`` delimit the inclusive tick
    window in which ``ticks`` is complete; beyond it liquidity is unknown and
    quotes stop rather than guess. ``None`` means the tick map is complete.
    """

    pool_key: str
    protocol: str
    pool_type: str
    token0: str
    token1: str
    sqrt_price_x96: int
    tick: int
    liquidity: int
    lp_fee_pips: int
    tick_spacing: int
    ticks: dict[int, int] = field(default_factory=dict)
    coverage_min_tick: int | None = None
    coverage_max_tick: int | None = None
    protocol_fee: int = 0  # Uniswap V4 packed protocol fee; 0 elsewhere

    def swap_fee_pips(self, zero_for_one: bool) -> int:
        if self.pool_type == "uniswap_v4":
            return v4_swap_fee_pips(self.protocol_fee, self.lp_fee_pips, zero_for_one)

        return self.lp_fee_pips


def _validate_pool(pool: ConcentratedPool) -> None:
    if (
        isinstance(pool.tick_spacing, bool)
        or not isinstance(pool.tick_spacing, int)
        or pool.tick_spacing <= 0
    ):
        raise QuoteError("tick spacing must be positive")

    if (
        isinstance(pool.tick, bool)
        or not isinstance(pool.tick, int)
        or not MIN_TICK <= pool.tick <= MAX_TICK
    ):
        raise QuoteError("pool tick out of range")

    if not MIN_SQRT_PRICE <= pool.sqrt_price_x96 < MAX_SQRT_PRICE:
        raise QuoteError("pool sqrt price out of range")

    if (
        isinstance(pool.liquidity, bool)
        or not isinstance(pool.liquidity, int)
        or pool.liquidity < 0
    ):
        raise QuoteError("pool liquidity cannot be negative")

    if (pool.coverage_min_tick is None) != (pool.coverage_max_tick is None):
        raise QuoteError("tick coverage bounds must both be present or absent")

    if pool.coverage_min_tick is not None:
        if (
            not isinstance(pool.coverage_min_tick, int)
            or isinstance(pool.coverage_min_tick, bool)
            or not isinstance(pool.coverage_max_tick, int)
            or isinstance(pool.coverage_max_tick, bool)
            or not pool.coverage_min_tick <= pool.tick <= pool.coverage_max_tick
        ):
            raise QuoteError("invalid tick coverage bounds")

    for tick, net in pool.ticks.items():
        if (
            isinstance(tick, bool)
            or not isinstance(tick, int)
            or not MIN_TICK <= tick <= MAX_TICK
            or tick % pool.tick_spacing != 0
            or isinstance(net, bool)
            or not isinstance(net, int)
            or not -(1 << 127) <= net < (1 << 127)
        ):
            raise QuoteError("invalid initialized tick data")
        if (
            pool.coverage_min_tick is not None
            and not pool.coverage_min_tick <= tick <= pool.coverage_max_tick
        ):
            raise QuoteError("initialized tick lies outside the known tick window")

    if not 0 <= pool.swap_fee_pips(True) < PIPS_DENOMINATOR:
        raise QuoteError("pool fee out of range")

    if not 0 <= pool.swap_fee_pips(False) < PIPS_DENOMINATOR:
        raise QuoteError("pool fee out of range")

    if pool.coverage_min_tick is not None and pool.coverage_max_tick is not None:
        if not pool.coverage_min_tick <= pool.tick <= pool.coverage_max_tick:
            raise QuoteError("current tick lies outside the known tick window")


def _next_boundary(
    pool: ConcentratedPool,
    sorted_ticks: list[int],
    tick: int,
    zero_for_one: bool,
) -> tuple[int, bool, bool]:
    """Return (boundary_tick, is_initialized_tick, is_coverage_edge).

    Mirrors ``nextInitializedTickWithinOneWord``: moving down finds the
    greatest initialized tick <= current; moving up the smallest > current.
    With no known tick in the direction, the boundary is the edge of the known
    window (the first tick whose liquidity change is unknown).
    """
    index = bisect_right(sorted_ticks, tick)

    if zero_for_one:
        if index > 0:
            return sorted_ticks[index - 1], True, False

        if pool.coverage_min_tick is None:
            return MIN_TICK, False, False

        edge = pool.coverage_min_tick - pool.tick_spacing
        return max(edge, MIN_TICK), False, edge > MIN_TICK

    if index < len(sorted_ticks):
        return sorted_ticks[index], True, False

    if pool.coverage_max_tick is None:
        return MAX_TICK, False, False

    edge = pool.coverage_max_tick + pool.tick_spacing
    return min(edge, MAX_TICK), False, edge < MAX_TICK


def quote_concentrated_exact_in(
    pool: ConcentratedPool,
    zero_for_one: bool,
    amount_in: int,
    sqrt_price_limit_x96: int | None = None,
) -> QuoteResult:
    """Simulate swapping ``amount_in`` of token0 (``zero_for_one``) or token1."""
    if isinstance(amount_in, bool) or not isinstance(amount_in, int) or amount_in < 0:
        raise QuoteError("amount_in must be a non-negative integer")

    _validate_pool(pool)

    token_in = pool.token0 if zero_for_one else pool.token1
    token_out = pool.token1 if zero_for_one else pool.token0
    fee_pips = pool.swap_fee_pips(zero_for_one)

    if sqrt_price_limit_x96 is None:
        limit = MIN_SQRT_PRICE + 1 if zero_for_one else MAX_SQRT_PRICE - 1
    else:
        limit = sqrt_price_limit_x96

        valid = (
            MIN_SQRT_PRICE < limit < pool.sqrt_price_x96
            if zero_for_one
            else pool.sqrt_price_x96 < limit < MAX_SQRT_PRICE
        )

        if not valid:
            raise QuoteError("sqrt price limit is not valid for this direction")

    sorted_ticks = sorted(pool.ticks)

    sqrt_price = pool.sqrt_price_x96
    tick = pool.tick
    liquidity = pool.liquidity
    remaining = amount_in
    amount_out = 0
    fee_total = 0
    crossed = 0
    steps = 0
    status = COMPLETE

    while remaining > 0 and sqrt_price != limit:
        boundary_tick, initialized, is_edge = _next_boundary(
            pool, sorted_ticks, tick, zero_for_one
        )

        sqrt_boundary = get_sqrt_price_at_tick(boundary_tick)
        target = (
            max(sqrt_boundary, limit) if zero_for_one else min(sqrt_boundary, limit)
        )

        step = compute_swap_step_exact_in(
            sqrt_price, target, liquidity, remaining, fee_pips
        )

        steps += 1
        consumed = step.amount_in + step.fee_amount

        if consumed > remaining:
            raise QuoteError("swap step consumed more than the remaining input")

        remaining -= consumed
        amount_out += step.amount_out
        fee_total += step.fee_amount
        sqrt_price = step.sqrt_price_next_x96

        if sqrt_price == sqrt_boundary:
            if is_edge or (not initialized and boundary_tick in (MIN_TICK, MAX_TICK)):
                # Reached the end of known (or possible) liquidity.
                tick = boundary_tick - 1 if zero_for_one else boundary_tick
                status = INSUFFICIENT_TICK_COVERAGE if is_edge else LIQUIDITY_EXHAUSTED
                break

            if initialized:
                net = pool.ticks[boundary_tick]
                liquidity += -net if zero_for_one else net

                if liquidity < 0:
                    raise QuoteError("tick crossing made liquidity negative")

                crossed += 1

            tick = boundary_tick - 1 if zero_for_one else boundary_tick
        else:
            tick = get_tick_at_sqrt_price(sqrt_price)

    if status == COMPLETE and remaining > 0:
        status = PRICE_LIMIT_REACHED

    return QuoteResult(
        pool_key=pool.pool_key,
        token_in=token_in,
        token_out=token_out,
        amount_in_requested=amount_in,
        amount_in_used=amount_in - remaining,
        amount_out=amount_out,
        fee_paid=fee_total,
        status=status,
        ticks_crossed=crossed,
        steps=steps,
        sqrt_price_after_x96=sqrt_price,
        tick_after=tick,
        liquidity_after=liquidity,
    )


# ---------------------------------------------------------------------------
# Aerodrome classic (constant product / stable curve)
# ---------------------------------------------------------------------------

def _stable_k(x: int, y: int, scale0: int, scale1: int) -> int:
    xs = (x * E18) // scale0
    ys = (y * E18) // scale1
    a = (xs * ys) // E18
    b = (xs * xs) // E18 + (ys * ys) // E18
    return (a * b) // E18


def _stable_f(x0: int, y: int) -> int:
    return (
        (x0 * (((y * y) // E18 * y) // E18)) // E18
        + (((((x0 * x0) // E18) * x0) // E18) * y) // E18
    )


def _stable_d(x0: int, y: int) -> int:
    return (3 * x0 * ((y * y) // E18)) // E18 + (((x0 * x0) // E18) * x0) // E18


def _stable_get_y(x0: int, xy: int, y: int) -> int:
    for _ in range(255):
        y_prev = y
        k = _stable_f(x0, y)
        derivative = _stable_d(x0, y)

        if derivative == 0:
            raise QuoteError("stable curve derivative is zero")

        if k < xy:
            y += ((xy - k) * E18) // derivative
        else:
            y -= ((k - xy) * E18) // derivative

        if abs(y - y_prev) <= 1:
            return y

    raise QuoteError("stable curve solver did not converge")


@dataclass(frozen=True)
class ConstantProductPool:
    """Aerodrome classic pool snapshot (volatile or stable), fee in bps (1e-4)."""

    pool_key: str
    protocol: str
    pool_type: str
    token0: str
    token1: str
    reserve0: int
    reserve1: int
    fee_bps: int
    stable: bool
    decimals0: int | None = None
    decimals1: int | None = None


def quote_constant_product_exact_in(
    pool: ConstantProductPool,
    zero_for_one: bool,
    amount_in: int,
) -> QuoteResult:
    """Port of Aerodrome ``Pool.getAmountOut`` (fee taken from the input)."""
    if isinstance(amount_in, bool) or not isinstance(amount_in, int) or amount_in < 0:
        raise QuoteError("amount_in must be a non-negative integer")

    if not 0 <= pool.fee_bps < 10_000:
        raise QuoteError("pool fee out of range")

    if pool.reserve0 <= 0 or pool.reserve1 <= 0:
        raise QuoteError("pool has no two-sided liquidity")

    token_in = pool.token0 if zero_for_one else pool.token1
    token_out = pool.token1 if zero_for_one else pool.token0
    reserve_in, reserve_out = (
        (pool.reserve0, pool.reserve1) if zero_for_one else (pool.reserve1, pool.reserve0)
    )

    fee = (amount_in * pool.fee_bps) // 10_000
    net_in = amount_in - fee

    if pool.stable:
        if pool.decimals0 is None or pool.decimals1 is None:
            raise QuoteError("stable pool quote requires token decimals")

        scale0, scale1 = 10**pool.decimals0, 10**pool.decimals1
        k = _stable_k(pool.reserve0, pool.reserve1, scale0, scale1)
        r0 = (pool.reserve0 * E18) // scale0
        r1 = (pool.reserve1 * E18) // scale1
        reserve_a, reserve_b = (r0, r1) if zero_for_one else (r1, r0)
        scale_in, scale_out = (scale0, scale1) if zero_for_one else (scale1, scale0)

        if net_in == 0:
            amount_out = 0
        else:
            scaled_in = (net_in * E18) // scale_in
            y = reserve_b - _stable_get_y(scaled_in + reserve_a, k, reserve_b)
            amount_out = (y * scale_out) // E18
    else:
        amount_out = (net_in * reserve_out) // (reserve_in + net_in)

    amount_out = max(0, min(amount_out, reserve_out - 1))

    return QuoteResult(
        pool_key=pool.pool_key,
        token_in=token_in,
        token_out=token_out,
        amount_in_requested=amount_in,
        amount_in_used=amount_in,
        amount_out=amount_out,
        fee_paid=fee,
        status=COMPLETE,
    )


# ---------------------------------------------------------------------------
# Uniform interface
# ---------------------------------------------------------------------------

QuotablePool = ConcentratedPool | ConstantProductPool


def quote_exact_in(pool: QuotablePool, token_in: str, amount_in: int) -> QuoteResult:
    token_in = token_in.lower()

    if token_in == pool.token0.lower():
        zero_for_one = True
    elif token_in == pool.token1.lower():
        zero_for_one = False
    else:
        raise QuoteError("token_in is not one of the pool's tokens")

    if isinstance(pool, ConcentratedPool):
        return quote_concentrated_exact_in(pool, zero_for_one, amount_in)

    return quote_constant_product_exact_in(pool, zero_for_one, amount_in)


def marginal_rate(pool: QuotablePool, token_in: str) -> float:
    """Approximate output per unit input for an infinitesimal trade (after fee).

    Used only to prune hopeless cycles; real profit always comes from
    ``quote_exact_in``. Returns 0.0 when the pool cannot trade.
    """
    token_in = token_in.lower()
    zero_for_one = token_in == pool.token0.lower()

    if isinstance(pool, ConcentratedPool):
        if pool.liquidity <= 0:
            return 0.0

        price = (pool.sqrt_price_x96 / (1 << 96)) ** 2  # token1 per token0 (raw units)
        fee = pool.swap_fee_pips(zero_for_one) / PIPS_DENOMINATOR
        rate = price if zero_for_one else 1.0 / price
        return rate * (1.0 - fee)

    reserve_in, reserve_out = (
        (pool.reserve0, pool.reserve1) if zero_for_one else (pool.reserve1, pool.reserve0)
    )

    if reserve_in <= 0 or reserve_out <= 0:
        return 0.0

    if not pool.stable:
        return reserve_out / reserve_in * (1.0 - pool.fee_bps / 10_000)

    probe = max(1, reserve_in // 1_000_000)

    try:
        result = quote_constant_product_exact_in(pool, zero_for_one, probe)
    except QuoteError:
        return 0.0

    return result.amount_out / probe if probe else 0.0


# ---------------------------------------------------------------------------
# Building pools from monitor report records
# ---------------------------------------------------------------------------

def _int(record: dict[str, Any], key: str) -> int | None:
    value = record.get(key)

    if value is None or isinstance(value, bool):
        return None

    if isinstance(value, int):
        return value

    # JSON reports should carry integers. Accept decimal strings for hand-edited
    # or CSV-derived reports, but never truncate a float into plausible state.
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value.strip()):
        return int(value)

    return None


def pool_from_record(record: dict[str, Any]) -> QuotablePool:
    """Build a quotable pool from one ``pool_activity.json`` entry.

    Raises ``NotQuotable`` with a stable reason string when the entry cannot be
    quoted safely (failed read, hooks, dynamic fee, no tick data, ...).
    """
    pool_type = record.get("pool_type")
    status = record.get("activity_status")
    token0 = record.get("token0")
    token1 = record.get("token1")

    if not isinstance(token0, str) or not isinstance(token1, str):
        raise NotQuotable("MISSING_TOKENS")

    token0, token1 = token0.lower(), token1.lower()

    if pool_type == "aerodrome_v2":
        if status not in ("RECENTLY ACTIVE", "LOW ACTIVITY", "POTENTIALLY DORMANT"):
            raise NotQuotable(f"V2_STATUS_{status}")

        reserve0, reserve1 = _int(record, "reserve0"), _int(record, "reserve1")
        fee = _int(record, "fee")
        stable = record.get("stable")

        if None in (reserve0, reserve1, fee) or not isinstance(stable, bool):
            raise NotQuotable("V2_INCOMPLETE_STATE")

        if stable and (
            _int(record, "token0_decimals") is None or _int(record, "token1_decimals") is None
        ):
            raise NotQuotable("STABLE_MISSING_DECIMALS")

        return ConstantProductPool(
            pool_key=str(record.get("pool_address")),
            protocol=str(record.get("protocol")),
            pool_type=pool_type,
            token0=token0,
            token1=token1,
            reserve0=reserve0,
            reserve1=reserve1,
            fee_bps=fee,
            stable=stable,
            decimals0=_int(record, "token0_decimals"),
            decimals1=_int(record, "token1_decimals"),
        )

    if pool_type not in ("uniswap_v3", "aerodrome_slipstream", "uniswap_v4"):
        raise NotQuotable("UNSUPPORTED_POOL_TYPE")

    if status != "STATE_AVAILABLE":
        raise NotQuotable(f"STATE_{status}")

    if pool_type == "uniswap_v4":
        hooks = record.get("hooks")

        if record.get("dynamic_fee") is not False:
            raise NotQuotable("V4_DYNAMIC_OR_UNKNOWN_FEE")

        if not isinstance(hooks, str) or hooks.lower() != ZERO_ADDRESS:
            raise NotQuotable("V4_HOOKS")

    if record.get("tick_data_status") != "READ_OK":
        raise NotQuotable(f"TICKS_{record.get('tick_data_status')}")

    sqrt_price = _int(record, "sqrt_price_x96")
    tick = _int(record, "tick")
    liquidity = _int(record, "active_liquidity")
    spacing = _int(record, "tick_spacing")
    cov_min = _int(record, "tick_coverage_min_tick")
    cov_max = _int(record, "tick_coverage_max_tick")

    if pool_type == "uniswap_v4":
        lp_fee = _int(record, "lp_fee")
        raw_protocol_fee = record.get("protocol_fee")

        # Monitor JSON emits this field as an integer. Do not coerce missing,
        # boolean, float, or string values into a plausible zero fee.
        if isinstance(raw_protocol_fee, bool) or not isinstance(raw_protocol_fee, int):
            raise NotQuotable("V4_PROTOCOL_FEE_MISSING_OR_INVALID")

        if not 0 <= raw_protocol_fee < (1 << 24):
            raise NotQuotable("V4_PROTOCOL_FEE_OUT_OF_RANGE")

        protocol_fee = raw_protocol_fee
        if (
            (protocol_fee & 0xFFF) > MAX_V4_PROTOCOL_FEE
            or ((protocol_fee >> 12) & 0xFFF) > MAX_V4_PROTOCOL_FEE
        ):
            raise NotQuotable("V4_PROTOCOL_FEE_OUT_OF_RANGE")
    else:
        lp_fee = _int(record, "fee")
        protocol_fee = 0

    if None in (sqrt_price, tick, liquidity, spacing, lp_fee, cov_min, cov_max):
        raise NotQuotable("CL_INCOMPLETE_STATE")

    ticks: dict[int, int] = {}

    for entry in record.get("tick_initialized_ticks") or []:
        entry_tick = _int(entry, "tick")
        net = _int(entry, "liquidity_net")

        if entry_tick is None or net is None:
            raise NotQuotable("CL_BAD_TICK_ENTRY")

        ticks[entry_tick] = net

    key = record.get("pool_id") if pool_type == "uniswap_v4" else record.get("pool_address")

    return ConcentratedPool(
        pool_key=str(key),
        protocol=str(record.get("protocol")),
        pool_type=pool_type,
        token0=token0,
        token1=token1,
        sqrt_price_x96=sqrt_price,
        tick=tick,
        liquidity=liquidity,
        lp_fee_pips=lp_fee,
        tick_spacing=spacing,
        ticks=ticks,
        coverage_min_tick=cov_min,
        coverage_max_tick=cov_max,
        protocol_fee=protocol_fee,
    )


def load_quotable_pools(
    records: list[dict[str, Any]],
) -> tuple[list[QuotablePool], dict[str, int]]:
    """Convert report entries to pools; count skipped entries by reason."""
    pools: list[QuotablePool] = []
    skipped: dict[str, int] = {}

    for record in records:
        try:
            pools.append(pool_from_record(record))
        except NotQuotable as exc:
            reason = str(exc)
            skipped[reason] = skipped.get(reason, 0) + 1

    return pools, skipped
