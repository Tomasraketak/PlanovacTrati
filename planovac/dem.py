"""Digitální model terénu (DEM).

Výchozí zdroj: Copernicus DEM GLO-30 (rozlišení ~30 m, volně dostupný, AWS Open Data, globální pokrytí).
Dlaždice 1°×1° (~40 MB) jsou uvnitř rozdělené na 4×4 bloky; přes HTTP Range se stáhnou jen bloky, které
zasahují do oblasti výpočtu (``data/cache/dem``), a převzorkují se do metrické mřížky UTM (zvolené automaticky
podle oblasti) v rozlišení zvoleném uživatelem. Celá dlaždice se stahuje, jen když čtení po blocích selže.
Alternativně lze zadat vlastní GeoTIFF (např. DMR 5G ČÚZK, DMR 5.0 SK, DGM DE, ALS AT, NMT PL).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import io
import json
import logging
import math
import os
from pathlib import Path
import threading
import time
import zlib
from typing import Callable

import numpy as np
import requests
from scipy import ndimage

from .geo import Grid
from .paths import cache_dir

log = logging.getLogger(__name__)

COPERNICUS_URL = "https://copernicus-dem-30m.s3.amazonaws.com/{name}/{name}.tif"
USER_AGENT = "PlanovacTrati/2.1 (+https://github.com/tomasraketak/planovactrati)"

_tls = threading.local()


def _session() -> requests.Session:
    s = getattr(_tls, "session", None)
    if s is None:
        s = requests.Session()
        s.headers["User-Agent"] = USER_AGENT
        _tls.session = s
    return s


def tile_name(lat: int, lon: int) -> str:
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return f"Copernicus_DSM_COG_10_{ns}{abs(lat):02d}_00_{ew}{abs(lon):03d}_00_DEM"


def tiles_for_bbox(west, south, east, north) -> list[tuple[int, int]]:
    return [
        (la, lo)
        for la in range(math.floor(south), math.floor(north) + 1)
        for lo in range(math.floor(west), math.floor(east) + 1)
    ]


def download_tile(lat: int, lon: int, progress: Callable[[str], None] | None = None) -> Path | None:
    """Stáhne dlaždici (pokud už není v cache). Vrací cestu nebo None (moře / chybí)."""
    name = tile_name(lat, lon)
    folder = cache_dir("dem")
    path = folder / f"{name}.tif"
    missing = folder / f"{name}.missing"
    if path.exists() and path.stat().st_size > 0:
        return path
    if missing.exists():
        return None
    url = COPERNICUS_URL.format(name=name)
    if progress:
        progress(f"Stahuji výškový model {name} …")
    tmp = folder / f"{name}.{os.getpid()}.{threading.get_ident()}.part"
    sess = _session()
    for attempt in range(4):
        try:
            with sess.get(url, stream=True, timeout=(15, 120)) as r:
                if r.status_code in (403, 404):
                    missing.write_text("tile not available", encoding="utf-8")
                    return None
                r.raise_for_status()
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        if chunk:
                            f.write(chunk)
            os.replace(tmp, path)
            return path
        except requests.RequestException as e:  # pragma: no cover - síť
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            log.warning("Stažení %s selhalo (%s), pokus %d", name, e, attempt + 1)
            if attempt == 3:
                raise RuntimeError(f"Nepodařilo se stáhnout výškový model {name}: {e}") from e
            time.sleep(1.5 * (attempt + 1))
    return None


def _dekoduj_blok(data: bytes, h: int, w: int) -> np.ndarray:
    """Blok GeoTIFFu Float32, little-endian, Deflate, prediktor 3 (floating point)."""
    a = np.frombuffer(zlib.decompress(data), dtype=np.uint8).reshape(h, w * 4)
    a = np.cumsum(a, axis=1, dtype=np.uint8).reshape(h, 4, w)       # bajty jsou uložené po rovinách, nejvyšší první
    return np.ascontiguousarray(a.transpose(0, 2, 1)).view(">f4")[..., 0].astype(np.float32)


def _rozsah(url: str, od: int, delka: int) -> bytes:
    """Část vzdáleného souboru (HTTP Range)."""
    for pokus in range(3):
        try:
            r = _session().get(url, headers={"Range": f"bytes={od}-{od + delka - 1}"}, timeout=(15, 90), stream=True)
            if r.status_code in (403, 404):
                raise FileNotFoundError(url)
            r.raise_for_status()
            if r.status_code != 206:
                r.close()
                raise ValueError("server nepodporuje čtení po částech")
            return r.content
        except requests.RequestException:
            if pokus == 2:
                raise
            time.sleep(1.5 * (pokus + 1))
    raise RuntimeError(url)  # pragma: no cover


def _zapis(path: Path, data: bytes) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def nacti_bloky(lat: int, lon: int, oblast, progress: Callable[[str], None] | None = None):
    """(výšky dlaždice, transformace); mimo ``oblast`` (polygon lon/lat) je NaN a nic se nestahuje.

    None = dlaždice neexistuje (moře) nebo do oblasti nezasahuje. Nejde-li číst po blocích, vyhodí výjimku.
    """
    import tifffile
    from rasterio.transform import from_origin
    from shapely.geometry import box

    if not box(lon, lat, lon + 1, lat + 1).intersects(oblast):
        return None
    name = tile_name(lat, lon)
    url = COPERNICUS_URL.format(name=name)
    folder = cache_dir("dem")
    if (folder / f"{name}.missing").exists():
        return None
    popis = folder / f"{name}.bloky.json"
    if popis.exists():
        d = json.loads(popis.read_text(encoding="utf-8"))
    else:
        try:
            hlava = _rozsah(url, 0, 1 << 16)
        except FileNotFoundError:
            (folder / f"{name}.missing").write_text("tile not available", encoding="utf-8")
            return None
        with tifffile.TiffFile(io.BytesIO(hlava)) as tf:
            p = tf.pages[0]
            if (int(p.compression), int(p.predictor), str(p.dtype), tf.byteorder) != (8, 3, "float32", "<"):
                raise ValueError("nečekaný formát výškového modelu")
            px, py = p.tags["ModelPixelScaleTag"].value[:2]
            x0, y0 = p.tags["ModelTiepointTag"].value[3:5]
            geo = p.tags["GeoKeyDirectoryTag"].value
            if (1025, 0, 1, 2) in zip(geo[4::4], geo[5::4], geo[6::4], geo[7::4]):
                x0, y0 = x0 - px / 2, y0 + py / 2      # PixelIsPoint: souřadnice patří středu pixelu, ne rohu
            d = dict(radky=p.imagelength, sloupce=p.imagewidth, w=p.tilewidth, h=p.tilelength, px=px, py=py, x0=x0,
                     y0=y0, od=[int(v) for v in p.dataoffsets], delka=[int(v) for v in p.databytecounts])
        _zapis(popis, json.dumps(d).encode())
    ns = math.ceil(d["sloupce"] / d["w"])
    potreba = []
    for k in range(len(d["od"])):
        r, c = k // ns * d["h"], k % ns * d["w"]
        zap, sev = d["x0"] + c * d["px"], d["y0"] - r * d["py"]
        # o kousek větší obdélník: interpolace na okraji potřebuje i sousední blok
        if box(zap - 0.002, sev - d["h"] * d["py"] - 0.002, zap + d["w"] * d["px"] + 0.002, sev + 0.002).intersects(oblast):
            potreba.append((k, r, c, folder / f"{name}.b{k:02d}"))
    n_chybi = sum(1 for *_, f in potreba if not f.exists())
    if n_chybi and progress:
        progress(f"Stahuji výškový model {name} ({n_chybi} z {len(d['od'])} bloků) …")
    out = np.full((d["radky"], d["sloupce"]), np.nan, dtype=np.float32)

    def jeden(it):
        k, r, c, f = it
        a = None
        if f.exists():
            try:
                a = _dekoduj_blok(f.read_bytes(), d["h"], d["w"])
            except (ValueError, zlib.error):       # poškozená cache → stáhnout znovu
                f.unlink(missing_ok=True)
        if a is None:
            data = _rozsah(url, d["od"][k], d["delka"][k])
            a = _dekoduj_blok(data, d["h"], d["w"])
            _zapis(f, data)
        cil = out[r:r + d["h"], c:c + d["w"]]
        cil[:] = a[:cil.shape[0], :cil.shape[1]]

    with ThreadPoolExecutor(max_workers=6) as ex:
        list(ex.map(jeden, potreba))
    return out, from_origin(d["x0"], d["y0"], d["px"], d["py"])


def _reproject_into(src_path, grid: Grid, dst: np.ndarray) -> None:
    """``src_path`` = cesta k rastru, nebo dvojice (pole ve WGS84, transformace)."""
    import rasterio
    from rasterio.warp import Resampling, reproject

    tmp = np.full(grid.shape, np.nan, dtype=np.float32)

    def prevzorkuj(zdroj, src_res_m, **kw):
        # při zhrubnutí rastru průměrujeme, jinak bilineární interpolace
        resampling = Resampling.average if grid.res > 1.5 * src_res_m else Resampling.bilinear
        reproject(source=zdroj, destination=tmp, dst_transform=grid.transform, dst_crs=grid.crs, dst_nodata=np.nan,
                  resampling=resampling, num_threads=min(4, os.cpu_count() or 1), **kw)

    if isinstance(src_path, tuple):
        a, tr = src_path
        prevzorkuj(a, abs(tr.a) * 111_000.0, src_transform=tr, src_crs="EPSG:4326", src_nodata=np.nan)
    else:
        with rasterio.open(src_path) as src:
            prevzorkuj(rasterio.band(src, 1),
                       abs(src.res[0]) * (1.0 if src.crs and src.crs.is_projected else 111_000.0), src_nodata=src.nodata)
    ok = np.isfinite(tmp) & ~np.isfinite(dst)
    dst[ok] = tmp[ok]


def fill_nan(a: np.ndarray, fallback: float = 0.0) -> np.ndarray:
    """Vyplní NaN hodnotou nejbližšího platného pixelu."""
    bad = ~np.isfinite(a)
    if not bad.any():
        return a
    if bad.all():
        return np.full_like(a, fallback)
    idx = ndimage.distance_transform_edt(bad, return_distances=False, return_indices=True)
    return a[tuple(idx)]


def load_dem(grid: Grid, custom_path: str = "", progress: Callable[[str], None] | None = None,
             oblast=None) -> np.ndarray:
    """Vrátí výšky (m n. m.) na mřížce ``grid``.

    ``oblast`` (polygon lon/lat) – výškový model se stahuje jen pro ni; zbytek mřížky se doplní nejbližší hodnotou.
    """
    dem = np.full(grid.shape, np.nan, dtype=np.float32)
    if custom_path:
        p = Path(custom_path)
        if not p.exists():
            raise FileNotFoundError(f"Vlastní DEM nenalezen: {p}")
        if progress:
            progress(f"Načítám vlastní výškový model {p.name} …")
        _reproject_into(p, grid, dem)
    else:
        west, south, east, north = grid.bbox_lonlat(0.01)
        tiles = tiles_for_bbox(west, south, east, north)
        if oblast is None:
            from shapely.geometry import box

            oblast = box(west, south, east, north)

        def zdroj(ll):
            cela = cache_dir("dem") / f"{tile_name(*ll)}.tif"
            if cela.exists() and cela.stat().st_size > 0:      # celá dlaždice stažená starší verzí
                return cela
            try:
                return nacti_bloky(ll[0], ll[1], oblast, progress)
            except Exception as e:                             # noqa: BLE001 – záloha: celý soubor
                log.warning("Výškový model po blocích nelze číst (%s), stahuji celou dlaždici", e)
                return download_tile(ll[0], ll[1], progress)

        with ThreadPoolExecutor(max_workers=min(4, len(tiles))) as ex:
            zdroje = list(ex.map(zdroj, tiles))
        if progress:
            progress(f"Převzorkovávám výškový model na {grid.res:.0f} m …")
        for z in zdroje:
            if z is not None:
                _reproject_into(z, grid, dem)
    if not np.isfinite(dem).any():
        raise RuntimeError("Výškový model pro zadanou oblast není k dispozici.")
    return fill_nan(dem)

