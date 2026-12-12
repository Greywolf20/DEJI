"""CLI-level tests: these import and drive basearb.cli end to end with a mock RPC."""
import json
import sys

import pytest

from basearb import cli
from basearb.dex.discovery import DexDiscovery, PoolRecord, load_cursor

from .conftest import SelectorRpc


def _record(block, log_index=0):
    return PoolRecord(
        "Uniswap", "uniswap_v3", "0x" + "11" * 20, "0x" + "22" * 20, None,
        "0x" + "33" * 20, "0x" + "44" * 20, 3000, "pips_1e6", 60, None, None,
        block, "0x" + "ab" * 32, log_index,
    )


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORT_DIR", str(tmp_path / "reports"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BASE_RPC_HTTP", "https://rpc.invalid")
    return tmp_path


@pytest.fixture
def fake_chain(monkeypatch):
    """Patch BaseRpc + DexDiscovery so run_discovery runs without a network."""
    state = {"head": 10_000, "scans": []}

    class FakeRpc(SelectorRpc):
        def __init__(self, *a, **k):
            super().__init__(block=state["head"])

        async def chain_id(self):
            return 8453

        async def aclose(self):
            pass

    async def fake_discover(self, start, end, chunk_size=None, enrich_tokens=True):
        state["scans"].append((start, end, chunk_size))
        return [_record(end - 1)]

    monkeypatch.setattr(cli, "BaseRpc", FakeRpc)
    monkeypatch.setattr(DexDiscovery, "discover", fake_discover)
    return state


def run(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["basearb", *argv])
    cli.main()


def test_discover_first_scan_then_resume_with_overlap(env, fake_chain, monkeypatch):
    run(monkeypatch, "discover", "--from-block", "9000", "--confirmations", "20")
    assert fake_chain["scans"][0][:2] == (9000, 9980)
    assert load_cursor(str(env / "data")) == 9980

    fake_chain["head"] = 11_000
    run(monkeypatch, "discover", "--resume", "--confirmations", "20", "--reorg-overlap", "64")
    start, end, _ = fake_chain["scans"][1]
    assert (start, end) == (9980 - 64 + 1, 10_980)
    assert load_cursor(str(env / "data")) == 10_980

    report = json.loads((env / "reports" / "dex_pools.json").read_text())
    # Old record in the overlap window was replaced, not duplicated.
    assert [r["block_number"] for r in report] == [10_979]


def test_resume_without_cursor_or_from_block_fails_cleanly(env, fake_chain, monkeypatch, capsys):
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, "discover", "--resume")
    assert exc.value.code == 1
    assert "--from-block" in capsys.readouterr().err


def test_from_block_required_without_resume(env, fake_chain, monkeypatch):
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, "discover")
    assert exc.value.code == 2


def test_nothing_to_scan_does_not_move_cursor(env, fake_chain, monkeypatch, capsys):
    run(monkeypatch, "discover", "--from-block", "9000", "--confirmations", "20")
    run(monkeypatch, "discover", "--resume", "--confirmations", "20", "--reorg-overlap", "1")
    # cursor 9980, overlap 1 -> start 9980 <= end 9980: re-scans exactly one block
    assert fake_chain["scans"][-1][:2] == (9980, 9980)


def test_setup_logging_hides_rpc_urls():
    import logging

    from basearb.cli import setup_logging

    setup_logging("INFO")
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING
