"""Záložní zdroj dat: Overture Maps (GeoParquet na S3), když je Overpass API nedostupné.

Overture publikuje budovy, silnice, železnice, vodu, využití území a sídla jako parquet soubory
prostorově seřazené po řádkových skupinách. Čte se přes HTTP Range (jen potřebné řádkové skupiny,
jen potřebné sloupce), takže se nestahuje celá země.

Soubory jednoho typu pokrývají celý svět a jsou seřazené prostorově. Patička každého má 0,5–2 MB, takže přečíst je
všechny (512 souborů budov) znamená stáhnout stovky MB. Proto je v balíčku ``overture_rozlozeni.json`` – přibližné
území každého souboru – a čtou se jen patičky souborů kolem zadané oblasti. Kdyby se rozložení v novém vydání
změnilo (jiný počet souborů nebo mezera v pokrytí oblasti), přečte se index celý jako dřív.
Využívá se jen ``pyarrow`` (je součástí Streamlitu) a ``requests`` – žádná další závislost.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import Callable

import numpy as np
import requests

from .dem import USER_AGENT
from .paths import cache_dir

log = logging.getLogger(__name__)

BUCKET = "https://overturemaps-us-west-2.s3.amazonaws.com/"
POSLEDNI_ZNAME_VYDANI = "2026-09-23.1"

Progress = Callable[[str], None]


class ZdrojError(RuntimeError):
    pass


def _get(url: str, **kw):
    kw.setdefault("timeout", 60)
    kw.setdefault("headers", {"User-Agent": USER_AGENT})
    last = None
    for _ in range(3):
        try:
            r = requests.get(url, **kw)
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            last = e
    raise ZdrojError(f"Overture Maps nedostupné: {last}")


import os


def _zapis_text_atomicky(path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)


def vydani() -> str:
    """Poslední vydání Overture (cache na disku 30 dní, vydání zůstávají dostupná 60; při chybě poslední známé)."""
    f = cache_dir("overture") / "vydani.json"
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        if time.time() - d["cas"] < 30 * 86400:
            return d["vydani"]
    except Exception:
        pass
    try:
        x = _get(BUCKET, params={"list-type": 2, "prefix": "release/", "delimiter": "/"}).text
        v = sorted(re.findall(r"release/([0-9][^/]+)/", x))
        if v:
            _zapis_text_atomicky(f, json.dumps({"vydani": v[-1], "cas": time.time()}))
            return v[-1]
    except ZdrojError:
        pass
    return POSLEDNI_ZNAME_VYDANI


class _RangeFile:
    """Soubor na HTTP čtený po částech (Range) – stačí pro ``pyarrow.parquet.ParquetFile``."""

    closed = False

    def __init__(self, url: str, size: int | None = None):
        self.url, self.pos = url, 0
        self.s = requests.Session()
        self.s.headers["User-Agent"] = USER_AGENT
        self.size = size if size is not None else int(self.s.head(url, timeout=60).headers["Content-Length"])

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def seek(self, o, w=0):
        self.pos = {0: o, 1: self.pos + o, 2: self.size + o}[w]
        return self.pos

    def tell(self):
        return self.pos

    def readable(self):
        return True

    def seekable(self):
        return True

    def writable(self):
        return False

    def flush(self):
        pass

    def close(self):
        if not self.closed:
            self.closed = True
            try:
                self.s.close()
            except Exception:  # noqa: BLE001
                pass

    def read(self, n=-1):
        if n is None or n < 0 or self.pos + n > self.size:
            n = self.size - self.pos
        if n <= 0:
            return b""
        for pokus in range(5):
            try:
                r = self.s.get(self.url, headers={"Range": f"bytes={self.pos}-{self.pos + n - 1}"}, timeout=90)
                r.raise_for_status()
                break
            except requests.RequestException:
                if pokus == 4:
                    raise
                time.sleep(1.5 * (pokus + 1))
        self.pos += n
        return r.content

    def readinto(self, b):
        d = self.read(len(b))
        b[:len(d)] = d
        return len(d)


def _soubory(theme: str, typ: str, rel: str) -> list[str]:
    prefix = f"release/{rel}/theme={theme}/type={typ}/"
    klice, token = [], None
    while True:
        p = {"list-type": 2, "prefix": prefix}
        if token:
            p["continuation-token"] = token
        x = _get(BUCKET, params=p).text
        klice += re.findall(r"<Key>([^<]+)</Key>", x)
        m = re.search(r"<NextContinuationToken>([^<]+)</NextContinuationToken>", x)
        if not m:
            break
        token = m.group(1)
    return klice


def _stat_soubor(klic: str) -> tuple[list[list[float]], int]:
    """([[W, E, S, N, řádků] pro každou řádkovou skupinu], velikost souboru)."""
    import pyarrow.parquet as pq

    with _RangeFile(BUCKET + klic) as rf:
        size = rf.size
        md = pq.ParquetFile(rf).metadata
        nazvy = ("bbox.xmin", "bbox.xmax", "bbox.ymin", "bbox.ymax")
        sl = {}
        if md.num_row_groups:
            rg0 = md.row_group(0)
            sl = {p: c for c in range(rg0.num_columns) if (p := rg0.column(c).path_in_schema) in nazvy}
        out = []
        for g in range(md.num_row_groups):
            rg = md.row_group(g)
            st = [rg.column(sl[p]).statistics if p in sl else None for p in nazvy]
            if any(x is None for x in st):
                out.append([-180, 180, -90, 90, rg.num_rows])
            else:
                out.append([st[0].min, st[1].max, st[2].min, st[3].max, rg.num_rows])
    return out, size


_zamek = threading.Lock()
_rezim = threading.local()


class jen_z_cache:
    """``with zdroje.jen_z_cache(): ...`` – čte jen to, co už je na disku; jinak ``ZdrojError`` (bez sítě)."""

    def __enter__(self):
        self._puvodni = getattr(_rezim, "jen_cache", False)
        _rezim.jen_cache = True

    def __exit__(self, *a):
        _rezim.jen_cache = self._puvodni


OKRAJ_NAPOVEDY_DEG = 1.0      # o kolik se území z nápovědy rozšíří (hranice souborů se mezi vydáními posouvají)


@lru_cache(maxsize=1)
def _rozlozeni() -> dict:
    try:
        return json.loads((Path(__file__).parent / "overture_rozlozeni.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def _kandidati(theme: str, typ: str, klice: list[str], bbox) -> list[str] | None:
    """Soubory, které podle nápovědy zasahují do ``bbox``; None = nápověda chybí nebo neodpovídá vydání."""
    r = _rozlozeni().get(f"{theme}_{typ}")
    if not r or len(r) != len(klice):
        return None
    w, s, e, n = bbox
    o = OKRAJ_NAPOVEDY_DEG
    return [k for k, (x0, x1, y0, y1) in zip(klice, r) if x1 >= w - o and x0 <= e + o and y1 >= s - o and y0 <= n + o]


def _pokryto(idx: dict, klice, bbox, podil: float = 0.97) -> bool:
    """Pokrývají řádkové skupiny souborů ``klice`` (skoro) celý ``bbox``? Mezera = soubor, o kterém nevíme."""
    w, s, e, n = bbox
    xs, ys = np.linspace(w, e, 41), np.linspace(s, n, 41)
    m = np.zeros((41, 41), dtype=bool)
    for k in klice:
        for x0, x1, y0, y1, _ in idx.get(k, ()):
            if x1 >= w and x0 <= e and y1 >= s and y0 <= n:
                m |= ((ys >= y0) & (ys <= y1))[:, None] & ((xs >= x0) & (xs <= x1))[None, :]
    return float(m.mean()) >= podil


_zamky_indexu: dict[str, threading.Lock] = {}


def _index(theme: str, typ: str, rel: str, progress: Progress | None,
           bbox=None) -> tuple[dict[str, list[list[float]]], dict[str, int]]:
    """Statistiky řádkových skupin a velikosti souborů vrstvy zasahujících do ``bbox`` (None = všech).

    Index se ukládá na disk a podle potřeby doplňuje – přečtené patičky se nikdy nečtou znovu.
    """
    f = cache_dir("overture") / f"index_{rel}_{theme}_{typ}.json"
    with _zamek:
        zamek = _zamky_indexu.setdefault(f.name, threading.Lock())
    with zamek:
        idx: dict = {}
        sizes: dict[str, int] = {}
        klice: list[str] | None = None
        if f.exists():
            try:
                idx = json.loads(f.read_text(encoding="utf-8"))
                chybi_klice = idx.pop("_chybi", [])
                sizes = idx.pop("_sizes", {}) or {}
                klice = sorted(set(idx) | set(chybi_klice))
                if not chybi_klice:
                    return idx, sizes
            except Exception:
                idx, sizes, klice = {}, {}, None
        if klice is None:
            klice = sorted(_soubory(theme, typ, rel))
        if not klice:
            (cache_dir("overture") / "vydani.json").unlink(missing_ok=True)      # vydání už zmizelo → příště zjistit nové
            raise ZdrojError(f"Overture Maps: vydání {rel} neobsahuje {theme}/{typ}")

        def bezpecne(k):
            try:
                return _stat_soubor(k)
            except Exception as e:           # soubor se nepodařilo přečíst → doplní se příště
                log.warning("Overture: %s: %s", k[-40:], str(e)[:120])
                return None

        def nacti(seznam):
            chybejici = [k for k in seznam if k not in idx]
            if not chybejici:
                return 0
            if progress:
                progress(f"Overture Maps: čtu index {theme}/{typ} ({len(chybejici)} z {len(klice)} souborů) …")
            with ThreadPoolExecutor(min(16, len(chybejici))) as ex:
                for k, st in zip(chybejici, ex.map(bezpecne, chybejici)):
                    if st is not None:
                        idx[k], sizes[k] = st
            _zapis_text_atomicky(f, json.dumps({**idx, "_chybi": [k for k in klice if k not in idx], "_sizes": sizes}))
            return sum(1 for k in chybejici if k not in idx)

        kand = _kandidati(theme, typ, klice, bbox) if bbox is not None else None
        nepreceteno = nacti(kand) if kand else 0
        if not kand or (not nepreceteno and not _pokryto(idx, kand, bbox)):
            nepreceteno = nacti(klice)
        if not idx:
            raise ZdrojError("Overture Maps: nepodařilo se načíst žádný soubor")
        if nepreceteno and progress:
            progress(f"Overture Maps: {nepreceteno} souborů se nepodařilo načíst, doplní se při dalším spuštění.")
        return idx, sizes


def _soubor_cache(theme: str, typ: str, bbox, sloupce: list[str]):
    import hashlib

    key = hashlib.sha1(f"{theme}|{typ}|{tuple(bbox)}|{sloupce}".encode()).hexdigest()[:20]
    return cache_dir("overture") / f"{key}.parquet"


def _v_obdelniku(t, bbox):
    import pyarrow.compute as pc

    w, s, e, n = bbox
    b = t["bbox"]
    return t.filter(pc.and_(pc.and_(pc.greater_equal(pc.struct_field(b, "xmax"), w),
                                    pc.less_equal(pc.struct_field(b, "xmin"), e)),
                            pc.and_(pc.greater_equal(pc.struct_field(b, "ymax"), s),
                                    pc.less_equal(pc.struct_field(b, "ymin"), n))))


def predstahni(theme: str, typ: str, obdelniky: list, sloupce: list[str], progress: Progress | None = None) -> None:
    """Stáhne najednou všechny ``obdelniky``, které ještě nejsou v cache, a uloží každý zvlášť (viz ``cti``).

    Bloky parquetu jsou větší než dlaždice; při stahování po jedné by se tentýž blok stahoval mnohokrát.
    """
    import pyarrow as pa
    import pyarrow.parquet as pq

    chybi = [tuple(b) for b in obdelniky if not _soubor_cache(theme, typ, b, sloupce).exists()]
    if not chybi:
        return
    if getattr(_rezim, "jen_cache", False):
        raise ZdrojError("Overture Maps: oblast není v cache")
    obal = (min(b[0] for b in chybi), min(b[1] for b in chybi), max(b[2] for b in chybi), max(b[3] for b in chybi))
    idx, sizes = _index(theme, typ, vydani(), progress, obal)
    po_souborech = {}
    for k, rgs in idx.items():
        gs = [g for g, st in enumerate(rgs)
              if any(st[1] >= w and st[0] <= e and st[3] >= s and st[2] <= n for w, s, e, n in chybi)]
        if gs:
            po_souborech[k] = gs
    if progress:
        progress(f"Overture Maps: čtu {theme}/{typ} ({sum(map(len, po_souborech.values()))} bloků) …")
    cols = list(dict.fromkeys(sloupce + ["bbox"]))
    # po jednotlivých blocích: víc souběžných spojení a po oříznutí na oblast málo paměti
    ukoly = [(k, g) for k, gs in po_souborech.items() for g in gs]

    def cti_blok(it):
        k, g = it
        with _RangeFile(BUCKET + k, size=sizes.get(k)) as rf:
            return _v_obdelniku(_metadata_soubor(k, rf).read_row_group(g, columns=cols), obal)

    meta: dict = {}
    meta_zamky = {k: threading.Lock() for k in po_souborech}

    def _metadata_soubor(k, rf):
        with meta_zamky[k]:                        # patička souboru jen jednou, i když se z něj čte víc bloků
            if k not in meta:
                meta[k] = pq.read_metadata(rf)
        return pq.ParquetFile(rf, metadata=meta[k])

    with ThreadPoolExecutor(8) as ex:
        tabs = list(ex.map(cti_blok, ukoly))
    tab = pa.concat_tables(tabs) if tabs else pa.table({c: [] for c in cols})
    for b in chybi:
        cf = _soubor_cache(theme, typ, b, sloupce)
        tmp = cf.with_name(f"{cf.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            pq.write_table(_v_obdelniku(tab, b) if tabs else tab, tmp)
            os.replace(tmp, cf)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise


def cti(theme: str, typ: str, bbox, sloupce: list[str], progress: Progress | None = None):
    """Vrátí ``pyarrow.Table`` s řádky, jejichž bbox leží (aspoň částečně) v ``bbox`` = (W, S, E, N).

    Cache výsledku je na disku (klíč = vrstva, obdélník, sloupce – bez vydání, aby nové měsíční vydání Overture
    nevynutilo stažení všeho znovu).
    """
    import pyarrow.parquet as pq

    cf = _soubor_cache(theme, typ, bbox, sloupce)
    if cf.exists():
        try:
            return pq.read_table(cf)
        except Exception:
            cf.unlink(missing_ok=True)
    predstahni(theme, typ, [bbox], sloupce, progress)
    return pq.read_table(cf)


# ----------------------------------------------------------------- vrstvy pro planovac

def budovy_stredy(bbox, progress: Progress | None = None) -> np.ndarray:
    """Středy budov (lon, lat) v obdélníku – ze středu bboxu budovy."""
    t = cti("buildings", "building", bbox, [], progress)
    if t.num_rows == 0:
        return np.zeros((0, 2))
    bb = t["bbox"].combine_chunks()
    x = (bb.field("xmin").to_numpy(zero_copy_only=False) + bb.field("xmax").to_numpy(zero_copy_only=False)) / 2
    y = (bb.field("ymin").to_numpy(zero_copy_only=False) + bb.field("ymax").to_numpy(zero_copy_only=False)) / 2
    w, s, e, n = bbox
    ok = (x >= w) & (x <= e) & (y >= s) & (y <= n)
    return np.column_stack([x[ok], y[ok]])


def geometrie(theme: str, typ: str, bbox, sloupce: list[str], progress: Progress | None = None):
    """Seznam (řádek jako dict, shapely geometrie v lon/lat)."""
    import shapely

    t = cti(theme, typ, bbox, sloupce + ["geometry"], progress)
    if t.num_rows == 0:
        return []
    geom = shapely.from_wkb(t["geometry"].to_pylist())
    radky = t.drop_columns(["geometry", "bbox"]).to_pylist()
    return list(zip(radky, geom))
