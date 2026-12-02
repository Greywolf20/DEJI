import json
import sys

import pytest

from basearb import cli
from basearb.scan import (
    ScanError,
    from_raw,
    resolve_token,
    run_scan,
    summarize,
    to_raw,
    token_index,
    write_arbitrage_reports,
)

E18 = 10**18
WETH = "0x" + "aa" * 20
USDC = "0x" + "bb" * 20
FAKE = "0x" + "cc" * 20


def v2_record(addr, r_weth, r_usdc, symbol_weth="WETH"):
    return dict(
        pool_type="aerodrome_v2", protocol="Aerodrome", pool_address=addr,
        activity_status="RECENTLY ACTIVE", token0=WETH, token1=USDC,
        token0_symbol=symbol_weth, token1_symbol="USDC", token0_decimals=18, token1_decimals=18,
        reserve0=r_weth, reserve1=r_usdc, fee=30, stable=False)


def report(*records):
    return {"network": "Base Mainnet", "chain_id": 8453, "block_number": 123, "block_timestamp": 99,
            "pools": list(records)}


ARB_REPORT = report(
    v2_record("0x" + "01" * 20, 1000 * E18, 2000 * E18),
    v2_record("0x" + "02" * 20, 1000 * E18, 1500 * E18),
    {"pool_type": "uniswap_v3", "activity_status": "READ_ERROR", "token0": WETH, "token1": USDC},
)


def test_unit_conversion():
    assert to_raw("1.5", 18) == 15 * 10**17
    assert to_raw("0", 6) == 0
    assert from_raw(15 * 10**17, 18) == "1.5"
    assert from_raw(1, 18) == "0.000000000000000001"
    assert from_raw(5, None) == "5"
    for bad in ("abc", "-1", "nan", "inf", "0.0000001"):
        with pytest.raises(ScanError):
            to_raw(bad, 6)


def test_token_resolution_by_address_and_symbol_and_ambiguity():
    index = token_index(ARB_REPORT["pools"])
    assert index[WETH]["symbol"] == "WETH" and index[WETH]["decimals"] == 18
    assert resolve_token(index, "weth") == WETH
    assert resolve_token(index, WETH.upper().replace("0X", "0x")) == WETH

    with pytest.raises(ScanError, match="does not appear"):
        resolve_token(index, "0x" + "dd" * 20)
    with pytest.raises(ScanError, match="No token with symbol"):
        resolve_token(index, "DOGE")

    clone = v2_record("0x" + "03" * 20, 1, 1)
    clone["token0"] = FAKE  # a copycat also called WETH
    index = token_index([*ARB_REPORT["pools"], clone])
    with pytest.raises(ScanError, match="ambiguous"):
        resolve_token(index, "WETH")
    assert resolve_token(index, WETH) == WETH  # address disambiguates


def test_run_scan_finds_the_arbitrage_and_reports_skips():
    payload, pools = run_scan(ARB_REPORT, "WETH", "100")
    assert len(pools) == 2 and payload["pools_skipped"] == {"STATE_READ_ERROR": 1}
    assert payload["block_number"] == 123 and payload["paper_trading_only"] is True
    assert payload["live_execution_enabled"] is False
    top = payload["opportunities"][0]
    assert top["route"] == "WETH -> USDC -> WETH"
    assert top["net_profit"] > 0
    assert top["net_profit_display"] == from_raw(top["net_profit"], 18)
    assert top["amount_in"] <= 100 * E18
    assert top["hops"][0]["amount_out"] == top["hops"][1]["amount_in"]
    assert payload["stats"]["profitable"] == 1


def test_run_scan_gas_and_validation():
    payload, _ = run_scan(ARB_REPORT, "WETH", "100", gas_cost="1000")
    assert payload["opportunities"] == []
    with pytest.raises(ScanError, match="greater than zero"):
        run_scan(ARB_REPORT, "WETH", "0")
    with pytest.raises(ScanError, match="no 'pools'"):
        run_scan({}, "WETH", "1")
    no_decimals = report({**v2_record("0x" + "01" * 20, 1, 1), "token0_decimals": None})
    with pytest.raises(ScanError, match="decimals"):
        run_scan(no_decimals, "WETH", "1")


def test_reports_and_summary(tmp_path):
    payload, _ = run_scan(ARB_REPORT, "WETH", "100")
    json_path, csv_path = write_arbitrage_reports(payload, str(tmp_path))
    assert json.loads(open(json_path).read())["opportunities"]
    rows = open(csv_path).read().splitlines()
    assert rows[0].startswith("route,") and "WETH -> USDC -> WETH" in rows[1]
    text = summarize(payload)
    assert "PAPER ONLY" in text and "WETH -> USDC -> WETH" in text
    empty, _ = run_scan(ARB_REPORT, "WETH", "100", gas_cost="1000")
    assert "No profitable cycle" in summarize(empty)


# ---- CLI --------------------------------------------------------------------

def run_cli(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["basearb", *argv])
    cli.main()


@pytest.fixture
def report_file(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORT_DIR", str(tmp_path / "out"))
    path = tmp_path / "pool_activity.json"
    path.write_text(json.dumps(ARB_REPORT))
    return path


def test_cli_scan_arb_end_to_end(report_file, tmp_path, monkeypatch, capsys):
    run_cli(monkeypatch, "scan-arb", "--input", str(report_file),
            "--start-token", "WETH", "--max-amount-in", "100")
    out = capsys.readouterr().out
    assert "PAPER ONLY" in out and "WETH -> USDC -> WETH" in out
    saved = json.loads((tmp_path / "out" / "arbitrage_candidates.json").read_text())
    assert saved["opportunities"][0]["net_profit"] > 0


def test_cli_scan_arb_errors_exit_cleanly(report_file, monkeypatch):
    with pytest.raises(SystemExit, match="scan-arb: .*ambiguous|scan-arb: No token"):
        run_cli(monkeypatch, "scan-arb", "--input", str(report_file),
                "--start-token", "DOGE", "--max-amount-in", "1")
    with pytest.raises(SystemExit, match="scan-arb"):
        run_cli(monkeypatch, "scan-arb", "--input", "/nonexistent.json",
                "--start-token", "WETH", "--max-amount-in", "1")
    bad = report_file.parent / "bad.json"
    bad.write_text("{not json")
    with pytest.raises(SystemExit, match="scan-arb"):
        run_cli(monkeypatch, "scan-arb", "--input", str(bad),
                "--start-token", "WETH", "--max-amount-in", "1")


def test_cli_scan_arb_requires_arguments(monkeypatch):
    with pytest.raises(SystemExit) as exc:
        run_cli(monkeypatch, "scan-arb")
    assert exc.value.code == 2


def test_cli_monitor_pools_passes_tick_options(monkeypatch, tmp_path):
    captured = {}

    class FakeRpc:
        def __init__(self, *a, **k): pass
        async def chain_id(self): return 8453
        async def aclose(self): pass

    async def fake_monitor(rpc, input_path, report_dir, **kwargs):
        captured.update(kwargs)

    monkeypatch.setenv("REPORT_DIR", str(tmp_path))
    monkeypatch.setattr(cli, "BaseRpc", FakeRpc)
    monkeypatch.setattr(cli, "monitor_pools", fake_monitor)

    run_cli(monkeypatch, "monitor-pools", "--no-tick-data", "--tick-word-radius", "2", "--concurrency", "5")
    assert captured == {"include_tick_data": False, "include_v4_tick_data": False,
                        "v4_tick_word_radius": 2, "concurrency": 5}

    captured.clear()
    run_cli(monkeypatch, "monitor-pools")
    assert captured == {"include_tick_data": True, "include_v4_tick_data": True}

    with pytest.raises(SystemExit) as exc:
        run_cli(monkeypatch, "monitor-pools", "--tick-word-radius", "99")
    assert exc.value.code == 2
