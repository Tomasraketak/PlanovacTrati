"""Orchestrace celého návrhu trati: data -> koridor -> osa -> niveleta -> analýza."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field, replace as dc_replace
from typing import Callable

from concurrent.futures import ThreadPoolExecutor

import numpy as np
import shapely
from scipy.spatial import cKDTree
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

from . import paralelne
from . import soubeh as soubeh_mod
from . import corridor, costs, dem, horizontal, omezeni, osm as osm_mod, stanice as stanice_mod, structures, synthetic, traction, vertical
from .config import TYP_STANICE, Project
from .costsurface import CostSurface, build_cost_surfaces, siroka_mesta
from .geo import CRS_METRIC, Grid, crs_popis, crs_pro_body, to_lonlat, to_xy

log = logging.getLogger(__name__)
Progress = Callable[[float, str], None]


@dataclass
class Result:
    project: Project
    grid: Grid
    dem: np.ndarray
    cost: CostSurface
    osm: osm_mod.OsmData
    body_xy: list[tuple[float, float]]
    koridory: list[corridor.SegmentPath]
    osa: horizontal.Alignment
    z_teren: np.ndarray
    z_kolej: np.ndarray
    analyza: structures.Analyza
    rozpocet: costs.Rozpocet
    jizda: traction.JizdniDoby
    vzdusna_m: float
    vzdusna_useky_m: list[float]
    varovani: list[str] = field(default_factory=list)
    trvani_s: float = 0.0
    omezeni: list[omezeni.Usek] = field(default_factory=list)     # úseky se sníženou rychlostí
    omezeni_protokol: list[str] = field(default_factory=list)
    auto: list = field(default_factory=list)            # jízdy autem mezi stanicemi (auto.JizdaAutem)
    auto_varovani: list[str] = field(default_factory=list)
    zaklad_cena_mil: float = 0.0          # cena varianty bez úseků se sníženou rychlostí
    zaklad_demolice: int = 0
    porovnani_vlaku: list[traction.PorovnaniVlaku] = field(default_factory=list)
    soubeh: list[soubeh_mod.UsekSoubehu] = field(default_factory=list)
    matice: list[traction.BunkaMatice] = field(default_factory=list)   # vlak × linka
    varianty: list[dict] = field(default_factory=list)     # obchvat měst × tunel pod městem
    vystavba_tunelu_let: float = 0.0                       # orientační doba výstavby nejdelšího tunelu
    sleva_soubeh_mil: float = 0.0

    # ----------------------------------------------------------- souhrny
    @property
    def crs(self) -> str:
        """Metrická projekce výpočtu (např. EPSG:32632 / 32633 / 32634)."""
        return getattr(self.grid, "crs", CRS_METRIC)

    @property
    def delka_m(self) -> float:
        return self.osa.delka

    @property
    def vzdusna_primo_m(self) -> float:
        """Vzdušná vzdálenost start – cíl (bez mezilehlých bodů)."""
        a, b = self.body_xy[0], self.body_xy[-1]
        return float(np.hypot(b[0] - a[0], b[1] - a[1]))

    @property
    def prodlouzeni_pct(self) -> float:
        return 100.0 * (self.delka_m / self.vzdusna_m - 1.0)

    def prodlouzeni_useku(self) -> list[tuple[str, str, float, float, float]]:
        """(z, do, délka osy, vzdušná, prodloužení %) pro úseky mezi body."""
        out = []
        b = self.project.body
        for k in range(len(b) - 1):
            L = self.osa.body_s[k + 1] - self.osa.body_s[k]
            d = self.vzdusna_useky_m[k]
            out.append((b[k].nazev, b[k + 1].nazev, L, d, 100.0 * (L / d - 1) if d > 0 else 0.0))
        return out

    def sklon_promile(self) -> np.ndarray:
        return np.gradient(self.z_kolej, self.osa.s) * 1000.0


def _elipsy(pts: list[tuple[float, float]], ratio: float, margin: float = 0.0) -> list[np.ndarray]:
    """Elipsy, ze kterých trasa jednotlivých úseků nemůže vybočit (jinak by překročila povolené prodloužení)."""
    out = []
    t = np.linspace(0, 2 * np.pi, 72)
    for a, b in zip(pts[:-1], pts[1:]):
        d = np.hypot(b[0] - a[0], b[1] - a[1])
        sa = ratio * d / 2
        sb = np.sqrt(max(sa ** 2 - (d / 2) ** 2, 0)) + margin
        sa += margin
        cx, cy = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        ang = np.arctan2(b[1] - a[1], b[0] - a[0])
        out.append(np.column_stack([cx + sa * np.cos(t) * np.cos(ang) - sb * np.sin(t) * np.sin(ang),
                                    cy + sa * np.cos(t) * np.sin(ang) + sb * np.sin(t) * np.cos(ang)]))
    return out


def _area_bounds(pts: list[tuple[float, float]], ratio: float, margin: float):
    xy = np.vstack(_elipsy(pts, ratio))
    return xy[:, 0].min() - margin, xy[:, 1].min() - margin, xy[:, 0].max() + margin, xy[:, 1].max() + margin


def _oblast_dat(pts: list[tuple[float, float]], ratio: float, okraj_m: float, crs: str = CRS_METRIC):
    """Území (polygon lon/lat), pro které jsou potřeba data: elipsy přípustných tras + malý okraj."""
    casti = []
    for e in _elipsy(pts, ratio, min(okraj_m, 1500.0) + 200.0):
        lo, la = to_lonlat(e[:, 0], e[:, 1], crs=crs)
        casti.append(Polygon(np.column_stack([lo, la])).buffer(0))
    return unary_union(casti)


def run_project(project: Project, progress: Progress | None = None) -> Result:
    t0 = time.time()
    errors = project.validate()
    if errors:
        raise ValueError("\n".join(errors))

    def prog(frac: float, msg: str):
        log.info("[%3.0f %%] %s", frac * 100, msg)
        if progress:
            progress(frac, msg)

    nav, vyp = project.navrh, project.vypocet
    body = project.body
    lon = np.array([b.lon for b in body])
    lat = np.array([b.lat for b in body])
    crs = crs_pro_body(lon, lat)
    bx, by = to_xy(lon, lat, crs=crs)
    body_xy = [(float(x), float(y)) for x, y in zip(bx, by)]
    je_stanice = [b.je_stanice for b in body]
    stanice_xy = [p for p, js in zip(body_xy, je_stanice) if js]
    stanice_geom = [stanice_mod.geometrie_stanice(b, body, i, nav, ds=10.0, crs=crs) if b.je_stanice else None
                    for i, b in enumerate(body)]
    ma_pevne_st = any(g is not None and g.pevna for g in stanice_geom)
    varovani: list[str] = []
    zpresneni_zprava: list[str] = []

    # ------------------------------------------------------------ oblast
    ratio = 1 + nav.max_prodlouzeni_pct / 100.0
    extra_okraj = max(vyp.okraj_km * 1000, 1500.0) if ma_pevne_st else vyp.okraj_km * 1000
    xmin, ymin, xmax, ymax = _area_bounds(body_xy, ratio, extra_okraj)
    for g in stanice_geom:
        if g is not None and g.pevna:
            xmin = min(xmin, float(g.xy[:, 0].min()) - 1000.0)
            xmax = max(xmax, float(g.xy[:, 0].max()) + 1000.0)
            ymin = min(ymin, float(g.xy[:, 1].min()) - 1000.0)
            ymax = max(ymax, float(g.xy[:, 1].max()) + 1000.0)
    res = float(vyp.rozliseni_m)
    while (xmax - xmin) * (ymax - ymin) / res ** 2 > vyp.max_bunek_mil * 1e6:
        res *= 1.5
    if res != vyp.rozliseni_m:
        varovani.append(f"Oblast je velká – rozlišení automaticky zhrubeno na {res:.0f} m.")
    grid = Grid.from_bounds(xmin, ymin, xmax, ymax, res, crs=crs)
    prog(0.02, f"Oblast {grid.ncols * res / 1000:.0f} × {grid.nrows * res / 1000:.0f} km, "
               f"rastr {grid.ncols} × {grid.nrows} · {crs_popis(crs)}")

    # -------------------------------------------------------------- data
    if vyp.demo:
        prog(0.05, "Generuji syntetický terén (demo) …")
        z = synthetic.synthetic_dem(grid)
        osm = synthetic.synthetic_osm(grid, stanice_xy)
        osm.crs = crs
    else:
        osm_mod.nastav_zdroj(vyp.zdroj_dat)
        bbox_ll = grid.bbox_lonlat(0.005)
        oblast_ll = _oblast_dat(body_xy, ratio, vyp.okraj_km * 1000, crs)
        prog(0.08, "Stahuji výškový model a mapová data (souběžně) …")
        with ThreadPoolExecutor(max_workers=2) as ex_io:
            f_dem = ex_io.submit(dem.load_dem, grid, vyp.vlastni_dem, lambda m: prog(0.10, m), oblast_ll)
            f_osm = ex_io.submit(
                osm_mod.fetch_area,
                bbox_ll,
                vyp.stahovat_budovy,
                vyp.chranena_uzemi,
                lambda m: prog(0.18, m),
                oblast_ll,
                crs,
            )
            z = f_dem.result()
            osm = f_osm.result()
        varovani += osm.varovani

    Rmin, Rpref = nav.min_polomer(), nav.doporuceny_polomer()
    rmin_useky = [nav.min_polomer_pro(b.max_rychlost_kmh) if b.max_rychlost_kmh else Rmin for b in body[:-1]]
    tol = max(vyp.tolerance_zjednoduseni_m, 2 * res)
    n_seg = len(body_xy) - 1
    n_vl = paralelne.pocet_vlaken(vyp.vlakna)

    # parametry jednotlivých bodů: nástupiště/délka stanice, okruh bez penalizace zástavby, váha stanice v DP, podzemní zóny
    delky_nast = [stanice_mod.delka_nastupiste_bodu(b, nav) for b in body]
    polomery = [nav.polomer_zastavky_m if b.je_zastavka else nav.polomer_stanice_m for b in body if b.je_stanice]
    vahy_st = [0.25 if b.je_zastavka else 1.0 for b in body]
    g_max = max(nav.max_sklon_promile / 1000.0, 0.005)
    podzemni_stanice_xy = []
    for i, b in enumerate(body):
        if b.je_podzemni:
            cil_h = abs(b.cilova_vyska_rel_m() or 15.0)
            r_tun = float(np.clip(cil_h / g_max + delky_nast[i] / 2.0, 400.0, 1500.0))
            podzemni_stanice_xy.append((body_xy[i][0], body_xy[i][1], r_tun))
    nazvy = [b.nazev for b in body]
    demol_mil = project.vahy.demolice_optimalizace_mil(project.ceny)
    hod_casu = project.vahy.hodnota_casu_mil_min

    sledovatelne = soubeh_mod.koleje_sledovatelne(osm, Rmin) if project.soubeh.povolit else []
    prichytit = soubeh_mod.PrichytitKolej(sledovatelne, 1.5 * res) if sledovatelne else None

    def stahni_budovy(oblast, f):
        """Doplní budovy uvnitř (multi)polygonu ``oblast`` (metrické souřadnice)."""
        parts = list(getattr(oblast, "geoms", [oblast]))
        new = [osm.budovy] if len(osm.budovy) else []
        for i, poly in enumerate(parts):
            if poly.area < 1e4:
                continue
            ex = np.array(poly.exterior.coords)
            lo, la = to_lonlat(ex[:, 0], ex[:, 1], crs=crs)
            prog(f, f"Stahuji budovy v koridoru trati ({i + 1}/{len(parts)}) …")
            new.append(osm_mod.fetch_buildings_corridor(list(zip(lo, la)), lambda m: prog(f, m), crs=crs))
        if new:
            osm.budovy = np.unique(np.vstack(new).round(1), axis=0)

    def koridory_a_osa(cs, popis: str, map_fn, f0: float, f1: float):
        """Koridory všech úseků (souběžně) + směrové řešení."""
        var: list[str] = []

        def jeden(k):
            prog(f0, f"Hledám koridor {popis}{body[k].nazev} → {body[k + 1].nazev} …")
            ga = stanice_geom[k] if (stanice_geom[k] is not None and stanice_geom[k].pevna) else None
            gb = stanice_geom[k + 1] if (stanice_geom[k + 1] is not None and stanice_geom[k + 1].pevna) else None
            a_pt = (float(ga.p_out[0]), float(ga.p_out[1])) if ga is not None else body_xy[k]
            b_pt = (float(gb.p_in[0]), float(gb.p_in[1])) if gb is not None else body_xy[k + 1]
            if float(np.hypot(b_pt[0] - a_pt[0], b_pt[1] - a_pt[1])) < max(2.0 * res, 40.0):
                xy_d = np.array([a_pt, b_pt], dtype=float)
                L_d = float(np.hypot(b_pt[0] - a_pt[0], b_pt[1] - a_pt[1]))
                return corridor.SegmentPath(xy_d, L_d, L_d, 0.0, L_d, True)
            return corridor.find_segment(cs.cost, grid, a_pt, b_pt, nav.max_prodlouzeni_pct,
                                         progress=lambda m: prog(f0, m), prichytit=prichytit, map_fn=map_fn)

        if map_fn is not None and n_seg > 1:
            with ThreadPoolExecutor(max_workers=n_seg) as ex:
                kor = list(ex.map(jeden, range(n_seg)))
        else:
            kor = [jeden(k) for k in range(n_seg)]
        for k, sp in enumerate(kor):
            if not sp.limit_splnen:
                var.append(f"Úsek {body[k].nazev} → {body[k + 1].nazev}: limit prodloužení nelze splnit.")
        prog(f1, f"Navrhuji směrové řešení {popis}(přímé a oblouky) …")
        o = fit(kor)
        return kor, o, var + o.varovani

    # zóna u KONCOVÝCH stanic: vlak se tu rozjíždí / brzdí, takže menší oblouk nic nestojí a osa může sledovat koridor
    # místo velkých oklik. Poloměr nikdy neklesne pod to, co dovolí rozjezdová křivka – oblouk tedy vlak nezpomalí.
    # U mezilehlých stanic ne: projíždějí tudy expresy, pro které by to byl propad rychlosti uprostřed trati.
    zona_st = None
    if nav.zona_stanice_m > 0 and nav.rychlost_u_stanice_kmh > 0:
        zona_st = ([body_xy[0], body_xy[-1]], nav.zona_stanice_m,
                   min(Rmin, omezeni.polomer_pro_rychlost(nav.rychlost_u_stanice_kmh, nav)),
                   lambda d: min(Rmin, omezeni.polomer_pro_rychlost(omezeni.rychlost_u_konce(d), nav)))
    mezi_obl = 0.5 * nav.rychlost_kmh        # nejkratší přímá mezi oblouky [m]
    rezim = {"u_stanic": False}

    def fit(kor, zony=None, ref_xy=None, u_stanic=None):
        u = rezim["u_stanic"] if u_stanic is None else u_stanic
        return horizontal.fit_alignment(body_xy, je_stanice, [k.xy for k in kor], Rmin, Rpref, Lp=delky_nast,
                                        tol=tol, ds=10.0, zony=zony, ref_xy=ref_xy, rmin_useky=rmin_useky,
                                        stanice_zona=zona_st if u else None, mezi=mezi_obl,
                                        stanice_geom=stanice_geom if ma_pevne_st else None)

    vrstvy_cache: dict = {}

    def stavba_cs(s_tunelem: bool):
        """(základní, tunel pod městem | None) – náročné vrstvy se počítají jen jednou (i přes 2. průchod s budovami)."""
        return build_cost_surfaces(grid, z, osm, stanice_xy, nav, project.vahy, project.soubeh, project.koef,
                                   project.ceny, polomery, s_tunelem, n_vl,
                                   podzemni_stanice_xy=podzemni_stanice_xy or None, vrstvy_cache=vrstvy_cache)

    # pro malé náhledové rastry (< 400 tis. buněk) trvá start procesů déle než samotná Dijkstra
    n_proc = n_vl if grid.nrows * grid.ncols >= 400_000 else 1
    with paralelne.procesy(n_proc) as pool:
        map_fn = paralelne.map_procesy(pool)
        prog(0.3, f"Počítám nákladovou mapu (zástavba, terén, voda, chráněná území) – {n_vl} vláken …")
        mesta = project.vahy.tunel_pod_mestem
        cs_a, cs_b = stavba_cs(mesta)
        kor_a, osa_a, var_a = koridory_a_osa(cs_a, "", map_fn, 0.35, 0.5)
        kor_b = osa_b = None
        if cs_b is not None:
            kor_b, osa_b, var_b = koridory_a_osa(cs_b, "(tunel pod městem) ", map_fn, 0.45, 0.5)

        # budovy nejsou pro celou oblast -> stáhnout v pásu kolem 1. variant a návrh zopakovat
        if not osm.budovy_kompletni and not vyp.demo:
            try:
                osy = [osa_a] + ([osa_b] if osa_b is not None else [])
                pas1 = unary_union([LineString(o.xy).buffer(1200).simplify(150) for o in osy])
                stahni_budovy(pas1, 0.52)
                prog(0.56, "Přepočítávám nákladovou mapu s budovami a hledám trasu znovu …")
                cs_a, cs_b = stavba_cs(cs_b is not None)
                kor_a, osa_a, var_a = koridory_a_osa(cs_a, "", map_fn, 0.57, 0.62)
                if cs_b is not None:
                    kor_b, osa_b, var_b = koridory_a_osa(cs_b, "(tunel pod městem) ", map_fn, 0.6, 0.64)
                osy = [osa_a] + ([osa_b] if osa_b is not None else [])
                pas2 = unary_union([LineString(o.xy).buffer(250).simplify(50) for o in osy]).difference(
                    pas1.buffer(-50))
                if not pas2.is_empty and pas2.area > 1e5:
                    try:
                        stahni_budovy(pas2, 0.66)
                    except osm_mod.OverpassError as e:
                        varovani.append(f"{e}. Budovy na krátkých úsecích mimo první prohledaný pás chybí – "
                                        "počet demolic tam může být podhodnocen.")
            except osm_mod.OverpassError as e:
                varovani.append(f"{e}. Budovy nebyly staženy – vyhýbání se domům a počet demolic jsou jen přibližné "
                                "(podle zástavby).")

        hotove_varianty: dict[bytes, omezeni.Varianta] = {}

        def vyhodnot(o: horizontal.Alignment) -> omezeni.Varianta:
            """Vyhodnocení osy; stejná osa (častá u zkoušek úseků se sníženou rychlostí) se nepočítá dvakrát."""
            klic = o.xy.tobytes()
            v = hotove_varianty.get(klic)
            if v is None:
                v = hotove_varianty[klic] = vyhodnot_osu(o)
            return dc_replace(v, osa=o)

        def vyhodnot_osu(o: horizontal.Alignment) -> omezeni.Varianta:
            """Niveleta + stavby + rozpočet + jízdní doba pro danou osu."""
            line = LineString(o.xy)
            s = o.s
            z_ter = grid.sample(z, o.xy[:, 0], o.xy[:, 1]).astype(float)
            voda, reky = structures.water_flags(line, s, osm)
            bud = structures.building_density(o.xy, s, osm.budovy)
            f_soub, zel, sil = soubeh_mod.faktor_osy(o.xy, osm, project.soubeh)
            bud = np.where(zel, 0.0, bud)          # na stávající trati se nebourá
            rr, cc = grid.rowcol(o.xy[:, 0], o.xy[:, 1])
            zast_os = cs_a.zastavba[rr, cc] & ~zel
            # stanice a zastávky: poloha, délka nástupiště, váha (stanice 1, zastávka 0,25), umístění a cílová hloubka
            idx = [i for i, b in enumerate(body) if b.je_stanice]
            st_s = [o.body_s[i] for i in idx]
            st_info = [(delky_nast[i], vahy_st[i], body[i].umisteni, body[i].cilova_vyska_rel_m()) for i in idx]
            st_vz = np.zeros(len(s))
            st_rez = np.zeros(len(s), dtype=np.int8)
            st_len_arr = np.full(len(s), nav.delka_nastupiste_m)
            for sx, (Lp_i, w_i, um_i, _) in zip(st_s, st_info):
                m = np.abs(s - sx) <= Lp_i / 2 + 5.0
                st_vz[m] = np.maximum(st_vz[m], w_i)
                st_len_arr[m] = Lp_i
                rz = vertical.rezim_stanice(um_i)
                if rz != vertical.REZIM_AUTO:
                    st_rez[m] = rz
            z_rail = vertical.design_profile(s, z_ter, voda, bud, st_s, nav, project.ceny, demolice_mil=demol_mil,
                                             faktor=f_soub, zastavba=zast_os, stanice_info=st_info)
            h = z_rail - z_ter
            zast_mask = zast_os & (cs_a.stanice_vyjimka[rr, cc] < 0.5)
            an = structures.analyze(o.xy, s, h, voda, reky, bud, osm, nav, project.ceny,
                                    stanice_xy=stanice_xy, zastavba_mask=zast_mask, demolice_mil=demol_mil,
                                    bez_demolic=zel, zast=zast_os, st=st_vz, stanice_rezim=st_rez, st_len=st_len_arr)
            sleva = costs.sleva_soubeh(s, h, an.typy, f_soub, nav, project.ceny)
            # příplatek za hloubku stanic/zastávek
            podz = 0.0
            for sx, (Lp_i, w_i, _, _) in zip(st_s, st_info):
                m = np.abs(s - sx) <= Lp_i / 2
                if m.any():
                    podz += project.ceny.podzemni_stanice_mil_m * w_i * max(0.0, float(-h[m].min()))
            n_zast = sum(1 for b in body[1:-1] if b.je_zastavka)
            n_mezi = sum(1 for b in body[1:-1] if b.typ == TYP_STANICE)
            rozp = costs.estimate(o.delka, s, h, an, n_mezi, 2, project.ceny, sleva_mil=sleva, n_zastavek=n_zast,
                                  podzemni_mil=podz)
            jizda = traction.compute(s, z_rail, o.krivost, o.body_s, nazvy, je_stanice, nav, project.vlak, None,
                                     traction.limity_useku(body, o.body_s))
            nd = len(an.demolice_idx)
            cena_m = vertical.best_cost(h, nav, project.ceny, voda, bud, demol_mil, zast_os, st_vz, st_rez, st_len_arr) * f_soub
            # hodnota času: průměr zastávkového vlaku a expresu – oblouk u mezilehlé stanice zastávkový vlak skoro
            # nezdrží, ale expres ano
            J = (rozp.celkem_mil + project.vahy.penalizace_demolice_mil * project.vahy.budovy * nd
                 + hod_casu * 0.5 * (jizda.celkem_s + jizda.express_s) / 60.0)
            return omezeni.Varianta(osa=o, cena_mil=rozp.celkem_mil, demolice=nd, J=J,
                                    jizdni_doba_s=jizda.celkem_s,
                                    data=dict(z_ter=z_ter, z_rail=z_rail, an=an, rozp=rozp, jizda=jizda,
                                              cena_m=cena_m, soubeh=soubeh_mod.useky(s, zel, sil), sleva=sleva))

        def priprav_strom_budov(kor_):
            B = osm.budovy
            if len(B):
                pas = unary_union([LineString(c.xy) for c in kor_]).buffer(600)
                B = B[shapely.contains_xy(pas, B[:, 0], B[:, 1])]
            return cKDTree(B) if len(B) else None

        def objektiv_pro(cs_, strom_b, r_dem=None):
            """Cíl zpřesnění osy: náklady podél osy (nákladová mapa) + pokuta za každou budovu blíž než r od osy."""
            k = project.koef
            r_dem = r_dem or k.demolice_polomer_m
            mil_na_bunku = max((project.ceny.trat_zaklad_mil_km + project.ceny.technologie_mil_km) / 1000.0 * res, 1e-3)
            P = ((project.ceny.demolice_mil_budova + project.vahy.penalizace_demolice_mil * project.vahy.budovy)
                 * k.demolice_nasobek / mil_na_bunku)
            cost_ = cs_.cost
            nr, nc = cost_.shape

            def f(xy):
                d = np.hypot(np.diff(xy[:, 0]), np.diff(xy[:, 1]))
                ds_ = np.r_[d, d[-1:]]
                rr, cc = grid.rowcol(xy[:, 0], xy[:, 1])
                rr, cc = np.clip(rr, 0, nr - 1), np.clip(cc, 0, nc - 1)
                celkem = float((cost_[rr, cc] * ds_).sum() / res)
                if strom_b is not None:
                    # dotaz do předpočítaného KD-stromu budov místo opakovaného stavění cKDTree(xy)
                    d_near, _ = strom_b.query(xy, distance_upper_bound=r_dem)
                    near = np.flatnonzero(np.isfinite(d_near))
                    if len(near):
                        hits = strom_b.query_ball_point(xy[near], r_dem)
                        celkem += P * len({bi for sub in hits for bi in sub})
                return celkem

            def vhodne(i, a, p, b):
                if strom_b is None:
                    return False
                t = np.linspace(0, 1, 7)[:, None]
                pts = np.vstack([a + t * (p - a), p + t * (b - p)])
                dist, _ = strom_b.query(pts, distance_upper_bound=80.0)
                return bool(np.isfinite(dist).any())

            return f, vhodne

        zpresnit = vyp.zpresneni_osy and len(osm.budovy) > 0

        prog(0.7, "Optimalizuji niveletu (výškové řešení) …")
        var_a_ev = vyhodnot(osa_a)
        porovnani_var = [("Obchvat měst (základní)", var_a_ev)]
        vybrana, kor, cs = var_a_ev, kor_a, cs_a
        var_osa = var_a
        if osa_b is not None:
            prog(0.74, "Vyhodnocuji variantu s tunelem pod městem …")
            var_b_ev = vyhodnot(osa_b)
            porovnani_var.append(("Tunel pod městem", var_b_ev))
            if var_b_ev.J < var_a_ev.J - 1e-6:
                vybrana, kor, cs, var_osa = var_b_ev, kor_b, cs_b, var_b
        if zona_st is not None:
            prog(0.75, f"Zkouším menší oblouky do {nav.zona_stanice_m:.0f} m od koncových stanic …")
            kand = [("Obchvat měst", osa_a, kor_a, cs_a, var_a)]
            if osa_b is not None:
                kand.append(("Tunel pod městem", osa_b, kor_b, cs_b, var_b))
            for nm, o0, k_, c_, v_ in kand:
                o_st = fit(k_, u_stanic=True)
                if len(o_st.xy) == len(o0.xy) and np.allclose(o_st.xy, o0.xy):
                    continue                      # u stanic nebylo co zlepšit
                ev = vyhodnot(o_st)
                porovnani_var.append((f"{nm} + menší oblouky u konců trati", ev))
                if ev.J < vybrana.J - 1e-6:
                    vybrana, kor, cs = ev, k_, c_
                    var_osa = v_
                    rezim["u_stanic"] = True
        # plynulost: odebrat oblouky, které skoro nic nepřinášejí
        strom_b = priprav_strom_budov(kor)
        o_hl = horizontal.vyhlad_osu(vybrana.osa, body_xy, objektiv_pro(cs, strom_b)[0])
        if o_hl is not vybrana.osa:
            ev = vyhodnot(o_hl)
            if ev.J <= vybrana.J * 1.002:
                n0, n1 = (sum(p.typ == "oblouk" for p in v.osa.prvky) for v in (vybrana, ev))
                zpresneni_zprava.append(f"Vyhlazení osy: {n0} → {n1} oblouků, cena "
                                        f"{ev.cena_mil - vybrana.cena_mil:+,.0f} mil. Kč".replace(",", " "))
                porovnani_var = [(nm, ev if v is vybrana else v) for nm, v in porovnani_var]
                vybrana = ev
        vybrana_varianta = vybrana               # pro tabulku variant (zpřesnění osy vytvoří nový objekt)
        r_zpres = project.koef.demolice_polomer_m
        f_obj = f_vh = None
        if zpresnit:
            prog(0.76, "Zpřesňuji osu kolem budov …")
            t_z = time.time()

            def zkus_nas(nas: float):
                r_n = project.koef.demolice_polomer_m * nas
                fo, fv = objektiv_pro(cs, strom_b, r_n)
                osa_z = horizontal.zlepsi_osu(vybrana.osa, body_xy, fo, vhodne=fv)
                if osa_z is vybrana.osa:
                    return None
                return vyhodnot(osa_z), r_n

            nasobky = (0.8, 1.0, 1.4)          # zkusí několik „šířek pásu“ budov; vyhraje nejlepší skutečné J
            if n_vl > 1:
                with ThreadPoolExecutor(max_workers=min(n_vl, len(nasobky))) as ex_z:
                    kandidati_z = list(ex_z.map(zkus_nas, nasobky))
            else:
                kandidati_z = [zkus_nas(nas) for nas in nasobky]
            nejlepsi_z = None
            for res_z in kandidati_z:
                if res_z is None:
                    continue
                v_z, r_n = res_z
                if v_z.J < (nejlepsi_z[0].J if nejlepsi_z else vybrana.J) - 1e-6:
                    nejlepsi_z = (v_z, r_n)
            if nejlepsi_z is not None:
                v_z, r_zpres = nejlepsi_z
                zpresneni_zprava.append(
                    f"Zpřesnění osy kolem budov: demolice {vybrana.demolice} → {v_z.demolice}, "
                    f"cena {v_z.cena_mil - vybrana.cena_mil:+,.0f} mil. Kč, délka "
                    f"{(v_z.osa.delka - vybrana.osa.delka):+,.0f} m ({time.time() - t_z:.0f} s) – přijato".replace(",", " "))
                vybrana = v_z
            else:
                zpresneni_zprava.append("Zpřesnění osy kolem budov: nic lepšího nenalezeno.")
            f_obj, f_vh = objektiv_pro(cs, strom_b, r_zpres)
        zaklad = vybrana
        varovani += var_osa
        osa = vybrana.osa
        var, useky_omez, protokol = zaklad, [], []
        if project.omezeni.povolit and project.omezeni.max_pocet > 0:
            prog(0.76, "Hledám místa, kde by snížená rychlost výrazně ušetřila …")

            def navrhni(zony, kor=kor, osa=osa):
                return fit(kor, zony, osa.xy)

            f_hl = objektiv_pro(cs, strom_b)[0]

            def zpresni_cb(o):
                o = horizontal.vyhlad_osu(o, body_xy, f_hl)
                if not zpresnit or f_obj is None:
                    return o
                return horizontal.zlepsi_osu(o, body_xy, f_obj, vhodne=f_vh,
                                             offsets=(-120.0, -40.0, 40.0, 120.0), sweeps=2)

            var, useky_omez, protokol = omezeni.najdi_omezeni(
                zaklad, [k.xy for k in kor], zaklad.data["cena_m"], res, nav, project.omezeni, navrhni, vyhodnot,
                project.vahy.penalizace_demolice_mil, progress=lambda m: prog(0.8, m),
                vlakna=n_vl, hodnota_casu_mil_min=hod_casu, zpresni=zpresni_cb)
    osa = var.osa
    protokol = zpresneni_zprava + protokol
    koridory = kor
    z_ter, z_rail, an, rozp, jizda = (var.data[k] for k in ("z_ter", "z_rail", "an", "rozp", "jizda"))
    useky_soubehu, sleva_soubehu = var.data["soubeh"], var.data["sleva"]

    # oblouky pod návrhovou rychlost, které nejsou povolenou snížením (blízké body, ostrý úhel) – říct kde a na kolik
    varovani = [w for w in varovani if not w.startswith("Oblouk u vrcholu")]
    lim_v = np.full(len(osa.s), nav.rychlost_kmh)
    for s0, s1, v in traction.limity_useku(body, osa.body_s):
        lim_v[(osa.s >= s0) & (osa.s <= s1)] = v
    for p in osa.prvky:
        if p.typ != "oblouk" or p.R >= Rmin - 1:
            continue
        c = (p.s0 + p.s1) / 2
        v_obl = np.sqrt(p.R * (nav.prevyseni_mm + nav.nedostatek_prevyseni_mm) / 11.8)
        if (v_obl >= float(np.interp(c, osa.s, lim_v)) - 1 or any(u.s0 <= c <= u.s1 for u in useky_omez)
                or v_obl >= omezeni.rychlost_u_konce(min(p.s1, osa.delka - p.s0)) - 5):
            continue
        k = int(np.argmin([abs(c - x) for x in osa.body_s]))
        varovani.append(f"km {c / 1000:.1f} (u bodu „{body[k].nazev}“): oblouk má poloměr jen {p.R:.0f} m, vlak tu musí "
                        f"zpomalit na {np.floor(v_obl / 5) * 5:.0f} km/h. Zadané body tu jsou příliš blízko sebe nebo v "
                        "ostrém úhlu – posuňte je, nebo některý odeberte.")

    for b, js, q in zip(body, je_stanice, body_xy):
        vedle = float(np.hypot(*(osa.xy - q).T).min())
        if not js and vedle > 10.0:
            varovani.append(f"Průjezdní bod „{b.nazev}“ trať míjí o {vedle:.0f} m – přesný průjezd by vyžadoval prudký oblouk.")

    # kontrola dosažených výšek/hloubek pevně zadaných stanic a zastávek
    for i, b in enumerate(body):
        cil_rel = b.cilova_vyska_rel_m()
        if cil_rel is None:
            continue
        k_s = min(int(np.searchsorted(osa.s, osa.body_s[i])), len(osa.s) - 1)
        skut_rel = float(z_rail[k_s] - z_ter[k_s])
        if abs(skut_rel - cil_rel) > 3.5:
            varovani.append(
                f"Stanice/zastávka „{b.nazev}“ má požadované umístění {b.popis_umisteni()}, ale kvůli max. sklonu "
                f"{nav.max_sklon_promile:g} ‰ bylo dosaženo {skut_rel:+.1f} m vůči terénu."
            )

    prog(0.94, "Porovnávám jízdní doby vlaků …")
    lim = traction.limity_useku(body, osa.body_s)
    porovnani = traction.porovnani_vlaku(osa.s, z_rail, osa.krivost, osa.body_s, nazvy, je_stanice, nav,
                                         project.vlak, lim)
    matice = traction.matice_jizdnich_dob(osa.s, z_rail, osa.krivost, osa.body_s, nazvy, je_stanice, nav,
                                          project.vlak, project.linky, lim)

    vz_useky = [float(np.hypot(b[0] - a[0], b[1] - a[1])) for a, b in zip(body_xy[:-1], body_xy[1:])]
    vz = max(sum(vz_useky), 1.0)
    for k in range(n_seg):
        L = osa.body_s[k + 1] - osa.body_s[k]
        d = vz_useky[k]
        if d > 0 and L / d - 1 > nav.max_prodlouzeni_pct / 100 + 0.02:
            varovani.append(f"Úsek {body[k].nazev} → {body[k + 1].nazev} je po vložení oblouků "
                            f"o {100 * (L / d - 1):.1f} % delší než vzdušná čára.")
    # orientační doba výstavby nejdelšího tunelu (ražba ze dvou portálů)
    tun = [u.delka for u in an.objekty if u.typ in (structures.TUNEL,)]
    vystavba = (max(tun) / 1000 / (2 * project.ceny.rychlost_razeni_km_rok) + 1.0) if tun else 0.0
    varianty = [{"varianta": nm, "delka_km": v.osa.delka / 1000, "cena_mld": v.cena_mil / 1000,
                 "demolice": v.demolice, "jizdni_doba_s": v.jizdni_doba_s, "J_mld": v.J / 1000,
                 "vybrana": v is vybrana_varianta} for nm, v in porovnani_var]
    prog(1.0, "Hotovo.")
    return Result(project=project, grid=grid, dem=z, cost=cs, osm=osm, body_xy=body_xy, koridory=koridory, osa=osa,
                  z_teren=z_ter, z_kolej=z_rail, analyza=an, rozpocet=rozp, jizda=jizda, vzdusna_m=vz,
                  vzdusna_useky_m=vz_useky, varovani=varovani, trvani_s=time.time() - t0, omezeni=useky_omez,
                  omezeni_protokol=protokol, zaklad_cena_mil=zaklad.cena_mil, zaklad_demolice=zaklad.demolice,
                  porovnani_vlaku=porovnani, soubeh=useky_soubehu, sleva_soubeh_mil=sleva_soubehu,
                  matice=matice, varianty=varianty, vystavba_tunelu_let=vystavba)


def jizda_pro(r: Result, vlak_nazev: str, linka) -> traction.JizdniDoby:
    """Přepočítá jízdní doby výsledku pro jiný vlak a linku (bez nového návrhu trati)."""
    from .config import VLAKY, Vlak

    p = r.project
    v = (Vlak.z_predvolby(vlak_nazev, pobyt_stanice_s=p.vlak.pobyt_stanice_s, rezerva_pct=p.vlak.rezerva_pct)
         if vlak_nazev in VLAKY else p.vlak)
    if isinstance(linka, str):
        linka = next((li for li in p.linky if li.nazev == linka), None)
    return traction.compute(r.osa.s, r.z_kolej, r.osa.krivost, r.osa.body_s, [b.nazev for b in p.body],
                            [b.je_stanice for b in p.body], p.navrh, v, linka,
                            traction.limity_useku(p.body, r.osa.body_s))


def matice_pro(r: Result, linky) -> list[traction.BunkaMatice]:
    """Matice vlak × linka pro výsledek a (případně upravené) linky."""
    p = r.project
    return traction.matice_jizdnich_dob(r.osa.s, r.z_kolej, r.osa.krivost, r.osa.body_s, [b.nazev for b in p.body],
                                        [b.je_stanice for b in p.body], p.navrh, p.vlak, linky,
                                        traction.limity_useku(p.body, r.osa.body_s))
