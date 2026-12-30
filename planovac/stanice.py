"""Geometrie stanic a zastávek podle železničních předpisů (ČSN 73 4959, ČSN 73 6360, TSI INF).

Stanice ani zastávka ve skutečnosti není jen bod, ale přímý či mírně zakřivený úsek koleje
o reálné délce (nástupiště + případná zhlaví), orientovaný v určitém směru (azimutu) a případně
vedený v oblouku o poloměru odvozeném z průjezdné rychlosti.
"""
from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

from .config import Bod, NavrhoveParametry, TYP_STANICE, TYP_ZASTAVKA
from .geo import CRS_METRIC, crs_pro_body, to_xy

# Absolutní nejmenší poloměr oblouku u hrany nástupiště dle ČSN 73 4959 [m]
MIN_POLOMER_NASTUPISTE_M = 300.0
DOPORUCENY_MIN_POLOMER_NASTUPISTE_M = 500.0
# Maximální převýšení koleje u nástupiště dle ČSN 73 4959 [mm]
MAX_PREVYSENI_NASTUPISTE_MM = 110.0

# Předpisové předvolby délek: (klíč, popisek pro GUI, délka [m], norma / zdůvodnění)
PREDPIS_DELKY_STANICE: tuple[tuple[str, str, float, str], ...] = (
    ("nastupiste_400", "Nástupiště dálkové / VRT (400 m)", 400.0, "TSI INF P1/P2, dohoda AGC – jen nástupiště"),
    ("regionalni_600", "Regionální stanice vč. zhlaví (600 m)", 600.0, "ČSN 73 4959 – nástupiště 200–250 m + zhlaví"),
    ("vrt_osobni_800", "Osobní / VRT stanice vč. zhlaví (800 m)", 800.0, "TSI INF P1/P2 – nástupiště 400 m + zhlaví"),
    ("smisena_1100", "Smíšená stanice (1 100 m)", 1100.0, "TSI INF F1 – užitečná délka kolejí 740 m + zhlaví"),
)

PREDPIS_DELKY_ZASTAVKA: tuple[tuple[str, str, float, str], ...] = (
    ("regionalni_140", "Regionální zastávka (140 m)", 140.0, "ČSN 73 4959 – kratší regionální soupravy"),
    ("standard_200", "Standardní zastávka SŽ (200 m)", 200.0, "ČSN 73 4959 / TSI INF P5 – standardní nová zastávka"),
    ("primestska_250", "Příměstská / větší zastávka (250 m)", 250.0, "ČSN 73 4959 – zdvojené příměstské jednotky"),
    ("dalkova_300", "Dálková zastávka (300 m)", 300.0, "ČSN 73 4959 – rychlíkové soupravy"),
)


def predpisova_delka_m(typ: str, navrh: NavrhoveParametry | None = None) -> float:
    """Doporučená celková délka stanice či zastávky [m] podle českých a evropských předpisů.

    * Zastávka nemá zhlaví: délka = délka nástupiště (výchozí 200 m dle ČSN 73 4959 / TSI P5).
    * Stanice zahrnuje nástupiště + obě zhlaví:
      - smíšená trať (sklon ≤ 15 ‰, nákladní vlaky 740 m dle TSI F1): 1 100 m,
      - osobní / VRT trať (rychlost ≥ 200 km/h, nástupiště 400 m dle AGC/TSI P1/P2 + zhlaví): 800 m,
      - regionální / konvenční osobní trať (< 200 km/h): 600 m.
    """
    nav = navrh or NavrhoveParametry()
    if typ == TYP_ZASTAVKA:
        return float(max(80.0, nav.delka_nastupiste_zastavky_m))
    if typ == TYP_STANICE:
        if nav.max_sklon_promile <= 15.0:
            return 1100.0
        if nav.rychlost_kmh >= 200.0:
            return 800.0
        return 600.0
    return 0.0


def popis_predpisove_delky(typ: str, navrh: NavrhoveParametry | None = None) -> str:
    """Krátké zdůvodnění automatické délky podle předpisů."""
    nav = navrh or NavrhoveParametry()
    if typ == TYP_ZASTAVKA:
        return f"ČSN 73 4959 / TSI P5 ({predpisova_delka_m(typ, nav):.0f} m, bez zhlaví)"
    if typ == TYP_STANICE:
        if nav.max_sklon_promile <= 15.0:
            return "TSI F1 smíšená trať (užit. délka 740 m + zhlaví = 1 100 m)"
        if nav.rychlost_kmh >= 200.0:
            return "TSI P1/P2 + AGC osobní/VRT (nástupiště 400 m + zhlaví = 800 m)"
        return "ČSN 73 4959 regionální stanice (nástupiště + zhlaví = 600 m)"
    return ""


def delka_nastupiste_bodu(bod: Bod, navrh: NavrhoveParametry) -> float:
    """Efektivní délka stanice / zastávky [m] pro geometrii a výškový profil.

    Pokud uživatel zadal vlastní délku ``bod.delka_m``, použije se ta; jinak u stanice/zastávky
    s pevnou geometrií předpisová délka ``predpisova_delka_m`` a u klasického bodu globální
    délka nástupiště z ``navrh`` (zpětná kompatibilita starších projektů).
    """
    if not bod.je_stanice:
        return 0.0
    if bod.delka_m is not None and bod.delka_m > 0:
        return float(bod.delka_m)
    if bod.ma_pevnou_geometrii:
        return predpisova_delka_m(bod.typ, navrh)
    return float(navrh.delka_nastupiste_zastavky_m if bod.je_zastavka else navrh.delka_nastupiste_m)


def vizualni_delka_bodu(bod: Bod, navrh: NavrhoveParametry) -> float:
    """Délka čáry stanice/zastávky [m] pro vykreslení v mapě (vždy reálná předpisová délka)."""
    if not bod.je_stanice:
        return 0.0
    if bod.delka_m is not None and bod.delka_m > 0:
        return float(bod.delka_m)
    return predpisova_delka_m(bod.typ, navrh)


def min_polomer_stanice(rychlost_kmh: float, navrh: NavrhoveParametry | None = None) -> float:
    """Nejmenší povolený poloměr oblouku stanice/zastávky [m] pro průjezdnou rychlost ``rychlost_kmh``.

    Podle ČSN 73 4959 platí u hrany nástupiště absolutní minimum R ≥ 300 m a omezení převýšení
    D ≤ 110 mm (pro rychlosti do 200 km/h; nad 200 km/h vedou hlavní průjezdné koleje mimo hrany
    nástupišť s plným traťovým převýšením D).
    """
    nav = navrh or NavrhoveParametry()
    v = max(float(rychlost_kmh), 30.0)
    d_eff = min(nav.prevyseni_mm, MAX_PREVYSENI_NASTUPISTE_MM) if v <= 200.0 else nav.prevyseni_mm
    di = max(d_eff + nav.nedostatek_prevyseni_mm, 60.0)
    r = 11.8 * v * v / di
    return max(MIN_POLOMER_NASTUPISTE_M, math.ceil(r / 50.0) * 50.0)


def doporuceny_polomer_stanice(rychlost_kmh: float, navrh: NavrhoveParametry | None = None) -> float:
    """Doporučený (komfortní) poloměr oblouku stanice/zastávky [m] (D = 60–100 mm, I = 60 mm, min. 500 m)."""
    nav = navrh or NavrhoveParametry()
    v = max(float(rychlost_kmh), 30.0)
    di = 140.0 if v <= 200.0 else 160.0
    r = 11.8 * v * v / di
    return max(DOPORUCENY_MIN_POLOMER_NASTUPISTE_M, min_polomer_stanice(v, nav), math.ceil(r / 100.0) * 100.0)


def max_rychlost_v_oblouku_stanice(polomer_m: float, navrh: NavrhoveParametry | None = None) -> float:
    """Maximální průjezdná rychlost [km/h] obloukem stanice/zastávky o poloměru ``polomer_m``."""
    nav = navrh or NavrhoveParametry()
    R = float(polomer_m)
    if R <= 0 or not math.isfinite(R):
        return float(nav.rychlost_kmh)
    # nejprve zkusit limit pro nástupiště (D ≤ 110 mm); pokud vyjde > 200 km/h, platí plné traťové D
    d_nast = min(nav.prevyseni_mm, MAX_PREVYSENI_NASTUPISTE_MM)
    v_nast = math.sqrt(R * max(d_nast + nav.nedostatek_prevyseni_mm, 60.0) / 11.8)
    if v_nast <= 200.0:
        v = v_nast
    else:
        v = math.sqrt(R * max(nav.prevyseni_mm + nav.nedostatek_prevyseni_mm, 60.0) / 11.8)
    return min(float(nav.rychlost_kmh), math.floor(v / 5.0) * 5.0)


def azimut_z_vektoru(dx: float, dy: float) -> float:
    """Geografický azimut [0..360°) ze složek vektoru (dx = východ, dy = sever)."""
    if math.hypot(dx, dy) < 1e-9:
        return 90.0
    return float(math.degrees(math.atan2(dx, dy)) % 360.0)


def azimut_z_bodu(lat1: float, lon1: float, lat2: float, lon2: float, crs: str | None = None) -> float:
    """Geografický azimut [0..360°) z bodu 1 směrem k bodu 2 (v metrickém CRS)."""
    c = crs or crs_pro_body([lon1, lon2], [lat1, lat2])
    x1, y1 = to_xy(lon1, lat1, crs=c)
    x2, y2 = to_xy(lon2, lat2, crs=c)
    return azimut_z_vektoru(float(x2 - x1), float(y2 - y1))


def automaticky_azimut(body: list[Bod], idx: int, crs: str | None = None) -> float:
    """Orientační azimut stanice/zastávky [°] podle spojnice sousedních bodů trasy."""
    if not body or not (0 <= idx < len(body)):
        return 90.0
    n = len(body)
    if n == 1:
        return 90.0
    if idx == 0:
        a, b = body[0], body[1]
    elif idx == n - 1:
        a, b = body[-2], body[-1]
    else:
        a, b = body[idx - 1], body[idx + 1]
    return azimut_z_bodu(a.lat, a.lon, b.lat, b.lon, crs=crs)


@dataclass
class StaniceGeometrie:
    """Půdorysná geometrie stanice nebo zastávky v metrických souřadnicích."""

    p_in: np.ndarray        # začátek stanice (vjezd), tvar (2,)
    t_in: np.ndarray        # jednotková tečna na vjezdu (ve směru jízdy)
    p_mid: np.ndarray       # střed stanice (= poloha bodu)
    t_mid: np.ndarray       # jednotková tečna uprostřed
    p_out: np.ndarray       # konec stanice (odjezd), tvar (2,)
    t_out: np.ndarray       # jednotková tečna na odjezdu (ve směru jízdy)
    xy: np.ndarray          # navzorkovaná osa stanice (M×2) od p_in po p_out
    krivost: np.ndarray     # křivost 1/R se znaménkem (+ vlevo, − vpravo), tvar (M,)
    delka_m: float
    azimut_deg: float
    polomer_m: float | None = None
    oblouk_smer: str = ""   # "" | "L" | "P"
    pevna: bool = False     # True = uživatel zadal orientaci nebo oblouk (trasa ji musí přesně dodržet)


def geometrie_stanice_xy(
    p_mid: tuple[float, float] | np.ndarray,
    delka_m: float,
    azimut_deg: float,
    polomer_m: float | None = None,
    oblouk_smer: str = "",
    pevna: bool = True,
    ds: float = 10.0,
) -> StaniceGeometrie:
    """Sestaví přímou nebo obloukovou osu stanice/zastávky se středem v ``p_mid``.

    ``azimut_deg`` je směr tečny ve středu stanice (0° = sever, 90° = východ, 180° = jih, 270° = západ).
    ``oblouk_smer``: ``"L"`` (zatáčí vlevo ve směru jízdy, křivost +1/R) nebo ``"P"`` (vpravo, −1/R).
    """
    pm = np.asarray(p_mid, dtype=float)
    L = float(max(delka_m, 10.0))
    az = float(azimut_deg) % 360.0
    th = math.radians(az)
    t_mid = np.array([math.sin(th), math.cos(th)], dtype=float)
    n_left = np.array([-t_mid[1], t_mid[0]], dtype=float)

    m = max(2, int(math.ceil(L / max(ds, 1.0))))
    u = np.linspace(-0.5 * L, 0.5 * L, m + 1)

    je_oblouk = polomer_m is not None and polomer_m > 0 and oblouk_smer in ("L", "P")
    if not je_oblouk:
        xy = pm[None, :] + np.outer(u, t_mid)
        k_arr = np.zeros(len(u), dtype=float)
        return StaniceGeometrie(
            p_in=xy[0].copy(),
            t_in=t_mid.copy(),
            p_mid=pm.copy(),
            t_mid=t_mid.copy(),
            p_out=xy[-1].copy(),
            t_out=t_mid.copy(),
            xy=xy,
            krivost=k_arr,
            delka_m=L,
            azimut_deg=az,
            polomer_m=None,
            oblouk_smer="",
            pevna=pevna,
        )

    R = float(polomer_m)
    sgn = 1.0 if oblouk_smer == "L" else -1.0
    center = pm + sgn * R * n_left
    v0 = pm - center
    a_mid = math.atan2(v0[1], v0[0])
    ang = a_mid + sgn * (u / R)
    xy = np.column_stack([center[0] + R * np.cos(ang), center[1] + R * np.sin(ang)])
    t_in = np.array([-sgn * math.sin(ang[0]), sgn * math.cos(ang[0])], dtype=float)
    t_out = np.array([-sgn * math.sin(ang[-1]), sgn * math.cos(ang[-1])], dtype=float)
    k_arr = np.full(len(u), sgn / R, dtype=float)
    return StaniceGeometrie(
        p_in=xy[0].copy(),
        t_in=t_in,
        p_mid=pm.copy(),
        t_mid=t_mid.copy(),
        p_out=xy[-1].copy(),
        t_out=t_out,
        xy=xy,
        krivost=k_arr,
        delka_m=L,
        azimut_deg=az,
        polomer_m=R,
        oblouk_smer=oblouk_smer,
        pevna=pevna,
    )


def geometrie_stanice(
    bod: Bod,
    body: list[Bod],
    idx: int,
    navrh: NavrhoveParametry,
    *,
    pro_vizualizaci: bool = False,
    ds: float = 10.0,
    crs: str = CRS_METRIC,
) -> StaniceGeometrie | None:
    """Půdorysná geometrie pro ``bod`` (None pro průjezdní bod).

    Pokud ``pro_vizualizaci=True``, vždy použije reálnou předpisovou délku (aby se i dosud
    nenatočená stanice v mapě vykreslila jako čára své skutečné délky); pro výpočet osy
    se ``pevna=True`` nastaví jen tehdy, když uživatel zadal směr (azimut) nebo oblouk.
    """
    if not bod.je_stanice:
        return None
    x, y = to_xy(bod.lon, bod.lat, crs=crs)
    az = float(bod.azimut_deg) if bod.azimut_deg is not None else automaticky_azimut(body, idx, crs=crs)
    L = vizualni_delka_bodu(bod, navrh) if pro_vizualizaci else delka_nastupiste_bodu(bod, navrh)
    R = bod.polomer_m if (bod.polomer_m and bod.oblouk_smer in ("L", "P")) else None
    smer = bod.oblouk_smer if R is not None else ""
    return geometrie_stanice_xy((float(x), float(y)), L, az, R, smer, pevna=bod.ma_pevnou_geometrii, ds=ds)
