import pytest

from basearb.config import Settings
from basearb.dex import discovery, uniswap_v4_state
from basearb.registry import RegistryError, load_registry, registry


def test_registry_loads_from_yaml_and_feeds_code():
    reg = registry()
    assert reg.chain_id == 8453
    assert discovery.AERODROME_REGISTRY == reg.aerodrome_factory_registry
    assert discovery.UNISWAP_V3_FACTORY == reg.uniswap_v3_factory
    assert discovery.UNISWAP_V4_POOL_MANAGER == reg.uniswap_v4_pool_manager
    assert uniswap_v4_state.BASE_V4_STATE_VIEW == reg.uniswap_v4_state_view.lower()


def test_registry_rejects_malformed_file(tmp_path):
    bad = tmp_path / "dex_registry.yaml"
    bad.write_text("chain_id: 8453\ndexes: {}\n")
    with pytest.raises(RegistryError, match="Malformed"):
        load_registry(bad)


def test_registry_rejects_bad_address(tmp_path):
    text = (
        "chain_id: 8453\ndexes:\n"
        "  aerodrome: {contracts: {factory_registry: '0x12', fallback_v2_pool_factory: '0x12', router: '0x12'}}\n"
        "  uniswap_v3: {contracts: {factory: '0x12'}}\n"
        "  uniswap_v4: {contracts: {pool_manager: '0x12', state_view: '0x12'}}\n"
    )
    bad = tmp_path / "r.yaml"
    bad.write_text(text)
    with pytest.raises(RegistryError, match="Invalid address"):
        load_registry(bad)


def test_registry_missing_file(tmp_path):
    with pytest.raises(RegistryError, match="not found"):
        load_registry(tmp_path / "nope.yaml")


def test_settings_read_env_at_creation_time(monkeypatch):
    monkeypatch.setenv("REQUEST_TIMEOUT_SECONDS", "7")
    assert Settings().timeout == 7
    monkeypatch.setenv("REQUEST_TIMEOUT_SECONDS", "9")
    assert Settings().timeout == 9


def test_max_log_range_setting(monkeypatch):
    monkeypatch.setenv("MAX_LOG_RANGE", "500")
    assert Settings().max_log_range == 500
    with pytest.raises(ValueError, match="MAX_LOG_RANGE"):
        Settings(max_log_range=0).validate()
