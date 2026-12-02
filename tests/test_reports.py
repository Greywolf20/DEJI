import json

from basearb.dex.discovery import PoolRecord, write_pool_report


def test_pool_report_writes_json_and_csv(tmp_path):
    record = PoolRecord(
        protocol="Uniswap", pool_type="uniswap_v3", factory_or_manager="0x" + "44" * 20,
        pool_address="0x" + "33" * 20, pool_id=None,
        token0="0x" + "11" * 20, token1="0x" + "22" * 20,
        fee=3000, fee_unit="pips_1e6", tick_spacing=60, stable=None, hooks=None,
        block_number=123, transaction_hash="0x" + "ab" * 32, log_index=4,
    )
    json_path, csv_path = write_pool_report([record], str(tmp_path))
    payload = json.loads(open(json_path, encoding="utf-8").read())
    assert payload[0]["fee"] == 3000
    assert payload[0]["pool_address"] == record.pool_address
    assert "fee_unit" in open(csv_path, encoding="utf-8").readline()
def test_uniswap_v4_pool_report_preserves_v4_fields(tmp_path):
    import csv

    record = PoolRecord(
        protocol="Uniswap",
        pool_type="uniswap_v4",
        factory_or_manager="0x" + "44" * 20,
        pool_address=None,
        pool_id="0x" + "55" * 32,
        token0="0x" + "11" * 20,
        token1="0x" + "22" * 20,
        fee=3000,
        fee_unit="pips_1e6",
        tick_spacing=60,
        stable=None,
        hooks="0x" + "33" * 20,
        block_number=300,
        transaction_hash="0x" + "ab" * 32,
        log_index=3,
    )

    json_path, csv_path = write_pool_report(
        [record],
        str(tmp_path),
    )

    with open(json_path, encoding="utf-8") as handle:
        payload = json.load(handle)

    assert len(payload) == 1
    assert payload[0]["pool_type"] == "uniswap_v4"
    assert payload[0]["pool_address"] is None
    assert payload[0]["pool_id"] == record.pool_id
    assert payload[0]["hooks"] == record.hooks
    assert payload[0]["tick_spacing"] == 60

    with open(csv_path, newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))

    assert len(rows) == 1
    assert rows[0]["pool_type"] == "uniswap_v4"
    assert rows[0]["pool_address"] == ""
    assert rows[0]["pool_id"] == record.pool_id
    assert rows[0]["hooks"] == record.hooks
    assert rows[0]["tick_spacing"] == "60"
