import pytest

from basearb.dex.discovery import EVENTS, DexDiscovery
from basearb.dex.uniswap_v4_pool_id import compute_pool_id
from basearb.rpc import BaseRpc


def topic_addr(address):
    return "0x" + "0" * 24 + address.lower().removeprefix("0x")


def make_v4_log(pool_id, token0, token1, fee=3000, spacing=60, hooks=None):
    if hooks is None:
        hooks = "0x" + "33" * 20

    data = (
        "0x"
        + format(fee, "064x")
        + format(spacing % (1 << 256), "064x")
        + ("0" * 24 + hooks[2:])
        + format(2**96, "064x")
        + format(0, "064x")
    )

    return {
        "topics": [
            EVENTS["uniswap_v4"],
            pool_id,
            topic_addr(token0),
            topic_addr(token1),
        ],
        "data": data,
        "blockNumber": hex(300),
        "logIndex": hex(3),
        "transactionHash": "0x" + "ab" * 32,
    }


def test_v4_rejects_pool_id_mismatch():
    decoder = DexDiscovery(BaseRpc("https://invalid.example"))
    token0 = "0x" + "11" * 20
    token1 = "0x" + "22" * 20
    hooks = "0x" + "33" * 20

    wrong_pool_id = "0x" + "99" * 32
    log = make_v4_log(wrong_pool_id, token0, token1, hooks=hooks)

    with pytest.raises(ValueError, match="PoolId"):
        decoder._decode_log(
            "Uniswap", "uniswap_v4", "0x" + "44" * 20, log
        )


@pytest.mark.parametrize(
    "bad_pool_id",
    [
        "0x1234",
        "0x" + "gg" * 32,
        "0x" + "11" * 31,
    ],
)
def test_v4_rejects_malformed_pool_id(bad_pool_id):
    decoder = DexDiscovery(BaseRpc("https://invalid.example"))
    token0 = "0x" + "11" * 20
    token1 = "0x" + "22" * 20

    log = make_v4_log(bad_pool_id, token0, token1)

    with pytest.raises(ValueError):
        decoder._decode_log(
            "Uniswap", "uniswap_v4", "0x" + "44" * 20, log
        )


def test_v4_rejects_incomplete_initialize_data():
    decoder = DexDiscovery(BaseRpc("https://invalid.example"))
    token0 = "0x" + "11" * 20
    token1 = "0x" + "22" * 20
    hooks = "0x" + "33" * 20

    pool_id = compute_pool_id(token0, token1, 3000, 60, hooks)
    log = make_v4_log(pool_id, token0, token1, hooks=hooks)
    log["data"] = "0x"

    with pytest.raises(ValueError):
        decoder._decode_log(
            "Uniswap", "uniswap_v4", "0x" + "44" * 20, log
        )


def test_v4_decodes_negative_tick_spacing():
    decoder = DexDiscovery(BaseRpc("https://invalid.example"))
    token0 = "0x" + "11" * 20
    token1 = "0x" + "22" * 20
    hooks = "0x" + "33" * 20
    spacing = -10

    pool_id = compute_pool_id(token0, token1, 3000, spacing, hooks)
    log = make_v4_log(
        pool_id,
        token0,
        token1,
        spacing=spacing,
        hooks=hooks,
    )

    result = decoder._decode_log(
        "Uniswap", "uniswap_v4", "0x" + "44" * 20, log
    )

    assert result.pool_id == pool_id
    assert result.tick_spacing == -10
    assert result.hooks == hooks