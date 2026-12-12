"""Glue between a pool monitor report and the arbitrage search (offline)."""
from __future__ import annotations

import csv
import json
from dataclasses import asdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .arbitrage import CycleResult, ScanStats, scan_opportunities
from .quote import QuotablePool, load_quotable_pools

BANNER = (
    "PAPER ONLY. Every pool was read at one block; results are snapshot quotes, "
    "gross of competing searchers, price movement after that block, and (unless a "
    "gas cost was given) gas. Nothing here sends transactions."
)


class ScanError(ValueError):
    """Bad scan input (unknown token, ambiguous symbol, bad amount, ...)."""


def token_index(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """address(lower) -> {symbol, decimals, pools} gathered from report entries."""
    index: dict[str, dict[str, Any]] = {}

    for record in records:
        for side in ("token0", "token1"):
            address = record.get(side)

            if not isinstance(address, str):
                continue

            entry = index.setdefault(
                address.lower(), {"symbol": None, "decimals": None, "pools": 0}
            )
            entry["pools"] += 1
            entry["symbol"] = entry["symbol"] or record.get(f"{side}_symbol")

            decimals = record.get(f"{side}_decimals")

            if isinstance(decimals, int) and not isinstance(decimals, bool):
                entry["decimals"] = decimals

    return index


def resolve_token(index: dict[str, dict[str, Any]], token: str) -> str:
    """Resolve an address or a unique symbol; refuse ambiguous symbols."""
    wanted = token.strip()

    if wanted.lower().startswith("0x") and len(wanted) == 42:
        if wanted.lower() not in index:
            raise ScanError(f"Token {wanted} does not appear in the pool report")
        return wanted.lower()

    matches = [
        (address, info)
        for address, info in index.items()
        if isinstance(info["symbol"], str) and info["symbol"].lower() == wanted.lower()
    ]

    if not matches:
        raise ScanError(f"No token with symbol {wanted!r} in the pool report")

    if len(matches) > 1:
        matches.sort(key=lambda item: item[1]["pools"], reverse=True)
        listing = ", ".join(f"{a} ({i['pools']} pools)" for a, i in matches[:5])
        raise ScanError(
            f"Symbol {wanted!r} is ambiguous (copycat tokens are common); "
            f"pass the address. Candidates: {listing}"
        )

    return matches[0][0]


def to_raw(amount: str, decimals: int) -> int:
    try:
        value = Decimal(str(amount))
    except InvalidOperation as exc:
        raise ScanError(f"Invalid amount: {amount!r}") from exc

    if not value.is_finite() or value < 0:
        raise ScanError(f"Invalid amount: {amount!r}")

    raw = value * (Decimal(10) ** decimals)

    if raw != raw.to_integral_value():
        raise ScanError(f"{amount} has more precision than the token's {decimals} decimals")

    return int(raw)


def from_raw(amount: int, decimals: int | None) -> str:
    if decimals is None:
        return str(amount)

    return format(Decimal(amount) / (Decimal(10) ** decimals), "f")


def result_to_dict(
    result: CycleResult,
    index: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    def symbol(address: str) -> str:
        return index.get(address.lower(), {}).get("symbol") or address[:10]

    decimals = index.get(result.start_token.lower(), {}).get("decimals")

    return {
        "route": " -> ".join(
            [symbol(result.hops[0].token_in)] + [symbol(h.token_out) for h in result.hops]
        ),
        "start_token": result.start_token,
        "amount_in": result.amount_in,
        "amount_out": result.amount_out,
        "gross_profit": result.gross_profit,
        "net_profit": result.net_profit,
        "amount_in_display": from_raw(result.amount_in, decimals),
        "net_profit_display": from_raw(result.net_profit, decimals),
        "profit_bps": round(result.profit_bps, 4),
        "hops": [asdict(h) for h in result.hops],
    }


def run_scan(
    report: dict[str, Any],
    start_token: str,
    max_amount_in: str,
    max_hops: int = 3,
    gas_cost: str = "0",
    min_net_profit: str = "0",
    max_cycles: int = 50_000,
) -> tuple[dict[str, Any], list[QuotablePool]]:
    """Run the search against a loaded pool_activity report; return the output payload."""
    chain_id = report.get("chain_id", 8453)

    if isinstance(chain_id, bool) or chain_id != 8453:
        raise ScanError(f"Expected a Base Mainnet pool report (chain_id 8453), got {chain_id!r}")

    records = report.get("pools")

    if not isinstance(records, list):
        raise ScanError("Pool report has no 'pools' list")

    index = token_index(records)
    start = resolve_token(index, start_token)
    decimals = index[start]["decimals"]

    if decimals is None:
        raise ScanError("Start token decimals are unknown in the report; cannot convert amounts")

    max_raw = to_raw(max_amount_in, decimals)

    if max_raw < 1:
        raise ScanError("max amount must be greater than zero")

    gas_raw = to_raw(gas_cost, decimals)
    min_profit_raw = max(1, to_raw(min_net_profit, decimals))

    pools, skipped = load_quotable_pools(records)
    results, stats = scan_opportunities(
        pools, start, max_raw, max_hops, gas_raw, min_profit_raw, max_cycles
    )

    payload = {
        "network": report.get("network", "Base Mainnet"),
        "chain_id": report.get("chain_id", 8453),
        "block_number": report.get("block_number"),
        "block_timestamp": report.get("block_timestamp"),
        "start_token": start,
        "start_symbol": index[start]["symbol"],
        "max_amount_in": max_raw,
        "gas_cost": gas_raw,
        "max_hops": max_hops,
        "pools_in_report": len(records),
        "pools_quotable": len(pools),
        "pools_skipped": skipped,
        "stats": asdict(stats),
        "paper_trading_only": True,
        "live_execution_enabled": False,
        "disclaimer": BANNER,
        "opportunities": [result_to_dict(r, index) for r in results],
    }

    return payload, pools


def write_arbitrage_reports(payload: dict[str, Any], report_dir: str) -> tuple[str, str]:
    target = Path(report_dir)
    target.mkdir(parents=True, exist_ok=True)

    json_path = target / "arbitrage_candidates.json"
    csv_path = target / "arbitrage_candidates.csv"

    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    columns = [
        "route", "amount_in", "amount_out", "gross_profit", "net_profit",
        "amount_in_display", "net_profit_display", "profit_bps", "block_number",
    ]

    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()

        for item in payload["opportunities"]:
            writer.writerow({**item, "block_number": payload.get("block_number")})

    return str(json_path), str(csv_path)


def summarize(payload: dict[str, Any], top: int = 10) -> str:
    stats: ScanStats | dict[str, Any] = payload["stats"]
    lines = [
        BANNER,
        f"Block {payload.get('block_number')}: {payload['pools_quotable']} of "
        f"{payload['pools_in_report']} pools quotable; "
        f"{stats['cycles_found']} cycles above spot parity, "
        f"{payload['stats']['profitable']} profitable after sizing.",
    ]

    if stats["truncated"]:
        lines.append("WARNING: cycle enumeration hit --max-cycles; results are incomplete.")

    if payload["pools_skipped"]:
        reasons = ", ".join(f"{k}={v}" for k, v in sorted(payload["pools_skipped"].items()))
        lines.append(f"Skipped pools: {reasons}")

    for item in payload["opportunities"][:top]:
        lines.append(
            f"  {item['route']}: in {item['amount_in_display']} -> "
            f"net {item['net_profit_display']} ({item['profit_bps']} bps)"
        )

    if not payload["opportunities"]:
        lines.append("No profitable cycle at the sizes tested.")

    return "\n".join(lines)
