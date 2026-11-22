"""Cesty k datovým složkám (cache, projekty, výstupy)."""
from __future__ import annotations

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECTS_DIR = ROOT / "projekty"
OUTPUT_DIR = ROOT / "vystupy"


def data_dir() -> Path:
    """Kořen datové cache – lze změnit proměnnou prostředí PLANOVAC_DATA."""
    return Path(os.environ.get("PLANOVAC_DATA", ROOT / "data"))


def cache_dir(sub: str) -> Path:
    p = data_dir() / "cache" / sub
    p.mkdir(parents=True, exist_ok=True)
    return p


def bezpecny_nazev_souboru(nazev: str, vychozi: str = "projekt", max_delka: int = 48) -> str:
    """Převede libovolný název projektu na bezpečný název souboru (Windows i Linux)."""
    s = (nazev or "").strip().lower()
    s = s.replace("–", "-").replace("—", "-")
    s = re.sub(r'[\\/:*?"<>|\s]+', "_", s)
    s = re.sub(r"_+", "_", s).strip("._-")
    return (s[:max_delka].strip("._-")) or vychozi

