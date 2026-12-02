import random

import pytest

from basearb.arbitrage import (
    Hop,
    ScanStats,
    evaluate_cycle,
    find_cycles,
    optimize_cycle,
    scan_opportunities,
)
from basearb.dex.uniswap_v4_math import get_sqrt_price_at_tick
from basearb.quote import ConcentratedPool, ConstantProductPool, marginal_rate

E18 = 10**18
A, B, C = "0x" + "aa" * 20, "0x" + "bb" * 20, "0x" + "cc" * 20


def v2(key, t0, t1, r0, r1, fee=30):
    return ConstantProductPool(key, "Aerodrome", "aerodrome_v2", t0, t1, r0, r1, fee, False)


def brute_force_best(hops, max_in, points=4000):
    best = (0, 0)
    for i in range(1, points + 1):
        amount = max_in * i // points
        result = evaluate_cycle(hops, amount)
        if result and result.net_profit > best[0]:
            best = (result.net_profit, amount)
    return best


def two_pool_hops(p1, p2):
    return [Hop(p1, A, B), Hop(p2, B, A)]


def test_no_arbitrage_when_pools_agree():
    p1 = v2("p1", A, B, 1000 * E18, 1000 * E18)
    p2 = v2("p2", A, B, 5000 * E18, 5000 * E18)  # same price, different depth
    assert list(find_cycles([p1, p2], A, max_hops=2)) == []
    results, stats = scan_opportunities([p1, p2], A, 100 * E18)
    assert results == [] and stats.cycles_found == 0


def test_two_pool_arbitrage_found_and_optimum_matches_brute_force():
    cheap = v2("cheap", A, B, 1000 * E18, 2000 * E18)    # B is cheap here (2 B per A)
    dear = v2("dear", A, B, 1000 * E18, 1500 * E18)      # 1.5 B per A
    # Buy B where it is cheap?  Sell A into 'cheap' (get 2 B/A), buy A back from 'dear'.
    hops = two_pool_hops(cheap, dear)

    best = optimize_cycle(hops, 500 * E18)
    assert best is not None and best.net_profit > 0

    ref_profit, ref_amount = brute_force_best(hops, 500 * E18)
    assert best.net_profit >= ref_profit  # at least as good as 4000-point brute force
    assert abs(best.amount_in - ref_amount) <= 500 * E18 // 4000 * 2

    # Opposite direction of the same pair is not profitable.
    assert optimize_cycle(two_pool_hops(dear, cheap), 500 * E18) is None


def test_scan_ranks_by_net_profit_and_gas_can_kill_it():
    cheap = v2("cheap", A, B, 1000 * E18, 2000 * E18)
    dear = v2("dear", A, B, 1000 * E18, 1500 * E18)
    results, stats = scan_opportunities([cheap, dear], A, 500 * E18)
    assert len(results) == 1 and stats.profitable == 1
    top = results[0]
    assert [h.pool_key for h in top.hops] == ["cheap", "dear"]
    assert top.gross_profit == top.net_profit > 0
    assert top.hops[0].amount_out == top.hops[1].amount_in

    huge_gas = top.gross_profit + 1
    results, _ = scan_opportunities([cheap, dear], A, 500 * E18, gas_cost=huge_gas)
    assert results == []


def test_triangular_cycle():
    ab = v2("ab", A, B, 1000 * E18, 1000 * E18)
    bc = v2("bc", B, C, 1000 * E18, 1000 * E18)
    ca = v2("ca", C, A, 1000 * E18, 1300 * E18)  # C->A pays 1.3 (mispriced)
    results, stats = scan_opportunities([ab, bc, ca], A, 200 * E18, max_hops=3)
    assert results, "profitable triangle should be found"
    assert len(results[0].hops) == 3
    assert [h.token_in for h in results[0].hops] == [A, B, C]
    assert scan_opportunities([ab, bc, ca], A, 200 * E18, max_hops=2)[0] == []


def test_concentrated_pool_participates_in_cycle():
    cl = ConcentratedPool(
        "cl", "Uniswap", "uniswap_v3", A, B, get_sqrt_price_at_tick(6931), 6931,  # ~2 B per A
        10**21, 500, 10, {}, -100000, 100000)
    dear = v2("dear", A, B, 1000 * E18, 1500 * E18)
    results, _ = scan_opportunities([cl, dear], A, 100 * E18)
    assert results and results[0].hops[0].pool_type == "uniswap_v3"
    assert results[0].hops[0].ticks_crossed == 0


def test_cycle_stops_being_profitable_beyond_optimum_and_incomplete_fills_rejected():
    cheap = v2("cheap", A, B, 1000 * E18, 2000 * E18)
    dear = v2("dear", A, B, 1000 * E18, 1500 * E18)
    hops = two_pool_hops(cheap, dear)
    best = optimize_cycle(hops, 500 * E18)
    too_big = evaluate_cycle(hops, best.amount_in * 20)
    assert too_big is None or too_big.net_profit < best.net_profit

    thin = ConcentratedPool("thin", "U", "uniswap_v3", A, B, get_sqrt_price_at_tick(6931), 6931,
                            10**18, 500, 10, {}, -100, 100)  # tiny known window
    assert evaluate_cycle([Hop(thin, A, B), Hop(dear, B, A)], 10**30) is None


def test_pruning_is_sound_on_random_pools():
    """Any cycle pruned by the spot test must be unprofitable at every size."""
    rng = random.Random(7)
    for _ in range(25):
        pools = [
            v2(f"p{i}", A, B, rng.randint(50, 5000) * E18, rng.randint(50, 5000) * E18, fee=rng.choice([5, 30, 100]))
            for i in range(3)
        ]
        kept = {tuple(h.pool.pool_key for h in cyc) for cyc in find_cycles(pools, A, 2)}
        for p1 in pools:
            for p2 in pools:
                if p1 is p2:
                    continue
                key = (p1.pool_key, p2.pool_key)
                hops = two_pool_hops(p1, p2)
                profit, _ = brute_force_best(hops, 5000 * E18, points=300)
                if key not in kept:
                    assert profit == 0, f"pruned profitable cycle {key}"
                else:
                    assert marginal_rate(p1, A) * marginal_rate(p2, B) > 1.0


def test_optimizer_matches_brute_force_on_random_pools():
    rng = random.Random(11)
    for _ in range(15):
        p1 = v2("p1", A, B, rng.randint(100, 3000) * E18, rng.randint(100, 3000) * E18)
        p2 = v2("p2", A, B, rng.randint(100, 3000) * E18, rng.randint(100, 3000) * E18)
        for hops in (two_pool_hops(p1, p2), two_pool_hops(p2, p1)):
            ref_profit, _ = brute_force_best(hops, 2000 * E18, points=2000)
            best = optimize_cycle(hops, 2000 * E18)
            got = best.net_profit if best else 0
            assert got >= ref_profit  # never worse than the coarse brute force

            if best is None:
                continue

            # Local optimality: nothing in a dense neighbourhood beats it
            # (tolerance covers integer rounding of a few raw units).
            lo, hi = max(1, best.amount_in // 2), best.amount_in * 3 // 2
            for i in range(601):
                neighbour = evaluate_cycle(hops, lo + (hi - lo) * i // 600)
                if neighbour:
                    assert neighbour.net_profit <= best.net_profit + best.net_profit // 10**8 + 10


def test_max_cycles_truncates_enumeration():
    pools = [v2(f"p{i}", A, B, 1000 * E18, (1000 + 50 * i) * E18) for i in range(6)]
    stats = ScanStats()
    cycles = list(find_cycles(pools, A, 2, max_cycles=3, stats=stats))
    assert len(cycles) == 3 and stats.truncated
    assert not ScanStats().truncated


def test_validation():
    with pytest.raises(ValueError):
        list(find_cycles([], A, max_hops=1))
    with pytest.raises(ValueError):
        optimize_cycle([], 0)
    with pytest.raises(ValueError):
        optimize_cycle([], 10, grid_points=2)
    assert evaluate_cycle([], 0) is None
