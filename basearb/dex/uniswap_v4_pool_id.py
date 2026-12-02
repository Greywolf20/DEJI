from __future__ import annotations

from ..keccak import keccak256


def _address_word(value: str, label: str) -> bytes:
    if not isinstance(value, str) or len(value) != 42 or not value.startswith("0x"):
        raise ValueError(f"Invalid Uniswap V4 {label} address")
    try:
        raw = bytes.fromhex(value[2:])
    except ValueError as exc:
        raise ValueError(f"Invalid hexadecimal Uniswap V4 {label} address") from exc
    if len(raw) != 20:
        raise ValueError(f"Invalid Uniswap V4 {label} address")
    return b"\x00" * 12 + raw


def compute_pool_id(
    currency0: str,
    currency1: str,
    fee: int,
    tick_spacing: int,
    hooks: str,
) -> str:
    """Calculate Uniswap V4 PoolId from its ABI-encoded PoolKey."""
    word0 = _address_word(currency0, "currency0")
    word1 = _address_word(currency1, "currency1")
    hooks_word = _address_word(hooks, "hooks")

    if currency0.lower() >= currency1.lower():
        raise ValueError("Uniswap V4 currency0 must be lower than currency1")
    if isinstance(fee, bool) or not isinstance(fee, int) or not 0 <= fee < (1 << 24):
        raise ValueError("Uniswap V4 fee must fit uint24")
    if (
        isinstance(tick_spacing, bool)
        or not isinstance(tick_spacing, int)
        or not -(1 << 23) <= tick_spacing < (1 << 23)
    ):
        raise ValueError("Uniswap V4 tickSpacing must fit int24")

    fee_word = fee.to_bytes(32, "big")
    spacing_word = (tick_spacing % (1 << 256)).to_bytes(32, "big")
    encoded_pool_key = word0 + word1 + fee_word + spacing_word + hooks_word
    return "0x" + keccak256(encoded_pool_key).hex()