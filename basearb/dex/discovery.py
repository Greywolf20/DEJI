
from __future__ import annotations

import asyncio
import csv
import json
import logging
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ..keccak import topic
from ..registry import registry
from ..rpc import BaseRpc, RpcError
from .abi import (
    ZERO_ADDRESS,
    decode_address,
    decode_address_array,
    decode_int,
    decode_string,
    decode_uint,
    encode_address_arg,
    encode_call,
    encode_uint_arg,
    topic_address,
)
from .uniswap_v4_pool_id import compute_pool_id

# Official deployment addresses come from config/dex_registry.yaml.
AERODROME_REGISTRY = registry().aerodrome_factory_registry
UNISWAP_V3_FACTORY = registry().uniswap_v3_factory
UNISWAP_V4_POOL_MANAGER = registry().uniswap_v4_pool_manager

logger = logging.getLogger("basearb.discovery")

# Default log-range cap (Alchemy free tier). Override via Settings.max_log_range.
DEFAULT_MAX_LOG_RANGE = 10
DEFAULT_CONCURRENCY = 4

# Provider messages meaning "this block range / result set is too big".
# (Rate-limit errors are retried inside BaseRpc and never reach this check.)
_RANGE_ERROR_PHRASES = (
    "block range",
    "range is too large",
    "range too large",
    "too many results",
    "more than 10000 results",
    "query returned more than",
    "response size",
    "max range",
    "exceeds the range",
    "log response size exceeded",
)


def _is_range_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return any(phrase in message for phrase in _RANGE_ERROR_PHRASES)


EVENTS = {
    "aerodrome_v2": topic(
        "PoolCreated(address,address,bool,address,uint256)"
    ),
    "aerodrome_slipstream": topic(
        "PoolCreated(address,address,int24,address)"
    ),
    "uniswap_v3": topic(
        "PoolCreated(address,address,uint24,int24,address)"
    ),
    "uniswap_v4": topic(
        "Initialize(bytes32,address,address,uint24,int24,address,uint160,int24)"
    ),
}


@dataclass
class PoolRecord:
    protocol: str
    pool_type: str
    factory_or_manager: str
    pool_address: str | None
    pool_id: str | None
    token0: str
    token1: str
    fee: int | None
    fee_unit: str | None
    tick_spacing: int | None
    stable: bool | None
    hooks: str | None
    block_number: int
    transaction_hash: str
    log_index: int
    token0_symbol: str | None = None
    token0_decimals: int | None = None
    token1_symbol: str | None = None
    token1_decimals: int | None = None


class DexDiscovery:

    def __init__(
        self,
        rpc: BaseRpc,
        max_log_range: int = DEFAULT_MAX_LOG_RANGE,
        concurrency: int = DEFAULT_CONCURRENCY,
    ):
        if isinstance(max_log_range, bool) or max_log_range < 1:
            raise ValueError("max_log_range must be at least 1")
        if isinstance(concurrency, bool) or not 1 <= concurrency <= 64:
            raise ValueError("concurrency must be between 1 and 64")
        self.rpc = rpc
        self.max_log_range = max_log_range
        self.concurrency = concurrency
        # One budget shared by every concurrent scan so total in-flight
        # requests never exceed `concurrency`, however many factories run.
        self._request_slots = asyncio.Semaphore(concurrency)
        self.range_splits = 0

    async def _call(
        self,
        to: str,
        data: str,
        block: str = "latest",
    ) -> str:
        return await self.rpc.call(
            "eth_call",
            [{"to": to, "data": data}, block],
        )

    async def _assert_contract(
        self,
        address: str,
        label: str,
    ) -> None:
        code = await self.rpc.call(
            "eth_getCode",
            [address, "latest"],
        )

        if not isinstance(code, str) or code in ("0x", "0x0"):
            raise RuntimeError(
                f"No contract bytecode found for {label} at {address}"
            )

    async def _logs(
        self,
        address: str,
        event_topic: str,
        start: int,
        end: int,
    ) -> list[dict[str, Any]]:

        result = await self.rpc.call(
            "eth_getLogs",
            [{
                "address": address,
                "fromBlock": hex(start),
                "toBlock": hex(end),
                "topics": [event_topic],
            }],
        )

        return result

    async def _logs_adaptive(
        self,
        address: str,
        event_topic: str,
        start: int,
        end: int,
    ) -> list[dict[str, Any]]:
        """eth_getLogs that halves the range when the provider rejects it as too large."""
        try:
            async with self._request_slots:
                return await self._logs(address, event_topic, start, end)
        except RpcError as exc:
            if end <= start or not _is_range_error(exc):
                raise

            middle = (start + end) // 2
            self.range_splits += 1
            logger.warning(
                "Range %d-%d rejected by provider (%s); splitting at %d",
                start, end, exc, middle,
            )
            low = await self._logs_adaptive(address, event_topic, start, middle)
            high = await self._logs_adaptive(address, event_topic, middle + 1, end)
            return low + high

    async def aerodrome_factories(
        self,
    ) -> tuple[str, list[str]]:

        fallback_data = await self._call(
            AERODROME_REGISTRY,
            encode_call("fallbackPoolFactory()"),
        )

        fallback = decode_address(fallback_data)

        factories_data = await self._call(
            AERODROME_REGISTRY,
            encode_call("poolFactories()"),
        )

        factories = decode_address_array(factories_data)

        # Include the fallback factory once.
        ordered = list(dict.fromkeys([fallback, *factories]))

        return fallback, ordered

    async def classify_aerodrome_factory(
        self,
        factory: str,
        fallback: str,
    ) -> str | None:
        """Return the discovery kind for a registered Aerodrome factory.

        The fallback factory is the classic V2 factory. Any other factory is
        accepted as Slipstream only if it answers the Slipstream-specific
        ``tickSpacings()`` call; otherwise it is reported as unknown (None)
        rather than being guessed.
        """
        if factory.lower() == fallback.lower():
            return "aerodrome_v2"

        try:
            data = await self._call(factory, encode_call("tickSpacings()"))
            spacings = decode_address_array(data)  # same ABI shape: dynamic array
        except Exception:
            return None

        return "aerodrome_slipstream" if spacings is not None else None

    async def discover(
        self,
        start_block: int,
        end_block: int,
        chunk_size: int | None = None,
        enrich_tokens: bool = True,
    ) -> list[PoolRecord]:

        if chunk_size is None:
            chunk_size = self.max_log_range

        if start_block < 0 or end_block < start_block:
            raise ValueError("Invalid block range")

        if chunk_size < 1 or chunk_size > self.max_log_range:
            raise ValueError(
                f"chunk_size must be between 1 and {self.max_log_range} "
                "(set MAX_LOG_RANGE to match your RPC provider's eth_getLogs limit)"
            )

        logger.info("Starting block scan: %s - %s", f"{start_block:,}", f"{end_block:,}")

        fallback, aero_factories = await self.aerodrome_factories()

        await self._assert_contract(
            AERODROME_REGISTRY,
            "Aerodrome FactoryRegistry",
        )

        await self._assert_contract(
            fallback,
            "Aerodrome fallback pool factory",
        )

        await self._assert_contract(
            UNISWAP_V3_FACTORY,
            "Uniswap V3 factory",
        )

        await self._assert_contract(
            UNISWAP_V4_POOL_MANAGER,
            "Uniswap V4 PoolManager",
        )

        for factory in aero_factories:
            await self._assert_contract(
                factory,
                "Aerodrome registered pool factory",
            )

        # Decide every scan up front, then run them all concurrently. They
        # share one request budget, and results are concatenated in a fixed
        # order so output does not depend on completion order.
        scans: list[tuple[str, str, str]] = []

        for factory in aero_factories:

            kind = await self.classify_aerodrome_factory(factory, fallback)

            if kind is None:
                logger.warning(
                    "Skipping registered Aerodrome factory %s: not the V2 "
                    "fallback and does not look like Slipstream",
                    factory,
                )
                continue

            scans.append(("Aerodrome", kind, factory))

        scans.append(("Uniswap", "uniswap_v3", UNISWAP_V3_FACTORY))
        scans.append(("Uniswap", "uniswap_v4", UNISWAP_V4_POOL_MANAGER))

        results = await asyncio.gather(
            *(
                self._scan_factory(
                    protocol, kind, address, start_block, end_block, chunk_size
                )
                for protocol, kind, address in scans
            )
        )

        records: list[PoolRecord] = [
            record for scan_records in results for record in scan_records
        ]

        logger.info("Scanning finished. %d pool events found.", len(records))

        await self._enrich(
            records,
            include_token_metadata=enrich_tokens,
        )

        records.sort(
            key=lambda p: (
                p.block_number,
                p.log_index,
                p.protocol,
                p.pool_type,
            )
        )

        return records

    async def _scan_factory(
        self,
        protocol: str,
        kind: str,
        address: str,
        start: int,
        end: int,
        chunk_size: int,
    ) -> list[PoolRecord]:

        event_topic = EVENTS[kind]

        ranges = [
            (cursor, min(cursor + chunk_size - 1, end))
            for cursor in range(start, end + 1, chunk_size)
        ]

        total_chunks = len(ranges)
        completed_chunks = 0
        found = 0
        started = time.monotonic()

        logger.info(
            "%s %s: blocks %s-%s (%d RPC requests, concurrency %d)",
            protocol, kind, f"{start:,}", f"{end:,}", total_chunks, self.concurrency,
        )

        async def one(chunk_start: int, chunk_end: int) -> list[PoolRecord]:
            nonlocal completed_chunks, found

            logs = await self._logs_adaptive(address, event_topic, chunk_start, chunk_end)
            decoded = [self._decode_log(protocol, kind, address, entry) for entry in logs]

            completed_chunks += 1
            found += len(decoded)

            if completed_chunks % 25 == 0 or completed_chunks == total_chunks:
                logger.info(
                    "%s %s: %d/%d requests, %d pools found, %.1fs elapsed",
                    protocol, kind, completed_chunks, total_chunks, found,
                    time.monotonic() - started,
                )

            return decoded

        out: list[PoolRecord] = []

        # Bounded batches keep memory flat on very long ranges; the shared
        # semaphore (not the batch size) limits requests in flight.
        batch_size = max(self.concurrency * 8, 32)

        for offset in range(0, total_chunks, batch_size):
            batch = ranges[offset:offset + batch_size]
            results = await asyncio.gather(*(one(lo, hi) for lo, hi in batch))

            for chunk_records in results:
                out.extend(chunk_records)

        logger.info("%s %s: %d pools found", protocol, kind, len(out))

        return out

    def _decode_log(
        self,
        protocol: str,
        kind: str,
        emitter: str,
        log: dict[str, Any],
    ) -> PoolRecord:

        topics = log["topics"]

        data = log.get("data", "0x")

        block = int(log["blockNumber"], 16)

        log_index = int(log["logIndex"], 16)

        tx_hash = log["transactionHash"]

        if kind == "aerodrome_v2":

            token0 = topic_address(topics[1])
            token1 = topic_address(topics[2])

            stable = bool(int(topics[3], 16))

            pool = decode_address(data, 0)

            return PoolRecord(
                protocol,
                kind,
                emitter,
                pool,
                None,
                token0,
                token1,
                None,
                "basis_points_1e4",
                None,
                stable,
                None,
                block,
                tx_hash,
                log_index,
            )

        if kind == "aerodrome_slipstream":

            token0 = topic_address(topics[1])
            token1 = topic_address(topics[2])

            spacing = decode_int(topics[3], 0, 24)

            pool = decode_address(data, 0)

            return PoolRecord(
                protocol,
                kind,
                emitter,
                pool,
                None,
                token0,
                token1,
                None,
                "runtime_fee_not_queried",
                spacing,
                None,
                None,
                block,
                tx_hash,
                log_index,
            )

        if kind == "uniswap_v3":

            token0 = topic_address(topics[1])
            token1 = topic_address(topics[2])

            fee = int(topics[3], 16)

            spacing = decode_int(data, 0, 24)

            pool = decode_address(data, 1)

            return PoolRecord(
                protocol,
                kind,
                emitter,
                pool,
                None,
                token0,
                token1,
                fee,
                "pips_1e6",
                spacing,
                None,
                None,
                block,
                tx_hash,
                log_index,
            )

        if kind == "uniswap_v4":

            pool_id = topics[1].lower()

            if (
                not isinstance(pool_id, str)
                or len(pool_id) != 66
                or not pool_id.startswith("0x")
            ):
                raise ValueError(
                    "Invalid Uniswap V4 Initialize event PoolId"
                )

            try:
                int(pool_id[2:], 16)
            except ValueError as exc:
                raise ValueError(
                    "Invalid hexadecimal Uniswap V4 Initialize event PoolId"
                ) from exc

            token0 = topic_address(topics[2])
            token1 = topic_address(topics[3])

            fee = decode_uint(data, 0)

            spacing = decode_int(data, 1, 24)

            hooks = decode_address(data, 2)

            computed_pool_id = compute_pool_id(
                token0,
                token1,
                fee,
                spacing,
                hooks,
            )

            if computed_pool_id != pool_id:
                raise ValueError(
                    "Uniswap V4 Initialize event PoolId does not match "
                    "the independently computed PoolKey hash"
                )

            # V4 pools are PoolManager state entries,
            # not separately deployed pool contracts.

            return PoolRecord(
                protocol,
                "uniswap_v4",
                emitter,
                None,
                pool_id,
                token0,
                token1,
                fee,
                "pips_1e6_or_dynamic_flag",
                spacing,
                None,
                hooks,
                block,
                tx_hash,
                log_index,
            )

        raise ValueError(
            f"Unsupported DEX event type: {kind}"
        )

    async def _token_metadata(
        self,
        token: str,
    ) -> tuple[str | None, int | None]:

        if token.lower() == ZERO_ADDRESS:
            return "ETH", 18

        try:

            symbol_data, decimals_data = await asyncio.gather(
                self._call(
                    token,
                    encode_call("symbol()"),
                ),
                self._call(
                    token,
                    encode_call("decimals()"),
                ),
            )

            symbol = decode_string(symbol_data)

            decimals = decode_uint(decimals_data)

            if decimals > 255:
                return symbol or None, None

            return symbol or None, decimals

        except Exception:
            return None, None

    async def _enrich(
        self,
        records: list[PoolRecord],
        include_token_metadata: bool = True,
    ) -> None:

        # Keep RPC concurrency bounded for free-tier endpoints.
        semaphore = asyncio.Semaphore(8)

        metadata = {}

        if include_token_metadata:

            tokens = sorted(
                {p.token0 for p in records}
                | {p.token1 for p in records}
            )

            async def one(token: str):

                async with semaphore:

                    return (
                        token,
                        await self._token_metadata(token),
                    )

            metadata = dict(
                await asyncio.gather(
                    *(one(token) for token in tokens)
                )
            )

        async def pool_fee(pool: PoolRecord):

            if (
                pool.pool_type != "aerodrome_v2"
                or pool.pool_address is None
                or pool.stable is None
            ):
                return pool, None

            async with semaphore:

                try:

                    call_data = encode_call(
                        "getFee(address,bool)",
                        encode_address_arg(pool.pool_address),
                        encode_uint_arg(int(pool.stable)),
                    )

                    value = decode_uint(
                        await self._call(
                            pool.factory_or_manager,
                            call_data,
                        )
                    )

                    return pool, value

                except Exception:
                    return pool, None

        fee_results = await asyncio.gather(
            *(pool_fee(pool) for pool in records)
        )

        for pool, fee in fee_results:

            if fee is not None:
                pool.fee = fee

            if include_token_metadata:

                (
                    pool.token0_symbol,
                    pool.token0_decimals,
                ) = metadata[pool.token0]

                (
                    pool.token1_symbol,
                    pool.token1_decimals,
                ) = metadata[pool.token1]


CURSOR_FILENAME = "discovery_cursor.json"
DEFAULT_CONFIRMATIONS = 20
DEFAULT_REORG_OVERLAP = 64


def load_cursor(data_dir: str) -> int | None:
    """Return the last fully scanned block, or None if there is no checkpoint."""
    path = Path(data_dir) / CURSOR_FILENAME
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))["last_scanned_block"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"Corrupt discovery cursor file: {path}") from exc
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"Invalid last_scanned_block in {path}")
    return value


def save_cursor(data_dir: str, block: int) -> str:
    target = Path(data_dir)
    target.mkdir(parents=True, exist_ok=True)
    path = target / CURSOR_FILENAME
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"last_scanned_block": block}), encoding="utf-8")
    tmp.replace(path)  # atomic: a crash never leaves a half-written cursor
    return str(path)


def resume_start_block(cursor: int, overlap: int = DEFAULT_REORG_OVERLAP) -> int:
    """Re-scan the last ``overlap`` blocks so a shallow reorg is corrected."""
    return max(0, cursor - overlap + 1)


def merge_records(
    existing: list[dict[str, Any]],
    new: list[PoolRecord],
    from_block: int,
) -> list[dict[str, Any]]:
    """Replace everything at or after ``from_block`` with freshly scanned records."""
    kept = [r for r in existing if int(r["block_number"]) < from_block]
    merged = kept + [asdict(r) for r in new]
    merged.sort(
        key=lambda r: (r["block_number"], r["log_index"], r["protocol"], r["pool_type"])
    )
    return merged


def write_pool_records(
    payload: list[dict[str, Any]],
    output_dir: str,
) -> tuple[str, str]:
    target = Path(output_dir)
    target.mkdir(parents=True, exist_ok=True)
    json_path = target / "dex_pools.json"
    csv_path = target / "dex_pools.csv"
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    columns = list(PoolRecord.__dataclass_fields__.keys())
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(payload)
    return str(json_path), str(csv_path)


def write_pool_report(
    records: list[PoolRecord],
    output_dir: str,
) -> tuple[str, str]:

    target = Path(output_dir)

    target.mkdir(
        parents=True,
        exist_ok=True,
    )

    json_path = target / "dex_pools.json"

    csv_path = target / "dex_pools.csv"

    payload = [
        asdict(record)
        for record in records
    ]

    json_path.write_text(
        json.dumps(payload, indent=2),
        encoding="utf-8",
    )

    columns = list(
        PoolRecord.__dataclass_fields__.keys()
    )

    with csv_path.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as handle:

        writer = csv.DictWriter(
            handle,
            fieldnames=columns,
        )

        writer.writeheader()

        writer.writerows(payload)

    return str(json_path), str(csv_path)
