import json
from pathlib import Path

from basearb.keccak import keccak256

REPORT = Path("reports/dex_pools.json")

EXPECTED_EMPTY_KECCAK = (
    "c5d2460186f7233c927e7db2dcc703c0"
    "e500b653ca82273b7bfad8045d85a470"
)

def encode_uint(value):
    if value < 0:
        raise ValueError("Unsigned integer cannot be negative")
    return value.to_bytes(32, "big")

def encode_int24(value):
    if not -(1 << 23) <= value < (1 << 23):
        raise ValueError("Tick spacing is outside int24 range")
    return (value % (1 << 256)).to_bytes(32, "big")

def encode_address(address):
    raw = bytes.fromhex(address.removeprefix("0x"))
    if len(raw) != 20:
        raise ValueError(f"Invalid address: {address}")
    return raw.rjust(32, b"\x00")

def main():
    empty_hash = keccak256(b"").hex()
    print("Keccak empty-input test:",
          "PASS" if empty_hash == EXPECTED_EMPTY_KECCAK else "FAIL")

    if empty_hash != EXPECTED_EMPTY_KECCAK:
        print("Actual:", empty_hash)
        return

    records = json.loads(REPORT.read_text(encoding="utf-8"))
    pools = [p for p in records if p["pool_type"] == "uniswap_v4"]

    print(f"\nUniswap V4 records found: {len(pools)}")

    for index, pool in enumerate(pools, 1):
        encoded_key = b"".join([
            encode_address(pool["token0"]),
            encode_address(pool["token1"]),
            encode_uint(pool["fee"]),
            encode_int24(pool["tick_spacing"]),
            encode_address(pool["hooks"]),
        ])

        calculated = "0x" + keccak256(encoded_key).hex()
        expected = pool["pool_id"].lower()
        passed = calculated.lower() == expected

        print(f"\nPool {index}:")
        print("Stored pool ID:    ", expected)
        print("Calculated pool ID:", calculated)
        print("Result:            ", "PASS" if passed else "FAIL")

if __name__ == "__main__":
    main()
