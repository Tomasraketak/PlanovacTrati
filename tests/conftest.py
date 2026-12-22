import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PLANOVAC_DATA", str(ROOT / ".pytest_cache" / "data"))

import pytest


@pytest.fixture(autouse=True)
def _bez_site(tmp_path, monkeypatch):
    """Testy nesmí sahat na internet ani do skutečné cache programu."""
    from planovac import zdroje

    def zakazano(*a, **k):
        raise zdroje.ZdrojError("test: bez sítě")

    monkeypatch.setenv("PLANOVAC_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(zdroje, "predstahni", zakazano)
