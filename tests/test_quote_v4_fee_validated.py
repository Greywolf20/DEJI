import pytest

from basearb.dex.uniswap_v4_math import (
    MAX_TICK,
    MIN_TICK,
    get_amount0_delta,
    get_amount1_delta,
    get_sqrt_price_at_tick,
)
from basearb.quote import (
    COMPLETE,
    INSUFFICIENT_TICK_COVERAGE,
    LIQUIDITY_EXHAUSTED,
    PRICE_LIMIT_REACHED,
    ConcentratedPool,
    ConstantProductPool,
    NotQuotable,
    QuoteError,
    load_quotable_pools,
    marginal_rate,
    pool_from_record,
    quote_concentrated_exact_in,
    quote_constant_product_exact_in,
    quote_exact_in,
    v4_swap_fee_pips,
)

E18 = 10**18
T0, T1 = "0x" + "11" * 20, "0x" + "22" * 20


def cl_pool(**kw):
    values = dict(
        pool_key="0x" + "aa" * 20, protocol="Uniswap", pool_type="uniswap_v3",
        token0=T0, token1=T1, sqrt_price_x96=get_sqrt_price_at_tick(0), tick=0,
        liquidity=10**20, lp_fee_pips=3000, tick_spacing=60, ticks={},
    )
    values.update(kw)
    return ConcentratedPool(**values)


# ---- fees -----------------------------------------------------------------

def test_v4_fee_compounds_protocol_and_lp_fee():
    assert v4_swap_fee_pips(0, 3000, True) == 3000
    # protocol fee 500 pips (zeroForOne = low 12 bits), lp 3000
    assert v4_swap_fee_pips(500, 3000, True) == 500 + 3000 - (500 * 3000) // 1_000_000
    # oneForZero reads the high 12 bits, so a low-bits-only fee does not apply
    assert v4_swap_fee_pips(500, 3000, False) == 3000
    assert v4_swap_fee_pips(500 << 12, 3000, False) == 3000 + 500 - 1


@pytest.mark.parametrize("bad_protocol_fee", [True, -1, 1 << 24, 1001, 1001 << 12])
def test_v4_swap_fee_rejects_invalid_protocol_fee(bad_protocol_fee):
    with pytest.raises(QuoteError):
        v4_swap_fee_pips(bad_protocol_fee, 3000, True)


def test_v4_swap_fee_accepts_protocol_fee_limit_in_either_direction():
    assert v4_swap_fee_pips(1000, 3000, True) == 1000 + 3000 - 3
    assert v4_swap_fee_pips(1000 << 12, 3000, False) == 1000 + 3000 - 3


# ---- concentrated: single range ------------------------------------------

def test_single_range_matches_virtual_reserve_constant_product():
    pool = cl_pool(tick_spacing=60)
    amount = 10**15
    q = quote_concentrated_exact_in(pool, True, amount)

    sqrt_p = pool.sqrt_price_x96
    x = pool.liquidity * (1 << 96) // sqrt_p   # virtual reserves at tick 0
    y = pool.liquidity * sqrt_p // (1 << 96)
    net = amount * (1_000_000 - 3000) // 1_000_000
    expected = y * net // (x + net)

    assert q.status == COMPLETE and q.complete
    assert abs(q.amount_out - expected) <= 2
    assert q.amount_in_used == amount
    assert q.fee_paid == pytest.approx(amount * 0.003, abs=2)
    assert q.ticks_crossed == 0


def test_zero_input_and_no_free_money():
    pool = cl_pool()
    assert quote_concentrated_exact_in(pool, True, 0).amount_out == 0
    out = quote_concentrated_exact_in(pool, True, 10**18)
    back = quote_concentrated_exact_in(
        cl_pool(sqrt_price_x96=out.sqrt_price_after_x96, tick=out.tick_after,
                liquidity=out.liquidity_after),
        False, out.amount_out)
    assert back.amount_out < 10**18  # round trip always loses to fees


def test_output_is_monotonic_and_splitting_never_beats_one_trade():
    pool = cl_pool()
    outs = [quote_concentrated_exact_in(pool, False, a).amount_out for a in (10**16, 10**17, 10**18)]
    assert outs == sorted(outs) and len(set(outs)) == 3

    whole = quote_concentrated_exact_in(pool, True, 2 * 10**18).amount_out
    first = quote_concentrated_exact_in(pool, True, 10**18)
    second = quote_concentrated_exact_in(
        cl_pool(sqrt_price_x96=first.sqrt_price_after_x96, tick=first.tick_after,
                liquidity=first.liquidity_after), True, 10**18)
    assert first.amount_out + second.amount_out <= whole + 2


# ---- concentrated: tick crossing -----------------------------------------

def test_tick_crossing_matches_hand_computed_piecewise_swap():
    # Liquidity L drops to L/2 when the price crosses tick -600 going down.
    L = 10**20
    ticks = {-600: L // 2, -1200: -(L // 2)}  # net>0 at -600: crossing down removes L/2
    pool = cl_pool(liquidity=L, ticks=ticks, coverage_min_tick=-6000, coverage_max_tick=6000)

    sqrt0 = pool.sqrt_price_x96
    sqrt600 = get_sqrt_price_at_tick(-600)

    # Input needed to reach tick -600 with liquidity L, with fee.
    to_boundary = get_amount0_delta(sqrt600, sqrt0, L, True)
    fee = 3000
    gross_to_boundary = -(-to_boundary * 1_000_000 // (1_000_000 - fee))  # ceil
    amount = gross_to_boundary + 10**17

    q = quote_concentrated_exact_in(pool, True, amount)

    assert q.status == COMPLETE and q.complete
    assert q.ticks_crossed == 1
    assert q.liquidity_after == L - L // 2
    assert q.tick_after < -600

    # Independent piecewise check of the output for the first leg.
    out_first_leg = get_amount1_delta(sqrt600, sqrt0, L, False)
    assert q.amount_out > out_first_leg  # plus output from the second leg

    # Crossing into thinner liquidity must be worse than if L stayed constant.
    constant = quote_concentrated_exact_in(cl_pool(liquidity=L), True, amount)
    assert q.amount_out < constant.amount_out


def test_crossing_up_adds_liquidity_net():
    L = 10**20
    pool = cl_pool(liquidity=L, ticks={600: L}, coverage_min_tick=-6000, coverage_max_tick=6000)
    q = quote_concentrated_exact_in(pool, False, 10**19)
    assert q.ticks_crossed == 1
    assert q.liquidity_after == 2 * L
    thin = quote_concentrated_exact_in(cl_pool(liquidity=L), False, 10**19)
    assert q.amount_out > thin.amount_out  # deeper liquidity beyond the tick


def test_stops_at_edge_of_known_tick_window_instead_of_guessing():
    pool = cl_pool(liquidity=10**18, coverage_min_tick=-120, coverage_max_tick=120)
    q = quote_concentrated_exact_in(pool, True, 10**24)
    assert q.status == INSUFFICIENT_TICK_COVERAGE
    assert not q.complete
    assert q.amount_in_used < q.amount_in_requested
    assert q.tick_after == -120 - 60 - 1  # stopped at the window edge (cov_min - spacing)


def test_complete_knowledge_exhausts_at_min_tick():
    pool = cl_pool(liquidity=10**10)  # coverage None => tick map assumed complete
    q = quote_concentrated_exact_in(pool, True, 10**30)
    assert q.status in (LIQUIDITY_EXHAUSTED, PRICE_LIMIT_REACHED)
    assert not q.complete


def test_price_limit_respected_and_validated():
    pool = cl_pool()
    limit = get_sqrt_price_at_tick(-10)
    q = quote_concentrated_exact_in(pool, True, 10**24, sqrt_price_limit_x96=limit)
    assert q.status == PRICE_LIMIT_REACHED
    assert q.sqrt_price_after_x96 == limit
    with pytest.raises(QuoteError):
        quote_concentrated_exact_in(pool, True, 1, sqrt_price_limit_x96=get_sqrt_price_at_tick(10))


def test_empty_range_is_crossed_without_trading():
    L = 10**20
    # No liquidity until tick -300, where L appears.
    pool = cl_pool(liquidity=0, ticks={-300: -L}, coverage_min_tick=-6000, coverage_max_tick=6000)
    q = quote_concentrated_exact_in(pool, True, 10**18)
    assert q.ticks_crossed == 1
    assert q.liquidity_after == L
    assert q.amount_out > 0


def test_inconsistent_state_is_rejected():
    with pytest.raises(QuoteError):
        quote_concentrated_exact_in(
            cl_pool(tick=5000, coverage_min_tick=-100, coverage_max_tick=100), True, 1)
    with pytest.raises(QuoteError):
        quote_concentrated_exact_in(cl_pool(), True, -1)
    with pytest.raises(QuoteError):
        quote_exact_in(cl_pool(), "0x" + "99" * 20, 1)


def test_negative_liquidity_from_bad_tick_data_is_caught():
    pool = cl_pool(liquidity=10, ticks={-60: 10**30}, coverage_min_tick=-6000, coverage_max_tick=6000)
    with pytest.raises(QuoteError, match="negative"):
        quote_concentrated_exact_in(pool, True, 10**30)


def test_extreme_ticks_do_not_crash():
    for t in (MIN_TICK + 1, MAX_TICK - 1):
        pool = cl_pool(sqrt_price_x96=get_sqrt_price_at_tick(t), tick=t)
        quote_concentrated_exact_in(pool, t > 0, 10**18)


# ---- Aerodrome classic -----------------------------------------------------

def v2(stable=False, r0=1_000_000 * E18, r1=1_000_000 * E18, fee=30, d0=18, d1=18):
    return ConstantProductPool("0xpool", "Aerodrome", "aerodrome_v2", T0, T1, r0, r1, fee, stable, d0, d1)


def test_volatile_matches_uniswap_v2_formula():
    pool = v2(r0=100 * E18, r1=200 * E18, fee=30)
    q = quote_constant_product_exact_in(pool, True, E18)
    net = E18 - E18 * 30 // 10_000
    assert q.amount_out == net * 200 * E18 // (100 * E18 + net)
    assert q.fee_paid == E18 * 30 // 10_000 and q.complete


def test_stable_pool_is_near_one_to_one_and_better_than_volatile():
    stable = quote_constant_product_exact_in(v2(stable=True, fee=5), True, 1000 * E18)
    volatile = quote_constant_product_exact_in(v2(stable=False, fee=5), True, 1000 * E18)
    assert stable.amount_out > volatile.amount_out
    assert stable.amount_out > 999 * E18  # ~1:1 less a 0.05% fee


def test_stable_handles_different_decimals_and_is_monotonic():
    pool = v2(stable=True, r0=1_000_000 * 10**6, r1=1_000_000 * E18, fee=5, d0=6, d1=18)
    a = quote_constant_product_exact_in(pool, True, 1000 * 10**6).amount_out
    b = quote_constant_product_exact_in(pool, True, 2000 * 10**6).amount_out
    assert 990 * E18 < a < 1000 * E18 and a < b
    back = quote_constant_product_exact_in(pool, False, a).amount_out
    assert back < 1000 * 10**6  # round trip loses money


def test_v2_output_never_drains_reserve_and_validates():
    pool = v2(r0=10**6, r1=10**6)
    assert quote_constant_product_exact_in(pool, True, 10**30).amount_out < 10**6
    with pytest.raises(QuoteError):
        quote_constant_product_exact_in(v2(r0=0), True, 1)
    with pytest.raises(QuoteError):
        quote_constant_product_exact_in(v2(stable=True, d0=None, d1=None), True, 1)


def test_marginal_rate_matches_small_quote():
    cl = cl_pool()
    small = quote_exact_in(cl, T0, 10**12).amount_out / 10**12
    assert marginal_rate(cl, T0) == pytest.approx(small, rel=1e-6)
    vol = v2(r0=100 * E18, r1=200 * E18)
    small = quote_exact_in(vol, T0, 10**9).amount_out / 10**9
    assert marginal_rate(vol, T0) == pytest.approx(small, rel=1e-6)
    assert marginal_rate(cl_pool(liquidity=0), T0) == 0.0


# ---- records ---------------------------------------------------------------

def cl_record(**kw):
    rec = dict(
        pool_type="uniswap_v3", protocol="Uniswap", pool_address="0x" + "aa" * 20,
        activity_status="STATE_AVAILABLE", token0=T0, token1=T1,
        sqrt_price_x96=get_sqrt_price_at_tick(0), tick=0, active_liquidity=10**20,
        fee=500, tick_spacing=10, tick_data_status="READ_OK",
        tick_coverage_min_tick=-2560, tick_coverage_max_tick=2559,
        tick_initialized_ticks=[{"tick": -100, "liquidity_gross": 5, "liquidity_net": 5}],
    )
    rec.update(kw)
    return rec


def test_pool_from_record_builds_and_refuses_unsafe_pools():
    pool = pool_from_record(cl_record())
    assert pool.ticks == {-100: 5} and pool.lp_fee_pips == 500

    for bad, reason in [
        (cl_record(tick_data_status="TICK_READ_ERROR"), "TICKS_TICK_READ_ERROR"),
        (cl_record(activity_status="READ_ERROR"), "STATE_READ_ERROR"),
        (cl_record(sqrt_price_x96=None), "CL_INCOMPLETE_STATE"),
        (cl_record(pool_type="mystery"), "UNSUPPORTED_POOL_TYPE"),
    ]:
        with pytest.raises(NotQuotable, match=reason):
            pool_from_record(bad)


def test_v4_records_require_static_fee_and_no_hooks():
    base = cl_record(pool_type="uniswap_v4", pool_id="0x" + "bb" * 32, lp_fee=3000,
                     protocol_fee=0, dynamic_fee=False, hooks="0x" + "0" * 40)
    assert pool_from_record(base).pool_key == "0x" + "bb" * 32
    assert pool_from_record({**base, "protocol_fee": 0}).protocol_fee == 0

    with pytest.raises(NotQuotable, match="V4_HOOKS"):
        pool_from_record({**base, "hooks": "0x" + "12" * 20})
    with pytest.raises(NotQuotable, match="V4_DYNAMIC"):
        pool_from_record({**base, "dynamic_fee": True})


@pytest.mark.parametrize("bad_protocol_fee", [None, True, "0", 0.0])
def test_v4_records_reject_missing_or_malformed_protocol_fee(bad_protocol_fee):
    base = cl_record(pool_type="uniswap_v4", pool_id="0x" + "bb" * 32, lp_fee=3000,
                     protocol_fee=0, dynamic_fee=False, hooks="0x" + "0" * 40)
    with pytest.raises(NotQuotable, match="V4_PROTOCOL_FEE_MISSING_OR_INVALID"):
        pool_from_record({**base, "protocol_fee": bad_protocol_fee})


@pytest.mark.parametrize("bad_protocol_fee", [-1, 1 << 24, 1001, 1001 << 12])
def test_v4_records_reject_out_of_range_protocol_fee(bad_protocol_fee):
    base = cl_record(pool_type="uniswap_v4", pool_id="0x" + "bb" * 32, lp_fee=3000,
                     protocol_fee=0, dynamic_fee=False, hooks="0x" + "0" * 40)
    with pytest.raises(NotQuotable, match="V4_PROTOCOL_FEE_OUT_OF_RANGE"):
        pool_from_record({**base, "protocol_fee": bad_protocol_fee})


def test_v2_records_and_loader_counts_skips():
    rec = dict(pool_type="aerodrome_v2", protocol="Aerodrome", pool_address="0xp",
               activity_status="RECENTLY ACTIVE", token0=T0, token1=T1,
               reserve0=5, reserve1=7, fee=30, stable=False)
    pools, skipped = load_quotable_pools([rec, {**rec, "activity_status": "RESERVE_BALANCE_MISMATCH"},
                                           {**rec, "stable": None}, {"pool_type": "x"}])
    assert len(pools) == 1
    assert skipped == {"V2_STATUS_RESERVE_BALANCE_MISMATCH": 1, "V2_INCOMPLETE_STATE": 1, "MISSING_TOKENS": 1}


@pytest.mark.parametrize("zero_for_one", [True, False])
def test_one_big_swap_equals_many_chained_small_swaps_across_ticks(zero_for_one):
    L = 10**20
    ticks = {-900: L // 3, -300: L // 2, 300: -(L // 2), 900: -(L // 3), 1500: L // 4}
    pool = cl_pool(liquidity=L, ticks=ticks, coverage_min_tick=-6000, coverage_max_tick=6000)

    total = 6 * 10**18 if zero_for_one else 7 * 10**18
    big = quote_concentrated_exact_in(pool, zero_for_one, total)
    assert big.complete and big.ticks_crossed >= 2  # really crosses several ticks

    pieces, remaining_out, state = 300, 0, pool
    for _ in range(pieces):
        q = quote_concentrated_exact_in(state, zero_for_one, total // pieces)
        assert q.complete
        remaining_out += q.amount_out
        state = cl_pool(liquidity=q.liquidity_after, sqrt_price_x96=q.sqrt_price_after_x96,
                        tick=q.tick_after, ticks=ticks, coverage_min_tick=-6000,
                        coverage_max_tick=6000)

    # Per-step rounding always favours the pool, so chained output <= single output,
    # and the two agree to well under 0.01%.
    assert remaining_out <= big.amount_out
    assert big.amount_out - remaining_out < big.amount_out * 1e-4
    assert state.tick == big.tick_after or abs(state.tick - big.tick_after) <= 1
    assert state.liquidity == big.liquidity_after
