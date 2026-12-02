
from basearb.dex.discovery import EVENTS, DexDiscovery
from basearb.dex.uniswap_v4_pool_id import compute_pool_id
from basearb.rpc import BaseRpc


def topic_addr(address):
    return "0x" + "0" * 24 + address.lower().removeprefix("0x")


def make_log(topics, data, block=100, index=1):
    return {
        "topics": topics,
        "data": data,
        "blockNumber": hex(block),
        "logIndex": hex(index),
        "transactionHash": "0x" + "ab" * 32,
    }


def test_decode_uniswap_v3_pool_created():
    decoder = DexDiscovery(BaseRpc("https://invalid.example"))
    token0 = "0x" + "11" * 20
    token1 = "0x" + "22" * 20
    pool = "0x" + "33" * 20

    log = make_log(
        [
            EVENTS["uniswap_v3"],
            topic_addr(token0),
            topic_addr(token1),
            "0x" + format(3000, "064x"),
        ],
        "0x" + format(60, "064x") + ("0" * 24 + pool[2:]),
        block=123,
        index=4,
    )

    result = decoder._decode_log(
        "Uniswap", "uniswap_v3", "0x" + "44" * 20, log
    )

    assert result.token0 == token0
    assert result.token1 == token1
    assert result.pool_address == pool
    assert result.fee == 3000
    assert result.tick_spacing == 60
    assert result.block_number == 123
    assert result.log_index == 4


def test_decode_aerodrome_v2_stable_pool_created():
    decoder = DexDiscovery(BaseRpc("https://invalid.example"))
    token0 = "0x" + "11" * 20
    token1 = "0x" + "22" * 20
    pool = "0x" + "33" * 20

    log = make_log(
        [
            EVENTS["aerodrome_v2"],
            topic_addr(token0),
            topic_addr(token1),
            "0x" + format(1, "064x"),
        ],
        "0x" + ("0" * 24 + pool[2:]) + format(5, "064x"),
    )

    result = decoder._decode_log(
        "Aerodrome", "aerodrome_v2", "0x" + "44" * 20, log
    )

    assert result.token0 == token0
    assert result.token1 == token1
    assert result.stable is True
    assert result.pool_address == pool
    assert result.protocol == "Aerodrome"
    assert result.pool_type == "aerodrome_v2"


def test_decode_aerodrome_v2_volatile_pool_created():
    decoder = DexDiscovery(BaseRpc("https://invalid.example"))
    token0 = "0x" + "11" * 20
    token1 = "0x" + "22" * 20
    pool = "0x" + "33" * 20

    log = make_log(
        [
            EVENTS["aerodrome_v2"],
            topic_addr(token0),
            topic_addr(token1),
            "0x" + format(0, "064x"),
        ],
        "0x" + ("0" * 24 + pool[2:]) + format(5, "064x"),
    )

    result = decoder._decode_log(
        "Aerodrome", "aerodrome_v2", "0x" + "44" * 20, log
    )

    assert result.token0 == token0
    assert result.token1 == token1
    assert result.stable is False
    assert result.pool_address == pool


def test_decode_aerodrome_slipstream_pool_created_indexed_tick_spacing():
    decoder = DexDiscovery(BaseRpc("https://invalid.example"))
    token0 = "0x" + "11" * 20
    token1 = "0x" + "22" * 20
    pool = "0x" + "33" * 20
    negative_10 = "0x" + format((1 << 256) - 10, "064x")

    log = make_log(
        [
            EVENTS["aerodrome_slipstream"],
            topic_addr(token0),
            topic_addr(token1),
            negative_10,
        ],
        "0x" + ("0" * 24 + pool[2:]),
        block=200,
        index=2,
    )

    result = decoder._decode_log(
        "Aerodrome", "aerodrome_slipstream", "0x" + "44" * 20, log
    )

    assert result.token0 == token0
    assert result.token1 == token1
    assert result.tick_spacing == -10
    assert result.pool_address == pool


def test_decode_uniswap_v4_initialize():
    decoder = DexDiscovery(BaseRpc("https://invalid.example"))
    token0 = "0x" + "11" * 20
    token1 = "0x" + "22" * 20
    hooks = "0x" + "33" * 20

    pool_id = compute_pool_id(
        token0,
        token1,
        3000,
        60,
        hooks,
    )

    data = (
        "0x"
        + format(3000, "064x")
        + format(60, "064x")
        + ("0" * 24 + hooks[2:])
        + format(2**96, "064x")
        + format(0, "064x")
    )

    log = make_log(
        [
            EVENTS["uniswap_v4"],
            pool_id,
            topic_addr(token0),
            topic_addr(token1),
        ],
        data,
        block=300,
        index=3,
    )

    result = decoder._decode_log(
        "Uniswap", "uniswap_v4", "0x" + "44" * 20, log
    )

    assert result.token0 == token0
    assert result.token1 == token1
    assert result.pool_id == pool_id
    assert result.pool_address is None
    assert result.hooks == hooks
    assert result.fee == 3000
    assert result.tick_spacing == 60
    assert result.block_number == 300
    assert result.log_index == 3
