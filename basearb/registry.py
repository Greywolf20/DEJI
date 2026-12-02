"""Single source of truth for Base Mainnet DEX deployment addresses.

Addresses live in ``config/dex_registry.yaml``. Set ``BASEARB_CONFIG_DIR`` to
point at a different config directory.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

_ADDRESS_LEN = 42


class RegistryError(RuntimeError):
    """Raised when the deployment registry is missing or malformed."""


@dataclass(frozen=True)
class DexRegistry:
    chain_id: int
    aerodrome_factory_registry: str
    aerodrome_v2_pool_factory: str
    aerodrome_router: str
    uniswap_v3_factory: str
    uniswap_v4_pool_manager: str
    uniswap_v4_state_view: str


def config_dir() -> Path:
    override = os.getenv("BASEARB_CONFIG_DIR")
    if override:
        return Path(override)
    return Path(__file__).resolve().parent.parent / "config"


def _address(value: object, label: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != _ADDRESS_LEN
        or not value.startswith("0x")
    ):
        raise RegistryError(f"Invalid address for {label}: {value!r}")
    try:
        int(value[2:], 16)
    except ValueError as exc:
        raise RegistryError(f"Invalid address for {label}: {value!r}") from exc
    return value


def load_registry(path: str | Path | None = None) -> DexRegistry:
    target = Path(path) if path else config_dir() / "dex_registry.yaml"
    if not target.is_file():
        raise RegistryError(f"DEX registry not found: {target}")
    data = yaml.safe_load(target.read_text(encoding="utf-8"))
    try:
        dexes = data["dexes"]
        aero = dexes["aerodrome"]["contracts"]
        v3 = dexes["uniswap_v3"]["contracts"]
        v4 = dexes["uniswap_v4"]["contracts"]
        chain_id = int(data["chain_id"])
        return DexRegistry(
            chain_id=chain_id,
            aerodrome_factory_registry=_address(aero["factory_registry"], "aerodrome.factory_registry"),
            aerodrome_v2_pool_factory=_address(aero["fallback_v2_pool_factory"], "aerodrome.fallback_v2_pool_factory"),
            aerodrome_router=_address(aero["router"], "aerodrome.router"),
            uniswap_v3_factory=_address(v3["factory"], "uniswap_v3.factory"),
            uniswap_v4_pool_manager=_address(v4["pool_manager"], "uniswap_v4.pool_manager"),
            uniswap_v4_state_view=_address(v4["state_view"], "uniswap_v4.state_view"),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RegistryError(f"Malformed DEX registry {target}: {exc!r}") from exc


@lru_cache(maxsize=1)
def registry() -> DexRegistry:
    reg = load_registry()
    if reg.chain_id != 8453:
        raise RegistryError("DEX registry is not for Base Mainnet (8453)")
    return reg
