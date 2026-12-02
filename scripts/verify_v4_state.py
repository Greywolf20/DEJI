
import asyncio
import json
from pathlib import Path

from basearb.config import Settings
from basearb.dex.abi import decode_int, decode_uint, encode_call
from basearb.dex.uniswap_v4_state import BASE_V4_STATE_VIEW
from basearb.rpc import BaseRpc

REPORT_PATH = Path("reports/pool_activity.json")


def _load_report():
    if not REPORT_PATH.exists():
        raise FileNotFoundError(REPORT_PATH)

    with REPORT_PATH.open("r", encoding="utf-8") as file:
        return json.load(file)


async def main():
    settings = Settings()
    settings.validate()

    # Read synchronously via a helper so the event loop is not blocked mid-run.
    report = await asyncio.to_thread(_load_report)

    if report.get("paper_trading_only") is not True:
        raise RuntimeError("Report is not marked paper-trading-only.")

    if report.get("live_execution_enabled") is not False:
        raise RuntimeError("Live execution safety check failed.")

    block_number = int(report["block_number"])
    block_tag = hex(block_number)

    pools = report.get("pools", [])

    positive = [
        pool for pool in pools
        if int(pool.get("active_liquidity", 0)) > 0
    ]

    zero = [
        pool for pool in pools
        if int(pool.get("active_liquidity", 0)) == 0
    ]

    if not positive or len(zero) < 2:
        raise RuntimeError(
            "Need at least one positive-liquidity pool "
            "and two zero-liquidity pools."
        )

    selected = [positive[0], zero[0], zero[1]]

    rpc = BaseRpc(settings.http_url, settings.timeout)

    try:
        chain_id = await rpc.chain_id()

        if chain_id != 8453:
            raise RuntimeError(
                f"Wrong chain ID: expected 8453, got {chain_id}"
            )

        print("BASE MAINNET DIRECT STATEVIEW VERIFICATION")
        print("------------------------------------------")
        print(f"Chain ID: {chain_id}")
        print(f"Historical block: {block_number}")
        print(f"StateView: {BASE_V4_STATE_VIEW}")
        print(f"Pools selected: {len(selected)}")
        print()

        code = await rpc.call(
            "eth_getCode",
            [BASE_V4_STATE_VIEW, block_tag],
        )

        if not code or code == "0x":
            raise RuntimeError(
                "StateView has no contract bytecode at this block."
            )

        for index, pool in enumerate(selected, start=1):
            pool_id = pool["pool_id"]
            expected = int(pool["active_liquidity"])

            if (
                not isinstance(pool_id, str)
                or len(pool_id) != 66
                or not pool_id.startswith("0x")
            ):
                raise RuntimeError(
                    f"Invalid Pool ID in report: {pool_id}"
                )

            slot0_data = encode_call(
                "getSlot0(bytes32)",
                pool_id[2:],
            )

            liquidity_data = encode_call(
                "getLiquidity(bytes32)",
                pool_id[2:],
            )

            slot0_result = await rpc.call(
                "eth_call",
                [
                    {
                        "to": BASE_V4_STATE_VIEW,
                        "data": slot0_data,
                    },
                    block_tag,
                ],
            )

            liquidity_result = await rpc.call(
                "eth_call",
                [
                    {
                        "to": BASE_V4_STATE_VIEW,
                        "data": liquidity_data,
                    },
                    block_tag,
                ],
            )

            if len(slot0_result) != 258:
                raise RuntimeError(
                    f"Unexpected slot0 response length for {pool_id}"
                )

            if len(liquidity_result) != 66:
                raise RuntimeError(
                    f"Unexpected liquidity response length for {pool_id}"
                )

            sqrt_price_x96 = decode_uint(slot0_result, 0)
            tick = decode_int(slot0_result, 1, 24)
            direct_liquidity = decode_uint(liquidity_result)

            matches = direct_liquidity == expected

            print(f"POOL {index}")
            print(f"Pool ID: {pool_id}")
            print(f"Report liquidity: {expected}")
            print(f"Direct liquidity: {direct_liquidity}")
            print(f"sqrtPriceX96: {sqrt_price_x96}")
            print(f"Tick: {tick}")
            print(f"Liquidity matches: {matches}")
            print()

        print("------------------------------------------")
        print("Verification requests completed.")
        print("All requests were read-only.")

    finally:
        await rpc.aclose()


if __name__ == "__main__":
    asyncio.run(main())
