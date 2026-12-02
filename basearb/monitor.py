import asyncio
import json
import logging
import time
from datetime import UTC, datetime

import websockets

log = logging.getLogger("basearb.monitor")

def normalize_header(header: dict) -> dict:
    return {
        "number": int(header["number"], 16),
        "hash": header.get("hash"),
        "parent_hash": header.get("parentHash"),
        "timestamp": int(header["timestamp"], 16),
        "observed_at": datetime.now(UTC).isoformat(),
    }

async def poll_heads(rpc, seconds: int, interval: float):
    end = time.monotonic() + seconds
    last = None
    while time.monotonic() < end:
        number = await rpc.block_number()
        if number != last:
            header = await rpc.call("eth_getBlockByNumber", [hex(number), False])
            yield normalize_header(header)
            last = number
        await asyncio.sleep(interval)

async def subscribe_heads(ws_url: str, seconds: int):
    request = {"jsonrpc": "2.0", "id": 1, "method": "eth_subscribe", "params": ["newHeads"]}
    async with websockets.connect(ws_url, ping_interval=20, close_timeout=5) as ws:
        await ws.send(json.dumps(request))
        ack = json.loads(await ws.recv())
        if "error" in ack:
            raise RuntimeError(f"WebSocket subscription failed: {ack['error']}")
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=max(0.1, deadline-time.monotonic()))
            except TimeoutError:
                break
            msg = json.loads(raw)
            result = msg.get("params", {}).get("result")
            if result and "number" in result:
                yield normalize_header(result)
