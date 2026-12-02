
import argparse
import asyncio
import json
import logging
from datetime import UTC, datetime
from pathlib import Path

from .config import Settings
from .dex.discovery import (
    DEFAULT_CONFIRMATIONS,
    DEFAULT_REORG_OVERLAP,
    DexDiscovery,
    load_cursor,
    merge_records,
    resume_start_block,
    save_cursor,
    write_pool_records,
    write_pool_report,
)
from .dex.pool_monitor import monitor_pools
from .monitor import poll_heads, subscribe_heads
from .reporting import write_health_report
from .rpc import BaseRpc
from .scan import run_scan, summarize, write_arbitrage_reports


def setup_logging(level):
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


async def doctor(settings):
    settings.validate()

    rpc = BaseRpc(
        settings.http_url,
        settings.timeout,
    )

    try:
        chain_id = await rpc.chain_id()

        if chain_id != settings.expected_chain_id:
            raise RuntimeError(
                f"Wrong chain: expected 8453, received {chain_id}"
            )

        number = await rpc.block_number()

        print(
            f"OK: Base Mainnet chain_id={chain_id}, "
            f"latest_block={number}"
        )

        print(
            "Safety: live execution disabled; "
            "Phase 1 RPC methods are read-only."
        )

        return {
            "ok": True,
            "chain_id": chain_id,
            "latest_block": number,
        }

    finally:
        await rpc.aclose()


async def get_head(settings):
    settings.validate()

    rpc = BaseRpc(
        settings.http_url,
        settings.timeout,
    )

    try:
        header = await rpc.latest_block()

        print(
            f"block={int(header['number'],16)} "
            f"hash={header['hash']} "
            f"timestamp={int(header['timestamp'],16)}"
        )

        return header

    finally:
        await rpc.aclose()


async def watch(settings, seconds):
    settings.validate()

    rpc = BaseRpc(
        settings.http_url,
        settings.timeout,
    )

    try:
        headers = []

        if settings.ws_url:
            stream = subscribe_heads(
                settings.ws_url,
                seconds,
            )
            source = "websocket"
        else:
            stream = poll_heads(
                rpc,
                seconds,
                settings.poll_interval,
            )
            source = "http_polling"

        async for header in stream:
            headers.append(header)
            print(f"{header['number']} {header['hash']}")

        health = {
            "created_at": datetime.now(
                UTC
            ).isoformat(),

            "network": "Base Mainnet",
            "chain_id": 8453,
            "source": source,
            "observations": len(headers),

            "paper_trading_enabled": (
                settings.paper_trading_enabled
            ),

            "live_execution_enabled": False,
        }

        paths = write_health_report(
            settings.report_dir,
            health,
            headers,
        )

        print(
            f"Reports written: {paths[0]} and {paths[1]}"
        )

    finally:
        await rpc.aclose()


async def run_discovery(settings, args):
    settings.validate()

    rpc = BaseRpc(
        settings.http_url,
        settings.timeout,
    )

    try:
        chain_id = await rpc.chain_id()

        if chain_id != settings.expected_chain_id:
            raise RuntimeError(
                f"Wrong chain: expected 8453, received {chain_id}"
            )

        head = await rpc.block_number()

        if args.to_block == "latest":
            # Stay behind the head so shallow reorgs cannot enter the report.
            end_block = max(0, head - args.confirmations)
        else:
            end_block = int(args.to_block)

        from_block = args.from_block
        existing: list[dict] = []

        if args.resume:
            cursor = load_cursor(settings.data_dir)

            if cursor is not None:
                from_block = resume_start_block(cursor, args.reorg_overlap)
                report_file = Path(settings.report_dir) / "dex_pools.json"

                if report_file.is_file():
                    existing = json.loads(report_file.read_text(encoding="utf-8"))

                print(f"Resuming from block {from_block} (cursor {cursor})")

        if from_block is None:
            raise RuntimeError(
                "No saved cursor found; pass --from-block for the first scan"
            )

        if from_block > end_block:
            print("Nothing to scan: already up to date.")
            return

        discovery = DexDiscovery(
            rpc,
            max_log_range=settings.max_log_range,
            concurrency=settings.discovery_concurrency,
        )

        pools = await discovery.discover(
            from_block,
            end_block,
            args.chunk_size,
            enrich_tokens=not args.skip_token_metadata,
        )

        if args.resume:
            merged = merge_records(existing, pools, from_block)
            paths = write_pool_records(merged, settings.report_dir)
            total = len(merged)
        else:
            paths = write_pool_report(pools, settings.report_dir)
            total = len(pools)

        # The cursor is only advanced after the reports were written.
        save_cursor(settings.data_dir, end_block)

        print(f"Scanned Base blocks {from_block}-{end_block}")
        print(f"Discovered {len(pools)} pool initialization events ({total} in report)")
        print(f"Reports written: {paths[0]} and {paths[1]}")
        print("Safety: read-only RPC; paper trading only; live execution disabled.")

    finally:
        await rpc.aclose()


async def run_pool_monitor(settings, input_path, include_tick_data=True, tick_word_radius=None, concurrency=None):
    settings.validate()

    rpc = BaseRpc(
        settings.http_url,
        settings.timeout,
    )

    try:
        chain_id = await rpc.chain_id()

        if chain_id != settings.expected_chain_id:
            raise RuntimeError(
                f"Wrong chain: expected 8453, received {chain_id}"
            )

        kwargs = {"include_tick_data": include_tick_data, "include_v4_tick_data": include_tick_data}

        if tick_word_radius is not None:
            kwargs["v4_tick_word_radius"] = tick_word_radius

        if concurrency is not None:
            kwargs["concurrency"] = concurrency

        await monitor_pools(
            rpc,
            input_path,
            settings.report_dir,
            **kwargs,
        )

    finally:
        await rpc.aclose()


def main():
    parser = argparse.ArgumentParser(
        prog="basearb"
    )

    sub = parser.add_subparsers(
        dest="command",
        required=True,
    )

    sub.add_parser("doctor")
    sub.add_parser("head")

    w = sub.add_parser("watch")

    w.add_argument(
        "--seconds",
        type=int,
        default=30,
    )

    sub.add_parser(
        "report",
        help="Create an empty initial health/report snapshot",
    )

    d = sub.add_parser(
        "discover",
        help="Discover Aerodrome and Uniswap pools from Base logs",
    )

    d.add_argument(
        "--from-block",
        type=int,
        default=None,
        help="First block to scan (required unless --resume has a saved cursor)",
    )

    d.add_argument(
        "--to-block",
        default="latest",
        help="Block number or latest",
    )

    d.add_argument(
        "--chunk-size",
        type=int,
        default=None,
        help="Blocks per eth_getLogs request (default: MAX_LOG_RANGE)",
    )

    d.add_argument(
        "--resume",
        action="store_true",
        help="Continue from the saved cursor and merge into the existing report",
    )

    d.add_argument(
        "--confirmations",
        type=int,
        default=DEFAULT_CONFIRMATIONS,
        help="With --to-block latest, stay this many blocks behind the head",
    )

    d.add_argument(
        "--reorg-overlap",
        type=int,
        default=DEFAULT_REORG_OVERLAP,
        help="On --resume, re-scan this many blocks before the cursor",
    )

    d.add_argument(
        "--skip-token-metadata",
        action="store_true",
    )

    m = sub.add_parser(
        "monitor-pools",
        help="Monitor discovered Aerodrome V2 pool activity",
    )

    m.add_argument(
        "--input",
        default="reports/dex_pools.json",
        help="Input pool discovery JSON report",
    )

    m.add_argument(
        "--no-tick-data",
        action="store_true",
        help="Skip tick-bitmap reads (faster, but pools cannot be quoted across ticks)",
    )

    m.add_argument(
        "--tick-word-radius",
        type=int,
        default=None,
        help="Bitmap words read each side of the current tick (default 1)",
    )

    m.add_argument(
        "--concurrency",
        type=int,
        default=None,
        help="Pools monitored in parallel",
    )

    a = sub.add_parser(
        "scan-arb",
        help="Offline paper search for profitable swap cycles in a pool report",
    )

    a.add_argument("--input", default="reports/pool_activity.json")
    a.add_argument("--start-token", required=True, help="Token address, or a unique symbol")
    a.add_argument(
        "--max-amount-in",
        required=True,
        help="Largest trade size to consider, in whole tokens (e.g. 5 or 0.25)",
    )
    a.add_argument("--max-hops", type=int, default=3, choices=[2, 3, 4])
    a.add_argument("--gas-cost", default="0", help="Gas cost in whole start-token units")
    a.add_argument("--min-profit", default="0", help="Minimum net profit, whole start-token units")
    a.add_argument("--max-cycles", type=int, default=50_000)
    a.add_argument("--top", type=int, default=10)

    args = parser.parse_args()

    settings = Settings()
    setup_logging(settings.log_level)

    try:
        if args.command == "doctor":
            asyncio.run(doctor(settings))

        elif args.command == "head":
            asyncio.run(get_head(settings))

        elif args.command == "watch":
            if args.seconds < 1:
                parser.error("--seconds must be >= 1")

            asyncio.run(
                watch(settings, args.seconds)
            )

        elif args.command == "discover":
            if args.chunk_size is not None and args.chunk_size < 1:
                parser.error("--chunk-size must be at least 1")

            if args.confirmations < 0 or args.reorg_overlap < 1:
                parser.error("--confirmations must be >= 0 and --reorg-overlap >= 1")

            if not args.resume and args.from_block is None:
                parser.error("--from-block is required unless --resume is used")

            asyncio.run(
                run_discovery(settings, args)
            )

        elif args.command == "monitor-pools":
            if args.tick_word_radius is not None and not 0 <= args.tick_word_radius <= 8:
                parser.error("--tick-word-radius must be between 0 and 8")

            if args.concurrency is not None and not 1 <= args.concurrency <= 32:
                parser.error("--concurrency must be between 1 and 32")

            asyncio.run(
                run_pool_monitor(
                    settings,
                    args.input,
                    include_tick_data=not args.no_tick_data,
                    tick_word_radius=args.tick_word_radius,
                    concurrency=args.concurrency,
                )
            )

        elif args.command == "scan-arb":
            settings.validate()

            if args.max_cycles < 1 or args.top < 1:
                parser.error("--max-cycles and --top must be at least 1")

            try:
                report = json.loads(Path(args.input).read_text(encoding="utf-8"))
                payload, _ = run_scan(
                    report,
                    args.start_token,
                    args.max_amount_in,
                    args.max_hops,
                    args.gas_cost,
                    args.min_profit,
                    args.max_cycles,
                )
            except (OSError, ValueError) as exc:
                # ScanError and malformed JSON are both ValueError subclasses.
                raise SystemExit(f"scan-arb: {exc}") from exc

            paths = write_arbitrage_reports(payload, settings.report_dir)
            print(summarize(payload, args.top))
            print(f"Reports written: {paths[0]} and {paths[1]}")

        elif args.command == "report":
            settings.validate()

            health = {
                "created_at": datetime.now(
                    UTC
                ).isoformat(),

                "network": "Base Mainnet",
                "chain_id": 8453,

                "paper_trading_enabled": (
                    settings.paper_trading_enabled
                ),

                "live_execution_enabled": False,

                "note": (
                    "Initial report; "
                    "no trades have been simulated."
                ),
            }

            paths = write_health_report(
                settings.report_dir,
                health,
                [],
            )

            print(
                f"Reports written: {paths[0]} and {paths[1]}"
            )

    except Exception as exc:
        parser.exit(
            1,
            f"error: {exc}\n",
        )


if __name__ == "__main__":
    main()
