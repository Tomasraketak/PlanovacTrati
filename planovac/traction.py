"""Trakční simulace jízdy vlaku a výpočet jízdních dob.

Model: hmotný bod. Tažná síla F(v) = min(F_max, P / v), jízdní odpor podle
Davisovy rovnice R(v) = A + B·v + C·v² (v v km/h), odpor ze sklonu m·g·i.
Rychlost je omezena návrhovou rychlostí, rychlostí v oblouku
v = √(R·(D + I) / 11,8) a zastavením ve stanicích. Dopředný průchod počítá
rozjezd, zpětný průchod brzdění s konstantním zpomalením.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .config import VLAKY, Linka, NavrhoveParametry, Vlak

G = 9.81
ROT = 1.06  # přirážka na rotující hmoty


@dataclass
class RadekJR:
    z: str
    do: str
    delka_km: float
    jizdni_doba_s: float
    prumerna_kmh: float


@dataclass
class JizdniDoby:
    s: np.ndarray
    v_kmh: np.ndarray           # rychlost – zastavuje ve všech stanicích
    v_express_kmh: np.ndarray   # rychlost – bez mezilehlých zastavení
    vlim_kmh: np.ndarray        # rychlostní profil trati
    radky: list[RadekJR]        # úseky mezi stanicemi (vč. rezervy)
    celkem_s: float             # celková doba vč. pobytů ve stanicích
    express_s: float            # celková doba bez mezilehlých zastavení
    jizdni_rad: list[tuple[str, float, float, bool]]  # (stanice, příjezd s, odjezd s, zastavuje)
    vlak: str = ""
    linka: str = ""


def limity_useku(body, body_s) -> list[tuple[float, float, float]]:
    """Ručně zadané limity rychlosti po úsecích: [(s0, s1, v_kmh)] – limit bodu k platí do bodu k+1."""
    out = []
    for k, b in enumerate(body[:-1]):
        v = getattr(b, "max_rychlost_kmh", None)
        if v:
            out.append((float(body_s[k]), float(body_s[k + 1]), float(v)))
    return out


def speed_limit(krivost: np.ndarray, navrh: NavrhoveParametry, vlak: Vlak, ds: float = 10.0,
                delka_vlaku_m: float = 200.0, limity=None, s: np.ndarray | None = None) -> np.ndarray:
    """Nejvyšší dovolená rychlost [km/h] v každém bodě osy (``limity`` = ručně zadané úseky [(s0, s1, v)])."""
    from scipy.ndimage import minimum_filter1d

    v = np.full(len(krivost), min(navrh.rychlost_kmh, vlak.max_rychlost_kmh), dtype=float)
    if limity and s is not None:
        for s0, s1, vl in limity:
            v[(s >= s0) & (s <= s1)] = np.minimum(v[(s >= s0) & (s <= s1)], vl)
    k = np.abs(krivost)
    with np.errstate(divide="ignore"):
        R = np.where(k > 1e-9, 1.0 / k, np.inf)
    # naklápěcí vlaky smí mít větší nedostatek převýšení -> projedou oblouk rychleji
    I = vlak.nedostatek_prevyseni_mm or navrh.nedostatek_prevyseni_mm
    vc = np.sqrt(R * (navrh.prevyseni_mm + I) / 11.8)
    v = np.minimum(v, vc)
    # omezení musí platit po celé délce vlaku -> rozšíření minim o délku vlaku
    size = max(1, int(round(delka_vlaku_m / ds))) | 1
    return minimum_filter1d(v, size=size, mode="nearest")


def simulate(s: np.ndarray, z: np.ndarray, vlim_kmh: np.ndarray, stops: list[float], vlak: Vlak) -> tuple[np.ndarray, np.ndarray]:
    """Vrací (rychlost m/s, čas v každém bodě s)."""
    import math

    n = len(s)
    vlim_arr = vlim_kmh / 3.6
    vlim = vlim_arr.tolist()
    for st in stops:
        vlim[int(np.argmin(np.abs(s - st)))] = 0.0
    ds_arr = np.diff(s)
    ds = ds_arr.tolist()
    grade = (np.diff(z) / np.maximum(ds_arr, 1e-6)).tolist()
    m = float(vlak.hmotnost_t)
    P = float(vlak.vykon_kw)
    F0 = float(vlak.max_tazna_sila_kn)
    oa, ob, oc = float(vlak.odpor_a_kn), float(vlak.odpor_b_kn), float(vlak.odpor_c_kn)
    amax = float(vlak.max_zrychleni_ms2)
    inv_mrot = 1.0 / (m * ROT)
    mg = m * G
    sqrt = math.sqrt

    # dopředný průchod (rozjezd)
    vf = [0.0] * n
    vv = 0.0
    for i in range(n - 1):
        vk = vv * 3.6
        if vv < 0.5:
            F = F0
        else:
            fp = P / vv
            F = fp if fp < F0 else F0
        R = oa + ob * vk + oc * vk * vk
        a = (F - R - mg * grade[i]) * inv_mrot
        if a > amax:
            a = amax
        v2 = vv * vv + 2.0 * a * ds[i]
        vn = sqrt(v2) if v2 > 0.25 else 0.5
        vl = vlim[i + 1]
        vv = vn if vn < vl else vl
        vf[i + 1] = vv
    # zpětný průchod (brzdění)
    vb = [0.0] * n
    b2 = 2.0 * float(vlak.brzdne_zpomaleni_ms2)
    vv = 0.0
    for i in range(n - 2, -1, -1):
        vn = sqrt(vv * vv + b2 * ds[i])
        vl = vlim[i]
        vv = vn if vn < vl else vl
        vb[i] = vv
    v = np.minimum(np.asarray(vf, dtype=np.float64), np.asarray(vb, dtype=np.float64))
    vmid = (v[:-1] + v[1:]) * 0.5
    dt = ds_arr / np.maximum(vmid, 0.3)
    t = np.empty(n, dtype=np.float64)
    t[0] = 0.0
    np.cumsum(dt, out=t[1:])
    return v, t


def compute(s, z, krivost, body_s, body_nazvy, je_stanice, navrh: NavrhoveParametry, vlak: Vlak,
            linka: Linka | None = None, limity=None, *, _vlim: np.ndarray | None = None,
            compute_express: bool = True) -> JizdniDoby:
    """Jízdní doby; ``linka`` určuje, ve kterých stanicích vlak zastavuje (None = ve všech)."""
    ds = float(np.median(np.diff(s))) if len(s) > 1 else 10.0
    vlim = _vlim if _vlim is not None else speed_limit(krivost, navrh, vlak, ds, limity=limity, s=s)
    st_s = [bs for bs, js in zip(body_s, je_stanice) if js]
    st_n = [nm for nm, js in zip(body_nazvy, je_stanice) if js]
    zastavuje = [k in (0, len(st_s) - 1) or linka is None or linka.zastavuje(st_n[k]) for k in range(len(st_s))]
    stops = [x for x, zs in zip(st_s, zastavuje) if zs]
    v, t = simulate(s, z, vlim, stops, vlak)
    if not compute_express or len(stops) <= 2:
        ve, te = v, t
    else:
        ve, te = simulate(s, z, vlim, [st_s[0], st_s[-1]], vlak)
    rez = 1 + vlak.rezerva_pct / 100.0
    pobyt = vlak.pobyt_stanice_s
    idx = [int(np.argmin(np.abs(s - x))) for x in st_s]
    t0_base = float(t[idx[0]]) if idx else 0.0
    te0_base = float(te[idx[0]]) if idx else 0.0
    jr = []
    cas_st = []
    pocet_pobytu = 0
    for k in range(len(st_s)):
        base = (t[idx[k]] - t0_base) * rez + pobyt * pocet_pobytu
        cas_st.append(base)
        if k == 0:
            jr.append((st_n[k], np.nan, 0.0, True))
        elif k == len(st_s) - 1:
            jr.append((st_n[k], base, np.nan, True))
        elif zastavuje[k]:
            jr.append((st_n[k], base, base + pobyt, True))
            pocet_pobytu += 1
        else:
            jr.append((st_n[k], base, base, False))      # projíždí
    radky = []
    zast_idx = [k for k in range(len(st_s)) if zastavuje[k]]
    for a, b in zip(zast_idx[:-1], zast_idx[1:]):
        odjezd = jr[a][2]
        jd = jr[b][1] - odjezd
        L = (s[idx[b]] - s[idx[a]]) / 1000.0
        radky.append(RadekJR(st_n[a], st_n[b], L, jd, L / max(jd / 3600, 1e-9)))
    celkem = jr[-1][1]
    express = float((te[idx[-1]] - te0_base) * rez) if idx else float(te[-1] * rez)
    return JizdniDoby(s=s, v_kmh=v * 3.6, v_express_kmh=ve * 3.6, vlim_kmh=vlim, radky=radky, celkem_s=celkem,
                      express_s=express, jizdni_rad=jr, vlak=vlak.nazev, linka=linka.nazev if linka else "")


@dataclass
class BunkaMatice:
    vlak: str
    linka: str
    celkem_s: float
    prumerna_kmh: float
    pocet_zastaveni: int


def matice_jizdnich_dob(s, z, krivost, body_s, body_nazvy, je_stanice, navrh: NavrhoveParametry, zaklad: Vlak,
                        linky: list[Linka], limity=None) -> list[BunkaMatice]:
    """Jízdní doby pro každý vlak (předvolby) × každou linku."""
    out = []
    L = (s[-1] - s[0]) / 1000.0
    ds = float(np.median(np.diff(s))) if len(s) > 1 else 10.0
    for nazev in VLAKY:
        v = Vlak.z_predvolby(nazev, pobyt_stanice_s=zaklad.pobyt_stanice_s, rezerva_pct=zaklad.rezerva_pct)
        vlim = speed_limit(krivost, navrh, v, ds, limity=limity, s=s)
        for li in linky:
            j = compute(s, z, krivost, body_s, body_nazvy, je_stanice, navrh, v, li, limity,
                        _vlim=vlim, compute_express=False)
            nz = sum(1 for x in j.jizdni_rad[1:-1] if x[3])
            out.append(BunkaMatice(nazev, li.nazev, j.celkem_s, L / max(j.celkem_s / 3600, 1e-9), nz))
    return out


@dataclass
class PorovnaniVlaku:
    vlak: str
    max_rychlost_kmh: float
    celkem_s: float          # se všemi zastávkami (vč. pobytů a rezervy)
    express_s: float         # bez mezilehlých zastavení
    prumerna_kmh: float
    jizda: JizdniDoby


def porovnani_vlaku(s, z, krivost, body_s, body_nazvy, je_stanice, navrh: NavrhoveParametry,
                    zaklad: Vlak, limity=None) -> list[PorovnaniVlaku]:
    """Jízdní doby pro všechny předvolby vlaků (pobyt a rezerva z ``zaklad``)."""
    out = []
    for nazev in VLAKY:
        v = Vlak.z_predvolby(nazev, pobyt_stanice_s=zaklad.pobyt_stanice_s, rezerva_pct=zaklad.rezerva_pct)
        j = compute(s, z, krivost, body_s, body_nazvy, je_stanice, navrh, v, None, limity)
        L = (s[-1] - s[0]) / 1000.0
        out.append(PorovnaniVlaku(nazev, v.max_rychlost_kmh, j.celkem_s, j.express_s,
                                  L / max(j.celkem_s / 3600, 1e-9), j))
    return out


def fmt_cas(sec: float) -> str:
    if sec is None or not np.isfinite(sec):
        return "–"
    sec = int(round(sec))
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
