import asyncio
import json
from types import SimpleNamespace

import pytest

from basearb.dex import pool_monitor
from basearb.dex.discovery import PoolRecord, write_pool_report

BLOCK = 45_850_485

TOKEN0 = "0x" + "3" * 40
TOKEN1 = "0x" + "4" * 40
MANAGER = "0x498581ff718922c3f8e6a244956af099b2652b2b"
POOL_ID = "0x" + "a" * 64
HOOKS = "0x" + "0" * 40


def make_record():
    return {
        "protocol": "Uniswap",
        "pool_type": "uniswap_v4",
        "pool_address": None,
        "factory_or_manager": MANAGER,
        "pool_id": POOL_ID,
        "token0": TOKEN0,
        "token1": TOKEN1,
        "fee": 3000,
        "tick_spacing": 60,
        "hooks": HOOKS,
    }


def make_snapshot(liquidity=987654321):
    return SimpleNamespace(
        protocol="Uniswap",
        pool_type="uniswap_v4",
        pool_address=None,
        pool_id=POOL_ID,
        factory_or_manager=MANAGER,
        token0=TOKEN0,
        token0_symbol="TOKEN0",
        token0_decimals=6,
        token1=TOKEN1,
        token1_symbol="TOKEN1",
        token1_decimals=18,
        sqrt_price_x96=1 << 96,
        tick=-120,
        active_liquidity=liquidity,
        token1_per_token0="1000000000000",
        token0_per_token1="0.000000000001",
        fee=3000,
        fee_unit="hundredths_of_a_bip",
        lp_fee=3000,
        protocol_fee=0,
        dynamic_fee=False,
        fee_model="STATIC",
        tick_spacing=60,
        hooks=HOOKS,
    )


def make_tick_data():
    return SimpleNamespace(
        block_number=BLOCK,
        tick_spacing=60,
        bitmaps={
            -2: 0,
            -1: 0,
            0: 0,
        },
        ticks={},
    )


class FakeRpc:
    async def block_number(self):
        return BLOCK

    async def call(self, method, params):
        if method == "eth_getBlockByNumber":
            return {
                "number": hex(BLOCK),
                "timestamp": hex(1_700_000_000),
            }

        raise AssertionError(
            f"Unexpected RPC call: {method} {params}"
        )


def patch_successful_state_and_ticks(monkeypatch, snapshot=None):
    snapshot = snapshot or make_snapshot()
    state_calls = []
    tick_calls = []

    async def fake_state_reader(rpc, pool, block_number):
        state_calls.append((pool.pool_id, block_number))
        return snapshot

    async def fake_tick_reader(
        rpc,
        state_view_address,
        pool_id,
        word_positions,
        tick_spacing,
        block_number,
        max_concurrency=8,
    ):
        tick_calls.append(
            {
                "state_view_address": state_view_address,
                "pool_id": pool_id,
                "word_positions": list(word_positions),
                "tick_spacing": tick_spacing,
                "block_number": block_number,
                "max_concurrency": max_concurrency,
            }
        )
        return make_tick_data()

    monkeypatch.setattr(
        pool_monitor,
        "read_uniswap_v4_state",
        fake_state_reader,
    )
    monkeypatch.setattr(
        pool_monitor,
        "read_uniswap_v4_tick_data",
        fake_tick_reader,
    )

    return snapshot, state_calls, tick_calls


@pytest.mark.asyncio
async def test_v4_monitor_serializes_pool_state_and_tick_sample(monkeypatch):
    record = make_record()
    snapshot, state_calls, tick_calls = patch_successful_state_and_ticks(
        monkeypatch
    )

    result = await pool_monitor._monitor_uniswap_v4(
        FakeRpc(),
        record,
        BLOCK,
        asyncio.Semaphore(1),
    )

    assert state_calls == [(POOL_ID, BLOCK)]
    assert result["pool_type"] == "uniswap_v4"
    assert result["pool_address"] is None
    assert result["pool_id"] == POOL_ID
    assert result["factory_or_manager"] == MANAGER

    assert result["token0"] == TOKEN0
    assert result["token1"] == TOKEN1
    assert result["token0_symbol"] == "TOKEN0"
    assert result["token1_symbol"] == "TOKEN1"

    assert result["sqrt_price_x96"] == 1 << 96
    assert result["tick"] == -120
    assert result["active_liquidity"] == 987654321

    assert result["fee"] == 3000
    assert result["lp_fee"] == 3000
    assert result["protocol_fee"] == 0
    assert result["dynamic_fee"] is False
    assert result["fee_model"] == "STATIC"

    assert result["tick_spacing"] == 60
    assert result["hooks"] == HOOKS

    assert result["reserve0"] is None
    assert result["reserve1"] is None
    assert result["token0_balance"] is None
    assert result["token1_balance"] is None

    assert result["activity_status"] == "STATE_AVAILABLE"

    assert result["tick_data_status"] == "READ_OK"
    assert result["tick_data_block_number"] == BLOCK
    assert result["tick_bitmap_word_positions"] == [-2, -1, 0]
    assert result["tick_bitmap_words"] == {
        "-2": "0x0",
        "-1": "0x0",
        "0": "0x0",
    }
    assert result["tick_initialized_tick_count"] == 0
    assert result["tick_initialized_ticks"] == []
    assert result["tick_coverage_complete"] is False

    assert len(tick_calls) == 1
    assert tick_calls[0]["pool_id"] == POOL_ID
    assert tick_calls[0]["block_number"] == BLOCK
    assert tick_calls[0]["tick_spacing"] == 60
    assert tick_calls[0]["word_positions"] == [-2, -1, 0]


@pytest.mark.asyncio
async def test_v4_monitor_detects_no_active_liquidity(monkeypatch):
    record = make_record()
    snapshot = make_snapshot(liquidity=0)
    _, _, tick_calls = patch_successful_state_and_ticks(
        monkeypatch,
        snapshot,
    )

    result = await pool_monitor._monitor_uniswap_v4(
        FakeRpc(),
        record,
        BLOCK,
        asyncio.Semaphore(1),
    )

    assert result["active_liquidity"] == 0
    assert result["activity_status"] == "NO_ACTIVE_LIQUIDITY"
    assert result["tick_data_status"] == "READ_OK"
    assert len(tick_calls) == 1


@pytest.mark.asyncio
async def test_v4_monitor_records_state_read_error(monkeypatch):
    record = make_record()

    async def failing_reader(rpc, pool, block_number):
        raise RuntimeError("Mock V4 state read failure")

    monkeypatch.setattr(
        pool_monitor,
        "read_uniswap_v4_state",
        failing_reader,
    )

    result = await pool_monitor._monitor_uniswap_v4(
        FakeRpc(),
        record,
        BLOCK,
        asyncio.Semaphore(1),
    )

    assert result["activity_status"] == "READ_ERROR"
    assert result["error"] == "Mock V4 state read failure"
    assert result["pool_id"] == POOL_ID


@pytest.mark.asyncio
async def test_v4_tick_read_error_does_not_hide_valid_pool_state(monkeypatch):
    record = make_record()
    snapshot = make_snapshot()

    async def fake_state_reader(rpc, pool, block_number):
        return snapshot

    async def failing_tick_reader(**kwargs):
        raise RuntimeError("Mock tick RPC failure")

    monkeypatch.setattr(
        pool_monitor,
        "read_uniswap_v4_state",
        fake_state_reader,
    )
    monkeypatch.setattr(
        pool_monitor,
        "read_uniswap_v4_tick_data",
        failing_tick_reader,
    )

    result = await pool_monitor._monitor_uniswap_v4(
        FakeRpc(),
        record,
        BLOCK,
        asyncio.Semaphore(1),
    )

    assert result["activity_status"] == "STATE_AVAILABLE"
    assert result["tick_data_status"] == "TICK_READ_ERROR"
    assert result["tick_data_error"] == "Mock tick RPC failure"


@pytest.mark.asyncio
async def test_v4_tick_read_skipped_for_dynamic_fee_pool(monkeypatch):
    record = make_record()
    snapshot = make_snapshot()
    snapshot.dynamic_fee = True

    async def fake_state_reader(rpc, pool, block_number):
        return snapshot

    async def unexpected_tick_reader(**kwargs):
        raise AssertionError("Tick reader must not run for dynamic fees")

    monkeypatch.setattr(
        pool_monitor,
        "read_uniswap_v4_state",
        fake_state_reader,
    )
    monkeypatch.setattr(
        pool_monitor,
        "read_uniswap_v4_tick_data",
        unexpected_tick_reader,
    )

    result = await pool_monitor._monitor_uniswap_v4(
        FakeRpc(),
        record,
        BLOCK,
        asyncio.Semaphore(1),
    )

    assert result["activity_status"] == "STATE_AVAILABLE"
    assert result["tick_data_status"] == "SKIPPED_DYNAMIC_FEE"


@pytest.mark.asyncio
async def test_v4_tick_read_skipped_for_nonzero_hooks(monkeypatch):
    record = make_record()
    snapshot = make_snapshot()
    snapshot.hooks = "0x" + "1" * 40

    async def fake_state_reader(rpc, pool, block_number):
        return snapshot

    async def unexpected_tick_reader(**kwargs):
        raise AssertionError("Tick reader must not run for nonzero hooks")

    monkeypatch.setattr(
        pool_monitor,
        "read_uniswap_v4_state",
        fake_state_reader,
    )
    monkeypatch.setattr(
        pool_monitor,
        "read_uniswap_v4_tick_data",
        unexpected_tick_reader,
    )

    result = await pool_monitor._monitor_uniswap_v4(
        FakeRpc(),
        record,
        BLOCK,
        asyncio.Semaphore(1),
    )

    assert result["activity_status"] == "STATE_AVAILABLE"
    assert result["tick_data_status"] == "SKIPPED_NONZERO_HOOKS"


@pytest.mark.asyncio
async def test_main_monitor_dispatches_v4_and_writes_reports(
    tmp_path,
    monkeypatch,
):
    record = make_record()
    snapshot, calls, tick_calls = patch_successful_state_and_ticks(
        monkeypatch
    )

    input_path = tmp_path / "discovered_pools.json"
    input_path.write_text(
        json.dumps([record]),
        encoding="utf-8",
    )

    report = await pool_monitor.monitor_aerodrome_v2_pools(
        FakeRpc(),
        str(input_path),
        str(tmp_path / "reports"),
    )

    assert calls == [(POOL_ID, BLOCK)]
    assert len(tick_calls) == 1

    assert report["network"] == "Base Mainnet"
    assert report["chain_id"] == 8453
    assert report["block_number"] == BLOCK

    assert report["total_discovered_pools"] == 1
    assert report["total_supported_pools"] == 1
    assert report["supported_aerodrome_v2_pools"] == 0
    assert report["supported_uniswap_v3_pools"] == 0
    assert report["supported_uniswap_v4_pools"] == 1

    assert report["unsupported_pools_skipped"] == 0
    assert report["paper_trading_only"] is True
    assert report["live_execution_enabled"] is False
    assert report["v4_tick_data_enabled"] is True
    assert report["v4_tick_word_radius"] == 1
    assert report["v4_tick_data_counts"] == {"READ_OK": 1}

    assert len(report["pools"]) == 1
    assert report["pools"][0]["pool_id"] == POOL_ID
    assert report["pools"][0]["activity_status"] == "STATE_AVAILABLE"
    assert report["pools"][0]["tick_data_status"] == "READ_OK"

    assert report["activity_counts"]["STATE_AVAILABLE"] == 1

    assert report["json_report"]
    assert report["csv_report"]

    assert (
        tmp_path / "reports" / "pool_activity.json"
    ).is_file()

    assert (
        tmp_path / "reports" / "pool_activity.csv"
    ).is_file()

    saved_report = json.loads(
        (tmp_path / "reports" / "pool_activity.json").read_text(
            encoding="utf-8"
        )
    )
    assert saved_report["pools"][0]["tick_data_status"] == "READ_OK"


@pytest.mark.asyncio
async def test_main_monitor_can_disable_v4_tick_reads(
    tmp_path,
    monkeypatch,
):
    record = make_record()
    snapshot, calls, tick_calls = patch_successful_state_and_ticks(
        monkeypatch
    )

    input_path = tmp_path / "discovered_pools.json"
    input_path.write_text(
        json.dumps([record]),
        encoding="utf-8",
    )

    report = await pool_monitor.monitor_aerodrome_v2_pools(
        FakeRpc(),
        str(input_path),
        str(tmp_path / "reports"),
        include_v4_tick_data=False,
    )

    assert calls == [(POOL_ID, BLOCK)]
    assert tick_calls == []
    assert report["v4_tick_data_enabled"] is False
    assert report["pools"][0]["tick_data_status"] == "DISABLED"


@pytest.mark.asyncio
async def test_v4_discovery_report_flows_into_monitor(
    tmp_path,
    monkeypatch,
):
    record = PoolRecord(
        protocol="Uniswap",
        pool_type="uniswap_v4",
        factory_or_manager=MANAGER,
        pool_address=None,
        pool_id=POOL_ID,
        token0=TOKEN0,
        token1=TOKEN1,
        fee=3000,
        fee_unit="pips_1e6",
        tick_spacing=60,
        stable=None,
        hooks=HOOKS,
        block_number=BLOCK,
        transaction_hash="0x" + "ab" * 32,
        log_index=3,
    )

    discovery_dir = tmp_path / "discovery"

    json_path, csv_path = write_pool_report(
        [record],
        str(discovery_dir),
    )

    assert json_path
    assert csv_path

    snapshot, _, tick_calls = patch_successful_state_and_ticks(
        monkeypatch
    )
    calls = []

    # Replace the state reader with a recorder that returns the test snapshot.
    async def fake_recording_reader(rpc, pool, block_number):
        calls.append({
            "pool_id": pool.pool_id,
            "manager": pool.factory_or_manager,
            "pool_address": getattr(
                pool,
                "pool_address",
                None,
            ),
            "block_number": block_number,
        })
        return snapshot

    monkeypatch.setattr(
        pool_monitor,
        "read_uniswap_v4_state",
        fake_recording_reader,
    )

    report = await pool_monitor.monitor_aerodrome_v2_pools(
        FakeRpc(),
        json_path,
        str(tmp_path / "integrated_reports"),
    )

    assert calls == [
        {
            "pool_id": POOL_ID,
            "manager": MANAGER,
            "pool_address": None,
            "block_number": BLOCK,
        }
    ]

    assert len(tick_calls) == 1
    assert report["total_discovered_pools"] == 1
    assert report["total_supported_pools"] == 1
    assert report["supported_uniswap_v4_pools"] == 1
    assert report["unsupported_pools_skipped"] == 0

    monitored_pool = report["pools"][0]

    assert monitored_pool["pool_type"] == "uniswap_v4"
    assert monitored_pool["pool_id"] == POOL_ID
    assert monitored_pool["factory_or_manager"] == MANAGER
    assert monitored_pool["pool_address"] is None
    assert monitored_pool["hooks"] == HOOKS
    assert monitored_pool["activity_status"] == "STATE_AVAILABLE"
    assert monitored_pool["tick_data_status"] == "READ_OK"

    assert report["paper_trading_only"] is True
    assert report["live_execution_enabled"] is False


def test_v4_tick_word_radius_validation():
    for invalid in (-1, 9, True, 1.5, "1"):
        with pytest.raises(ValueError):
            pool_monitor._validate_tick_word_radius(invalid)
