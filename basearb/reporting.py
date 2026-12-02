import csv
import json
from datetime import UTC, datetime
from pathlib import Path


def write_health_report(report_dir: str, health: dict, headers: list[dict]) -> tuple[Path, Path]:
    root = Path(report_dir)
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    json_path = root / f"phase1_health_{stamp}.json"
    csv_path = root / f"block_observations_{stamp}.csv"
    json_path.write_text(json.dumps(health, indent=2), encoding="utf-8")
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f, fieldnames=["number", "hash", "parent_hash", "timestamp", "observed_at"]
        )
        writer.writeheader()
        writer.writerows(headers)
    return json_path, csv_path
