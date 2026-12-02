from basearb.dex.abi import decode_address_array, decode_int, decode_string, decode_uint
from basearb.keccak import keccak256, selector, topic


def test_ethereum_keccak_vectors():
    assert keccak256(b"").hex() == "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"
    assert selector("transfer(address,uint256)") == "0xa9059cbb"
    assert topic("Transfer(address,address,uint256)") == (
        "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
    )


def test_decode_address_array():
    a = "000000000000000000000000" + "11" * 20
    b = "000000000000000000000000" + "22" * 20
    encoded = "0x" + "20".rjust(64, "0") + "2".rjust(64, "0") + a + b
    assert decode_address_array(encoded) == ["0x" + "11" * 20, "0x" + "22" * 20]


def test_decode_string_and_uint():
    value = b"WETH"
    encoded = "0x" + "20".rjust(64, "0") + format(len(value), "064x") + value.hex().ljust(64, "0")
    assert decode_string(encoded) == "WETH"
    assert decode_uint("0x" + format(8453, "064x")) == 8453


def test_decode_signed_int24_sign_extension():
    encoded_minus_60 = "0x" + format((1 << 256) - 60, "064x")
    assert decode_int(encoded_minus_60, bits=24) == -60
