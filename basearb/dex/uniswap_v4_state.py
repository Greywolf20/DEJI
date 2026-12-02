
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from ..registry import registry
from .abi import decode_int, decode_uint, encode_call
from .pool_state import (
    Q192,
    PoolStateError,
    _token_metadata,
    _validate_block_number,
    _validate_pool_address,
)
from .uniswap_v4_pool_id import compute_pool_id

# Official Uniswap V4 deployments on Base Mainnet (chain ID 8453),
# loaded from config/dex_registry.yaml (single source of truth).
BASE_V4_POOL_MANAGER = registry().uniswap_v4_pool_manager.lower()
BASE_V4_STATE_VIEW = registry().uniswap_v4_state_view.lower()

# PoolKey fee flag for dynamic-fee pools.
DYNAMIC_FEE_FLAG = 0x800000
MAX_LP_FEE = 1_000_000

# Uniswap V4 uses the zero address to represent native ETH.
ZERO_ADDRESS = "0x" + "0" * 40


@dataclass
class UniswapV4PoolStateSnapshot:
    protocol: str
    pool_type: str
    pool_address: str | None
    pool_id: str
    factory_or_manager: str

    token0: str
    token1: str

    reserve0: int | None
    reserve1: int | None
    stable: bool | None

    fee: int
    fee_unit: str
    lp_fee: int
    protocol_fee: int
    dynamic_fee: bool
    fee_model: str

    reserve_timestamp: int | None
    block_number: int
    observed_at: datetime

    token0_symbol: str | None = None
    token0_decimals: int | None = None
    token1_symbol: str | None = None
    token1_decimals: int | None = None

    sqrt_price_x96: int | None = None
    tick: int | None = None
    active_liquidity: int | None = None

    token1_per_token0: Decimal | None = None
    token0_per_token1: Decimal | None = None

    tick_spacing: int | None = None
    hooks: str | None = None


def _validate_pool_id(pool_id: str) -> str:
    if (
        not isinstance(pool_id, str)
        or len(pool_id) != 66
        or not pool_id.startswith("0x")
    ):
        raise PoolStateError(
            f"Invalid Uniswap V4 pool ID: {pool_id}"
        )

    try:
        int(pool_id[2:], 16)
    except ValueError as exc:
        raise PoolStateError(
            f"Invalid Uniswap V4 pool ID: {pool_id}"
        ) from exc

    return pool_id.lower()


def _validate_v4_token_address(address: str) -> str:
    """
    Validate a Uniswap V4 token address.

    Unlike V2/V3 pool token validation, V4 permits the zero address
    because it represents native ETH.
    """
    if (
        not isinstance(address, str)
        or len(address) != 42
        or not address.startswith("0x")
    ):
        raise PoolStateError(
            "Invalid Uniswap V4 token address"
        )

    try:
        bytes.fromhex(address[2:])
    except ValueError as exc:
        raise PoolStateError(
            "Invalid Uniswap V4 token address"
        ) from exc

    return address.lower()


async def _v4_token_metadata(
    rpc,
    token: str,
    block_tag: str,
) -> tuple[str | None, int | None]:
    """
    Return native ETH metadata or read ERC-20 metadata.

    Native ETH is represented by the zero address in V4 PoolKeys.
    It does not expose ERC-20 symbol() or decimals() methods.
    """
    if token.lower() == ZERO_ADDRESS:
        return "ETH", 18

    return await _token_metadata(
        rpc,
        token,
        block_tag,
    )


def _decode_hex_result(
    value: str,
    expected_words: int,
    label: str,
) -> None:
    if not isinstance(value, str):
        raise PoolStateError(
            f"{label} response is not hexadecimal data"
        )

    raw = value.removeprefix("0x")

    if len(raw) != expected_words * 64:
        raise PoolStateError(
            f"Invalid {label} response length"
        )

    try:
        bytes.fromhex(raw)
    except ValueError as exc:
        raise PoolStateError(
            f"Invalid hexadecimal {label} response"
        ) from exc


def _display_price(
    sqrt_price_x96: int,
    decimals0: int | None,
    decimals1: int | None,
) -> tuple[Decimal | None, Decimal | None]:
    if (
        sqrt_price_x96 <= 0
        or decimals0 is None
        or decimals1 is None
    ):
        return None, None

    raw_price = (
        Decimal(sqrt_price_x96) ** 2
        / Decimal(Q192)
    )

    adjustment = Decimal(10) ** (decimals0 - decimals1)
    token1_per_token0 = raw_price * adjustment

    if token1_per_token0 <= 0:
        return None, None

    return (
        token1_per_token0,
        Decimal(1) / token1_per_token0,
    )


async def read_uniswap_v4_state(
    rpc,
    pool,
    block_number: int,
) -> UniswapV4PoolStateSnapshot:
    """
    Read Uniswap V4 state through Base's deployed StateView.

    This is a read-only state reader. It does not submit transactions.

    Reads at one exact block:
    - StateView.getSlot0(poolId)
    - StateView.getLiquidity(poolId)
    - StateView deployed bytecode
    - ERC-20 token symbol and decimals where applicable

    Native ETH is represented by the zero address and receives
    the standard ETH metadata: symbol ETH, 18 decimals.

    V4 has no individual pool contract address. The pool is identified
    by its PoolId and managed by the shared PoolManager.

    PoolManager token balances are deliberately NOT treated as
    individual-pool reserves or balances.
    """

    if getattr(pool, "pool_type", None) != "uniswap_v4":
        raise PoolStateError(
            f"Unsupported pool type: {getattr(pool, 'pool_type', None)}"
        )

    _validate_block_number(block_number)

    manager = getattr(pool, "factory_or_manager", None)
    _validate_pool_address(manager)

    if manager.lower() != BASE_V4_POOL_MANAGER.lower():
        raise PoolStateError(
            "Discovered PoolManager does not match the official Base deployment"
        )

    pool_id = _validate_pool_id(
        getattr(pool, "pool_id", None)
    )

    token0 = getattr(pool, "token0", None)
    token1 = getattr(pool, "token1", None)

    if not isinstance(token0, str) or not isinstance(token1, str):
        raise PoolStateError(
            "V4 pool record is missing token addresses"
        )

    # V4-specific validation permits zero address for native ETH.
    # The shared V2/V3 validators remain unchanged.
    token0 = _validate_v4_token_address(token0)
    token1 = _validate_v4_token_address(token1)

    if token0 == token1:
        raise PoolStateError(
            "Uniswap V4 token addresses must be different"
        )

    discovered_fee = getattr(pool, "fee", None)

    if (
        isinstance(discovered_fee, bool)
        or not isinstance(discovered_fee, int)
        or discovered_fee < 0
        or discovered_fee >= (1 << 24)
    ):
        raise PoolStateError(
            "Invalid discovered Uniswap V4 fee value"
        )

    dynamic_fee = bool(discovered_fee & DYNAMIC_FEE_FLAG)

    if dynamic_fee and discovered_fee != DYNAMIC_FEE_FLAG:
        raise PoolStateError(
            "Unrecognised bits in the Uniswap V4 dynamic-fee flag"
        )

    if not dynamic_fee and discovered_fee > MAX_LP_FEE:
        raise PoolStateError(
            "Static Uniswap V4 fee exceeds the supported fee range"
        )

    tick_spacing = getattr(pool, "tick_spacing", None)

    if (
        isinstance(tick_spacing, bool)
        or not isinstance(tick_spacing, int)
        or not -(1 << 23) <= tick_spacing < (1 << 23)
    ):
        raise PoolStateError(
            "Invalid discovered Uniswap V4 tick spacing"
        )

    hooks = getattr(pool, "hooks", None)

    try:
        computed_pool_id = compute_pool_id(
            token0,
            token1,
            discovered_fee,
            tick_spacing,
            hooks,
        )
    except ValueError as exc:
        raise PoolStateError(
            f"Invalid Uniswap V4 PoolKey: {exc}"
        ) from exc

    if computed_pool_id != pool_id:
        raise PoolStateError(
            "Uniswap V4 PoolId does not match the independently "
            "computed PoolKey hash"
        )

    block_tag = hex(block_number)

    # Verify that the official StateView contract has bytecode at this
    # block before trusting calls to it.
    code_result, slot0_result, liquidity_result = await asyncio.gather(
        rpc.call(
            "eth_getCode",
            [BASE_V4_STATE_VIEW, block_tag],
        ),
        rpc.call(
            "eth_call",
            [
                {
                    "to": BASE_V4_STATE_VIEW,
                    "data": encode_call(
                        "getSlot0(bytes32)",
                        pool_id[2:],
                    ),
                },
                block_tag,
            ],
        ),
        rpc.call(
            "eth_call",
            [
                {
                    "to": BASE_V4_STATE_VIEW,
                    "data": encode_call(
                        "getLiquidity(bytes32)",
                        pool_id[2:],
                    ),
                },
                block_tag,
            ],
        ),
    )

    if (
        not isinstance(code_result, str)
        or not code_result.startswith("0x")
        or len(code_result) <= 2
    ):
        raise PoolStateError(
            "No StateView contract bytecode found on Base at the requested block"
        )

    try:
        code_bytes = bytes.fromhex(code_result[2:])
    except ValueError as exc:
        raise PoolStateError(
            "Invalid StateView bytecode response"
        ) from exc

    if not code_bytes or not any(code_bytes):
        raise PoolStateError(
            "StateView contract bytecode is empty"
        )

    _decode_hex_result(
        slot0_result,
        4,
        "Uniswap V4 StateView getSlot0",
    )

    _decode_hex_result(
        liquidity_result,
        1,
        "Uniswap V4 StateView getLiquidity",
    )

    sqrt_price_x96 = decode_uint(slot0_result, 0)
    tick = decode_int(slot0_result, 1, 24)
    protocol_fee = decode_uint(slot0_result, 2)
    lp_fee = decode_uint(slot0_result, 3)
    liquidity = decode_uint(liquidity_result)

    if sqrt_price_x96 >= (1 << 160):
        raise PoolStateError(
            "Uniswap V4 sqrtPriceX96 exceeds uint160"
        )

    if protocol_fee >= (1 << 24):
        raise PoolStateError(
            "Uniswap V4 protocol fee exceeds uint24"
        )

    if lp_fee >= (1 << 24) or lp_fee > MAX_LP_FEE:
        raise PoolStateError(
            "Uniswap V4 LP fee exceeds the supported fee range"
        )

    if liquidity >= (1 << 128):
        raise PoolStateError(
            "Uniswap V4 liquidity exceeds uint128"
        )

    # For static-fee pools, the PoolKey fee must match StateView's
    # current LP fee. For dynamic pools, the current LP fee may change.
    if not dynamic_fee and discovered_fee != lp_fee:
        raise PoolStateError(
            "Uniswap V4 static fee does not match StateView LP fee"
        )

    metadata0, metadata1 = await asyncio.gather(
        _v4_token_metadata(rpc, token0, block_tag),
        _v4_token_metadata(rpc, token1, block_tag),
    )

    symbol0, decimals0 = metadata0
    symbol1, decimals1 = metadata1

    price1, price0 = _display_price(
        sqrt_price_x96,
        decimals0,
        decimals1,
    )

    fee_model = (
        "DYNAMIC_HOOK_AFFECTED_CURRENT_STATE"
        if dynamic_fee
        else "STATIC"
    )

    return UniswapV4PoolStateSnapshot(
        protocol=getattr(pool, "protocol", "Uniswap"),
        pool_type="uniswap_v4",
        pool_address=None,
        pool_id=pool_id,
        factory_or_manager=manager,
        token0=token0,
        token1=token1,
        reserve0=None,
        reserve1=None,
        stable=None,
        fee=lp_fee,
        fee_unit="pips_1e6_current_state",
        lp_fee=lp_fee,
        protocol_fee=protocol_fee,
        dynamic_fee=dynamic_fee,
        fee_model=fee_model,
        reserve_timestamp=None,
        block_number=block_number,
        observed_at=datetime.now(UTC),
        token0_symbol=symbol0,
        token0_decimals=decimals0,
        token1_symbol=symbol1,
        token1_decimals=decimals1,
        sqrt_price_x96=sqrt_price_x96,
        tick=tick,
        active_liquidity=liquidity,
        token1_per_token0=price1,
        token0_per_token1=price0,
        tick_spacing=tick_spacing,
        hooks=hooks,
    )
