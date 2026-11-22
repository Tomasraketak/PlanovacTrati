"""Souběh nové trati se stávající železnicí a s hlavními silnicemi.

* Osa do ±``zeleznice_tolerance_m`` od stávající koleje → využije se stávající těleso a pozemky:
  stavba je o ``zeleznice_sleva_pct`` levnější a nepočítají se penalizace (zástavba, domy,
  chráněná území) ani demolice.
* Osa do ``silnice_vzdalenost_m`` od okraje dálnice / silnice pro motorová vozidla / silnice
  I. třídy → společný koridor, stavba o ``silnice_sleva_pct`` levnější.

Rastr nákladové mapy (typicky 50 m) přesnost ±4 m nezachytí, proto se vrcholy koridoru ležící
blízko koleje „přichytí“ přímo na kolej (``prichytit_ke_koleji``) a sleva se počítá přesně na
vzorcích výsledné osy po 10 m (``faktor_osy``).
"""
from __future__ import annotations

from dataclasses import dataclass
import weakref

import numpy as np
import shapely
from shapely import STRtree
from shapely.geometry import MultiLineString, Point
from shapely.ops import nearest_points

from .config import POLOVICNI_SIRKA_SILNICE, Soubeh
from .geo import Grid
from .osm import OsmData

ZELEZNICE, SILNICE = "stávající trať", "silnice"

_SOUBEH_CACHE: dict[int, dict] = {}


def _soubeh_index(osm: OsmData, cfg: Soubeh) -> dict:
    """Kešovaný prostorový index kolejí a silničních pásů (vyhýbá se opakovanému bufferování při vyhodnocení variant)."""
    key = id(osm)
    sig = (len(osm.zeleznice), len(osm.silnice), cfg.silnice_tridy, float(cfg.silnice_vzdalenost_m))
    cache = _SOUBEH_CACHE.get(key)
    if cache is None:
        cache = {}
        _SOUBEH_CACHE[key] = cache
        try:
            weakref.finalize(osm, _SOUBEH_CACHE.pop, key, None)
        except TypeError:
            pass
    if sig in cache:
        return cache[sig]
    kol_lines = [ls for ls in osm.zeleznice if ls.length > 0]
    pasy = silnice_pasy(osm, cfg)
    entry = {
        "zel_tree": STRtree(kol_lines) if kol_lines else None,
        "sil_tree": STRtree(pasy) if pasy else None,
    }
    cache[sig] = entry
    return entry


@dataclass
class UsekSoubehu:
    druh: str
    s0: float
    s1: float

    @property
    def delka(self) -> float:
        return self.s1 - self.s0


def _tridy(cfg: Soubeh) -> set[str]:
    return {t.strip() for t in cfg.silnice_tridy.split(",") if t.strip()}


def koleje(osm: OsmData) -> MultiLineString | None:
    lines = [ls for ls in osm.zeleznice if ls.length > 0]
    return MultiLineString(lines) if lines else None


def koleje_sledovatelne(osm: OsmData, rmin: float, min_delka: float = 500.0, krok: float = 50.0) -> list:
    """Části stávajících kolejí, které jsou dost přímé (poloměr ≥ ``rmin``), aby je nová trať mohla
    skutečně sledovat v toleranci ±4 m. Klikaté úseky (průjezdy obcemi) se nezvýhodňují."""
    from shapely.geometry import LineString

    from .geo import resample_polyline

    out = []
    for ls in osm.zeleznice:
        if ls.length < min_delka:
            continue
        xy = resample_polyline(np.asarray(ls.coords), krok)
        if len(xy) < 7:
            continue
        k = 3  # body vzdálené 3 kroky (150 m) – poloměr kružnice opsané třem bodům
        a, b, c = xy[:-2 * k], xy[k:-k], xy[2 * k:]
        ab = np.hypot(*(b - a).T)
        bc = np.hypot(*(c - b).T)
        ca = np.hypot(*(a - c).T)
        cross = np.abs((b - a)[:, 0] * (c - a)[:, 1] - (b - a)[:, 1] * (c - a)[:, 0])
        with np.errstate(divide="ignore", invalid="ignore"):
            R = np.where(cross > 1e-6, ab * bc * ca / (2 * cross), np.inf)
        ok = np.zeros(len(xy), dtype=bool)
        ok[k:-k] = R >= rmin
        idx = np.flatnonzero(np.diff(np.concatenate([[0], ok.astype(int), [0]])))
        for i0, i1 in zip(idx[::2], idx[1::2]):
            if (i1 - i0) * krok >= min_delka:
                out.append(LineString(xy[i0:i1]))
    return out


def silnice_pasy(osm: OsmData, cfg: Soubeh, navic_m: float = 0.0):
    """Pásy podél silnic, ve kterých osa dostane slevu (polygony)."""
    tridy = _tridy(cfg)
    out = []
    for trida, _, ls in osm.silnice:
        if trida in tridy:
            out.append(ls.buffer(POLOVICNI_SIRKA_SILNICE.get(trida, 4.0) + cfg.silnice_vzdalenost_m + navic_m))
    return out


def faktor_rastr(grid: Grid, osm: OsmData, cfg: Soubeh, rmin: float = 0.0):
    """(faktor ceny buňky, maska buněk se sledovatelnou stávající kolejí) pro nákladovou mapu."""
    from .costsurface import _rasterize

    f = np.ones(grid.shape)
    if not cfg.povolit:
        return f, np.zeros(grid.shape, dtype=bool)
    pasy = silnice_pasy(osm, cfg)
    if pasy:
        m = _rasterize(pasy, grid).astype(bool)
        f[m] = 1 - cfg.silnice_sleva_pct / 100.0
    kol = koleje_sledovatelne(osm, rmin) if rmin > 0 else [ls for ls in osm.zeleznice if ls.length > 0]
    rail = _rasterize(kol, grid).astype(bool) if kol else np.zeros(grid.shape, dtype=bool)
    f[rail] = np.minimum(f[rail], 1 - cfg.zeleznice_sleva_pct / 100.0)
    return f, rail


def faktor_osy(xy: np.ndarray, osm: OsmData, cfg: Soubeh):
    """Faktor ceny v každém vzorku osy + masky souběhu (železnice, silnice)."""
    n = len(xy)
    f = np.ones(n)
    zel = np.zeros(n, dtype=bool)
    sil = np.zeros(n, dtype=bool)
    if not cfg.povolit or n == 0:
        return f, zel, sil
    pts = shapely.points(xy)
    idx = _soubeh_index(osm, cfg)
    zt = idx["zel_tree"]
    if zt is not None and cfg.zeleznice_tolerance_m >= 0:
        hit = zt.query(pts, predicate="dwithin", distance=float(cfg.zeleznice_tolerance_m))
        if hit.shape[1] > 0:
            zel[hit[0]] = True
    st = idx["sil_tree"]
    if st is not None:
        hit = st.query(pts, predicate="intersects")
        if hit.shape[1] > 0:
            sil[hit[0]] = True
            sil &= ~zel
    f[sil] = 1 - cfg.silnice_sleva_pct / 100.0
    f[zel] = 1 - cfg.zeleznice_sleva_pct / 100.0
    return f, zel, sil


def prichytit_ke_koleji(xy: np.ndarray, osm: OsmData, max_vzdalenost: float) -> np.ndarray:
    """Posune vnitřní vrcholy lomené čáry ležící blízko koleje přesně na kolej."""
    k = koleje(osm)
    if k is None or len(xy) < 3:
        return xy
    out = xy.copy()
    d = shapely.distance(shapely.points(xy[1:-1]), k)
    for i in np.flatnonzero(d <= max_vzdalenost) + 1:
        p = nearest_points(k, Point(xy[i]))[0]
        out[i] = (p.x, p.y)
    return out


def useky(s: np.ndarray, zel: np.ndarray, sil: np.ndarray, min_delka: float = 50.0) -> list[UsekSoubehu]:
    out = []
    for druh, mask in ((ZELEZNICE, zel), (SILNICE, sil)):
        if not mask.any():
            continue
        idx = np.flatnonzero(np.diff(np.concatenate([[0], mask.astype(int), [0]])))
        for a, b in zip(idx[::2], idx[1::2]):
            s0, s1 = float(s[a]), float(s[b - 1])
            if s1 - s0 >= min_delka:
                out.append(UsekSoubehu(druh, s0, s1))
    return sorted(out, key=lambda u: u.s0)


class PrichytitKolej:
    """Picklovatelný objekt: přichytí vrcholy lomené čáry ke koleji (pro výpočet v jiných procesech)."""

    def __init__(self, koleje_linie: list, max_vzdalenost: float):
        self.osm = OsmData(zeleznice=list(koleje_linie))
        self.max_vzdalenost = max_vzdalenost

    def __call__(self, xy: np.ndarray) -> np.ndarray:
        if not self.osm.zeleznice:
            return xy
        return prichytit_ke_koleji(xy, self.osm, self.max_vzdalenost)
