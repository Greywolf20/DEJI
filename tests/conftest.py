"""Shared test helpers."""
from __future__ import annotations

from basearb.keccak import selector


def word(value: int) -> str:
    return format(value % (1 << 256), "064x")


def addr_word(address: str) -> str:
    return address.lower().removeprefix("0x").rjust(64, "0")


class SelectorRpc:
    """Mock RPC answering eth_call by (target, 4-byte selector)."""

    def __init__(self, block=1000, timestamp=1_700_000_000):
        self.block = block
        self.timestamp = timestamp
        self.calls: list[tuple[str, list]] = []
        self.responses: dict[tuple[str, str], object] = {}

    def on(self, to: str, signature: str, result):
        self.responses[(to.lower(), selector(signature))] = result

    async def block_number(self):
        return self.block

    async def call(self, method, params=None):
        self.calls.append((method, params))
        if method == "eth_getBlockByNumber":
            return {"number": hex(self.block), "timestamp": hex(self.timestamp)}
        if method == "eth_call":
            tx = params[0]
            key = (tx["to"].lower(), tx["data"][:10])
            if key not in self.responses:
                raise RuntimeError(f"unmocked eth_call {key}")
            value = self.responses[key]
            if isinstance(value, Exception):
                raise value
            return value
        raise RuntimeError(f"unmocked method {method}")
