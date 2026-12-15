#!/usr/bin/env python3
"""Download and checksum public datasets for maturity level 5 validation."""
from __future__ import annotations

import hashlib
import io
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"

STEEL_URL = "https://archive.ics.uci.edu/static/public/851/steel+industry+energy+consumption.zip"
CCPP_URL = "https://archive.ics.uci.edu/static/public/294/combined+cycle+power+plant.zip"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _fetch(url: str) -> bytes:
    with urlopen(url, timeout=120) as resp:
        return resp.read()


def download_steel() -> Path:
    dest_dir = RAW / "uci_steel"
    dest_dir.mkdir(parents=True, exist_ok=True)
    csv_path = dest_dir / "Steel_industry_data.csv"
    if not csv_path.exists():
        blob = _fetch(STEEL_URL)
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            zf.extractall(dest_dir)
    return csv_path


def download_ccpp() -> Path:
    dest_dir = RAW / "uci_ccpp"
    dest_dir.mkdir(parents=True, exist_ok=True)
    csv_path = dest_dir / "Folds5x2_pp.csv"
    xlsx = dest_dir / "CCPP" / "Folds5x2_pp.xlsx"
    if not csv_path.exists():
        if not xlsx.exists():
            blob = _fetch(CCPP_URL)
            with zipfile.ZipFile(io.BytesIO(blob)) as zf:
                zf.extractall(dest_dir)
        df = pd.read_excel(xlsx)
        df.to_csv(csv_path, index=False)
    return csv_path


def main() -> None:
    RAW.mkdir(parents=True, exist_ok=True)
    steel = download_steel()
    ccpp = download_ccpp()
    lines = [
        f"{_sha256(steel)}  uci_steel/{steel.name}",
        f"{_sha256(ccpp)}  uci_ccpp/{ccpp.name}",
    ]
    (RAW / "checksums.sha256").write_text("\n".join(lines) + "\n", encoding="utf-8")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"downloaded_utc={stamp}")
    for line in lines:
        print(line)
    print("OK — see data/raw/DATA_PROVENANCE.md")


if __name__ == "__main__":
    main()
