
import asyncio
from datetime import UTC, datetime

from basearb.config import Settings
from basearb.dex.discovery import PoolRecord
from basearb.dex.pool_state import read_aerodrome_v2_state
from basearb.rpc import BaseRpc

POOL_ADDRESS = "0x12ca0cf8d3f6449725c9decd42e2beb1391ef75c"
FACTORY_ADDRESS = "0x420dd381b31aef6683db6b902084cb0ffece40da"


def classify_pool_activity(reserve_age_days: float) -> str:
    """Classify pool activity using its last reserve update timestamp."""

    if reserve_age_days < 1:
        return "RECENTLY ACTIVE"

    if reserve_age_days <= 30:
        return "LOW ACTIVITY"

    return "POTENTIALLY DORMANT"


async def main():
    settings = Settings()
    settings.validate()

    rpc = BaseRpc(
        settings.http_url,
        timeout=settings.timeout,
    )

    try:
        # Verify Base Mainnet.
        chain_id = await rpc.chain_id()

        if chain_id != 8453:
            raise RuntimeError(
                f"Wrong network: expected 8453, received {chain_id}"
            )

        # Get the latest block number.
        block_number = await rpc.block_number()

        # Retrieve the timestamp of that exact block.
        block_data = await rpc.call(
            "eth_getBlockByNumber",
            [hex(block_number), False],
        )

        if not block_data or "timestamp" not in block_data:
            raise RuntimeError(
                "Could not retrieve timestamp for selected block"
            )

        block_timestamp = int(
            block_data["timestamp"],
            16,
        )

        block_datetime = datetime.fromtimestamp(
            block_timestamp,
            tz=UTC,
        )

        # Build the known Aerodrome V2 pool record.
        pool = PoolRecord(
            protocol="Aerodrome",
            pool_type="aerodrome_v2",
            factory_or_manager=FACTORY_ADDRESS,
            pool_address=POOL_ADDRESS,
            pool_id=None,
            token0="",
            token1="",
            fee=None,
            fee_unit=None,
            tick_spacing=None,
            stable=False,
            hooks=None,
            block_number=block_number,
            transaction_hash="",
            log_index=0,
        )

        # Read reserves, fee, token addresses and metadata.
        snapshot = await read_aerodrome_v2_state(
            rpc,
            pool,
            block_number,
        )

        # Compare reserve timestamp with blockchain time.
        reserve_age_seconds = max(
            0,
            block_timestamp - snapshot.reserve_timestamp,
        )

        reserve_age_days = reserve_age_seconds / 86400

        reserve_datetime = datetime.fromtimestamp(
            snapshot.reserve_timestamp,
            tz=UTC,
        )

        activity_status = classify_pool_activity(
            reserve_age_days
        )

        # Display results.
        print("\n===== AERODROME V2 LIVE STATE =====")
        print("Network: Base Mainnet")
        print("Chain ID:", chain_id)
        print("Pool:", snapshot.pool_address)
        print("Block:", snapshot.block_number)
        print(
            "Pool type:",
            "Stable" if snapshot.stable else "Volatile",
        )

        print("\nTOKEN 0")
        print("Address:", snapshot.token0)
        print("Symbol:", snapshot.token0_symbol)
        print("Decimals:", snapshot.token0_decimals)
        print("Raw reserve:", snapshot.reserve0)
        print("Display reserve:", snapshot.reserve0_display)

        print("\nTOKEN 1")
        print("Address:", snapshot.token1)
        print("Symbol:", snapshot.token1_symbol)
        print("Decimals:", snapshot.token1_decimals)
        print("Raw reserve:", snapshot.reserve1)
        print("Display reserve:", snapshot.reserve1_display)

        print("\nPOOL INFORMATION")
        print("Pool fee:", snapshot.fee, snapshot.fee_unit)
        print("Reserve timestamp:", snapshot.reserve_timestamp)
        print("Reserve updated at:", reserve_datetime.isoformat())
        print("Block timestamp:", block_timestamp)
        print("Block time:", block_datetime.isoformat())
        print("Reserve age (seconds):", reserve_age_seconds)
        print("Reserve age (days):", round(reserve_age_days, 2))
        print("Activity status:", activity_status)

        print("\n===================================\n")

    finally:
        await rpc.aclose()


if __name__ == "__main__":
    asyncio.run(main())
