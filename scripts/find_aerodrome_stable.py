
import asyncio

from basearb.config import Settings
from basearb.dex.discovery import EVENTS
from basearb.rpc import BaseRpc

FACTORY = "0x420dd381b31aef6683db6b902084cb0ffece40da"

# Aerodrome V2 PoolCreated event, indexed stable=true.
STABLE_TOPIC = "0x" + "0" * 63 + "1"

# Keep each request to at most 10 blocks.
BLOCK_CHUNK = 10

# A deliberately small initial test window.
WINDOW_SIZE = 1000


async def main():
    settings = Settings()
    settings.validate()

    rpc = BaseRpc(settings.http_url)

    try:
        chain_id = await rpc.chain_id()
        if chain_id != 8453:
            raise RuntimeError(f"Wrong chain: {chain_id}")

        latest = await rpc.block_number()

        start = max(0, latest - WINDOW_SIZE + 1)

        print(f"Network: Base Mainnet ({chain_id})")
        print(f"Latest block: {latest:,}")
        print(f"Scanning blocks: {start:,} - {latest:,}")
        print("Filter: Aerodrome V2 stable=true")
        print()

        total = 0

        for first in range(start, latest + 1, BLOCK_CHUNK):
            last = min(first + BLOCK_CHUNK - 1, latest)

            logs = await rpc.call(
                "eth_getLogs",
                [{
                    "address": FACTORY,
                    "fromBlock": hex(first),
                    "toBlock": hex(last),
                    "topics": [
                        EVENTS["aerodrome_v2"],
                        None,
                        None,
                        STABLE_TOPIC,
                    ],
                }],
            )

            for log in logs:
                total += 1
                print(f"Stable pool event #{total}")
                print(f"Block: {int(log['blockNumber'], 16)}")
                print(f"Transaction: {log['transactionHash']}")
                print(f"Log index: {int(log['logIndex'], 16)}")
                print(f"Topics: {log['topics']}")
                print(f"Data: {log['data']}")
                print()

        print(f"Completed. Stable events found: {total}")

    finally:
        await rpc.aclose()


if __name__ == "__main__":
    asyncio.run(main())
