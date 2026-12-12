from __future__ import annotations

import asyncio
import csv
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from basearb.dex.pool_state import (
    read_aerodrome_v2_state,
    read_uniswap_v3_state,
)
from basearb.dex.slipstream_state import read_slipstream_state
from basearb.dex.tick_data import read_pool_tick_window
from basearb.dex.uniswap_v4_state import (
    BASE_V4_STATE_VIEW,
    ZERO_ADDRESS,
    read_uniswap_v4_state,
)
from basearb.dex.uniswap_v4_ticks import (
    read_uniswap_v4_tick_data,
    tick_to_bitmap_position,
)

logger = logging.getLogger(__name__)

SUPPORTED_POOL_TYPES = {
    "aerodrome_v2",
    "aerodrome_slipstream",
    "uniswap_v3",
    "uniswap_v4",
}

DEFAULT_V4_TICK_WORD_RADIUS = 1


# =========================================================
# POOL RECORD ADAPTER
# =========================================================

def _pool_state_argument(
    record: dict[str, Any],
) -> SimpleNamespace:
    """Build a metadata object for an address-based (V2/V3/Slipstream) pool."""
    address = record.get("pool_address")

    if not isinstance(address, str) or not address:
        raise ValueError("Pool record has no valid pool_address")

    return SimpleNamespace(**record)


def _v4_pool_state_argument(
    record: dict[str, Any],
) -> SimpleNamespace:
    """Build a metadata object for a PoolId-based V4 pool."""
    return SimpleNamespace(**record)


# =========================================================
# INPUT
# =========================================================

def load_pool_records(
    input_path: str | Path,
) -> list[dict[str, Any]]:
    """Load and validate discovered pool records."""

    path = Path(input_path)

    if not path.exists():
        raise FileNotFoundError(
            f"Pool discovery report not found: {path}"
        )

    with path.open("r", encoding="utf-8") as file:
        data = json.load(file)

    if not isinstance(data, list):
        raise ValueError(
            "Pool discovery report must contain a JSON list."
        )

    records = []

    for index, record in enumerate(data):
        if not isinstance(record, dict):
            raise ValueError(
                f"Pool record at index {index} must be a JSON object."
            )

        records.append(record)

    return records


# =========================================================
# ACTIVITY CLASSIFICATION
# =========================================================

def classify_activity(
    days_since_activity: float,
) -> str:
    """Classify pool activity based on elapsed days."""

    if days_since_activity < 1:
        return "RECENTLY ACTIVE"

    if days_since_activity <= 30:
        return "LOW ACTIVITY"

    return "POTENTIALLY DORMANT"


def _classify_v2_activity(
    reserve0: Any,
    reserve1: Any,
    reserve_timestamp: Any,
    block_timestamp: Any,
) -> str:
    """Classify Aerodrome V2 pool activity."""

    try:
        reserve0 = int(reserve0)
        reserve1 = int(reserve1)
    except (TypeError, ValueError, OverflowError):
        return "INVALID_RESERVE_DATA"

    if reserve0 < 0 or reserve1 < 0:
        return "INVALID_RESERVE_DATA"

    if reserve0 == 0 or reserve1 == 0:
        return "NO_LIQUIDITY"

    try:
        reserve_timestamp = int(reserve_timestamp)
        block_timestamp = int(block_timestamp)
    except (TypeError, ValueError, OverflowError):
        return "UNKNOWN_TIMESTAMP"

    if reserve_timestamp <= 0 or block_timestamp <= 0:
        return "UNKNOWN_TIMESTAMP"

    if reserve_timestamp > block_timestamp:
        return "INVALID_FUTURE_TIMESTAMP"

    days_since_activity = (
        block_timestamp - reserve_timestamp
    ) / 86400

    return classify_activity(days_since_activity)


# =========================================================
# V2 BALANCE VERIFICATION
# =========================================================

def _integer_value(value: Any) -> int | None:
    """Convert a value to an integer without guessing."""

    if value is None:
        return None

    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _v2_liquidity_status(
    reserve0: Any,
    reserve1: Any,
    balance0: Any,
    balance1: Any,
) -> str:
    """Compare V2 reserves with actual ERC-20 balances."""

    reserve0 = _integer_value(reserve0)
    reserve1 = _integer_value(reserve1)
    balance0 = _integer_value(balance0)
    balance1 = _integer_value(balance1)

    if (
        reserve0 is None
        or reserve1 is None
        or balance0 is None
        or balance1 is None
    ):
        return "BALANCE_UNAVAILABLE"

    if reserve0 < 0 or reserve1 < 0:
        return "INVALID_RESERVE_DATA"

    if balance0 < 0 or balance1 < 0:
        return "BALANCE_UNAVAILABLE"

    if reserve0 != balance0 or reserve1 != balance1:
        return "RESERVE_BALANCE_MISMATCH"

    if reserve0 == 0 and reserve1 == 0:
        return "NO_LIQUIDITY"

    if reserve0 == 0 or reserve1 == 0:
        return "INSUFFICIENT_TWO_SIDED_LIQUIDITY"

    return "LIQUIDITY_AVAILABLE"


# =========================================================
# REPORT WRITING
# =========================================================

def write_activity_reports(
    report_dir: str | Path,
    report: dict[str, Any],
) -> tuple[str, str]:
    """Write pool activity reports in JSON and CSV formats."""

    directory = Path(report_dir)
    directory.mkdir(parents=True, exist_ok=True)

    json_path = directory / "pool_activity.json"
    csv_path = directory / "pool_activity.csv"

    with json_path.open(
        "w",
        encoding="utf-8",
    ) as file:
        json.dump(
            report,
            file,
            indent=2,
            default=str,
        )

    pools = report.get("pools", [])

    preferred_fields = [
        "protocol",
        "pool_type",
        "pool_address",
        "factory_or_manager",
        "pool_id",
        "token0",
        "token1",
        "token0_symbol",
        "token1_symbol",
        "token0_decimals",
        "token1_decimals",
        "reserve0",
        "reserve1",
        "reserve0_display",
        "reserve1_display",
        "reserve_timestamp",
        "token0_balance",
        "token1_balance",
        "token0_balance_display",
        "token1_balance_display",
        "sqrt_price_x96",
        "tick",
        "active_liquidity",
        "token1_per_token0",
        "token0_per_token1",
        "fee",
        "fee_unit",
        "protocol_fee",
        "lp_fee",
        "dynamic_fee",
        "fee_model",
        "tick_spacing",
        "hooks",
        "tick_data_status",
        "tick_data_block_number",
        "tick_bitmap_word_positions",
        "tick_bitmap_words",
        "tick_initialized_tick_count",
        "tick_initialized_ticks",
        "tick_coverage_min_tick",
        "tick_coverage_max_tick",
        "tick_coverage_complete",
        "tick_data_error",
        "stable",
        "block_number",
        "activity_status",
        "error",
    ]

    all_fields = set()

    for pool in pools:
        all_fields.update(pool.keys())

    fieldnames = [
        field
        for field in preferred_fields
        if field in all_fields
    ]

    fieldnames.extend(
        sorted(all_fields - set(fieldnames))
    )

    with csv_path.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as file:

        if fieldnames:
            writer = csv.DictWriter(
                file,
                fieldnames=fieldnames,
                extrasaction="ignore",
            )

            writer.writeheader()
            writer.writerows(pools)

    return str(json_path), str(csv_path)


# =========================================================
# BLOCK INFORMATION
# =========================================================

async def _get_block_context(
    rpc: Any,
) -> tuple[int, int]:
    """
    Obtain one consistent block number and timestamp.
    """

    block_number = await rpc.block_number()

    block = await rpc.call(
        "eth_getBlockByNumber",
        [hex(block_number), False],
    )

    if not isinstance(block, dict):
        raise RuntimeError(
            "RPC did not return a valid block object."
        )

    timestamp_value = block.get("timestamp")

    if timestamp_value is None:
        raise RuntimeError(
            "Block response does not contain a timestamp."
        )

    try:
        block_timestamp = int(timestamp_value, 16)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(
            "Block response contains an invalid timestamp."
        ) from exc

    return int(block_number), block_timestamp


# =========================================================
# SNAPSHOT SERIALIZATION
# =========================================================

def _snapshot_value(
    snapshot: Any,
    name: str,
    default: Any = None,
) -> Any:
    return getattr(snapshot, name, default)


def _base_result(
    record: dict[str, Any],
    block_number: int,
) -> dict[str, Any]:
    """Create a result using discovered pool information."""

    return {
        **record,
        "block_number": block_number,
        "activity_status": "READ_ERROR",
    }


def _validate_tick_word_radius(radius: int) -> None:
    if (
        isinstance(radius, bool)
        or not isinstance(radius, int)
        or radius < 0
        or radius > 8
    ):
        raise ValueError(
            "v4_tick_word_radius must be an integer from 0 to 8"
        )


def _tick_monitor_eligibility(snapshot: Any) -> tuple[bool, str]:
    """
    Tick collection is initially limited to static-fee,
    zero-hook pools. This does not imply quote eligibility.
    """

    if bool(_snapshot_value(snapshot, "dynamic_fee", True)):
        return False, "SKIPPED_DYNAMIC_FEE"

    hooks = _snapshot_value(snapshot, "hooks")

    if not isinstance(hooks, str):
        return False, "SKIPPED_UNKNOWN_HOOKS"

    if hooks.lower() != ZERO_ADDRESS.lower():
        return False, "SKIPPED_NONZERO_HOOKS"

    return True, "ELIGIBLE"


async def _collect_v4_tick_sample(
    rpc: Any,
    snapshot: Any,
    block_number: int,
    word_radius: int,
) -> dict[str, Any]:
    """
    Read a bounded bitmap window and initialized tick liquidity.

    The returned window is explicitly marked incomplete. It must
    never be treated as the pool's complete tick map.
    """

    result: dict[str, Any] = {
        "tick_data_status": "NOT_READ",
        "tick_data_block_number": None,
        "tick_bitmap_word_positions": [],
        "tick_bitmap_words": {},
        "tick_initialized_tick_count": 0,
        "tick_initialized_ticks": [],
        "tick_coverage_min_tick": None,
        "tick_coverage_max_tick": None,
        "tick_coverage_complete": False,
        "tick_data_error": None,
    }

    eligible, eligibility_status = _tick_monitor_eligibility(
        snapshot
    )

    if not eligible:
        result["tick_data_status"] = eligibility_status
        return result

    tick = _snapshot_value(snapshot, "tick")
    tick_spacing = _snapshot_value(snapshot, "tick_spacing")

    try:
        center_word, _ = tick_to_bitmap_position(
            tick,
            tick_spacing,
        )

        word_positions = list(
            range(
                center_word - word_radius,
                center_word + word_radius + 1,
            )
        )

        tick_data = await read_uniswap_v4_tick_data(
            rpc=rpc,
            state_view_address=BASE_V4_STATE_VIEW,
            pool_id=snapshot.pool_id,
            word_positions=word_positions,
            tick_spacing=tick_spacing,
            block_number=block_number,
        )

        if tick_data.block_number != block_number:
            raise RuntimeError(
                "V4 tick data block does not match pool state block"
            )

        actual_positions = sorted(tick_data.bitmaps)

        initialized_ticks = [
            {
                "tick": tick_index,
                "liquidity_gross": values[0],
                "liquidity_net": values[1],
            }
            for tick_index, values in sorted(
                tick_data.ticks.items()
            )
        ]

        result.update(
            {
                "tick_data_status": "READ_OK",
                "tick_data_block_number": tick_data.block_number,
                "tick_bitmap_word_positions": actual_positions,
                "tick_bitmap_words": {
                    str(position): hex(bitmap)
                    for position, bitmap in sorted(
                        tick_data.bitmaps.items()
                    )
                },
                "tick_initialized_tick_count": len(
                    initialized_ticks
                ),
                "tick_initialized_ticks": initialized_ticks,
            }
        )

        if actual_positions:
            result["tick_coverage_min_tick"] = (
                min(actual_positions) * 256 * tick_spacing
            )
            result["tick_coverage_max_tick"] = (
                ((max(actual_positions) + 1) * 256 - 1)
                * tick_spacing
            )

        return result

    except Exception as exc:
        logger.exception(
            "Uniswap V4 tick data read failed: %s",
            _snapshot_value(snapshot, "pool_id"),
        )

        result["tick_data_status"] = "TICK_READ_ERROR"
        result["tick_data_error"] = str(exc)
        return result


async def _collect_pool_tick_sample(
    rpc: Any,
    pool_address: str,
    tick: Any,
    tick_spacing: Any,
    block_number: int,
    word_radius: int,
) -> dict[str, Any]:
    """Bounded tick-bitmap window for V3 / Slipstream pools.

    Same result keys as the V4 sample. The window is never the full tick map:
    ``tick_coverage_min_tick`` / ``tick_coverage_max_tick`` say what is known.
    """

    result: dict[str, Any] = {
        "tick_data_status": "NOT_READ",
        "tick_data_block_number": None,
        "tick_bitmap_word_positions": [],
        "tick_bitmap_words": {},
        "tick_initialized_tick_count": 0,
        "tick_initialized_ticks": [],
        "tick_coverage_min_tick": None,
        "tick_coverage_max_tick": None,
        "tick_coverage_complete": False,
        "tick_data_error": None,
    }

    try:
        center_word, _ = tick_to_bitmap_position(tick, tick_spacing)

        window = await read_pool_tick_window(
            rpc,
            pool_address,
            range(center_word - word_radius, center_word + word_radius + 1),
            tick_spacing,
            block_number,
        )

        coverage = window.coverage

        result.update(
            {
                "tick_data_status": "READ_OK",
                "tick_data_block_number": window.block_number,
                "tick_bitmap_word_positions": sorted(window.bitmaps),
                "tick_bitmap_words": {
                    str(position): hex(bitmap)
                    for position, bitmap in sorted(window.bitmaps.items())
                },
                "tick_initialized_tick_count": len(window.ticks),
                "tick_initialized_ticks": [
                    {
                        "tick": tick_index,
                        "liquidity_gross": values[0],
                        "liquidity_net": values[1],
                    }
                    for tick_index, values in sorted(window.ticks.items())
                ],
                "tick_coverage_min_tick": coverage[0] if coverage else None,
                "tick_coverage_max_tick": coverage[1] if coverage else None,
            }
        )

        return result

    except Exception as exc:
        logger.exception("Tick data read failed: %s", pool_address)
        result["tick_data_status"] = "TICK_READ_ERROR"
        result["tick_data_error"] = str(exc)
        return result


# =========================================================
# AERODROME V2
# =========================================================

async def _monitor_aerodrome_v2(
    rpc: Any,
    record: dict[str, Any],
    block_number: int,
    block_timestamp: int,
    semaphore: asyncio.Semaphore,
) -> dict[str, Any]:

    result = _base_result(record, block_number)

    async with semaphore:
        try:
            snapshot = await read_aerodrome_v2_state(
                rpc,
                _pool_state_argument(record),
                block_number,
            )

            result.update(
                {
                    "protocol": snapshot.protocol,
                    "pool_type": snapshot.pool_type,
                    "pool_address": snapshot.pool_address,
                    "token0": snapshot.token0,
                    "token0_symbol": snapshot.token0_symbol,
                    "token0_decimals": snapshot.token0_decimals,
                    "token1": snapshot.token1,
                    "token1_symbol": snapshot.token1_symbol,
                    "token1_decimals": snapshot.token1_decimals,
                    "reserve0": snapshot.reserve0,
                    "reserve1": snapshot.reserve1,
                    "reserve0_display": _snapshot_value(
                        snapshot,
                        "reserve0_display",
                    ),
                    "reserve1_display": _snapshot_value(
                        snapshot,
                        "reserve1_display",
                    ),
                    "reserve_timestamp": snapshot.reserve_timestamp,
                    "stable": _snapshot_value(
                        snapshot,
                        "stable",
                    ),
                    "fee": snapshot.fee,
                    "fee_unit": snapshot.fee_unit,
                    "token0_balance": _snapshot_value(
                        snapshot,
                        "token0_balance",
                    ),
                    "token1_balance": _snapshot_value(
                        snapshot,
                        "token1_balance",
                    ),
                    "token0_balance_display": _snapshot_value(
                        snapshot,
                        "token0_balance_display",
                    ),
                    "token1_balance_display": _snapshot_value(
                        snapshot,
                        "token1_balance_display",
                    ),
                }
            )

            has_balance_fields = (
                hasattr(snapshot, "token0_balance")
                and hasattr(snapshot, "token1_balance")
            )

            if has_balance_fields:
                liquidity_status = _v2_liquidity_status(
                    snapshot.reserve0,
                    snapshot.reserve1,
                    snapshot.token0_balance,
                    snapshot.token1_balance,
                )

                if liquidity_status != "LIQUIDITY_AVAILABLE":
                    result["activity_status"] = liquidity_status
                    return result

            result["activity_status"] = _classify_v2_activity(
                snapshot.reserve0,
                snapshot.reserve1,
                snapshot.reserve_timestamp,
                block_timestamp,
            )

            return result

        except Exception as exc:
            logger.exception(
                "Aerodrome V2 pool monitoring failed: %s",
                record.get("pool_address"),
            )

            result["activity_status"] = "READ_ERROR"
            result["error"] = str(exc)

            return result


# =========================================================
# UNISWAP V3
# =========================================================

async def _monitor_uniswap_v3(
    rpc: Any,
    record: dict[str, Any],
    block_number: int,
    semaphore: asyncio.Semaphore,
    include_tick_data: bool = True,
    tick_word_radius: int = DEFAULT_V4_TICK_WORD_RADIUS,
) -> dict[str, Any]:

    result = _base_result(record, block_number)

    async with semaphore:
        try:
            snapshot = await read_uniswap_v3_state(
                rpc,
                _pool_state_argument(record),
                block_number,
            )

            result.update(
                {
                    "protocol": snapshot.protocol,
                    "pool_type": snapshot.pool_type,
                    "pool_address": snapshot.pool_address,
                    "token0": snapshot.token0,
                    "token0_symbol": snapshot.token0_symbol,
                    "token0_decimals": snapshot.token0_decimals,
                    "token1": snapshot.token1,
                    "token1_symbol": snapshot.token1_symbol,
                    "token1_decimals": snapshot.token1_decimals,
                    "sqrt_price_x96": snapshot.sqrt_price_x96,
                    "tick": snapshot.tick,
                    "active_liquidity": snapshot.active_liquidity,
                    "token0_balance": snapshot.token0_balance,
                    "token1_balance": snapshot.token1_balance,
                    "token0_balance_display": snapshot.token0_balance_display,
                    "token1_balance_display": snapshot.token1_balance_display,
                    "token1_per_token0": snapshot.token1_per_token0,
                    "token0_per_token1": snapshot.token0_per_token1,
                    "reserve0": None,
                    "reserve1": None,
                    "reserve_timestamp": None,
                    "stable": None,
                    "fee": snapshot.fee,
                    "fee_unit": snapshot.fee_unit,
                    "activity_status": "STATE_AVAILABLE",
                }
            )

            if include_tick_data and snapshot.active_liquidity is not None:
                result.update(
                    await _collect_pool_tick_sample(
                        rpc,
                        snapshot.pool_address,
                        snapshot.tick,
                        record.get("tick_spacing"),
                        block_number,
                        tick_word_radius,
                    )
                )
            else:
                result["tick_data_status"] = "DISABLED"

            return result

        except Exception as exc:
            logger.exception(
                "Uniswap V3 pool monitoring failed: %s",
                record.get("pool_address"),
            )

            result["activity_status"] = "READ_ERROR"
            result["error"] = str(exc)

            return result


# =========================================================
# AERODROME SLIPSTREAM
# =========================================================

async def _monitor_slipstream(
    rpc: Any,
    record: dict[str, Any],
    block_number: int,
    semaphore: asyncio.Semaphore,
    include_tick_data: bool = True,
    tick_word_radius: int = DEFAULT_V4_TICK_WORD_RADIUS,
) -> dict[str, Any]:

    result = _base_result(record, block_number)

    async with semaphore:
        try:
            snapshot = await read_slipstream_state(
                rpc,
                _pool_state_argument(record),
                block_number,
            )

            result.update(
                {
                    "protocol": snapshot.protocol,
                    "pool_type": snapshot.pool_type,
                    "pool_address": snapshot.pool_address,
                    "token0": snapshot.token0,
                    "token0_symbol": snapshot.token0_symbol,
                    "token0_decimals": snapshot.token0_decimals,
                    "token1": snapshot.token1,
                    "token1_symbol": snapshot.token1_symbol,
                    "token1_decimals": snapshot.token1_decimals,
                    "sqrt_price_x96": snapshot.sqrt_price_x96,
                    "tick": snapshot.tick,
                    "active_liquidity": snapshot.active_liquidity,
                    "token0_balance": snapshot.token0_balance,
                    "token1_balance": snapshot.token1_balance,
                    "token0_balance_display": snapshot.token0_balance_display,
                    "token1_balance_display": snapshot.token1_balance_display,
                    "token1_per_token0": snapshot.token1_per_token0,
                    "token0_per_token1": snapshot.token0_per_token1,
                    "reserve0": None,
                    "reserve1": None,
                    "reserve_timestamp": None,
                    "stable": None,
                    "fee": snapshot.fee,
                    "fee_unit": snapshot.fee_unit,
                    "activity_status": (
                        "STATE_AVAILABLE"
                        if snapshot.active_liquidity > 0
                        else "NO_ACTIVE_LIQUIDITY"
                    ),
                }
            )

            if include_tick_data and snapshot.active_liquidity is not None:
                result.update(
                    await _collect_pool_tick_sample(
                        rpc,
                        snapshot.pool_address,
                        snapshot.tick,
                        record.get("tick_spacing"),
                        block_number,
                        tick_word_radius,
                    )
                )
            else:
                result["tick_data_status"] = "DISABLED"

            return result

        except Exception as exc:
            logger.exception(
                "Aerodrome Slipstream pool monitoring failed: %s",
                record.get("pool_address"),
            )

            result["activity_status"] = "READ_ERROR"
            result["error"] = str(exc)

            return result


# =========================================================
# UNISWAP V4
# =========================================================

async def _monitor_uniswap_v4(
    rpc: Any,
    record: dict[str, Any],
    block_number: int,
    semaphore: asyncio.Semaphore,
    include_tick_data: bool = True,
    tick_word_radius: int = DEFAULT_V4_TICK_WORD_RADIUS,
) -> dict[str, Any]:

    _validate_tick_word_radius(tick_word_radius)

    result = _base_result(record, block_number)

    async with semaphore:
        try:
            snapshot = await read_uniswap_v4_state(
                rpc,
                _v4_pool_state_argument(record),
                block_number,
            )

            result.update(
                {
                    "protocol": snapshot.protocol,
                    "pool_type": snapshot.pool_type,
                    "pool_address": None,
                    "pool_id": snapshot.pool_id,
                    "factory_or_manager": snapshot.factory_or_manager,
                    "token0": snapshot.token0,
                    "token0_symbol": snapshot.token0_symbol,
                    "token0_decimals": snapshot.token0_decimals,
                    "token1": snapshot.token1,
                    "token1_symbol": snapshot.token1_symbol,
                    "token1_decimals": snapshot.token1_decimals,
                    "sqrt_price_x96": snapshot.sqrt_price_x96,
                    "tick": snapshot.tick,
                    "active_liquidity": snapshot.active_liquidity,
                    "token1_per_token0": snapshot.token1_per_token0,
                    "token0_per_token1": snapshot.token0_per_token1,
                    "reserve0": None,
                    "reserve1": None,
                    "reserve_timestamp": None,
                    "stable": None,
                    "token0_balance": None,
                    "token1_balance": None,
                    "token0_balance_display": None,
                    "token1_balance_display": None,
                    "fee": snapshot.fee,
                    "fee_unit": snapshot.fee_unit,
                    "lp_fee": snapshot.lp_fee,
                    "protocol_fee": snapshot.protocol_fee,
                    "dynamic_fee": snapshot.dynamic_fee,
                    "fee_model": snapshot.fee_model,
                    "tick_spacing": snapshot.tick_spacing,
                    "hooks": snapshot.hooks,
                    "activity_status": (
                        "STATE_AVAILABLE"
                        if snapshot.active_liquidity > 0
                        else "NO_ACTIVE_LIQUIDITY"
                    ),
                }
            )

            if include_tick_data:
                result.update(
                    await _collect_v4_tick_sample(
                        rpc=rpc,
                        snapshot=snapshot,
                        block_number=block_number,
                        word_radius=tick_word_radius,
                    )
                )
            else:
                result.update(
                    {
                        "tick_data_status": "DISABLED",
                        "tick_data_block_number": None,
                        "tick_bitmap_word_positions": [],
                        "tick_bitmap_words": {},
                        "tick_initialized_tick_count": 0,
                        "tick_initialized_ticks": [],
                        "tick_coverage_min_tick": None,
                        "tick_coverage_max_tick": None,
                        "tick_coverage_complete": False,
                        "tick_data_error": None,
                    }
                )

            return result

        except Exception as exc:
            logger.exception(
                "Uniswap V4 pool monitoring failed: %s",
                record.get("pool_id"),
            )

            result["activity_status"] = "READ_ERROR"
            result["error"] = str(exc)

            return result


# =========================================================
# MAIN MONITOR
# =========================================================

async def monitor_pools(
    rpc: Any,
    input_path: str | Path,
    report_dir: str | Path,
    concurrency: int = 2,
    include_v4_tick_data: bool = True,
    v4_tick_word_radius: int = DEFAULT_V4_TICK_WORD_RADIUS,
    include_tick_data: bool = True,
    quiet: bool = False,
) -> dict[str, Any]:
    """
    Monitor discovered Aerodrome (V2 and Slipstream) and Uniswap V3/V4 pools.

    ``monitor_aerodrome_v2_pools`` is kept as a backwards-compatible alias.

    V4 tick data is a bounded sample around the current tick.
    It is not a complete pool tick map and must not be used as
    complete swap-quote coverage.

    This monitor performs read-only blockchain calls.
    It does not sign, approve, or submit transactions.
    """

    if (
        isinstance(concurrency, bool)
        or not isinstance(concurrency, int)
        or concurrency < 1
    ):
        raise ValueError(
            "concurrency must be an integer of at least 1"
        )

    _validate_tick_word_radius(v4_tick_word_radius)

    records = load_pool_records(input_path)

    block_number, block_timestamp = await _get_block_context(rpc)

    v2_records = [
        record
        for record in records
        if record.get("pool_type") == "aerodrome_v2"
    ]

    slipstream_records = [
        record
        for record in records
        if record.get("pool_type") == "aerodrome_slipstream"
    ]

    v3_records = [
        record
        for record in records
        if record.get("pool_type") == "uniswap_v3"
    ]

    v4_records = [
        record
        for record in records
        if record.get("pool_type") == "uniswap_v4"
    ]

    unsupported_records = [
        record
        for record in records
        if record.get("pool_type") not in SUPPORTED_POOL_TYPES
    ]

    semaphore = asyncio.Semaphore(concurrency)

    tasks = []

    for record in records:

        pool_type = record.get("pool_type")

        if pool_type == "aerodrome_v2":
            tasks.append(
                _monitor_aerodrome_v2(
                    rpc,
                    record,
                    block_number,
                    block_timestamp,
                    semaphore,
                )
            )

        elif pool_type == "aerodrome_slipstream":
            tasks.append(
                _monitor_slipstream(
                    rpc,
                    record,
                    block_number,
                    semaphore,
                    include_tick_data=include_tick_data,
                    tick_word_radius=v4_tick_word_radius,
                )
            )

        elif pool_type == "uniswap_v3":
            tasks.append(
                _monitor_uniswap_v3(
                    rpc,
                    record,
                    block_number,
                    semaphore,
                    include_tick_data=include_tick_data,
                    tick_word_radius=v4_tick_word_radius,
                )
            )

        elif pool_type == "uniswap_v4":
            tasks.append(
                _monitor_uniswap_v4(
                    rpc,
                    record,
                    block_number,
                    semaphore,
                    include_tick_data=include_v4_tick_data,
                    tick_word_radius=v4_tick_word_radius,
                )
            )

    monitored_pools = (
        await asyncio.gather(*tasks)
        if tasks
        else []
    )

    activity_counts: dict[str, int] = {}
    tick_data_counts: dict[str, int] = {}

    for pool in monitored_pools:
        status = pool.get(
            "activity_status",
            "UNKNOWN",
        )

        activity_counts[status] = (
            activity_counts.get(status, 0) + 1
        )

        if pool.get("pool_type") in ("uniswap_v4", "uniswap_v3", "aerodrome_slipstream"):
            tick_status = pool.get(
                "tick_data_status",
                "UNKNOWN",
            )
            tick_data_counts[tick_status] = (
                tick_data_counts.get(tick_status, 0) + 1
            )

    report = {
        "network": "Base Mainnet",
        "chain_id": 8453,
        "block_number": block_number,
        "block_timestamp": block_timestamp,
        "total_discovered_pools": len(records),
        "total_supported_pools": (
            len(v2_records)
            + len(slipstream_records)
            + len(v3_records)
            + len(v4_records)
        ),
        "supported_aerodrome_v2_pools": len(v2_records),
        "supported_aerodrome_slipstream_pools": len(slipstream_records),
        "supported_uniswap_v3_pools": len(v3_records),
        "supported_uniswap_v4_pools": len(v4_records),
        "unsupported_pools_skipped": len(unsupported_records),
        "activity_counts": activity_counts,
        "v4_tick_data_enabled": bool(include_v4_tick_data),
        "v4_tick_word_radius": v4_tick_word_radius,
        "v4_tick_data_counts": tick_data_counts,
        "tick_data_counts": tick_data_counts,
        "tick_data_enabled": bool(include_tick_data),
        "paper_trading_only": True,
        "live_execution_enabled": False,
        "pools": monitored_pools,
    }

    json_path, csv_path = write_activity_reports(
        report_dir,
        report,
    )

    report["json_report"] = json_path
    report["csv_report"] = csv_path

    if not quiet:
        print("\n===== POOL MONITOR SUMMARY =====")
        print("Network: Base Mainnet")
        print(f"Block: {block_number}")
        print(f"Total discovered pools: {len(records)}")
        print(f"Supported Aerodrome V2: {len(v2_records)}")
        print(f"Supported Aerodrome Slipstream: {len(slipstream_records)}")
        print(f"Supported Uniswap V3: {len(v3_records)}")
        print(f"Supported Uniswap V4: {len(v4_records)}")
        print(f"Unsupported pools skipped: {len(unsupported_records)}")

        for status, count in sorted(activity_counts.items()):
            print(f"{status}: {count}")

        if include_v4_tick_data:
            print("\n===== V4 TICK DATA SUMMARY =====")
            for status, count in sorted(tick_data_counts.items()):
                print(f"{status}: {count}")

        print(f"JSON report: {json_path}")
        print(f"CSV report: {csv_path}")

    return report


# Backwards-compatible name (the monitor handles more than Aerodrome V2 now).
monitor_aerodrome_v2_pools = monitor_pools
