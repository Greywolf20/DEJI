from __future__ import annotations

from ..keccak import selector

ZERO_ADDRESS = "0x" + "0" * 40

def word(data: str, index: int) -> str:
    raw = data.removeprefix("0x")
    start = index * 64
    value = raw[start:start + 64]
    if len(value) != 64:
        raise ValueError("ABI data is shorter than expected")
    return value

def decode_uint(data: str, index: int = 0) -> int:
    return int(word(data, index), 16)

def decode_int(data: str, index: int = 0, bits: int = 256) -> int:
    # ABI encodes signed integers as 256-bit sign-extended words, even for int24.
    value = decode_uint(data, index)
    if value >= 1 << 255:
        value -= 1 << 256
    if not -(1 << (bits - 1)) <= value < (1 << (bits - 1)):
        raise ValueError(f"Decoded integer does not fit int{bits}")
    return value

def decode_address_word(value: str) -> str:
    return "0x" + value[-40:].lower()

def decode_address(data: str, index: int = 0) -> str:
    return decode_address_word(word(data, index))

def encode_address_arg(address: str) -> str:
    if not address.startswith("0x") or len(address) != 42:
        raise ValueError(f"Invalid EVM address: {address}")
    return address[2:].lower().rjust(64, "0")

def encode_uint_arg(value: int) -> str:
    if value < 0:
        raise ValueError("uint argument cannot be negative")
    return format(value, "064x")

def encode_call(signature: str, *args: str) -> str:
    return selector(signature) + "".join(args)

def decode_address_array(data: str) -> list[str]:
    # ABI dynamic array return: offset word, length word, then address words.
    offset = decode_uint(data, 0) // 32
    length = decode_uint(data, offset)
    return [decode_address(data, offset + 1 + i) for i in range(length)]

def decode_string(data: str) -> str:
    raw = data.removeprefix("0x")
    if len(raw) == 64:
        # Some ERC-20 contracts return bytes32 instead of a dynamic string.
        return bytes.fromhex(raw).rstrip(b"\x00").decode("utf-8", errors="replace")
    offset = int(raw[:64], 16) * 2
    length = int(raw[offset:offset + 64], 16)
    payload = raw[offset + 64:offset + 64 + length * 2]
    return bytes.fromhex(payload).decode("utf-8", errors="replace")

def topic_address(value: str) -> str:
    return decode_address_word(value)
