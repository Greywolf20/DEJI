
import asyncio

from basearb.config import Settings
from basearb.dex.abi import (
    decode_uint,
    encode_address_arg,
    encode_call,
    encode_uint_arg,
)
from basearb.rpc import BaseRpc

FACTORY = "0x420dd381b31aef6683db6b902084cb0ffece40da"
POOL = "0xae126ac05d39531308f1766f96bf1473dde4b536"
STABLE = True

async def main():
    rpc = BaseRpc(Settings().http_url)

    try:
        data = encode_call(
            "getFee(address,bool)",
            encode_address_arg(POOL),
            encode_uint_arg(int(STABLE)),
        )

        result = await rpc.call(
            "eth_call",
            [{"to": FACTORY, "data": data}, "latest"],
        )

        fee = decode_uint(result)

        print("Factory:", FACTORY)
        print("Pool:", POOL)
        print("Stable:", STABLE)
        print("Raw return:", result)
        print("Fee:", fee)
        print("Fee percentage:", fee / 100, "%")

    finally:
        await rpc.aclose()


asyncio.run(main())