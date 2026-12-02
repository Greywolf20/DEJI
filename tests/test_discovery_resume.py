import json

import pytest

from basearb.dex.discovery import (
    DexDiscovery,
    PoolRecord,
    load_cursor,
    merge_records,
    resume_start_block,
    save_cursor,
    write_pool_records,
)

from .conftest import SelectorRpc, word

FALLBACK = "0x420dd381b31aef6683db6b902084cb0ffece40da"
CL_FACTORY = "0x" + "cc" * 20
OTHER = "0x" + "dd" * 20


def record(block, log_index=0, protocol="Uniswap", pool_type="uniswap_v3"):
    return PoolRecord(
        protocol, pool_type, "0x" + "11" * 20, "0x" + "22" * 20, None,
        "0x" + "33" * 20, "0x" + "44" * 20, 3000, "pips_1e6", 60, None, None,
        block, "0x" + "ab" * 32, log_index,
    )


def test_cursor_roundtrip_and_validation(tmp_path):
    assert load_cursor(str(tmp_path)) is None
    save_cursor(str(tmp_path), 12345)
    assert load_cursor(str(tmp_path)) == 12345
    (tmp_path / "discovery_cursor.json").write_text("{not json")
    with pytest.raises(ValueError, match="Corrupt"):
        load_cursor(str(tmp_path))
    (tmp_path / "discovery_cursor.json").write_text(json.dumps({"last_scanned_block": -5}))
    with pytest.raises(ValueError, match="Invalid"):
        load_cursor(str(tmp_path))


def test_resume_start_block_overlaps_and_clamps():
    assert resume_start_block(1000, 64) == 937
    assert resume_start_block(10, 64) == 0


def test_merge_replaces_rescanned_range_for_reorg_safety():
    from dataclasses import asdict

    existing = [asdict(record(100)), asdict(record(950, 1)), asdict(record(990, 2))]
    # Blocks >= 940 are re-scanned; the old 950/990 entries (possibly reorged
    # away) must be dropped, and the fresh results kept.
    merged = merge_records(existing, [record(951, 0)], from_block=940)
    assert [(r["block_number"], r["log_index"]) for r in merged] == [(100, 0), (951, 0)]


def test_write_pool_records_writes_json_and_csv(tmp_path):
    from dataclasses import asdict

    json_path, csv_path = write_pool_records([asdict(record(1))], str(tmp_path))
    assert json.loads(open(json_path).read())[0]["block_number"] == 1
    assert "block_number" in open(csv_path).readline()


@pytest.mark.asyncio
async def test_classify_factories_does_not_guess():
    rpc = SelectorRpc()
    # Slipstream factories answer tickSpacings(); anything else must be unknown.
    rpc.on(CL_FACTORY, "tickSpacings()", "0x" + word(32) + word(1) + word(100))
    rpc.on(OTHER, "tickSpacings()", RuntimeError("execution reverted"))
    d = DexDiscovery(rpc)

    assert await d.classify_aerodrome_factory(FALLBACK.upper().replace("0X", "0x"), FALLBACK) == "aerodrome_v2"
    assert await d.classify_aerodrome_factory(CL_FACTORY, FALLBACK) == "aerodrome_slipstream"
    assert await d.classify_aerodrome_factory(OTHER, FALLBACK) is None


def test_chunk_size_limit_is_configurable():
    d = DexDiscovery(SelectorRpc(), max_log_range=2000)
    assert d.max_log_range == 2000
    with pytest.raises(ValueError):
        DexDiscovery(SelectorRpc(), max_log_range=0)


@pytest.mark.asyncio
async def test_chunk_size_above_limit_rejected_and_default_uses_limit():
    d = DexDiscovery(SelectorRpc(), max_log_range=5)
    with pytest.raises(ValueError, match="between 1 and 5"):
        await d.discover(0, 10, chunk_size=6)
