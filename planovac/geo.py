"""Geografické pomůcky: projekce WGS84 <-> UTM (automatická zóna pro ČR i sousední země) a pravidelná rastrová mřížka."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
import re

import numpy as np
from pyproj import Transformer
from scipy import ndimage

# Výchozí metrická projekce (UTM zóna 33N, pokrývá celé Česko 12°–18° v. d.).
# Pro projekty v sousedních zemích (DE/AT: 31N–33N, SK/PL: 33N–35N) se zóna volí automaticky.
CRS_METRIC = "EPSG:32633"
CRS_WGS84 = "EPSG:4326"

# ČR a všechny sousední země (pro vyhledávání, výchozí pohledy mapy a popisky)
PODPOROVANE_ZEME: dict[str, dict] = {
    "cz": {"nazev": "Česko", "vlajka": "🇨🇿", "center": [49.8, 15.5], "zoom": 8},
    "sk": {"nazev": "Slovensko", "vlajka": "🇸🇰", "center": [48.7, 19.7], "zoom": 8},
    "at": {"nazev": "Rakousko", "vlajka": "🇦🇹", "center": [47.6, 13.8], "zoom": 7},
    "de": {"nazev": "Německo", "vlajka": "🇩🇪", "center": [51.1, 10.4], "zoom": 6},
    "pl": {"nazev": "Polsko", "vlajka": "🇵🇱", "center": [52.0, 19.1], "zoom": 6},
}
STATY_KODY: tuple[str, ...] = tuple(PODPOROVANE_ZEME)
VYCHOZI_POHLED_MAPY: tuple[list[float], int] = ([50.0, 15.5], 6)


def utm_crs(lon: float, lat: float = 50.0) -> str:
    """Vrátí standardní EPSG kód UTM zóny (WGS84) pro danou polohu.

    Pokrývá ČR (UTM 33N) i všechny sousední země – Německo a Rakousko (31N–33N),
    Slovensko a Polsko (33N–35N) – i jakoukoli jinou oblast na Zemi.
    """
    zona = int(math.floor((float(lon) + 180.0) / 6.0)) % 60 + 1
    return f"EPSG:{32600 + zona if float(lat) >= 0.0 else 32700 + zona}"


def crs_pro_body(lons, lats=None) -> str:
    """Vybere jednu optimální UTM zónu podle středu zadaných bodů trasy.

    Pro trasy v ČR vrací ``EPSG:32633``; pro trasy v sousedních zemích či přes hranice
    vybere nejbližší UTM zónu s minimálním zkreslením délek, ploch a poloměrů oblouků.
    """
    lo = np.asarray(list(lons), dtype=float)
    if lo.size == 0:
        return CRS_METRIC
    la = np.asarray(list(lats), dtype=float) if lats is not None else np.full_like(lo, 50.0)
    rad = np.deg2rad(lo)
    mean_lon = float(np.rad2deg(np.arctan2(np.mean(np.sin(rad)), np.mean(np.cos(rad)))))
    mean_lat = float(np.mean(la)) if la.size else 50.0
    return utm_crs(mean_lon, mean_lat)


def utm_zona(crs: str) -> int | None:
    """Číslo UTM zóny z kódu ``EPSG:326xx`` / ``EPSG:327xx``, jinak None."""
    m = re.fullmatch(r"EPSG:(326|327)(\d{2})", str(crs).strip().upper())
    return int(m.group(2)) if m else None


def crs_popis(crs: str) -> str:
    """Čitelný popisek projekce pro GUI a reporty (např. ``UTM 32N (EPSG:32632)``)."""
    m = re.fullmatch(r"EPSG:(326|327)(\d{2})", str(crs).strip().upper())
    if m:
        hemi = "N" if m.group(1) == "326" else "S"
        return f"UTM {int(m.group(2))}{hemi} ({crs})"
    return str(crs)


@lru_cache(maxsize=64)
def _fwd(crs: str = CRS_METRIC) -> Transformer:
    return Transformer.from_crs(CRS_WGS84, crs, always_xy=True)


@lru_cache(maxsize=64)
def _inv(crs: str = CRS_METRIC) -> Transformer:
    return Transformer.from_crs(crs, CRS_WGS84, always_xy=True)


def to_xy(lon, lat, crs: str = CRS_METRIC):
    """WGS84 (lon, lat) -> metrické (x, y) v zadaném CRS (výchozí UTM 33N)."""
    return _fwd(crs).transform(lon, lat)


def to_lonlat(x, y, crs: str = CRS_METRIC):
    """Metrické (x, y) v zadaném CRS -> WGS84 (lon, lat)."""
    return _inv(crs).transform(x, y)


def xy_array_to_latlon(xy: np.ndarray, crs: str = CRS_METRIC) -> list[list[float]]:
    """Pole Nx2 (x, y) -> seznam [lat, lon] pro Leaflet."""
    lon, lat = to_lonlat(xy[:, 0], xy[:, 1], crs=crs)
    return [[float(a), float(b)] for a, b in zip(lat, lon)]


@dataclass
class Grid:
    """Pravidelná mřížka v metrickém CRS; počátek = levý horní roh."""

    x0: float
    y0: float
    res: float
    nrows: int
    ncols: int
    crs: str = CRS_METRIC

    @classmethod
    def from_bounds(cls, xmin, ymin, xmax, ymax, res, crs: str = CRS_METRIC) -> "Grid":
        ncols = int(np.ceil((xmax - xmin) / res))
        nrows = int(np.ceil((ymax - ymin) / res))
        return cls(float(xmin), float(ymin + nrows * res), float(res), nrows, ncols, crs)

    @property
    def shape(self) -> tuple[int, int]:
        return self.nrows, self.ncols

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        return (self.x0, self.y0 - self.nrows * self.res, self.x0 + self.ncols * self.res, self.y0)

    @property
    def transform(self):
        from rasterio.transform import Affine

        return Affine(self.res, 0.0, self.x0, 0.0, -self.res, self.y0)

    def rowcol(self, x, y):
        """Souřadnice -> (řádek, sloupec) jako celá čísla (oříznuto do rastru)."""
        c = np.floor((np.asarray(x) - self.x0) / self.res).astype(int)
        r = np.floor((self.y0 - np.asarray(y)) / self.res).astype(int)
        return np.clip(r, 0, self.nrows - 1), np.clip(c, 0, self.ncols - 1)

    def frac_rowcol(self, x, y):
        """Spojité (řádek, sloupec) se středem buňky v celém čísle."""
        c = (np.asarray(x) - self.x0) / self.res - 0.5
        r = (self.y0 - np.asarray(y)) / self.res - 0.5
        return r, c

    def xy(self, r, c):
        """Střed buňky (řádek, sloupec) -> (x, y)."""
        x = self.x0 + (np.asarray(c) + 0.5) * self.res
        y = self.y0 - (np.asarray(r) + 0.5) * self.res
        return x, y

    def cell_centers(self):
        """Mřížky souřadnic X, Y (shape = rastr)."""
        xs = self.x0 + (np.arange(self.ncols) + 0.5) * self.res
        ys = self.y0 - (np.arange(self.nrows) + 0.5) * self.res
        return np.meshgrid(xs, ys)

    def sample(self, arr: np.ndarray, x, y, order: int = 1) -> np.ndarray:
        """Bilineární (order=1) vzorkování rastru v bodech."""
        r, c = self.frac_rowcol(x, y)
        return ndimage.map_coordinates(arr, [np.atleast_1d(r), np.atleast_1d(c)], order=order, mode="nearest")

    def bbox_lonlat(self, margin_deg: float = 0.0) -> tuple[float, float, float, float]:
        """Obalový obdélník rastru ve WGS84 (west, south, east, north)."""
        xmin, ymin, xmax, ymax = self.bounds
        mx, my = (xmin + xmax) / 2, (ymin + ymax) / 2
        xs = np.array([xmin, xmax, xmin, xmax, mx, mx, xmin, xmax])
        ys = np.array([ymin, ymin, ymax, ymax, ymin, ymax, my, my])
        lon, lat = to_lonlat(xs, ys, crs=self.crs)
        return (float(min(lon)) - margin_deg, float(min(lat)) - margin_deg,
                float(max(lon)) + margin_deg, float(max(lat)) + margin_deg)


def polyline_length(xy: np.ndarray) -> float:
    if len(xy) < 2:
        return 0.0
    return float(np.sum(np.hypot(*np.diff(xy, axis=0).T)))


def chainage(xy: np.ndarray) -> np.ndarray:
    """Kumulativní délka (staničení) podél lomené čáry."""
    if len(xy) < 2:
        return np.zeros(len(xy))
    return np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(xy, axis=0).T))])


def resample_polyline(xy: np.ndarray, step: float) -> np.ndarray:
    """Převzorkuje lomenou čáru s konstantním krokem (poslední bod zachován)."""
    s = chainage(xy)
    n = max(2, int(np.ceil(s[-1] / step)) + 1)
    t = np.linspace(0.0, s[-1], n)
    return np.column_stack([np.interp(t, s, xy[:, 0]), np.interp(t, s, xy[:, 1])])


def douglas_peucker(xy: np.ndarray, tol: float, keep: set[int] | None = None) -> list[int]:
    """Douglas–Peuckerovo zjednodušení; vrací indexy zachovaných bodů.

    ``keep`` – indexy, které musí zůstat (např. stanice); čára se v nich rozdělí.
    """
    keep = set(keep or ())
    anchors = sorted({0, len(xy) - 1} | {k for k in keep if 0 <= k < len(xy)})
    out: set[int] = set(anchors)

    def rec(i0: int, i1: int) -> None:
        stack = [(i0, i1)]
        while stack:
            a, b = stack.pop()
            if b - a < 2:
                continue
            p, q = xy[a], xy[b]
            seg = q - p
            L = np.hypot(*seg)
            pts = xy[a + 1:b]
            if L < 1e-9:
                d = np.hypot(*(pts - p).T)
            else:
                d = np.abs(seg[0] * (pts[:, 1] - p[1]) - seg[1] * (pts[:, 0] - p[0])) / L
            k = int(np.argmax(d))
            if d[k] > tol:
                m = a + 1 + k
                out.add(m)
                stack.append((a, m))
                stack.append((m, b))

    for a, b in zip(anchors[:-1], anchors[1:]):
        rec(a, b)
    return sorted(out)
