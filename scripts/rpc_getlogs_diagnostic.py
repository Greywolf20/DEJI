
import asyncio

import httpx

from basearb.config import Settings
from basearb.dex.discovery import EVENTS, DexDiscovery
from basearb.rpc import BaseRpc


async def main():
    settings = Settings()
    rpc = BaseRpc(settings.http_url)
    discovery = DexDiscovery(rpc)

    fallback, factories = await discovery.aerodrome_factories()
    factory = factories[0]

    head = await rpc.block_number()
    start = max(0, head - 1000)
    end = min(start + 9, head)
    event_name = (
        "aerodrome_v2"
        if factory.lower() == fallback.lower()
        else "aerodrome_slipstream"
    )

    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "eth_getLogs",
        "params": [{
            "address": factory,
            "fromBlock": hex(start),
            "toBlock": hex(end),
            "topics": [EVENTS[event_name]],
        }],
    }

    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            settings.http_url,
            json=payload,
        )

        print("HTTP STATUS:", response.status_code)
        print("RESPONSE:", response.text[:2000])


asyncio.run(main())
