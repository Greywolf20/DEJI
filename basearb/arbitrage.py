"""Paper-only cycle arbitrage search over a set of pool snapshots.

A *cycle* starts and ends in the same token (e.g. WETH -> USDC -> WETH across two
pools, or a 3-hop triangle). For each cycle this module finds the input size that
maximises profit using exact quotes (``basearb.quote``), then ranks the results.

What this is not: an execution engine. Results describe a *snapshot* of every
pool read at one block. They are gross of anything that happens after that block
(other searchers, price moves, reverts) and of gas unless a gas cost is supplied.
Nothing here signs or sends transactions.
"""
from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from .quote import (
    QuotablePool,
    QuoteError,
    marginal_rate,
    quote_exact_in,
)

# Spot product must exceed 1 by more than this to be worth optimising; guards
# against float noise on the (conservative) pruning check.
SPOT_EPSILON = 1e-12
DEFAULT_GRID_POINTS = 64
MAX_REFINE_ITERATIONS = 200


@dataclass(frozen=True)
class Hop:
    pool: QuotablePool
    token_in: str
    token_out: str


@dataclass(frozen=True)
class HopQuote:
    pool_key: str
    protocol: str
    pool_type: str
    token_in: str
    token_out: str
    amount_in: int
    amount_out: int
    fee_paid: int
    ticks_crossed: int


@dataclass(frozen=True)
class CycleResult:
    start_token: str
    amount_in: int
    amount_out: int
    gross_profit: int
    net_profit: int          # gross_profit minus the supplied gas cost
    hops: tuple[HopQuote, ...]

    @property
    def profit_bps(self) -> float:
        return self.net_profit / self.amount_in * 10_000 if self.amount_in else 0.0


@dataclass
class ScanStats:
    pools: int = 0
    cycles_found: int = 0          # simple cycles with spot product > 1
    cycles_optimised: int = 0
    profitable: int = 0
    truncated: bool = False        # hit max_cycles before enumeration finished


# ---------------------------------------------------------------------------
# Enumeration
# ---------------------------------------------------------------------------

def _build_graph(pools: Sequence[QuotablePool]) -> dict[str, list[tuple[QuotablePool, str]]]:
    graph: dict[str, list[tuple[QuotablePool, str]]] = {}

    for pool in pools:
        token0, token1 = pool.token0.lower(), pool.token1.lower()

        if token0 == token1:
            continue

        graph.setdefault(token0, []).append((pool, token1))
        graph.setdefault(token1, []).append((pool, token0))

    return graph


def find_cycles(
    pools: Sequence[QuotablePool],
    start_token: str,
    max_hops: int = 3,
    max_cycles: int = 50_000,
    stats: ScanStats | None = None,
) -> Iterator[list[Hop]]:
    """Yield simple cycles from ``start_token`` whose *spot* rate product exceeds 1.

    With concave AMM curves, a cycle whose marginal product is <= 1 cannot be
    profitable at any size, so such cycles are pruned without quoting. A pool is
    used at most once per cycle and intermediate tokens never repeat.
    """
    if not 2 <= max_hops <= 4:
        raise ValueError("max_hops must be between 2 and 4")

    start = start_token.lower()
    graph = _build_graph(pools)
    found = 0
    truncated = False

    def walk(
        token: str,
        path: list[Hop],
        used: set[str],
        seen_tokens: set[str],
        product: float,
    ) -> Iterator[list[Hop]]:
        nonlocal found, truncated

        for pool, other in graph.get(token, []):
            if truncated:
                return

            key = pool.pool_key

            if key in used:
                continue

            rate = marginal_rate(pool, token)

            if rate <= 0.0:
                continue

            hop = Hop(pool, token, other)
            new_product = product * rate

            if other == start:
                if len(path) + 1 >= 2 and new_product > 1.0 + SPOT_EPSILON:
                    if found >= max_cycles:
                        truncated = True

                        if stats is not None:
                            stats.truncated = True

                        return

                    found += 1

                    if stats is not None:
                        stats.cycles_found += 1

                    yield [*path, hop]

                continue

            if len(path) + 1 >= max_hops or other in seen_tokens:
                continue

            yield from walk(
                other,
                [*path, hop],
                used | {key},
                seen_tokens | {other},
                new_product,
            )

    yield from walk(start, [], set(), {start}, 1.0)


# ---------------------------------------------------------------------------
# Evaluation and sizing
# ---------------------------------------------------------------------------

def evaluate_cycle(
    hops: Sequence[Hop],
    amount_in: int,
    gas_cost: int = 0,
) -> CycleResult | None:
    """Quote ``amount_in`` around the cycle; None unless every hop fills fully."""
    if isinstance(gas_cost, bool) or not isinstance(gas_cost, int) or gas_cost < 0:
        raise ValueError("gas_cost must be a non-negative integer")

    if amount_in <= 0:
        return None

    amount = amount_in
    quotes: list[HopQuote] = []

    for hop in hops:
        try:
            quote = quote_exact_in(hop.pool, hop.token_in, amount)
        except QuoteError:
            return None

        if not quote.complete or quote.amount_out <= 0:
            return None

        quotes.append(
            HopQuote(
                pool_key=hop.pool.pool_key,
                protocol=hop.pool.protocol,
                pool_type=hop.pool.pool_type,
                token_in=hop.token_in,
                token_out=hop.token_out,
                amount_in=amount,
                amount_out=quote.amount_out,
                fee_paid=quote.fee_paid,
                ticks_crossed=quote.ticks_crossed,
            )
        )
        amount = quote.amount_out

    gross = amount - amount_in

    return CycleResult(
        start_token=hops[0].token_in,
        amount_in=amount_in,
        amount_out=amount,
        gross_profit=gross,
        net_profit=gross - gas_cost,
        hops=tuple(quotes),
    )


def optimize_cycle(
    hops: Sequence[Hop],
    max_amount_in: int,
    gas_cost: int = 0,
    grid_points: int = DEFAULT_GRID_POINTS,
) -> CycleResult | None:
    """Find the input size (<= max_amount_in) that maximises net profit.

    Coarse geometric grid to find the profitable region, then ternary search on
    integers around the best grid point. Profit through AMM hops is unimodal in
    the input size, so this converges on the optimum; per-step rounding can only
    move the answer by a few raw units. Returns None if no size is profitable.
    """
    if (
        isinstance(max_amount_in, bool)
        or not isinstance(max_amount_in, int)
        or max_amount_in < 1
    ):
        raise ValueError("max_amount_in must be at least 1")

    if isinstance(gas_cost, bool) or not isinstance(gas_cost, int) or gas_cost < 0:
        raise ValueError("gas_cost must be a non-negative integer")

    if grid_points < 3:
        raise ValueError("grid_points must be at least 3")

    cache: dict[int, CycleResult | None] = {}

    def result_at(amount: int) -> CycleResult | None:
        if amount not in cache:
            cache[amount] = evaluate_cycle(hops, amount, gas_cost)

        return cache[amount]

    def score(amount: int) -> int | None:
        result = result_at(amount)
        return None if result is None else result.net_profit

    ratio = max_amount_in ** (1.0 / (grid_points - 1)) if max_amount_in > 1 else 1.0
    grid = sorted({max(1, min(max_amount_in, round(ratio**i))) for i in range(grid_points)})

    if grid[-1] != max_amount_in:
        grid.append(max_amount_in)

    scores = [(score(amount), amount) for amount in grid]
    valid = [(s, a) for s, a in scores if s is not None]

    if not valid:
        return None

    best_score, best_amount = max(valid)
    index = grid.index(best_amount)
    low = grid[max(0, index - 1)]
    high = grid[min(len(grid) - 1, index + 1)]

    for _ in range(MAX_REFINE_ITERATIONS):
        if high - low <= 2:
            break

        third = (high - low) // 3
        m1, m2 = low + third, high - third
        s1, s2 = score(m1), score(m2)
        v1 = s1 if s1 is not None else -(1 << 255)
        v2 = s2 if s2 is not None else -(1 << 255)

        if v1 < v2:
            low = m1
        else:
            high = m2

    candidates = [a for a in range(low, high + 1) if a >= 1]
    best = max(
        (a for a in candidates + [best_amount] if score(a) is not None),
        key=lambda a: score(a),
    )
    result = result_at(best)

    if result is None or result.net_profit <= 0:
        return None

    return result


def scan_opportunities(
    pools: Sequence[QuotablePool],
    start_token: str,
    max_amount_in: int,
    max_hops: int = 3,
    gas_cost: int = 0,
    min_net_profit: int = 1,
    max_cycles: int = 50_000,
) -> tuple[list[CycleResult], ScanStats]:
    """Find profitable cycles from ``start_token``, best net profit first."""
    if (
        isinstance(max_cycles, bool)
        or not isinstance(max_cycles, int)
        or max_cycles < 1
    ):
        raise ValueError("max_cycles must be a positive integer")

    if (
        isinstance(min_net_profit, bool)
        or not isinstance(min_net_profit, int)
        or min_net_profit < 0
    ):
        raise ValueError("min_net_profit must be a non-negative integer")

    stats = ScanStats(pools=len(pools))
    results: list[CycleResult] = []

    for hops in find_cycles(pools, start_token, max_hops, max_cycles, stats):
        stats.cycles_optimised += 1
        result = optimize_cycle(hops, max_amount_in, gas_cost)

        if result is not None and result.net_profit >= min_net_profit:
            results.append(result)

    stats.profitable = len(results)
    results.sort(key=lambda r: r.net_profit, reverse=True)

    return results, stats
