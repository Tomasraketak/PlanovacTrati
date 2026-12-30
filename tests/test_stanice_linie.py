"""Testy pro stanice a zastávky jako reálné linie/oblouky dle předpisů (natočení, oblouk, hloubka/výška)."""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
from shapely.geometry import LineString

from planovac import body as body_mod, horizontal, pipeline, report, stanice
from planovac.config import (
    Bod,
    NavrhoveParametry,
    Project,
    TYP_PRUJEZD,
    TYP_STANICE,
    TYP_ZASTAVKA,
    UMISTENI_AUTO,
    UMISTENI_PODZEMNI,
    UMISTENI_POVRCH,
    UMISTENI_VYVYSENA,
)


def test_predpisove_delky_a_polomery():
    # Zastávka bez zhlaví = 200 m dle ČSN 73 4959 / TSI P5
    n_vrt = NavrhoveParametry(rychlost_kmh=320.0, max_sklon_promile=30.0)
    n_smis = NavrhoveParametry(rychlost_kmh=160.0, max_sklon_promile=12.5)
    n_reg = NavrhoveParametry(rychlost_kmh=120.0, max_sklon_promile=25.0)

    assert stanice.predpisova_delka_m(TYP_ZASTAVKA, n_vrt) == 200.0
    assert stanice.predpisova_delka_m(TYP_STANICE, n_vrt) == 800.0
    assert stanice.predpisova_delka_m(TYP_STANICE, n_smis) == 1100.0
    assert stanice.predpisova_delka_m(TYP_STANICE, n_reg) == 600.0

    # ČSN 73 4959: absolutní min. R = 300 m, u vyšších rychlostí roste s V²
    assert stanice.min_polomer_stanice(50.0, n_vrt) == 300.0
    r120 = stanice.min_polomer_stanice(120.0, n_vrt)
    r160 = stanice.min_polomer_stanice(160.0, n_vrt)
    r200 = stanice.min_polomer_stanice(200.0, n_vrt)
    assert 750.0 <= r120 <= 900.0
    assert r120 < r160 < r200
    assert stanice.doporuceny_polomer_stanice(160.0, n_vrt) >= r160
    # Zpětný výpočet max. rychlosti v oblouku stanice
    assert stanice.max_rychlost_v_oblouku_stanice(r160, n_vrt) >= 155.0
    assert stanice.max_rychlost_v_oblouku_stanice(300.0, n_vrt) <= 80.0


def test_geometrie_prima_a_obloukova_stanice():
    # Přímá stanice 800 m na východ (azimut 90°)
    g_st = stanice.geometrie_stanice_xy((1000.0, 2000.0), 800.0, 90.0)
    assert np.allclose(g_st.p_in, [600.0, 2000.0], atol=1e-6)
    assert np.allclose(g_st.p_out, [1400.0, 2000.0], atol=1e-6)
    assert np.allclose(g_st.t_in, [1.0, 0.0], atol=1e-6)
    assert np.allclose(g_st.t_out, [1.0, 0.0], atol=1e-6)
    assert np.allclose(g_st.krivost, 0.0)

    # Oblouková zastávka 200 m na sever (azimut 0°), oblouk R = 1000 m vlevo (L)
    g_l = stanice.geometrie_stanice_xy((0.0, 0.0), 200.0, 0.0, polomer_m=1000.0, oblouk_smer="L")
    # Křivost +1/1000, vjezd jihovýchodně od středu? Ne: zatáčí vlevo (k západu), takže x(p_out) < 0 a x(p_in) < 0
    assert np.allclose(g_l.krivost, 1.0 / 1000.0)
    assert g_l.p_out[1] > 0 and g_l.p_out[0] < 0
    assert g_l.p_in[1] < 0 and g_l.p_in[0] < 0
    # Tečny na vjezdu/odjezdu svírají úhel L / R = 0.2 rad
    ang = math.acos(float(np.clip(np.dot(g_l.t_in, g_l.t_out), -1.0, 1.0)))
    assert abs(ang - 200.0 / 1000.0) < 1e-6

    # Oblouk vpravo (P) má zápornou křivost a zahýbá na východ (x > 0)
    g_p = stanice.geometrie_stanice_xy((0.0, 0.0), 200.0, 0.0, polomer_m=1000.0, oblouk_smer="P")
    assert np.allclose(g_p.krivost, -1.0 / 1000.0)
    assert g_p.p_out[0] > 0 and g_p.p_in[0] > 0


def test_yaml_validace_a_body_helpers():
    p = Project(
        nazev="Test geometrie stanic",
        body=[
            Bod("Start", 49.0, 14.5, TYP_STANICE, azimut_deg=45.0, delka_m=800.0,
                umisteni=UMISTENI_POVRCH),
            Bod("Zastávka oblouk", 49.1, 14.7, TYP_ZASTAVKA, azimut_deg=85.0, delka_m=200.0,
                polomer_m=1200.0, oblouk_smer="L", umisteni=UMISTENI_PODZEMNI, hloubka_m=25.0),
            Bod("Cíl", 49.2, 14.9, TYP_STANICE, azimut_deg=30.0, delka_m=1100.0,
                polomer_m=2500.0, oblouk_smer="P", umisteni=UMISTENI_VYVYSENA, hloubka_m=12.0),
        ],
    )
    assert not p.validate()
    p2 = Project.from_yaml(p.to_yaml())
    assert p2.body == p.body

    # Neplatný poloměr (< 300 m) a neplatná délka
    p_bad = Project(
        body=[
            Bod("A", 49.0, 14.5, TYP_STANICE, delka_m=30.0),
            Bod("B", 49.2, 14.9, TYP_STANICE, polomer_m=200.0, oblouk_smer="L"),
        ]
    )
    chyby = p_bad.validate()
    assert any("Délka stanice" in c for c in chyby)
    assert any("Poloměr oblouku" in c for c in chyby)

    # Obrácení směru přetočí azimut o 180° a prohodí L <-> P
    rev = body_mod.obrat_smer(p.body)
    assert rev[0].nazev == "Cíl"
    assert rev[0].azimut_deg == 210.0 and rev[0].oblouk_smer == "L"
    assert rev[1].nazev == "Zastávka oblouk"
    assert rev[1].azimut_deg == 265.0 and rev[1].oblouk_smer == "P"
    assert rev[2].azimut_deg == 225.0 and rev[2].oblouk_smer == ""

    # Přepnutí na průjezdní bod vymaže orientaci, délku, oblouk i výšku/hloubku
    prep = body_mod.prepni_typ(p.body, 1, TYP_PRUJEZD)
    assert prep[1].azimut_deg is None
    assert prep[1].delka_m is None
    assert prep[1].polomer_m is None
    assert prep[1].oblouk_smer == ""
    assert prep[1].umisteni == UMISTENI_AUTO and prep[1].hloubka_m is None

    # Přidání s parametry a výběr klikem podél linie stanice
    nove, idx = body_mod.pridej(
        [], 49.0, 14.5, TYP_STANICE,
        umisteni=UMISTENI_PODZEMNI, hloubka_m=30.0,
        azimut_deg=90.0, delka_m=1000.0, polomer_m=2000.0, oblouk_smer="L",
    )
    assert idx == 0 and nove[0].je_podzemni and nove[0].hloubka_m == 30.0 and nove[0].azimut_deg == 90.0
    # Klik 450 m východně od středu leží na linii stanice (vzdálenost k ose ~0 m)
    hit = body_mod.nejblizsi_bod(nove, 49.0, 14.506, max_m=100.0, navrh=NavrhoveParametry())
    assert hit == 0


def test_fit_alignment_natocene_a_obloukove_stanice_hladke():
    # Otestuje různé vzájemné úhly natočení včetně 90° i otočení o 150° proti směru jízdy
    a, b, c = (0.0, 0.0), (12000.0, 1000.0), (24000.0, -500.0)
    kor = [np.array([a, (6000.0, 1500.0), b]), np.array([b, (18000.0, -800.0), c])]
    for az_a, az_b, az_c in (
        (90.0, 90.0, 90.0),     # rovnoběžné
        (0.0, 120.0, 45.0),     # kolmý výjezd + šikmý střed
        (250.0, 75.0, 180.0),   # výjezd proti směru trasy (>105°)
    ):
        g0 = stanice.geometrie_stanice_xy(a, 800.0, az_a, pevna=True)
        g1 = stanice.geometrie_stanice_xy(b, 400.0, az_b, polomer_m=1500.0, oblouk_smer="L", pevna=True)
        g2 = stanice.geometrie_stanice_xy(c, 800.0, az_c, polomer_m=2200.0, oblouk_smer="P", pevna=True)
        al = horizontal.fit_alignment(
            [a, b, c], [True, True, True], kor, 1500.0, 2400.0,
            Lp=[800.0, 400.0, 800.0], tol=100.0, stanice_geom=[g0, g1, g2],
        )
        assert LineString(al.xy).is_simple, f"Smyčka pro azimuty {(az_a, az_b, az_c)}"
        # Osa musí přesně obsahovat středy i konce všech pevných stanic
        for g in (g0, g1, g2):
            for pt in (g.p_in, g.p_mid, g.p_out):
                d = float(np.min(np.hypot(al.xy[:, 0] - pt[0], al.xy[:, 1] - pt[1])))
                assert d < 6.0
        # Ve stanici g1 je přesná křivost +1/1500 a v g2 -1/2200
        i1 = int(np.argmin(np.abs(al.s - al.body_s[1])))
        i2 = int(np.argmin(np.abs(al.s - al.body_s[2])))
        assert abs(al.krivost[i1] - 1.0 / 1500.0) < 1e-6
        assert abs(al.krivost[i2] - (-1.0 / 2200.0)) < 1e-6

        # Tečná spojitost (žádný ostrý zlom mezi kroky po 10 m)
        diffs = np.diff(al.xy, axis=0)
        lens = np.hypot(diffs[:, 0], diffs[:, 1])
        ok_step = lens > 1e-6
        dirs = diffs[ok_step] / lens[ok_step, None]
        dots = np.sum(dirs[:-1] * dirs[1:], axis=1)
        max_deg = float(np.degrees(np.arccos(np.clip(dots, -1.0, 1.0))).max())
        assert max_deg < 6.0, f"Příliš ostrý zlom {max_deg:.1f}° pro {(az_a, az_b, az_c)}"


def test_zlepsi_osu_zachova_pevnou_stanici():
    a, b = (0.0, 0.0), (15000.0, 0.0)
    kor = [np.array([a, (5000.0, 500.0), (10000.0, -500.0), b])]
    g0 = stanice.geometrie_stanice_xy(a, 800.0, 80.0, pevna=True)
    g1 = stanice.geometrie_stanice_xy(b, 800.0, 100.0, polomer_m=2000.0, oblouk_smer="L", pevna=True)
    al = horizontal.fit_alignment([a, b], [True, True], kor, 1500.0, 2400.0, Lp=[800.0, 800.0],
                                  tol=50.0, stanice_geom=[g0, g1])
    # Objektiv tlačí osu k y = 0 (mimo stanice se posune, stanice zůstanou zamčené)
    al2 = horizontal.zlepsi_osu(al, [a, b], lambda xy: float(np.sum(np.abs(xy[:, 1]))))
    assert LineString(al2.xy).is_simple
    for g in (g0, g1):
        for pt in (g.p_in, g.p_mid, g.p_out):
            assert float(np.min(np.hypot(al2.xy[:, 0] - pt[0], al2.xy[:, 1] - pt[1]))) < 1e-3


def test_pipeline_end_to_end_linie_oblouk_a_hloubka():
    demo_path = Path(__file__).resolve().parent.parent / "projekty" / "demo.yaml"
    p = Project.load(demo_path)
    p.vypocet.rozliseni_m = 100.0
    p.vypocet.vlakna = 1
    p.navrh.max_sklon_promile = 25.0
    # Stanice 0: přímá natočená 65°, délka 800 m, povrchová
    p.body[0].azimut_deg = 65.0
    p.body[0].delka_m = 800.0
    p.body[0].umisteni = UMISTENI_POVRCH
    # Stanice 1: zastávka v mírném oblouku R = 1200 m vlevo, natočená 70°, podzemní -24 m
    p.body[1].typ = TYP_ZASTAVKA
    p.body[1].azimut_deg = 70.0
    p.body[1].delka_m = 200.0
    p.body[1].polomer_m = 1200.0
    p.body[1].oblouk_smer = "L"
    p.body[1].umisteni = UMISTENI_PODZEMNI
    p.body[1].hloubka_m = 24.0
    # Stanice 2: stanice v oblouku R = 2500 m vpravo, natočená 55°, vyvýšená +12 m
    p.body[2].azimut_deg = 55.0
    p.body[2].delka_m = 800.0
    p.body[2].polomer_m = 2500.0
    p.body[2].oblouk_smer = "P"
    p.body[2].umisteni = UMISTENI_VYVYSENA
    p.body[2].hloubka_m = 12.0

    assert not p.validate()
    r = pipeline.run_project(p)

    assert LineString(r.osa.xy).is_simple
    # Křivost v zastávce 1 odpovídá R = 1200 m L a rychlostní profil to zohlední
    i1 = int(np.argmin(np.abs(r.osa.s - r.osa.body_s[1])))
    assert abs(r.osa.krivost[i1] - 1.0 / 1200.0) < 1e-6
    assert r.jizda.vlim_kmh[i1] < p.navrh.rychlost_kmh
    # Hloubka/výška ve stanici 1 (−24 m) a stanici 2 (+12 m)
    h1 = float(r.z_kolej[i1] - r.z_teren[i1])
    i2 = int(np.argmin(np.abs(r.osa.s - r.osa.body_s[2])))
    h2 = float(r.z_kolej[i2] - r.z_teren[i2])
    assert abs(h1 - (-24.0)) < 2.0
    assert abs(h2 - 12.0) < 2.0
    assert float(np.max(np.abs(r.sklon_promile()))) <= p.navrh.max_sklon_promile + 0.3

    # Reporty a exporty obsahují délku, geometrii a linie stanic
    ts = report.tab_stanice(r)
    assert "Délka [m]" in ts.columns and "Směr / oblouk" in ts.columns
    assert list(ts["Délka [m]"]) == [800, 200, 800]
    gj = json.loads(report.to_geojson(r))
    st_lines = [f for f in gj["features"] if f["geometry"]["type"] == "LineString" and "osa" in str(f["properties"].get("typ", ""))]
    assert len(st_lines) == 3
    kml = report.to_kml(r)
    assert "(osa)" in kml
    m_html = report.build_map(r, fit=False).get_root().render()
    assert "Stanice a zast" in m_html and "800 m" in m_html
