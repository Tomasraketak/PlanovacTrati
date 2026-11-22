"""Výškové řešení (niveleta) metodou dynamického programování.

Stav = (poloha podél osy, výška nivelety na diskrétní hladině). Přechod mezi
sousedními polohami smí změnit výšku maximálně o ``max_sklon · krok``. Cena
polohy je cena 1 m trati při výšce nivelety ``h`` nad (+) / pod (−) terénem:
nejlevnější z přípustných variant násyp / zářez / estakáda / tunel (/ most nad
vodou). DP najde globálně nejlevnější niveletu splňující sklon; poté se vyhladí
(zakružovací oblouky) a obousměrnou projekcí se vynutí limit sklonu i zadané
hloubky podzemních / výšky vyvýšených stanic.
"""
from __future__ import annotations

import numpy as np
from scipy import ndimage

from .config import (
    Ceny,
    NavrhoveParametry,
    UMISTENI_AUTO,
    UMISTENI_PODZEMNI,
    UMISTENI_POVRCH,
    UMISTENI_VYVYSENA,
)

VARIANTY = ("násyp/zářez", "estakáda", "tunel", "most")

# Režimy stanice pro option_costs / structures.classify
REZIM_AUTO = 0
REZIM_PODZEMNI = 1
REZIM_VYVYSENA = 2
REZIM_POVRCH = 3

_UMISTENI_DO_REZIMU = {
    UMISTENI_AUTO: REZIM_AUTO,
    UMISTENI_PODZEMNI: REZIM_PODZEMNI,
    UMISTENI_VYVYSENA: REZIM_VYVYSENA,
    UMISTENI_POVRCH: REZIM_POVRCH,
}


def rezim_stanice(umisteni: str) -> int:
    return _UMISTENI_DO_REZIMU.get(umisteni, REZIM_AUTO)


def option_costs(
    h: np.ndarray,
    navrh: NavrhoveParametry,
    ceny: Ceny,
    voda: bool | np.ndarray = False,
    budovy_na_m: float | np.ndarray = 0.0,
    demolice_mil: float | None = None,
    zast: bool | np.ndarray = False,
    st: float | np.ndarray = 0.0,
    stanice_rezim: int | np.ndarray = 0,
    st_len: float | np.ndarray = 400.0,
) -> np.ndarray:
    """Cena [Kč/m] jednotlivých variant pro výšky ``h``; tvar (4, *h.shape), nepřípustné = inf.

    ``zast`` – osa vede zástavbou (povrchové varianty mají příplatek, tunel je dovolen už od menší hloubky),
    ``st`` – 0 mimo stanici, jinak váha stanice (1 = stanice, 0,25 = zastávka): v režimu ``auto`` smí být
    stanice nejvýš ``max_hloubka_stanice_m`` pod terénem; ``stanice_rezim`` může stanici vynutit jako
    podzemní (1, bez globálního stropu 15 m), vyvýšenou (2) nebo povrchovou (3).
    """
    h = np.asarray(h, dtype=np.float64)
    voda = np.broadcast_to(np.asarray(voda, dtype=bool), h.shape)
    bud = np.broadcast_to(np.asarray(budovy_na_m, dtype=np.float64), h.shape)
    st = np.broadcast_to(np.asarray(st, dtype=np.float64), h.shape)
    rez = np.broadcast_to(np.asarray(stanice_rezim, dtype=np.int8), h.shape)
    slen = np.broadcast_to(np.maximum(np.asarray(st_len, dtype=np.float64), 50.0), h.shape)
    zast = np.broadcast_to(np.asarray(zast, dtype=bool), h.shape) & (st <= 0)
    b, n = navrh.sirka_plane_m, navrh.sklon_svahu
    ah = np.abs(h)
    area = ah * (b + n * ah)
    zem = np.where(h >= 0, area * ceny.nasyp_kc_m3, area * ceny.vykop_kc_m3)
    zem = zem + (b + 2 * n * ah + 6.0) * ceny.pozemky_kc_m2
    # cena demolice pro optimalizaci = výkup + společenská penalizace (viz Vahy.penalizace_demolice_mil)
    demol = bud * (ceny.demolice_mil_budova if demolice_mil is None else demolice_mil) * 1e6
    zem = zem + demol
    # příplatek za vedení po povrchu zástavbou (vykoupení, rozdělení území) – mimo stanice
    pripl = np.where(zast, ceny.zastavba_prirazka_mil_km * 1000.0, 0.0)
    zem = zem + pripl
    zem_ok = (h <= navrh.vyska_nasypu_max_m) & (h >= -navrh.hloubka_zarezu_max_m) & ~voda
    prirazka = 1 + ceny.estakada_prirazka_pct_m / 100.0 * np.maximum(h - ceny.estakada_vyska_zaklad_m, 0)
    vyska_ok = h <= navrh.vyska_estakady_max_m if navrh.vyska_estakady_max_m > 0 else True
    estak = ceny.estakada_mil_km * 1000.0 * prirazka
    estak = estak + 0.3 * demol + 12.0 * ceny.pozemky_kc_m2 + 0.5 * pripl
    est_ok = ((h >= navrh.vyska_estakady_min_m) | ((rez == REZIM_VYVYSENA) & (h >= 1.0))) & ~voda & vyska_ok
    tunel = np.full(h.shape, ceny.tunel_mil_km * 1000.0)
    tun_ok = (
        (h <= -navrh.hloubka_tunelu_min_m)
        | (zast & (h <= -navrh.hloubka_tunelu_pod_mestem_m))
        | ((rez == REZIM_PODZEMNI) & (h <= -1.0))
    )
    most = ceny.most_mil_km * 1000.0 * prirazka + 0.3 * demol
    most_ok = voda & (h >= 4.0) & vyska_ok
    out = np.stack([
        np.where(zem_ok, zem, np.inf),
        np.where(est_ok, estak, np.inf),
        np.where(tun_ok, tunel, np.inf),
        np.where(most_ok, most, np.inf),
    ])
    auto_limit = (st > 0) & (rez != REZIM_PODZEMNI) & (h < -navrh.max_hloubka_stanice_m - 1e-9)
    if (st > 0).any():
        hloub = np.maximum(-h, 0.0)
        extra = ceny.podzemni_stanice_mil_m * 1e6 * st * hloub / slen     # Kč za metr osy
        out = out + extra
        out = np.where(auto_limit, np.inf, out)
    # záchrana: kdyby nic nebylo přípustné (např. voda a h mezi −15 a 4 m) – velmi drahé
    none = ~np.isfinite(out).any(axis=0) & ~auto_limit
    if none.any():
        out[0] = np.where(none, 1e7 + 1e5 * ah, out[0])
    return out


def best_cost(
    h,
    navrh,
    ceny,
    voda=False,
    budovy_na_m=0.0,
    demolice_mil=None,
    zast=False,
    st=0.0,
    stanice_rezim=0,
    st_len=400.0,
) -> np.ndarray:
    return option_costs(h, navrh, ceny, voda, budovy_na_m, demolice_mil, zast, st, stanice_rezim, st_len).min(axis=0)


def _resample_flags(s_dense, flag, s_coarse, half):
    """Příznak na hrubém kroku = True, pokud je True kdekoli v okolí ±half."""
    idx = np.flatnonzero(flag)
    if idx.size == 0:
        return np.zeros(len(s_coarse), dtype=bool)
    fs = s_dense[idx]
    lo = np.searchsorted(fs, s_coarse - half)
    hi = np.searchsorted(fs, s_coarse + half, side="right")
    return hi > lo


def _rolling_min(prev: np.ndarray, k: int, out: np.ndarray, tmp: np.ndarray) -> None:
    """Minimum v okně [j-k .. j+k] bez zbytečných alokací (rychlé pro typická k ≤ 4)."""
    n = prev.shape[0]
    if k <= 0 or n <= 1:
        out[:] = prev
        return
    if k == 1:
        np.minimum(prev[:-2], prev[1:-1], out=out[1:-1])
        np.minimum(out[1:-1], prev[2:], out=out[1:-1])
        out[0] = prev[0] if prev[0] < prev[1] else prev[1]
        out[-1] = prev[-2] if prev[-2] < prev[-1] else prev[-1]
        return
    if k == 2 and n > 4:
        np.minimum(prev[:-2], prev[1:-1], out=tmp[1:-1])
        np.minimum(tmp[1:-1], prev[2:], out=tmp[1:-1])
        tmp[0] = prev[0] if prev[0] < prev[1] else prev[1]
        tmp[-1] = prev[-2] if prev[-2] < prev[-1] else prev[-1]
        np.minimum(tmp[:-2], tmp[1:-1], out=out[1:-1])
        np.minimum(out[1:-1], tmp[2:], out=out[1:-1])
        out[0] = float(prev[:3].min())
        out[-1] = float(prev[-3:].min())
        return
    if k == 3 and n > 6:
        # okno 3 → pak min(t[j-2], t[j], t[j+2]) pokryje [j-3..j+3]
        np.minimum(prev[:-2], prev[1:-1], out=tmp[1:-1])
        np.minimum(tmp[1:-1], prev[2:], out=tmp[1:-1])
        tmp[0] = prev[0] if prev[0] < prev[1] else prev[1]
        tmp[-1] = prev[-2] if prev[-2] < prev[-1] else prev[-1]
        np.minimum(tmp[:-4], tmp[2:-2], out=out[2:-2])
        np.minimum(out[2:-2], tmp[4:], out=out[2:-2])
        out[0] = float(prev[:4].min())
        out[1] = float(prev[:5].min())
        out[-2] = float(prev[-5:].min())
        out[-1] = float(prev[-4:].min())
        return
    if k == 4 and n > 8:
        # okno 3 → pak min(t[j-3], t[j], t[j+3]) pokryje přesně [j-4..j+4]
        np.minimum(prev[:-2], prev[1:-1], out=tmp[1:-1])
        np.minimum(tmp[1:-1], prev[2:], out=tmp[1:-1])
        tmp[0] = prev[0] if prev[0] < prev[1] else prev[1]
        tmp[-1] = prev[-2] if prev[-2] < prev[-1] else prev[-1]
        np.minimum(tmp[:-6], tmp[3:-3], out=out[3:-3])
        np.minimum(out[3:-3], tmp[6:], out=out[3:-3])
        for j in (0, 1, 2):
            out[j] = float(prev[:j + 5].min())
        for j in (n - 3, n - 2, n - 1):
            out[j] = float(prev[j - 4:].min())
        return
    ndimage.minimum_filter1d(prev, size=2 * k + 1, mode="nearest", output=out)


def _rozbal_stanice_info(stanice_s: list[float], stanice_info, navrh: NavrhoveParametry):
    """Normalizuje položky ``stanice_info`` na (Lp, vaha, umisteni, cil_h_rel)."""
    raw = stanice_info or [(navrh.delka_nastupiste_m, 1.0)] * len(stanice_s)
    out = []
    for item in raw:
        if len(item) == 2:
            Lp_i, w_i = item
            out.append((float(Lp_i), float(w_i), UMISTENI_AUTO, None))
        else:
            Lp_i, w_i, um, ch = item[0], item[1], item[2], item[3]
            out.append((float(Lp_i), float(w_i), str(um or UMISTENI_AUTO), None if ch is None else float(ch)))
    return out


def _vynut_sklon_a_meze(zs: np.ndarray, lo: np.ndarray, hi: np.ndarray, lim: np.ndarray) -> tuple[np.ndarray, bool]:
    """Obousměrná projekce křivky ``zs`` na soustavu mezí ``lo <= z <= hi`` a sklonu ``|Δz| <= lim``.

    Vrací ``(nové_zs, splněno)``. Pokud jsou pevné meze vzájemně dosažitelné při daném sklonu,
    zaručí přesné splnění všech mezí i maximálního sklonu v každém kroku.
    """
    M = len(zs)
    L = lo.copy()
    U = hi.copy()
    for i in range(1, M):
        step = lim[i - 1]
        if L[i - 1] - step > L[i]:
            L[i] = L[i - 1] - step
        if U[i - 1] + step < U[i]:
            U[i] = U[i - 1] + step
    for i in range(M - 2, -1, -1):
        step = lim[i]
        if L[i + 1] - step > L[i]:
            L[i] = L[i + 1] - step
        if U[i + 1] + step < U[i]:
            U[i] = U[i + 1] + step
    if not bool((L <= U + 1e-6).all()):
        # konfliktní pevné kotvy (např. dvě blízké stanice s moc velkým výškovým rozdílem) -> jen limit sklonu
        out = zs.copy()
        for i in range(1, M):
            out[i] = float(np.clip(out[i], out[i - 1] - lim[i - 1], out[i - 1] + lim[i - 1]))
        return out, False
    # ošetření numerické tolerance 1e-6
    over = L > U
    if over.any():
        mid = 0.5 * (L[over] + U[over])
        L[over] = mid
        U[over] = mid
    out = zs.copy()
    out[0] = float(np.clip(out[0], L[0], U[0]))
    for i in range(1, M):
        step = lim[i - 1]
        a = max(L[i], out[i - 1] - step)
        b = min(U[i], out[i - 1] + step)
        if a > b:
            out[i] = 0.5 * (a + b)
        else:
            out[i] = float(np.clip(out[i], a, b))
    return out, True


def design_profile(
    s: np.ndarray,
    z_teren: np.ndarray,
    voda: np.ndarray,
    budovy_na_m: np.ndarray,
    stanice_s: list[float],
    navrh: NavrhoveParametry,
    ceny: Ceny,
    ds: float = 25.0,
    demolice_mil: float | None = None,
    faktor: np.ndarray | None = None,
    zastavba: np.ndarray | None = None,
    stanice_info: list[tuple] | None = None,
) -> np.ndarray:
    """Vrátí výšku nivelety [m n. m.] ve vzorcích ``s``.

    ``zastavba`` – maska vzorků osy vedených zástavbou;
    ``stanice_info`` – ke každé stanici v ``stanice_s`` dvojice ``(Lp, váha)`` nebo čtveřice
    ``(Lp, váha, umístění, cílová_výška_rel_m)`` (váha 1 = stanice, 0,25 = zastávka).
    """
    L = float(s[-1])
    M = max(3, int(np.ceil(L / ds)) + 1)
    sc = np.linspace(0, L, M)
    ds = sc[1] - sc[0]
    zc = np.interp(sc, s, z_teren)
    vc = _resample_flags(s, voda, sc, ds / 2 + 5)
    # budovy: průměr na hrubý krok -> na metr
    bc = np.interp(sc, s, ndimage.uniform_filter1d(budovy_na_m.astype(float), max(1, int(ds / max(s[1] - s[0], 1)))))
    # sleva za souběh se stávající tratí / silnicí (násobí cenu metru)
    fc = np.ones(M) if faktor is None else np.interp(sc, s, faktor)
    zc_zast = np.zeros(M, dtype=bool) if zastavba is None else _resample_flags(s, zastavba, sc, ds / 2 + 5)

    # stanice: váha, délka nástupiště, režim umístění a případná cílová nadmořská výška
    info = _rozbal_stanice_info(stanice_s, stanice_info, navrh)
    stc = np.zeros(M)
    st_len = np.full(M, navrh.delka_nastupiste_m)
    rezim_c = np.zeros(M, dtype=np.int8)
    cil_z_c = np.full(M, np.nan)
    tol_z_c = np.full(M, np.nan)
    stanice_cile: list[tuple[float, float, str, float | None, float]] = []

    extra_hloubka = 0.0
    extra_vyska = 0.0
    for st_s, (Lp_i, w_i, um_i, cil_h) in zip(stanice_s, info):
        z_ref = float(np.interp(st_s, sc, zc))
        rez_i = rezim_stanice(um_i)
        cil_z = None if cil_h is None else (z_ref + cil_h)
        if cil_h is not None:
            if cil_h < 0:
                extra_hloubka = max(extra_hloubka, abs(cil_h))
            else:
                extra_vyska = max(extra_vyska, cil_h)
        stanice_cile.append((st_s, Lp_i, um_i, cil_z, z_ref))
        m = np.abs(sc - st_s) <= Lp_i / 2 + ds / 2
        if not m.any():
            m[int(np.argmin(np.abs(sc - st_s)))] = True
        stc[m] = np.maximum(stc[m], w_i)
        st_len[m] = Lp_i
        if rez_i != REZIM_AUTO:
            rezim_c[m] = rez_i
        if cil_z is not None:
            cil_z_c[m] = cil_z
            tol_z_c[m] = 2.0 if um_i == UMISTENI_POVRCH else 0.75

    g = navrh.max_sklon_promile / 1000.0
    g_st = navrh.max_sklon_stanice_promile / 1000.0
    K = 4
    dz = g * ds / K
    gmax = np.full(M, g)
    for st_s, Lp_i, _, _, _ in stanice_cile:
        m = np.abs(sc - st_s) <= Lp_i / 2 + ds
        gmax[m] = g_st
    kmax = np.floor(gmax * ds / dz + 1e-9).astype(int)

    zmin = float(zc.min()) - max(40.0, navrh.hloubka_tunelu_min_m + 25.0, navrh.max_hloubka_stanice_m + 15.0, extra_hloubka + 25.0)
    zmax = float(zc.max()) + max(40.0, navrh.vyska_estakady_max_m + 5.0, extra_vyska + 20.0)
    # hrubší hladiny pro velké výškové rozsahy (paměť), nikdy však nesmí kmax mimo stanice spadnout na 0
    while (zmax - zmin) / dz > 6000 and dz * 2.0 <= g * ds + 1e-9:
        dz *= 2.0
        kmax = np.floor(gmax * ds / dz + 1e-9).astype(int)
    levels = np.arange(zmin, zmax + dz, dz)
    N = len(levels)

    # předpočítané 1D tabulky cen pro běžné kroky (bez budov a mimo stanici – ~90 % délky trati)
    h_lut = np.arange(-N, N + 1, dtype=np.float64) * dz
    lut_plain = best_cost(h_lut, navrh, ceny, False, 0.0, demolice_mil, False, 0.0).astype(np.float32)
    lut_voda = best_cost(h_lut, navrh, ceny, True, 0.0, demolice_mil, False, 0.0).astype(np.float32)
    lut_zast = best_cost(h_lut, navrh, ceny, False, 0.0, demolice_mil, True, 0.0).astype(np.float32)
    idx_z = np.clip(np.rint((zc - zmin) / dz).astype(int), 0, N)

    mult = (fc * ds).astype(np.float32)
    mult[0] *= 0.5
    fast_mask = (bc <= 0.0) & (stc <= 0.0) & ~np.isfinite(cil_z_c)

    ctmp = np.empty(N, dtype=np.float32)
    h_band_lo = -max(navrh.hloubka_zarezu_max_m, navrh.hloubka_tunelu_min_m) - 1.0
    h_band_hi = max(navrh.vyska_nasypu_max_m, navrh.vyska_estakady_min_m, 4.0) + 1.0
    dem_kc = (ceny.demolice_mil_budova if demolice_mil is None else demolice_mil) * 1e6
    inv_dz = 1.0 / dz

    def krok_cena(i: int) -> np.ndarray:
        if fast_mask[i]:
            off = N - int(idx_z[i])
            lut = lut_voda if vc[i] else (lut_zast if zc_zast[i] else lut_plain)
            np.multiply(lut[off:off + N], mult[i], out=ctmp)
            return ctmp
        if stc[i] <= 0.0 and not np.isfinite(cil_z_c[i]):
            # mimo stanice, jen s budovami: mimo úzké pásmo kolem terénu platí LUT (+ 0,3·demol nad terénem)
            z0 = float(zc[i])
            off = N - int(idx_z[i])
            lut = lut_voda if vc[i] else (lut_zast if zc_zast[i] else lut_plain)
            ctmp[:] = lut[off:off + N]
            j_lo = max(0, min(N, int((z0 + h_band_lo - zmin) * inv_dz)))
            j_hi = max(0, min(N, int((z0 + h_band_hi - zmin) * inv_dz) + 2))
            dem_i = float(bc[i]) * dem_kc
            if j_hi < N and dem_i > 0.0:
                ctmp[j_hi:] += np.float32(0.3 * dem_i)
            if j_hi > j_lo:
                ctmp[j_lo:j_hi] = best_cost(
                    levels[j_lo:j_hi] - z0,
                    navrh,
                    ceny,
                    bool(vc[i]),
                    float(bc[i]),
                    demolice_mil,
                    bool(zc_zast[i]),
                    0.0,
                ).astype(np.float32)
            ctmp[:] *= mult[i]
            return ctmp
        c_i = best_cost(
            levels - zc[i],
            navrh,
            ceny,
            bool(vc[i]),
            float(bc[i]),
            demolice_mil,
            bool(zc_zast[i]),
            float(stc[i]),
            int(rezim_c[i]),
            float(st_len[i]),
        ) * float(mult[i])
        cz = cil_z_c[i]
        if np.isfinite(cz):
            tol = max(float(tol_z_c[i]), dz)
            odch = np.maximum(np.abs(levels - cz) - tol, 0.0)
            c_i = c_i + 1e9 * odch
        return c_i.astype(np.float32)

    D = np.empty((M, N), dtype=np.float32)
    prev = krok_cena(0).copy()
    sh = float(prev.min())
    if np.isfinite(sh):
        prev -= np.float32(sh)
    D[0] = prev

    cur = np.empty(N, dtype=np.float32)
    tmp = np.empty(N, dtype=np.float32)
    kmin_arr = np.minimum(kmax[1:], kmax[:-1])

    for i in range(1, M):
        k = int(kmin_arr[i - 1])
        _rolling_min(prev, k, cur, tmp)
        cur += krok_cena(i)
        sh = float(cur.min())
        if np.isfinite(sh):
            cur -= np.float32(sh)
        D[i] = cur
        prev, cur = cur, prev

    # zpětný průchod
    lev = np.empty(M, dtype=int)
    lev[-1] = int(np.argmin(D[-1]))
    for i in range(M - 1, 0, -1):
        k = int(kmin_arr[i - 1])
        lo_i = max(0, lev[i] - k)
        hi_i = min(N, lev[i] + k + 1)
        lev[i - 1] = lo_i + int(np.argmin(D[i - 1, lo_i:hi_i]))
    zr = levels[lev]

    # vyhlazení – zakružovací oblouky Rv: okno ~ Rv·Δg
    Rv = navrh.min_polomer_vertikal()
    W = float(np.clip(Rv * 2 * g, 200.0, 1500.0))
    w = max(1, int(round(W / ds)))
    if w > 1:
        zs = ndimage.uniform_filter1d(zr, w, mode="nearest")
        zs = ndimage.uniform_filter1d(zs, w, mode="nearest")
    else:
        zs = zr.copy()

    # meze pro stanice (vodorovná nástupiště, podzemní/vyvýšené/povrchové kotvy, auto hloubka ≤ max_hloubka_stanice_m)
    lo_b = np.full(M, -np.inf)
    hi_b = np.full(M, np.inf)
    for st_s, Lp_i, um_i, cil_z, _ in stanice_cile:
        m = np.abs(sc - st_s) <= Lp_i / 2
        if not m.any():
            m[int(np.argmin(np.abs(sc - st_s)))] = True
        if cil_z is not None:
            if um_i == UMISTENI_POVRCH:
                v_st = float(np.clip(zs[m].mean(), cil_z - 2.0, cil_z + 2.0))
                zs[m] = v_st
                lo_b[m] = np.maximum(lo_b[m], cil_z - 2.0)
                hi_b[m] = np.minimum(hi_b[m], cil_z + 2.0)
            else:
                zs[m] = cil_z
                lo_b[m] = np.maximum(lo_b[m], cil_z)
                hi_b[m] = np.minimum(hi_b[m], cil_z)
        else:
            v_st = max(float(zs[m].mean()), float(zc[m].max()) - navrh.max_hloubka_stanice_m)
            zs[m] = v_st
            lo_b[m] = np.maximum(lo_b[m], zc[m] - navrh.max_hloubka_stanice_m)

    lim = np.minimum(gmax[1:], gmax[:-1]) * ds
    zs, ok = _vynut_sklon_a_meze(zs, lo_b, hi_b, lim)
    if not ok:
        # kdyby dvě pevné stanice byly moc blízko pro max. sklon, vyjdeme z už přípustného DP profilu zr
        zs, _ = _vynut_sklon_a_meze(zr, np.full(M, -np.inf), np.full(M, np.inf), lim)
    return np.interp(s, sc, zs)
