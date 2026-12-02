import pytest

from basearb.config import Settings


def test_default_safety():
    Settings().validate()

def test_live_execution_is_rejected():
    s = Settings(live_execution_enabled=True)
    with pytest.raises(RuntimeError, match="forbidden"):
        s.validate()

def test_wrong_chain_is_rejected():
    s = Settings(expected_chain_id=1)
    with pytest.raises(ValueError, match="pinned"):
        s.validate()


def test_paper_trading_must_remain_enabled():
    s = Settings(paper_trading_enabled=False)
    with pytest.raises(RuntimeError, match="PAPER_TRADING_ENABLED"):
        s.validate()
