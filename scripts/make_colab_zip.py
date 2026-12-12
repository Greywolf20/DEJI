"""Build colab/DEJI-master-colab.zip with pyproject.toml at the archive root.

The Colab notebook installs the project straight from the extracted archive, so
the package files must not sit inside a wrapper folder. Run from any directory:

    python scripts/make_colab_zip.py
"""
from __future__ import annotations

import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "colab" / "DEJI-master-colab.zip"
INCLUDE_DIRS = ("basearb", "config")
INCLUDE_FILES = ("pyproject.toml", ".env.example")
SKIP_PARTS = {"__pycache__", ".pytest_cache"}
SKIP_SUFFIXES = (".pyc", ".bak", ".pre_v4_fee_validation_backup")


def wanted(path: Path) -> bool:
    return not (SKIP_PARTS & set(path.parts)) and not path.name.endswith(SKIP_SUFFIXES)


def main() -> None:
    OUTPUT.parent.mkdir(exist_ok=True)
    files = [ROOT / name for name in INCLUDE_FILES]
    for folder in INCLUDE_DIRS:
        files += sorted(p for p in (ROOT / folder).rglob("*") if p.is_file())
    with zipfile.ZipFile(OUTPUT, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            if wanted(path.relative_to(ROOT)):
                archive.write(path, path.relative_to(ROOT).as_posix())
    print(f"Wrote {OUTPUT} ({OUTPUT.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
