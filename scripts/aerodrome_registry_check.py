import asyncio

from basearb.config import Settings
from basearb.dex.discovery import DexDiscovery
from basearb.rpc import BaseRpc


async def main():
    settings = Settings()
    settings.validate()
    rpc = BaseRpc(settings.http_url, settings.timeout)

    try:
        chain_id = await rpc.chain_id()
        print(f"Network chain ID: {chain_id}")

        discovery = DexDiscovery(rpc)
        fallback, factories = await discovery.aerodrome_factories()

        print(f"\nFallback factory: {fallback}")
        print(f"Unique factories: {len(factories)}")

        for i, address in enumerate(factories, 1):
            code = await rpc.call("eth_getCode", [address, "latest"])
            valid = isinstance(code, str) and code not in ("0x", "0x0")
            size = (len(code) - 2) // 2 if valid else 0

            kind = "FALLBACK / V2" if address.lower() == fallback.lower() else "REGISTERED / SLIPSTREAM"

            print(f"\nFactory {i}: {kind}")
            print(f"Address: {address}")
            print(f"Contract bytecode found: {valid}")
            print(f"Bytecode size: {size} bytes")

    finally:
        await rpc.aclose()

asyncio.run(main())
