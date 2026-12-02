
import asyncio
from types import SimpleNamespace

from basearb.config import Settings
from basearb.dex.uniswap_v4_math import MAX_TICK, MIN_TICK
from basearb.dex.uniswap_v4_state import (
    BASE_V4_POOL_MANAGER,
    BASE_V4_STATE_VIEW,
    ZERO_ADDRESS,
    read_uniswap_v4_state,
)
from basearb.dex.uniswap_v4_ticks import (
    read_uniswap_v4_tick_data,
    tick_to_bitmap_position,
)
from basearb.rpc import BaseRpc

POOL_ID = (
    "0xe94a7bbeef42af0f173570a5f094700785d65e9a3ca4a2033"
    "e8e3d3e66bfc5136b"
)

POOL = SimpleNamespace(
    pool_type="uniswap_v4",
    factory_or_manager=BASE_V4_POOL_MANAGER,
    pool_id=POOL_ID,
    token0="0x0000000000000000000000000000000000000000",
    token1="0x04a582e78490d6d098d385504e91588d48d52946",
    fee=3000,
    tick_spacing=60,
    hooks=ZERO_ADDRESS,
)


async def main():
    settings = Settings()
    settings.validate()

    if settings.live_execution_enabled:
        raise RuntimeError("Safety check failed: live execution is enabled.")

    if not settings.paper_trading_enabled:
        raise RuntimeError("Safety check failed: paper trading is disabled.")

    rpc = BaseRpc(settings.http_url, timeout=settings.timeout)

    try:
        chain_id = await rpc.chain_id()

        if chain_id != 8453:
            raise RuntimeError(f"Unexpected chain ID: {chain_id}")

        block_number = await rpc.block_number()

        print("\n===== FULL V4 TICK BITMAP DIAGNOSTIC =====")
        print("Network: Base Mainnet")
        print(f"Chain ID: {chain_id}")
        print(f"Block: {block_number}")
        print(f"Pool ID: {POOL_ID}")

        snapshot = await read_uniswap_v4_state(
            rpc=rpc,
            pool=POOL,
            block_number=block_number,
        )

        tick = snapshot.tick
        spacing = snapshot.tick_spacing
        liquidity = getattr(
            snapshot,
            "active_liquidity",
            getattr(snapshot, "liquidity", None),
        )

        print("\n===== POOL STATE =====")
        print(f"Current tick: {tick}")
        print(f"Tick spacing: {spacing}")
        print(f"Active liquidity: {liquidity}")
        print(f"Fee: {snapshot.fee}")
        print(f"LP fee: {snapshot.lp_fee}")
        print(f"Protocol fee: {snapshot.protocol_fee}")
        print(f"Dynamic fee: {snapshot.dynamic_fee}")
        print(f"Hooks: {snapshot.hooks}")

        if snapshot.dynamic_fee:
            raise RuntimeError("Dynamic-fee pool is not supported.")

        if snapshot.hooks.lower() != ZERO_ADDRESS.lower():
            raise RuntimeError("Nonzero hooks are not supported.")

        if liquidity is None or liquidity <= 0:
            raise RuntimeError("Pool has no active liquidity.")

        if spacing != POOL.tick_spacing:
            raise RuntimeError("Tick spacing mismatch.")

        current_word, current_bit = tick_to_bitmap_position(
            tick, spacing
        )

        min_word, _ = tick_to_bitmap_position(MIN_TICK, spacing)
        max_word, _ = tick_to_bitmap_position(MAX_TICK, spacing)

        word_positions = list(range(min_word, max_word + 1))

        print("\n===== BITMAP SCAN RANGE =====")
        print(f"Minimum word: {min_word}")
        print(f"Maximum word: {max_word}")
        print(f"Total words: {len(word_positions)}")
        print(f"Current word: {current_word}")
        print(f"Current bit: {current_bit}")

        tick_data = await read_uniswap_v4_tick_data(
            rpc=rpc,
            state_view_address=BASE_V4_STATE_VIEW,
            pool_id=POOL_ID,
            word_positions=word_positions,
            tick_spacing=spacing,
            block_number=block_number,
            max_concurrency=4,
        )

        if tick_data.block_number != block_number:
            raise RuntimeError("Bitmap scan block mismatch.")

        nonempty_words = {
            position: bitmap
            for position, bitmap in tick_data.bitmaps.items()
            if bitmap != 0
        }

        print("\n===== FULL BITMAP RESULTS =====")
        print(f"Bitmap words returned: {len(tick_data.bitmaps)}")
        print(f"Nonempty bitmap words: {len(nonempty_words)}")

        for position, bitmap in sorted(nonempty_words.items()):
            print(
                f"Word {position}: "
                f"{bitmap.bit_count()} initialized ticks"
            )

        print("\n===== INITIALIZED TICK DATA =====")
        print(f"Initialized ticks returned: {len(tick_data.ticks)}")

        for tick_index, values in sorted(tick_data.ticks.items()):
            gross, net = values
            print(
                f"Tick {tick_index}: "
                f"liquidityGross={gross}, liquidityNet={net}"
            )

        print("\n===== VALIDATION =====")
        print(f"Same-block verification: {'PASS' if tick_data.block_number == block_number else 'FAIL'}")
        print(f"All bitmap words returned: {'PASS' if len(tick_data.bitmaps) == len(word_positions) else 'FAIL'}")
        print(f"Initialized ticks found: {len(tick_data.ticks)}")
        print("Transaction submitted: NO")
        print("Wallet signing: NO")
        print("Live execution: DISABLED")

        if not tick_data.ticks:
            print(
                "\nWARNING: No initialized ticks were found across "
                "the scanned bitmap range. Do not use this pool "
                "for quote simulation until this discrepancy is resolved."
            )

    finally:
        await rpc.aclose()


if __name__ == "__main__":
    asyncio.run(main())
