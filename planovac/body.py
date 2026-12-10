"""Úpravy seznamu bodů trasy (stanice a průjezdní body) – používá GUI při klikání do mapy."""
from __future__ import annotations

from dataclasses import replace
import xml.etree.ElementTree as ET

import numpy as np

from .config import TYP_PRUJEZD, TYP_STANICE, TYP_ZASTAVKA, UMISTENI_AUTO, Bod
from .geo import CRS_METRIC, crs_pro_body, to_xy


def _xy(b: Bod, crs: str = CRS_METRIC) -> np.ndarray:
    x, y = to_xy(b.lon, b.lat, crs=crs)
    return np.array([x, y])


def nejlepsi_pozice(body: list[Bod], lat: float, lon: float, konce_faktor: float = 1.5) -> int:
    """Index, na který vložit nový bod, aby co nejméně prodloužil trasu.

    Vnitřní pozice (mezi dvěma body) mají přednost; před první / za poslední bod se vloží jen tehdy,
    když je to ``konce_faktor``× výhodnější (konce trasy se tak omylem nemění).
    """
    n = len(body)
    if n == 0:
        return 0
    if n == 1:
        return 1
    crs = crs_pro_body([b.lon for b in body] + [lon], [b.lat for b in body] + [lat])
    p = np.array(to_xy(lon, lat, crs=crs))
    pts = [_xy(b, crs) for b in body]
    nejlepsi_i, nejlepsi_c = 1, np.inf
    for i in range(1, n):
        a, b = pts[i - 1], pts[i]
        c = np.hypot(*(p - a)) + np.hypot(*(b - p)) - np.hypot(*(b - a))
        if c < nejlepsi_c:
            nejlepsi_i, nejlepsi_c = i, c
    pred = np.hypot(*(p - pts[0]))          # přírůstek délky při vložení před začátek
    za = np.hypot(*(p - pts[-1]))           # … za konec
    if pred * konce_faktor < nejlepsi_c and pred <= za:
        return 0
    if za * konce_faktor < nejlepsi_c:
        return n
    return nejlepsi_i


def vychozi_nazev(body: list[Bod], typ: str, obec: str = "") -> str:
    if typ == TYP_STANICE:
        return obec or f"Stanice {sum(b.typ == TYP_STANICE for b in body) + 1}"
    if typ == TYP_ZASTAVKA:
        return f"Zastávka {obec}" if obec else f"Zastávka {sum(b.je_zastavka for b in body) + 1}"
    n = sum(b.typ == TYP_PRUJEZD for b in body) + 1
    return f"Průjezdní bod {n}" + (f" (u {obec})" if obec else "")


def pridej(body: list[Bod], lat: float, lon: float, typ: str, nazev: str | None = None,
           obec: str = "") -> tuple[list[Bod], int]:
    """Vrátí nový seznam s přidaným bodem a jeho index."""
    i = nejlepsi_pozice(body, lat, lon)
    novy = Bod(nazev or vychozi_nazev(body, typ, obec), round(lat, 5), round(lon, 5), typ)
    out = list(body)
    out.insert(i, novy)
    return out, i


def posun(body: list[Bod], i: int, smer: int) -> tuple[list[Bod], int]:
    j = i + smer
    if not (0 <= i < len(body) and 0 <= j < len(body)):
        return list(body), i
    out = list(body)
    out[i], out[j] = out[j], out[i]
    return out, j


def smaz(body: list[Bod], i: int) -> list[Bod]:
    return [b for k, b in enumerate(body) if k != i]


def prepni_typ(body: list[Bod], i: int, novy: str | None = None) -> list[Bod]:
    """Přepne typ bodu (stanice → zastávka → průjezdní bod → stanice), nebo nastaví ``novy``."""
    poradi = [TYP_STANICE, TYP_ZASTAVKA, TYP_PRUJEZD]
    out = list(body)
    b = out[i]
    typ = novy or poradi[(poradi.index(b.typ) + 1) % len(poradi)]
    if typ == TYP_PRUJEZD:
        out[i] = replace(b, typ=typ, umisteni=UMISTENI_AUTO, hloubka_m=None)
    else:
        out[i] = replace(b, typ=typ)
    return out


def obrat_smer(body: list[Bod]) -> list[Bod]:
    """Obrátí pořadí bodů a zachová limity rychlosti na správných geografických úsecích."""
    if len(body) < 2:
        return list(body)
    limity = [b.max_rychlost_kmh for b in body[:-1]]
    rev = list(reversed(body))
    rev_lim = list(reversed(limity)) + [None]
    return [replace(b, max_rychlost_kmh=lim) for b, lim in zip(rev, rev_lim)]


def nejblizsi_bod(body: list[Bod], lat: float, lon: float, max_m: float = 3000.0) -> int | None:
    """Index bodu nejblíž kliknutí (pro výběr klikem na značku), nebo None."""
    if not body:
        return None
    crs = crs_pro_body([b.lon for b in body] + [lon], [b.lat for b in body] + [lat])
    p = np.array(to_xy(lon, lat, crs=crs))
    d = [np.hypot(*(p - _xy(b, crs))) for b in body]
    i = int(np.argmin(d))
    return i if d[i] <= max_m else None


def _tag_local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def import_gpx_kml(data: bytes, nazev_souboru: str = "") -> list[Bod]:
    """Načte body trasy ze souboru GPX nebo KML (např. export z Mapy.cz či Google Earth).

    První a poslední bod se nastaví jako stanice; mezilehlé pojmenované body ze značek jako stanice,
    body ze samotné linie/stopy jako průjezdní body (zjednodušeno na max. 25 bodů).
    """
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise ValueError(f"Neplatný XML/GPX/KML soubor: {e}") from e

    ext = nazev_souboru.lower().rsplit(".", 1)[-1] if "." in nazev_souboru else ""
    root_name = _tag_local(root.tag)
    body: list[Bod] = []

    if root_name == "gpx" or ext == "gpx":
        wpts, rtepts, trkpts = [], [], []
        for el in root.iter():
            t = _tag_local(el.tag)
            if t not in ("wpt", "rtept", "trkpt"):
                continue
            lat, lon = el.attrib.get("lat"), el.attrib.get("lon")
            if lat is None or lon is None:
                continue
            name = ""
            for ch in el:
                if _tag_local(ch.tag) == "name" and ch.text:
                    name = ch.text.strip()
                    break
            item = (float(lat), float(lon), name)
            if t == "wpt":
                wpts.append(item)
            elif t == "rtept":
                rtepts.append(item)
            else:
                trkpts.append(item)
        pts = wpts if len(wpts) >= 2 else (rtepts if len(rtepts) >= 2 else trkpts)
        je_stopa = pts is trkpts and len(pts) > 15
        if je_stopa and len(pts) > 25:
            step = max(1, (len(pts) - 1) // 24)
            pts = pts[::step] + ([pts[-1]] if (len(pts) - 1) % step else [])
        for k, (la, lo, nm) in enumerate(pts):
            kraj = k in (0, len(pts) - 1)
            typ = TYP_STANICE if (kraj or (not je_stopa and bool(nm))) else TYP_PRUJEZD
            body.append(Bod(nm or (f"Stanice {k + 1}" if typ == TYP_STANICE else f"Bod {k + 1}"),
                            round(la, 5), round(lo, 5), typ))
    elif root_name == "kml" or ext == "kml":
        pts_pm, line_pts = [], []
        for el in root.iter():
            if _tag_local(el.tag) != "placemark":
                continue
            name = ""
            for ch in el:
                if _tag_local(ch.tag) == "name" and ch.text:
                    name = ch.text.strip()
                    break
            for sub in el.iter():
                st = _tag_local(sub.tag)
                if st == "point":
                    for c in sub.iter():
                        if _tag_local(c.tag) == "coordinates" and c.text:
                            parts = c.text.strip().split(",")
                            if len(parts) >= 2:
                                pts_pm.append((float(parts[1]), float(parts[0]), name))
                elif st == "linestring" and not line_pts:
                    for c in sub.iter():
                        if _tag_local(c.tag) == "coordinates" and c.text:
                            for tok in c.text.strip().split():
                                parts = tok.split(",")
                                if len(parts) >= 2:
                                    line_pts.append((float(parts[1]), float(parts[0]), ""))
        if len(pts_pm) >= 2:
            for k, (la, lo, nm) in enumerate(pts_pm):
                body.append(Bod(nm or f"Stanice {k + 1}", round(la, 5), round(lo, 5), TYP_STANICE))
        elif len(line_pts) >= 2:
            if len(line_pts) > 25:
                step = max(1, (len(line_pts) - 1) // 24)
                line_pts = line_pts[::step] + ([line_pts[-1]] if (len(line_pts) - 1) % step else [])
            for k, (la, lo, _) in enumerate(line_pts):
                typ = TYP_STANICE if k in (0, len(line_pts) - 1) else TYP_PRUJEZD
                body.append(Bod(f"Stanice {k + 1}" if typ == TYP_STANICE else f"Bod {k + 1}",
                                round(la, 5), round(lo, 5), typ))
    else:
        raise ValueError("Nepodporovaný formát (očekáván soubor .gpx nebo .kml).")

    if len(body) < 2:
        raise ValueError("Soubor neobsahuje alespoň 2 body trasy.")
    return body

