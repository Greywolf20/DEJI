
import unittest
from unittest.mock import AsyncMock

from basearb.dex.abi import decode_uint
from basearb.dex.discovery import DexDiscovery, PoolRecord

FACTORY = "0x420dd381b31aef6683db6b902084cb0ffece40da"
POOL = "0xae126ac05d39531308f1766f96bf1473dde4b536"

TOKEN0 = "0x4200000000000000000000000000000000000006"
TOKEN1 = "0x55c284b2af95208475f2f26542eac92e9b315671"


def make_pool(stable: bool) -> PoolRecord:
    return PoolRecord(
        protocol="Aerodrome",
        pool_type="aerodrome_v2",
        factory_or_manager=FACTORY,
        pool_address=POOL,
        pool_id=None,
        token0=TOKEN0,
        token1=TOKEN1,
        fee=None,
        fee_unit="basis_points_1e4",
        tick_spacing=None,
        stable=stable,
        hooks=None,
        block_number=44527216,
        transaction_hash="0x" + "1" * 64,
        log_index=172,
    )


def encoded_uint(value: int) -> str:
    return "0x" + value.to_bytes(32, "big").hex()


class TestAerodromeV2Fees(unittest.IsolatedAsyncioTestCase):

    async def test_stable_pool_fee_is_five_basis_points(self):
        rpc = AsyncMock()
        rpc.call.return_value = encoded_uint(5)

        discovery = DexDiscovery(rpc)
        pool = make_pool(stable=True)

        await discovery._enrich(
            [pool],
            include_token_metadata=False,
        )

        self.assertEqual(pool.fee, 5)
        self.assertEqual(decode_uint(encoded_uint(5)), 5)

        rpc.call.assert_awaited_once()

        args = rpc.call.await_args.args
        self.assertEqual(args[0], "eth_call")

        call = args[1][0]
        self.assertEqual(call["to"], FACTORY)

        # The final ABI word is the stable boolean: 1.
        self.assertEqual(call["data"][-64:], "0" * 63 + "1")

        # The first ABI word contains the pool address.
        self.assertEqual(
            call["data"][-128:-64][-40:],
            POOL[2:].lower(),
        )

    async def test_volatile_pool_fee_is_thirty_basis_points(self):
        rpc = AsyncMock()
        rpc.call.return_value = encoded_uint(30)

        discovery = DexDiscovery(rpc)
        pool = make_pool(stable=False)

        await discovery._enrich(
            [pool],
            include_token_metadata=False,
        )

        self.assertEqual(pool.fee, 30)
        rpc.call.assert_awaited_once()

        call = rpc.call.await_args.args[1][0]
        self.assertEqual(call["to"], FACTORY)

        # The final ABI word is the stable boolean: 0.
        self.assertEqual(call["data"][-64:], "0" * 64)

    async def test_failed_fee_lookup_does_not_invent_a_fee(self):
        rpc = AsyncMock()
        rpc.call.side_effect = RuntimeError("Simulated RPC failure")

        discovery = DexDiscovery(rpc)
        pool = make_pool(stable=True)

        await discovery._enrich(
            [pool],
            include_token_metadata=False,
        )

        self.assertIsNone(pool.fee)
        rpc.call.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
