import asyncio

from basearb.config import Settings
from basearb.rpc import BaseRpc

FACTORY = "0x420dd381b31aef6683db6b902084cb0ffece40da"


async def main():
    rpc = BaseRpc(Settings().http_url)

    try:
        code = await rpc.call(
            "eth_getCode",
            [FACTORY, "latest"],
        )

        print("Factory:", FACTORY)
        print("Contract exists:", code != "0x")
        print("Bytecode length:", (len(code) - 2) // 2)

    finally:
        await rpc.aclose()


asyncio.run(main())