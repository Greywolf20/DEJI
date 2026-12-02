import json

import pytest

from basearb.dex import pool_monitor
from basearb.dex.pool_monitor import (
    _classify_v2_activity,
    _v2_liquidity_status,
    classify_activity,
    load_pool_records,
    monitor_aerodrome_v2_pools,
    monitor_pools,
)

from .conftest import SelectorRpc


def test_alias_points_to_monitor_pools():
    assert monitor_aerodrome_v2_pools is monitor_pools


@pytest.mark.parametrize(
    "days,expected",
    [
        (0, "RECENTLY ACTIVE"),
        (0.99, "RECENTLY ACTIVE"),
        (1, "LOW ACTIVITY"),
        (30, "LOW ACTIVITY"),
        (30.01, "POTENTIALLY DORMANT"),
    ],
)
def test_classify_activity_thresholds(days, expected):
    assert classify_activity(days) == expected


def test_v2_activity_edge_cases():
    now = 1_700_000_000
    assert _classify_v2_activity(0, 5, now, now) == "NO_LIQUIDITY"
    assert _classify_v2_activity(-1, 5, now, now) == "INVALID_RESERVE_DATA"
    assert _classify_v2_activity("x", 5, now, now) == "INVALID_RESERVE_DATA"
    assert _classify_v2_activity(1, 1, 0, now) == "UNKNOWN_TIMESTAMP"
    assert _classify_v2_activity(1, 1, now + 5, now) == "INVALID_FUTURE_TIMESTAMP"
    assert _classify_v2_activity(1, 1, now - 100, now) == "RECENTLY ACTIVE"
    assert _classify_v2_activity(1, 1, now - 86400 * 5, now) == "LOW ACTIVITY"
    assert _classify_v2_activity(1, 1, now - 86400 * 90, now) == "POTENTIALLY DORMANT"


def test_v2_liquidity_status():
    assert _v2_liquidity_status(5, 5, 5, 5) == "LIQUIDITY_AVAILABLE"
    assert _v2_liquidity_status(5, 5, 6, 5) == "RESERVE_BALANCE_MISMATCH"
    assert _v2_liquidity_status(0, 0, 0, 0) == "NO_LIQUIDITY"
    assert _v2_liquidity_status(0, 5, 0, 5) == "INSUFFICIENT_TWO_SIDED_LIQUIDITY"
    assert _v2_liquidity_status(5, 5, None, 5) == "BALANCE_UNAVAILABLE"
    assert _v2_liquidity_status(-1, 5, 5, 5) == "INVALID_RESERVE_DATA"


def test_load_pool_records_validation(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_pool_records(tmp_path / "missing.json")

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"not": "a list"}))
    with pytest.raises(ValueError, match="JSON list"):
        load_pool_records(bad)

    bad.write_text(json.dumps([1]))
    with pytest.raises(ValueError, match="JSON object"):
        load_pool_records(bad)

    good = tmp_path / "good.json"
    good.write_text(json.dumps([{"pool_type": "uniswap_v3"}]))
    assert load_pool_records(good) == [{"pool_type": "uniswap_v3"}]


@pytest.mark.asyncio
async def test_monitor_skips_unsupported_pool_type(tmp_path):
    report_in = tmp_path / "in.json"
    report_in.write_text(
        json.dumps([{"pool_type": "unsupported_protocol", "pool_address": "0x" + "9" * 40}])
    )
    rpc = SelectorRpc()

    report = await monitor_pools(rpc, str(report_in), str(tmp_path / "out"))

    assert report["total_discovered_pools"] == 1
    assert report["total_supported_pools"] == 0
    assert report["unsupported_pools_skipped"] == 1
    assert report["pools"] == []
    # Only block context was fetched; no pool was queried.
    assert all(method != "eth_call" for method, _ in rpc.calls)
    assert (tmp_path / "out" / "pool_activity.json").is_file()
    assert report["paper_trading_only"] is True
    assert report["live_execution_enabled"] is False


@pytest.mark.asyncio
async def test_read_error_is_reported_not_raised(tmp_path):
    report_in = tmp_path / "in.json"
    report_in.write_text(
        json.dumps([{"pool_type": "uniswap_v3", "protocol": "Uniswap", "pool_address": None}])
    )
    report = await monitor_pools(SelectorRpc(), str(report_in), str(tmp_path / "out"))
    assert report["activity_counts"] == {"READ_ERROR": 1}


@pytest.mark.asyncio
async def test_monitor_rejects_bad_concurrency(tmp_path):
    report_in = tmp_path / "in.json"
    report_in.write_text("[]")
    with pytest.raises(ValueError):
        await monitor_pools(SelectorRpc(), str(report_in), str(tmp_path), concurrency=0)


def test_pool_state_argument_requires_address():
    with pytest.raises(ValueError):
        pool_monitor._pool_state_argument({"pool_address": None})
    ns = pool_monitor._pool_state_argument({"pool_address": "0x" + "1" * 40, "stable": True})
    assert ns.stable is True
