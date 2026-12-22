"""Stahování a zpracování dat OpenStreetMap přes Overpass API.

Vrstvy:
* zástavba (landuse residential/industrial/commercial/retail),
* obce (place=city/town/village/hamlet),
* vodní plochy a řeky,
* silnice I./II. třídy, dálnice a železnice (křížení),
* chráněná území,
* budovy (středy, pro počty demolic).

Plošné vrstvy se stahují po pevných dlaždicích 0,5° × 0,5° a každá odpověď se ukládá do
``data/cache/osm`` (klíč = hash dotazu). Jednou stažené území tak využije každý další výpočet
i jiný projekt, který do něj zasahuje – i po aktualizaci programu; opakovaný výpočet nepotřebuje internet. Overpass bývá přetížený, proto se
zkouší několik serverů s opakováním a při selhání se vrstva vynechá s varováním.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Callable

import re

import numpy as np
import requests
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import linemerge, polygonize, unary_union

from .dem import USER_AGENT
from .geo import CRS_METRIC, STATY_KODY, to_lonlat, to_xy
from . import zdroje
from .paths import cache_dir

log = logging.getLogger(__name__)

OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]

Progress = Callable[[str], None]

# Zdroj dat: "auto" = Overpass a při selhání Overture Maps, "overpass" = jen Overpass, "overture" = jen Overture.
ZDROJE_REZIM = "auto"


def nastav_zdroj(rezim: str) -> None:
    global ZDROJE_REZIM
    ZDROJE_REZIM = rezim if rezim in ("auto", "overpass", "overture") else "auto"


class OverpassError(RuntimeError):
    pass


@dataclass
class OsmData:
    """Vektorová data v metrických souřadnicích (zvolená UTM zóna)."""

    zastavba: list[Polygon] = field(default_factory=list)
    obce: list[tuple[str, str, Point]] = field(default_factory=list)   # (název, typ, bod)
    voda_plochy: list[Polygon] = field(default_factory=list)
    reky: list[tuple[str, LineString]] = field(default_factory=list)
    silnice: list[tuple[str, str, LineString]] = field(default_factory=list)  # (třída, název, linie)
    zeleznice: list[LineString] = field(default_factory=list)
    chranena: list[tuple[str, int, Polygon]] = field(default_factory=list)   # (název, stupeň 1–3, polygon)
    budovy: np.ndarray = field(default_factory=lambda: np.zeros((0, 2)))
    budovy_kompletni: bool = False          # True = budovy staženy pro celou oblast
    zdroje: dict[str, str] = field(default_factory=dict)   # vrstva → odkud data pocházejí
    varovani: list[str] = field(default_factory=list)
    crs: str = CRS_METRIC


# --------------------------------------------------------------------------- HTTP

from concurrent.futures import ThreadPoolExecutor
import os
import threading

_NEDOSTUPNY_DO = 0.0          # po úplném selhání všech serverů se Overpass na chvíli přeskakuje (jistič)
JISTIC_S = 600.0
_EP_COOLDOWN_S = 90.0         # selhavší zrcadlo se na chvíli přesune na konec pořadí
_EP_LOCK = threading.Lock()
_EP_COOLDOWN: dict[str, float] = {}
_EP_POSLEDNI_OK: str | None = None
_TLS = threading.local()


def _http_session() -> requests.Session:
    s = getattr(_TLS, "session", None)
    if s is None:
        s = requests.Session()
        s.headers["User-Agent"] = USER_AGENT
        _TLS.session = s
    return s


def _zapis_atomicky(cfile, txt: str) -> None:
    tmp = cfile.with_name(f"{cfile.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(txt, encoding="utf-8")
        os.replace(tmp, cfile)
    except OSError:
        tmp.unlink(missing_ok=True)


def _serad_endpointy() -> list[str]:
    """Zdravé servery první (poslední úspěšný úplně vpředu), servery v cooldownu na konec."""
    now = time.time()
    with _EP_LOCK:
        zdrave, chladici = [], []
        for ep in OVERPASS_ENDPOINTS:
            if _EP_COOLDOWN.get(ep, 0.0) > now:
                chladici.append(ep)
            else:
                zdrave.append(ep)
        if _EP_POSLEDNI_OK in zdrave:
            zdrave.remove(_EP_POSLEDNI_OK)
            zdrave.insert(0, _EP_POSLEDNI_OK)
        return zdrave + chladici


def _soubor_cache(query: str, fmt: str = "json"):
    return cache_dir("osm") / f"{hashlib.sha1(query.encode('utf-8')).hexdigest()[:20]}.{fmt}"


def overpass(query: str, fmt: str = "json", progress: Progress | None = None, label: str = "",
             jen_cache: bool = False):
    """Provede dotaz (s cache). ``fmt`` = 'json' nebo 'csv'. ``jen_cache`` = bez sítě (chybí-li, OverpassError)."""
    global _NEDOSTUPNY_DO, _EP_POSLEDNI_OK
    cfile = _soubor_cache(query, fmt)
    if cfile.exists():
        try:
            txt = cfile.read_text(encoding="utf-8")
            return json.loads(txt) if fmt == "json" else txt
        except Exception:
            # poškozený soubor cache (např. přerušený zápis) → odstranit a stáhnout znovu
            try:
                cfile.unlink(missing_ok=True)
            except OSError:
                pass
    if jen_cache:
        raise OverpassError("není v cache")

    if ZDROJE_REZIM == "auto" and time.time() < _NEDOSTUPNY_DO:
        raise OverpassError(f"Overpass API nedostupné ({label}): přeskočeno po předchozím selhání")
    last_err = ""
    sess = _http_session()
    for rnd in range(2):
        for ep in _serad_endpointy():
            if progress:
                host = ep.split("/")[2]
                progress(f"OSM: stahuji {label} ({host}{', pokus ' + str(rnd + 1) if rnd else ''}) …")
            try:
                r = sess.post(ep, data={"data": query}, timeout=(12, 120))
            except requests.RequestException as e:
                last_err = str(e)
                with _EP_LOCK:
                    _EP_COOLDOWN[ep] = time.time() + _EP_COOLDOWN_S
                continue
            if r.status_code != 200:
                last_err = f"HTTP {r.status_code}"
                with _EP_LOCK:
                    _EP_COOLDOWN[ep] = time.time() + (_EP_COOLDOWN_S if r.status_code in (429, 502, 503, 504) else 30.0)
                continue
            txt = r.text
            if fmt == "json":
                try:
                    data = json.loads(txt)
                except json.JSONDecodeError:
                    last_err = "neplatná odpověď"
                    continue
                remark = str(data.get("remark", ""))
                if "error" in remark.lower() or "timed out" in remark.lower():
                    last_err = remark[:200]
                    with _EP_LOCK:
                        _EP_COOLDOWN[ep] = time.time() + 45.0
                    continue
                with _EP_LOCK:
                    _EP_POSLEDNI_OK = ep
                    _EP_COOLDOWN.pop(ep, None)
                _zapis_atomicky(cfile, txt)
                return data
            if txt.lstrip().startswith("<"):
                last_err = "chybová odpověď serveru"
                continue
            with _EP_LOCK:
                _EP_POSLEDNI_OK = ep
                _EP_COOLDOWN.pop(ep, None)
            _zapis_atomicky(cfile, txt)
            return txt
        time.sleep(3 + 6 * rnd)
    if ZDROJE_REZIM == "auto":
        _NEDOSTUPNY_DO = time.time() + JISTIC_S
    raise OverpassError(f"Overpass API nedostupné ({label}): {last_err}")


DLAZDICE_DEG = 0.5      # pevná mřížka dlaždic plošných vrstev (stejné dlaždice = stejné dotazy = cache)


def dlazdice(bbox, deg: float = DLAZDICE_DEG) -> list[tuple[float, float, float, float]]:
    """Dlaždice pevné mřížky ``deg`` stupňů, které pokrývají ``bbox`` = (W, S, E, N)."""
    import math

    w, s, e, n = bbox
    i0, i1 = math.floor(w / deg + 1e-9), math.ceil(e / deg - 1e-9)
    j0, j1 = math.floor(s / deg + 1e-9), math.ceil(n / deg - 1e-9)
    return [(round(i * deg, 4), round(j * deg, 4), round((i + 1) * deg, 4), round((j + 1) * deg, 4))
            for j in range(j0, max(j1, j0 + 1)) for i in range(i0, max(i1, i0 + 1))]


def dlazdice_oblasti(bbox, oblast=None, deg: float = DLAZDICE_DEG) -> list[tuple[float, float, float, float]]:
    """Jako ``dlazdice``, ale jen ty, které zasahují do ``oblast`` (polygon v lon/lat; None = celý obdélník)."""
    tiles = dlazdice(bbox, deg)
    if oblast is None:
        return tiles
    from shapely.geometry import box

    return [tb for tb in tiles if box(*tb).intersects(oblast)]


def _v_obdelniku(el: dict, bbox) -> bool:
    w, s, e, n = bbox
    b = el.get("bounds")
    if b:
        return b["minlon"] <= e and b["maxlon"] >= w and b["minlat"] <= n and b["maxlat"] >= s
    if "lat" in el:
        return w <= el["lon"] <= e and s <= el["lat"] <= n
    return True


def overpass_dlazdice(dotaz: Callable[[str], str], bbox, progress: Progress | None = None, label: str = "") -> dict:
    """Spustí ``dotaz(bbox_str)`` pro každou dlaždici (s cache) a spojí prvky bez duplicit (podle typu a id)."""
    tiles = dlazdice(bbox)
    videno: set = set()
    prvky = []
    for i, tb in enumerate(tiles):
        data = overpass(dotaz(_bbox_str(tb)), progress=progress,
                        label=f"{label} {i + 1}/{len(tiles)}" if len(tiles) > 1 else label)
        for el in data.get("elements", []):
            k = (el.get("type"), el.get("id"))
            if k in videno or not _v_obdelniku(el, bbox):
                continue
            videno.add(k)
            prvky.append(el)
    return {"elements": prvky}


def _bbox_str(bbox) -> str:
    west, south, east, north = bbox
    return f"({south:.5f},{west:.5f},{north:.5f},{east:.5f})"


# ---------------------------------------------------------------- geometrie

def _line_xy(geom: list[dict], crs: str = CRS_METRIC) -> np.ndarray:
    lon = np.array([g["lon"] for g in geom])
    lat = np.array([g["lat"] for g in geom])
    x, y = to_xy(lon, lat, crs=crs)
    return np.column_stack([x, y])


def _way_polygon(el, crs: str = CRS_METRIC) -> Polygon | None:
    g = el.get("geometry")
    if not g or len(g) < 4:
        return None
    xy = _line_xy(g, crs)
    try:
        p = Polygon(xy)
        if not p.is_valid:
            p = p.buffer(0)
        return p if not p.is_empty else None
    except Exception:
        return None


def _relation_polygons(el, crs: str = CRS_METRIC) -> list[Polygon]:
    outer, inner = [], []
    for m in el.get("members", []):
        if m.get("type") != "way" or not m.get("geometry"):
            continue
        g = [p for p in m["geometry"] if p]
        if len(g) < 2:
            continue
        ls = LineString(_line_xy(g, crs))
        (inner if m.get("role") == "inner" else outer).append(ls)
    if not outer:
        return []
    polys = list(polygonize(linemerge(outer)))
    if not polys:
        return []
    shape = unary_union(polys)
    if inner:
        holes = list(polygonize(linemerge(inner)))
        if holes:
            shape = shape.difference(unary_union(holes))
    if shape.is_empty:
        return []
    return list(getattr(shape, "geoms", [shape]))


def _polygons(data, crs: str = CRS_METRIC) -> list[tuple[dict, Polygon]]:
    out = []
    for el in data.get("elements", []):
        if el["type"] == "way":
            p = _way_polygon(el, crs)
            if p is not None:
                out.append((el.get("tags", {}), p))
        elif el["type"] == "relation":
            for p in _relation_polygons(el, crs):
                out.append((el.get("tags", {}), p))
    return out


def _lines(data, crs: str = CRS_METRIC) -> list[tuple[dict, LineString]]:
    out = []
    for el in data.get("elements", []):
        if el["type"] == "way" and el.get("geometry") and len(el["geometry"]) >= 2:
            out.append((el.get("tags", {}), LineString(_line_xy(el["geometry"], crs))))
    return out


_RE_PRISNA_OCHRANA = re.compile(
    r"(nationalpark|park narodowy|národný park|národní park|národní přírodní rezervace|národná prírodná rezervácia)"
)
_RE_REZERVACE = re.compile(
    r"(natura\s*2000|naturschutzgebiet|rezerwat|vogelschutz|europaschutz|special protection|"
    r"special area of conservation|\b(?:ffh|chvú|úev|nsg)\b)"
)


def _protect_level(tags: dict) -> int:
    """1 = nejpřísnější (NP, NPR), 2 = rezervace / přírodní památka / Natura 2000, 3 = CHKO / přírodní park / ostatní.

    Respektuje značení OSM v ČR i sousedních zemích (DE: Nationalpark / NSG / FFH / LSG / Naturpark,
    AT: Nationalpark / NSG / Europaschutzgebiet / LSG, PL: Park Narodowy / Rezerwat / Natura 2000 / Park Krajobrazowy,
    SK: Národný park / NPR / PR / CHVÚ / ÚEV / CHKO).
    """
    pc = str(tags.get("protect_class", "")).strip().lower()
    btype = str(tags.get("boundary", "")).strip().lower()
    popis = " ".join(
        str(tags.get(k, "") or "") for k in ("protection_title", "designation", "name", "official_name")
    ).lower()
    if btype == "national_park" or pc in ("1", "1a", "1b", "2") or _RE_PRISNA_OCHRANA.search(popis):
        return 1
    if tags.get("leisure") == "nature_reserve" or pc in ("3", "4", "97", "98") or _RE_REZERVACE.search(popis):
        return 2
    return 3


def _csv_points_lonlat(txt: str) -> np.ndarray:
    """Overpass CSV (``lat\\tlon``) -> pole Nx2 ``(lon, lat)`` ve WGS84."""
    try:
        arr = np.loadtxt(io.StringIO(txt), delimiter="\t", ndmin=2)
    except ValueError:
        rows = []
        for line in txt.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and parts[0] and parts[1]:
                try:
                    rows.append((float(parts[0]), float(parts[1])))
                except ValueError:
                    pass
        arr = np.array(rows).reshape(-1, 2)
    if arr.size == 0:
        return np.zeros((0, 2))
    return np.column_stack([arr[:, 1], arr[:, 0]])


def _csv_points(txt: str, crs: str = CRS_METRIC) -> np.ndarray:
    ll = _csv_points_lonlat(txt)
    if len(ll) == 0:
        return np.zeros((0, 2))
    x, y = to_xy(ll[:, 0], ll[:, 1], crs=crs)
    return np.column_stack([x, y])


# ------------------------------------------------------------- záložní zdroj (Overture Maps)

def _xy_geom(g, crs: str = CRS_METRIC):
    import shapely
    return shapely.transform(g, lambda c: np.column_stack(to_xy(c[:, 0], c[:, 1], crs=crs)))


def _nazev(r: dict) -> str:
    n = r.get("names") or {}
    return (n.get("primary") if isinstance(n, dict) else "") or ""


def _polys(g):
    return [p for p in getattr(g, "geoms", [g]) if p.geom_type == "Polygon" and not p.is_empty]


def _ov_geometrie(theme: str, typ: str, bbox, sloupce: list[str], progress):
    """``zdroje.geometrie`` po pevných dlaždicích (cache se sdílí mezi oblastmi), bez duplicit podle id."""
    w, s, e, n = bbox
    videno: set = set()
    out = []
    for tb in dlazdice(bbox):
        for r, g in zdroje.geometrie(theme, typ, tb, sloupce + ["id"], progress):
            k = r.get("id") or (typ, g.wkb)
            if k in videno:
                continue
            gw, gs, ge, gn = g.bounds
            if gw > e or ge < w or gs > n or gn < s:
                continue
            videno.add(k)
            out.append((r, g))
    return out


def _ov_zastavba(osm: OsmData, bbox, progress, crs: str = CRS_METRIC):
    cil = {"residential", "industrial", "commercial", "retail", "garages", "farmyard", "developed"}
    for r, g in _ov_geometrie("base", "land_use", bbox, ["class", "subtype"], progress):
        if (r.get("class") in cil) or (r.get("subtype") == "developed" and r.get("class") in (None, "")):
            osm.zastavba += [_xy_geom(p, crs) for p in _polys(g)]


def _ov_obce(osm: OsmData, bbox, progress, crs: str = CRS_METRIC):
    for r, g in _ov_geometrie("divisions", "division", bbox, ["class", "subtype", "names"], progress):
        if g.geom_type == "Point" and r.get("class") in ("city", "town", "village", "hamlet"):
            x, y = to_xy(g.x, g.y, crs=crs)
            osm.obce.append((_nazev(r), r["class"], Point(x, y)))


def _ov_voda(osm: OsmData, bbox, progress, crs: str = CRS_METRIC):
    for r, g in _ov_geometrie("base", "water", bbox, ["class", "subtype", "names"], progress):
        if g.geom_type in ("LineString", "MultiLineString"):
            if r.get("class") not in ("river", "canal", None):      # potoky a příkopy ne – stejně jako u dat z Overpassu
                continue
            for ls in getattr(g, "geoms", [g]):
                osm.reky.append((_nazev(r), _xy_geom(ls, crs)))
        else:
            osm.voda_plochy += [p for p in (_xy_geom(q, crs) for q in _polys(g)) if p.area > 2000]


def _ov_doprava(osm: OsmData, bbox, progress, crs: str = CRS_METRIC):
    for r, g in _ov_geometrie("transportation", "segment", bbox, ["class", "subtype", "names"], progress):
        for ls in getattr(g, "geoms", [g]):
            if ls.geom_type != "LineString":
                continue
            if r.get("subtype") == "rail":
                if r.get("class") in ("standard_gauge", "broad_gauge", "rail", None, ""):
                    osm.zeleznice.append(_xy_geom(ls, crs))
            elif r.get("subtype") == "road" and r.get("class") in ("motorway", "trunk", "primary", "secondary"):
                osm.silnice.append((r["class"], _nazev(r), _xy_geom(ls, crs)))


def _ov_budovy(bbox, progress, crs: str = CRS_METRIC) -> np.ndarray:
    ll = zdroje.budovy_stredy(bbox, progress)
    if len(ll) == 0:
        return np.zeros((0, 2))
    x, y = to_xy(ll[:, 0], ll[:, 1], crs=crs)
    return np.column_stack([x, y])


def zalozni_povolen() -> bool:
    return ZDROJE_REZIM in ("auto", "overture")


def overpass_povolen() -> bool:
    return ZDROJE_REZIM in ("auto", "overpass")


# -------------------------------------------------------------------- dotazy

def _q(body: str, timeout: int = 180) -> str:
    return f"[out:json][timeout:{timeout}];\n({body});\nout geom qt;"


def _vrstvy_prvku(el: dict) -> set[str]:
    """Do kterých vrstev patří prvek společného dotazu (odpovídá filtrům jednotlivých dotazů ve ``fetch_area``)."""
    tg, typ = el.get("tags", {}), el.get("type")
    out = set()
    if typ == "node":
        return {"obce"} if tg.get("place") in ("city", "town", "village", "hamlet") else out
    lu = tg.get("landuse")
    if lu in ("residential", "industrial", "commercial", "retail") or (typ == "way" and lu in ("garages", "farmyard")):
        out.add("zástavba")
    if tg.get("natural") == "water" or (typ == "way" and (lu == "reservoir"
                                                         or tg.get("waterway") in ("river", "canal"))) \
            or tg.get("waterway") == "riverbank":
        out.add("vodstvo")
    if typ == "way" and (tg.get("highway") in ("motorway", "trunk", "primary", "secondary")
                         or (tg.get("railway") == "rail" and "service" not in tg)):
        out.add("doprava")
    if tg.get("boundary") in ("protected_area", "national_park") or tg.get("leisure") == "nature_reserve":
        out.add("chráněná území")
    return out


def _stahni_spolecne(tb, vrstvy: list[tuple[str, str, str]], progress, label: str) -> None:
    """Jeden dotaz na všechny chybějící vrstvy dlaždice; odpověď se rozdělí do cache jednotlivých vrstev.

    ``vrstvy`` = [(název vrstvy, tělo dotazu, úplný dotaz vrstvy)]. Servery Overpass omezují hlavně počet dotazů,
    takže jeden větší je výrazně rychlejší než pět malých.
    """
    data = overpass(_q("".join(telo for _, telo, _ in vrstvy)), progress=progress, label=label)
    casti: dict[str, list] = {nazev: [] for nazev, _, _ in vrstvy}
    for el in data.get("elements", []):
        for v in _vrstvy_prvku(el):
            if v in casti:
                casti[v].append(el)
    for nazev, _, dotaz in vrstvy:
        _zapis_atomicky(_soubor_cache(dotaz), json.dumps({"elements": casti[nazev]}, ensure_ascii=False))


def fetch_area(bbox, budovy: bool = True, chranena: bool = True, progress: Progress | None = None,
               oblast=None, crs: str = CRS_METRIC) -> OsmData:
    """Stáhne všechny vrstvy pro obdélník ``bbox`` = (west, south, east, north) a převede do ``crs``.

    ``oblast`` (polygon v lon/lat) – stahují se jen dlaždice, do kterých zasahuje (kam trasa vůbec smí vést).

    Vrstvy se stahují po pevných dlaždicích (``DLAZDICE_DEG``) ve WGS84, takže jakákoli oblast, která už byla
    stažena (i v jiném projektu, jiném CRS nebo před aktualizací), se bere z cache na disku.
    """
    import math

    bbox = (math.floor(bbox[0] * 10) / 10, math.floor(bbox[1] * 10) / 10,
            math.ceil(bbox[2] * 10) / 10, math.ceil(bbox[3] * 10) / 10)
    osm = OsmData(crs=crs)

    tiles = dlazdice_oblasti(bbox, oblast)

    def overpass_zije() -> bool:
        return overpass_povolen() and not (zalozni_povolen() and time.time() < _NEDOSTUPNY_DO)

    class Vrstva:
        """Vrstva po dlaždicích. Pro každou dlaždici: cache Overpassu → cache Overture → Overpass → Overture.

        Co už jednou bylo staženo (z kteréhokoli zdroje), se nikdy nestahuje znovu.
        """

        def __init__(self, label, telo, zpracuj, zalozni=None, ov=None, dotaz=None):
            self.label, self.telo, self.zpracuj, self.zalozni, self.ov = label, telo, zpracuj, zalozni, ov
            self.dotaz = dotaz or (lambda b: _q(telo(b)))
            self.videno: set = set()
            self.ov_videno: set = set()
            self.prvky: list = []
            self.pouzito: set[str] = set()
            self.chyby: list[str] = []
            self.chybi = 0
            self.lze_ov = zalozni is not None and zalozni_povolen()
            self.ke_stazeni: list = []

        def pripoj_ov(self, tmp: OsmData):
            self.pouzito.add("Overture Maps")
            for atr in ("zastavba", "obce", "voda_plochy", "reky", "silnice", "zeleznice"):
                for it in getattr(tmp, atr):
                    g = it[-1] if isinstance(it, tuple) else it
                    k = (atr, g.wkb)
                    if k not in self.ov_videno:
                        self.ov_videno.add(k)
                        getattr(osm, atr).append(it)

        def pripoj_osm(self, data: dict):
            self.pouzito.add("OSM (Overpass)")
            for el in data.get("elements", []):
                k = (el.get("type"), el.get("id"))
                if k in self.videno or not _v_obdelniku(el, bbox):
                    continue
                self.videno.add(k)
                self.prvky.append(el)

        def z_cache(self, seznam):
            """Načte, co je na disku (bez sítě); zbytek si zapamatuje v ``ke_stazeni``."""
            self.ke_stazeni = []
            for i, tb in seznam:
                if overpass_povolen():
                    try:
                        self.pripoj_osm(overpass(self.dotaz(_bbox_str(tb)), jen_cache=True))
                        continue
                    except OverpassError:
                        pass
                if self.lze_ov:
                    try:
                        tmp = OsmData(crs=crs)
                        with zdroje.jen_z_cache():
                            self.zalozni(tmp, tb, progress, crs)
                        self.pripoj_ov(tmp)
                        continue
                    except Exception:              # noqa: BLE001 – není v cache
                        pass
                self.ke_stazeni.append((i, tb))

        def ze_site(self):
            """Stáhne chybějící dlaždice: Overpass (až 3 souběžně), co nejde, najednou z Overture."""
            zbyva = self.ke_stazeni

            def z_overpassu(it):
                i, tb = it
                lab = f"{self.label} {i + 1}/{len(tiles)}" if len(tiles) > 1 else self.label
                try:
                    return overpass(self.dotaz(_bbox_str(tb)), progress=progress, label=lab)
                except OverpassError as e:
                    self.chyby.append(str(e))
                    return None

            if zbyva and overpass_povolen():
                with ThreadPoolExecutor(max_workers=3) as ex:
                    vysl = list(ex.map(z_overpassu, zbyva))
                for data in vysl:
                    if data is not None:
                        self.pripoj_osm(data)
                zbyva = [it for it, data in zip(zbyva, vysl) if data is None]
            if zbyva and self.lze_ov:
                try:
                    if self.ov:
                        zdroje.predstahni(self.ov[0], self.ov[1], [tb for _, tb in zbyva],
                                          self.ov[2] + ["id", "geometry"], progress)
                except Exception as e:             # noqa: BLE001 – zkusí se ještě po dlaždicích
                    log.warning("Overture %s: %s", self.label, e)
                selhalo = []
                for it in zbyva:
                    try:
                        tmp = OsmData(crs=crs)
                        self.zalozni(tmp, it[1], progress, crs)
                        self.pripoj_ov(tmp)
                    except Exception as e:         # noqa: BLE001 – chybu zdroje vždy převést na varování
                        self.chyby.append(str(e))
                        log.warning("Overture %s: %s", self.label, e)
                        selhalo.append(it)
                zbyva = selhalo
            self.chybi = len(zbyva)

        def dokonci(self):
            self.zpracuj({"elements": self.prvky})
            osm.zdroje[self.label] = " + ".join(sorted(self.pouzito)) or "nedostupné"
            if self.chybi:
                osm.varovani.append(
                    f"{self.chyby[0] if self.chyby else 'Zdroj dat nedostupný'}. Vrstva '{self.label}': {self.chybi} z "
                    f"{len(tiles)} částí území se nepodařilo stáhnout – zkuste výpočet později zopakovat "
                    "(stažené části zůstávají v cache).")
                log.warning("vrstva %s: %d dlaždic chybí", self.label, self.chybi)
            elif self.chyby and "Overture Maps" in self.pouzito:
                osm.varovani.append(f"Vrstva '{self.label}': Overpass nedostupný, část dat ze záložního zdroje "
                                    "Overture Maps.")

    def zastavba(data):
        osm.zastavba += [p for _, p in _polygons(data, crs)]

    def obce(data):
        els = data.get("elements", [])
        if not els:
            return
        lons = np.array([el["lon"] for el in els], dtype=float)
        lats = np.array([el["lat"] for el in els], dtype=float)
        xs, ys = to_xy(lons, lats, crs=crs)
        for el, x, y in zip(els, xs, ys):
            tags = el.get("tags", {})
            nazev = tags.get("name") or tags.get("name:cs") or ""
            osm.obce.append((nazev, tags.get("place", ""), Point(float(x), float(y))))

    def voda(data):
        for el in data.get("elements", []):
            tags = el.get("tags", {})
            ww = tags.get("waterway", "")
            if el["type"] == "way" and ww in ("river", "canal"):
                if el.get("geometry") and len(el["geometry"]) >= 2:
                    osm.reky.append((tags.get("name", ""), LineString(_line_xy(el["geometry"], crs))))
            elif el["type"] == "way":
                p = _way_polygon(el, crs)
                if p is not None and p.area > 2000:
                    osm.voda_plochy.append(p)
            else:
                osm.voda_plochy += [p for p in _relation_polygons(el, crs) if p.area > 2000]

    def doprava(data):
        for tags, ls in _lines(data, crs):
            if tags.get("railway") == "rail":
                osm.zeleznice.append(ls)
            else:
                osm.silnice.append((tags.get("highway", ""), tags.get("ref") or tags.get("name") or "", ls))

    def chranena_uzemi(data):
        for tags, p in _polygons(data, crs):
            nazev = tags.get("name:cs") or tags.get("name") or tags.get("official_name") or "chráněné území"
            osm.chranena.append((nazev, _protect_level(tags), p))

    vrstvy = [
        Vrstva("zástavba", lambda b: (
            f'way["landuse"~"^(residential|industrial|commercial|retail|garages|farmyard)$"]{b};'
            f'relation["landuse"~"^(residential|industrial|commercial|retail)$"]{b};'), zastavba, _ov_zastavba,
            ("base", "land_use", ["class", "subtype"])),
        Vrstva("obce", lambda b: f'node["place"~"^(city|town|village|hamlet)$"]{b};', obce, _ov_obce,
               ("divisions", "division", ["class", "subtype", "names"]),
               dotaz=lambda b: f'[out:json][timeout:120];node["place"~"^(city|town|village|hamlet)$"]{b};out qt;'),
        Vrstva("vodstvo", lambda b: (
            f'way["natural"="water"]{b};relation["natural"="water"]{b};'
            f'way["landuse"="reservoir"]{b};way["waterway"="riverbank"]{b};relation["waterway"="riverbank"]{b};'
            f'way["waterway"~"^(river|canal)$"]{b};'), voda, _ov_voda,
            ("base", "water", ["class", "subtype", "names"])),
        Vrstva("doprava", lambda b: (
            f'way["highway"~"^(motorway|trunk|primary|secondary)$"]{b};way["railway"="rail"]["service"!~"."]{b};'),
            doprava, _ov_doprava, ("transportation", "segment", ["class", "subtype", "names"])),
    ]
    if chranena:
        vrstvy.append(Vrstva("chráněná území", lambda b: (
            f'relation["boundary"~"^(protected_area|national_park)$"]{b};'
            f'way["boundary"~"^(protected_area|national_park)$"]{b};'
            f'relation["leisure"="nature_reserve"]{b};way["leisure"="nature_reserve"]{b};'), chranena_uzemi))

    # 1) vše, co už je na disku
    for v in vrstvy:
        v.z_cache(list(enumerate(tiles)))
    # 2) chybí-li dlaždici víc vrstev, stáhnout je jedním dotazem; selže-li, zkusí se dál vrstvy jednotlivě
    spolecne = [(i, tb, [v for v in vrstvy if (i, tb) in v.ke_stazeni]) for i, tb in enumerate(tiles)]
    spolecne = [x for x in spolecne if len(x[2]) > 1]
    if spolecne and overpass_zije():
        def jedna(x):
            i, tb, vs = x
            b = _bbox_str(tb)
            try:
                _stahni_spolecne(tb, [(v.label, v.telo(b), v.dotaz(b)) for v in vs], progress,
                                 f"mapová data {i + 1}/{len(tiles)}")
            except OverpassError as e:
                log.warning("společný dotaz: %s", e)

        with ThreadPoolExecutor(max_workers=min(3, len(spolecne))) as ex:
            list(ex.map(jedna, spolecne))
        for v in vrstvy:
            v.z_cache(v.ke_stazeni)
    # 3) zbytek po vrstvách; je-li Overpass mimo provoz, čtou se vrstvy z Overture souběžně
    with ThreadPoolExecutor(max_workers=1 if overpass_zije() else len(vrstvy)) as ex:
        list(ex.map(lambda v: v.ze_site(), vrstvy))
    for v in vrstvy:
        v.dokonci()
    if budovy:
        try:
            osm.budovy = fetch_buildings_bbox(bbox, progress, crs=crs)
            osm.budovy_kompletni = True
        except OverpassError as e:
            osm.varovani.append(f"{e}. Budovy v oblasti nebyly staženy (použije se jen zástavba).")
    return osm


def _budovy_dlazdice_lonlat(q: str, tb, progress, label: str) -> np.ndarray:
    """Středy budov v dlaždici jako WGS84 ``(lon, lat)``: cache Overpassu → cache Overture → Overpass → Overture."""
    if overpass_povolen():
        try:
            return _csv_points_lonlat(overpass(q, fmt="csv", jen_cache=True))
        except OverpassError:
            pass
    if zalozni_povolen():
        try:
            with zdroje.jen_z_cache():
                return zdroje.budovy_stredy(tb, progress)
        except Exception:                  # noqa: BLE001 – není v cache
            pass
    chyba = None
    if overpass_povolen():
        try:
            return _csv_points_lonlat(overpass(q, fmt="csv", progress=progress, label=label))
        except OverpassError as e:
            chyba = e
    if zalozni_povolen():
        try:
            return zdroje.budovy_stredy(tb, progress)
        except Exception as e2:            # noqa: BLE001
            chyba = chyba or e2
    raise OverpassError(str(chyba))


def _budovy_dlazdice(q: str, tb, progress, label: str, crs: str = CRS_METRIC) -> np.ndarray:
    """Středy budov v dlaždici v metrickém CRS: cache Overpassu → cache Overture → Overpass → Overture."""
    ll = _budovy_dlazdice_lonlat(q, tb, progress, label)
    if len(ll) == 0:
        return np.zeros((0, 2))
    x, y = to_xy(ll[:, 0], ll[:, 1], crs=crs)
    return np.column_stack([x, y])


_VYCHOZI_BUDOVY_DLAZDICE = _budovy_dlazdice


def fetch_buildings_bbox(bbox, progress: Progress | None = None, tile_deg: float = 0.3,
                         crs: str = CRS_METRIC) -> np.ndarray:
    """Středy budov v obdélníku, stahováno po dlaždicích (souběžně až 3 vlákna)."""
    west, south, east, north = bbox
    lons = np.arange(np.floor(west / tile_deg) * tile_deg, east, tile_deg)
    lats = np.arange(np.floor(south / tile_deg) * tile_deg, north, tile_deg)
    ukoly = []
    n = len(lons) * len(lats)
    i = 0
    for la in lats:
        for lo in lons:
            i += 1
            tb = (round(lo, 4), round(la, 4), round(lo + tile_deg, 4), round(la + tile_deg, 4))
            q = f'[out:csv(::lat,::lon;false)][timeout:180];way["building"]{_bbox_str(tb)};out center qt;'
            ukoly.append((q, tb, f"budovy {i}/{n}"))

    def _stahni(it):
        q, tb, lab = it
        if _budovy_dlazdice is _VYCHOZI_BUDOVY_DLAZDICE:
            return _budovy_dlazdice(q, tb, progress, lab, crs=crs)
        return _budovy_dlazdice(q, tb, progress, lab)

    if len(ukoly) > 1:
        with ThreadPoolExecutor(max_workers=min(3, len(ukoly))) as ex:
            parts = list(ex.map(_stahni, ukoly))
    else:
        parts = [_stahni(it) for it in ukoly]
    pts = np.vstack(parts) if parts else np.zeros((0, 2))
    return pts


BUDOVY_DEG = 0.05        # dlaždice budov v koridoru (~3,6 × 5,5 km) – pevná mřížka, aby se daly znovu použít


def _bud_dotaz(tb) -> str:
    return f'[out:csv(::lat,::lon;false)][timeout:180];way["building"]{_bbox_str(tb)};out center qt;'


def fetch_buildings_corridor(poly_lonlat: list[tuple[float, float]], progress: Progress | None = None,
                             crs: str = CRS_METRIC) -> np.ndarray:
    """Středy budov uvnitř polygonu koridoru (lon, lat), vrácené v metrickém ``crs``.

    Budovy se stahují po pevných dlaždicích ``BUDOVY_DEG`` (souběžně po dávkách); stažené dlaždice a budovy
    se atomicky ukládají ve WGS84 (``lonlat``) do ``data/cache/osm/budovy_store.npz``, takže jedna cache
    funguje pro všechny UTM zóny a země. Starší soubory s klíčem ``body`` (UTM 33N) se při načtení převedou.
    """
    import shapely
    from shapely.geometry import Polygon, box

    lon = np.array([p[0] for p in poly_lonlat])
    lat = np.array([p[1] for p in poly_lonlat])
    x, y = to_xy(lon, lat, crs=crs)
    poly = Polygon(np.column_stack([x, y])).buffer(0)
    poly_ll = Polygon(np.column_stack([lon, lat])).buffer(0)
    store = cache_dir("osm") / "budovy_store.npz"
    lonlat = np.zeros((0, 2))
    hotove: set[str] = set()
    pokryto = None                      # starší formát úložiště: pokryté území (polygon v UTM 33N)
    if store.exists():
        try:
            with np.load(store, allow_pickle=False) as d:
                if "lonlat" in d:
                    lonlat = np.array(d["lonlat"], dtype=np.float64).reshape(-1, 2)
                elif "body" in d:       # přechod ze starého formátu (UTM 33N -> WGS84)
                    stare = np.array(d["body"], dtype=np.float64).reshape(-1, 2)
                    if len(stare):
                        slo, sla = to_lonlat(stare[:, 0], stare[:, 1], crs=CRS_METRIC)
                        lonlat = np.column_stack([slo, sla])
                if "dlazdice" in d:
                    hotove = set(str(k) for k in d["dlazdice"])
                if "pokryto" in d:
                    pokryto = shapely.from_wkb(bytes(d["pokryto"]))
        except Exception:
            lonlat, hotove, pokryto = np.zeros((0, 2)), set(), None

    def klic(tb):
        return f"{tb[0]:.3f},{tb[1]:.3f}"

    tiles = [tb for tb in dlazdice(poly_ll.bounds, BUDOVY_DEG) if box(*tb).intersects(poly_ll)]
    chybi = []
    for tb in tiles:
        if klic(tb) in hotove:
            continue
        if pokryto is not None:         # dlaždice celá v dříve staženém území (UTM 33N) → hotová
            cx, cy = to_xy(np.array([tb[0], tb[2], tb[2], tb[0]]),
                           np.array([tb[1], tb[1], tb[3], tb[3]]), crs=CRS_METRIC)
            if pokryto.buffer(1).contains(Polygon(np.column_stack([cx, cy]))):
                hotove.add(klic(tb))
                continue
        chybi.append(tb)

    def uloz(ll_arr):
        # rychlý nekomprimovaný npz + atomický přesun (přerušení procesu nepoškodí cache)
        tmp = store.with_name(f"budovy_store.{os.getpid()}.{threading.get_ident()}.tmp.npz")
        try:
            np.savez(tmp, lonlat=ll_arr, dlazdice=np.array(sorted(hotove)),
                     **({"pokryto": np.frombuffer(shapely.to_wkb(pokryto), dtype=np.uint8)}
                        if pokryto is not None else {}))
            os.replace(tmp, store)
        except OSError:
            tmp.unlink(missing_ok=True)

    if chybi and not overpass_povolen():
        # Overture: bloky dat jsou větší než dlaždice → stáhnout všechny dlaždice najednou
        try:
            zdroje.predstahni("buildings", "building", chybi, [], progress)
        except Exception as e:                 # noqa: BLE001 – zkusí se po dlaždicích
            log.warning("Overture budovy: %s", e)

    selhalo: list[str] = []
    nove_casti: list[np.ndarray] = []
    n_chybi = len(chybi)

    def stahni_dlazdici(args):
        idx_i, tb = args
        lab = f"budovy v koridoru {idx_i + 1}/{n_chybi}"
        try:
            if _budovy_dlazdice is _VYCHOZI_BUDOVY_DLAZDICE:
                pts = _budovy_dlazdice_lonlat(_bud_dotaz(tb), tb, progress, lab)
            else:
                xy = _budovy_dlazdice(_bud_dotaz(tb), tb, progress, lab)
                if len(xy):
                    lo_b, la_b = to_lonlat(xy[:, 0], xy[:, 1], crs=crs)
                    pts = np.column_stack([lo_b, la_b])
                else:
                    pts = np.zeros((0, 2))
            return tb, pts, None
        except OverpassError as e:
            return tb, None, str(e)

    # stahování po dávkách 12 dlaždic (3 vlákna) s průběžným ukládáním
    davka = 12
    ov_najednou = overpass_povolen() and zalozni_povolen()
    for start in range(0, n_chybi, davka):
        if ov_najednou and time.time() < _NEDOSTUPNY_DO:     # Overpass právě selhal → zbytek najednou z Overture
            ov_najednou = False
            try:
                zdroje.predstahni("buildings", "building", chybi[start:], [], progress)
            except Exception as e:             # noqa: BLE001
                log.warning("Overture budovy: %s", e)
        cast = [(start + j, tb) for j, tb in enumerate(chybi[start:start + davka])]
        if len(cast) > 1:
            with ThreadPoolExecutor(max_workers=min(3, len(cast))) as ex:
                vysl = list(ex.map(stahni_dlazdici, cast))
        else:
            vysl = [stahni_dlazdici(cast[0])]
        pridano = False
        for tb, nove, err in vysl:
            if err is not None:
                selhalo.append(err)
                continue
            if nove is not None and len(nove):
                nove_casti.append(nove)
            hotove.add(klic(tb))
            pridano = True
        if nove_casti:
            lonlat = np.unique(np.vstack([lonlat] + nove_casti).round(6), axis=0)
            nove_casti = []
        if pridano:
            uloz(lonlat)
    if selhalo and progress:
        progress(f"Část budov se nepodařilo stáhnout ({len(selhalo)}×), výpočet pokračuje s tím, co je k dispozici.")
    if selhalo and n_chybi == len(selhalo) and len(lonlat) == 0:
        raise OverpassError(selhalo[0])
    if len(lonlat) == 0:
        return np.zeros((0, 2))
    w, s_, e, n_ = poly_ll.bounds
    v_bbox = (lonlat[:, 0] >= w) & (lonlat[:, 0] <= e) & (lonlat[:, 1] >= s_) & (lonlat[:, 1] <= n_)
    vyber = lonlat[v_bbox]
    if len(vyber) == 0:
        return np.zeros((0, 2))
    bx, by = to_xy(vyber[:, 0], vyber[:, 1], crs=crs)
    body = np.column_stack([bx, by])
    uvnitr = shapely.contains_xy(poly, body[:, 0], body[:, 1])
    return body[uvnitr]


# ------------------------------------------------------------------ Nominatim

def geocode(text: str, limit: int = 6, countrycodes: str | None = None) -> list[dict]:
    """Vyhledá místo podle názvu (Nominatim) v ČR a sousedních zemích (CZ, SK, AT, DE, PL).

    ``countrycodes``: čárkou oddělené kódy států (výchozí ``cz,sk,at,de,pl``; prázdný řetězec = bez omezení).
    Vrací ``[{'nazev', 'lat', 'lon', 'stat'}]``.
    """
    codes = ",".join(STATY_KODY) if countrycodes is None else countrycodes
    params = {
        "q": text,
        "format": "json",
        "limit": limit,
        "accept-language": "cs,sk,de,pl,en",
        "addressdetails": 1,
    }
    if codes:
        params["countrycodes"] = codes
    r = _http_session().get("https://nominatim.openstreetmap.org/search", params=params, timeout=20)
    r.raise_for_status()
    return [
        {
            "nazev": d["display_name"],
            "lat": float(d["lat"]),
            "lon": float(d["lon"]),
            "stat": str((d.get("address") or {}).get("country_code", "")).lower(),
        }
        for d in r.json()
    ]


def nejblizsi_obec(lat: float, lon: float) -> str:
    """Název nejbližší obce (Nominatim reverse, cache na disku). Při chybě vrací ""."""
    key = cache_dir("osm") / "reverse.json"
    try:
        cache = json.loads(key.read_text(encoding="utf-8")) if key.exists() else {}
    except Exception:
        cache = {}
    k = f"{lat:.3f},{lon:.3f}"
    if k in cache:
        return cache[k]
    try:
        r = _http_session().get(
            "https://nominatim.openstreetmap.org/reverse",
            params={"lat": lat, "lon": lon, "format": "json", "zoom": 12, "accept-language": "cs,sk,de,pl,en"},
            timeout=8,
        )
        r.raise_for_status()
        a = r.json().get("address", {})
        nazev = (a.get("village") or a.get("town") or a.get("city") or a.get("hamlet")
                 or a.get("municipality") or a.get("suburb") or a.get("borough")
                 or a.get("city_district") or a.get("quarter") or "")
    except Exception:
        return ""
    cache[k] = nazev
    _zapis_atomicky(key, json.dumps(cache, ensure_ascii=False))
    return nazev

