"""v2.0: podzemní/vyvýšené stanice a zastávky, porovnání variant, GPX/KML import, opravy chyb a optimalizace."""
from __future__ import annotations

import hashlib
import json
import pickle
import queue
import time
from pathlib import Path

import numpy as np
import pytest

from planovac import beh, body as body_mod, costsurface, osm, report, structures, varianty, vertical
from planovac.config import (
    Bod,
    Ceny,
    Koeficienty,
    NavrhoveParametry,
    Project,
    TYP_PRUJEZD,
    TYP_STANICE,
    TYP_ZASTAVKA,
    UMISTENI_AUTO,
    UMISTENI_PODZEMNI,
    UMISTENI_POVRCH,
    UMISTENI_VYVYSENA,
    Vahy,
)
from planovac.geo import Grid
from planovac.osm import OsmData
from planovac.paths import bezpecny_nazev_souboru
from planovac.pipeline import run_project


# --------------------------------------------------------------------------- konfigurace a validace


def test_umisteni_stanic_yaml_a_validace():
    p = Project(
        nazev="Test podzemí",
        body=[
            Bod("Start", 49.0, 14.5, TYP_STANICE, umisteni=UMISTENI_POVRCH),
            Bod("Centrum", 49.1, 14.7, TYP_STANICE, umisteni=UMISTENI_PODZEMNI, hloubka_m=28.0),
            Bod("Zastávka tunel", 49.15, 14.8, TYP_ZASTAVKA, umisteni=UMISTENI_PODZEMNI, hloubka_m=18.0),
            Bod("Mostní", 49.2, 14.9, TYP_STANICE, umisteni=UMISTENI_VYVYSENA, hloubka_m=12.0),
            Bod("Cíl", 49.3, 15.1, TYP_STANICE),
        ],
    )
    assert not p.validate()
    assert p.body[1].je_podzemni and p.body[1].cilova_vyska_rel_m() == -28.0
    assert p.body[2].je_zastavka and p.body[2].je_podzemni and p.body[2].cilova_vyska_rel_m() == -18.0
    assert p.body[3].je_vyvysena and p.body[3].cilova_vyska_rel_m() == 12.0
    assert p.body[0].je_povrchova and p.body[0].cilova_vyska_rel_m() == 0.0
    assert p.body[4].cilova_vyska_rel_m() is None

    # YAML roundtrip
    p2 = Project.from_yaml(p.to_yaml())
    assert p2.body == p.body

    # Zkratka podzemni: true i auto-povýšení při zadání hloubka_m
    d = {
        "body": [
            {"nazev": "A", "lat": 49.0, "lon": 14.5, "podzemni": True},
            {"nazev": "B", "lat": 49.1, "lon": 14.6, "hloubka_m": 32},
            {"nazev": "C", "lat": 49.2, "lon": 14.7},
        ]
    }
    p3 = Project.from_dict(d)
    assert p3.body[0].umisteni == UMISTENI_PODZEMNI and p3.body[0].cilova_vyska_rel_m() == -15.0
    assert p3.body[1].umisteni == UMISTENI_PODZEMNI and p3.body[1].hloubka_m == 32.0
    assert p3.body[2].umisteni == UMISTENI_AUTO and p3.body[2].hloubka_m is None

    # Neplatná hloubka a výška nad limit estakády
    p_bad = Project(
        body=[
            Bod("A", 49.0, 14.5, umisteni=UMISTENI_PODZEMNI, hloubka_m=200.0),
            Bod("B", 49.2, 14.8, umisteni=UMISTENI_VYVYSENA, hloubka_m=70.0),
        ],
        navrh=NavrhoveParametry(vyska_estakady_max_m=50.0),
    )
    chyby = p_bad.validate()
    assert any("Hloubka podzemní" in c for c in chyby)
    assert any("max. výška estakády" in c for c in chyby)


def test_from_yaml_neplatny_yaml_vyhodi_value_error():
    with pytest.raises(ValueError):
        Project.from_yaml("nazev: [neuzavreno")
    with pytest.raises(ValueError):
        Project.from_yaml("- jen seznam\n- ne slovnik\n")


# --------------------------------------------------------------------------- niveleta a stavby


def test_podzemni_a_vyvysena_stanice_profil():
    s = np.arange(0.0, 30001.0, 20.0)
    ter = np.full_like(s, 300.0)
    n = NavrhoveParametry(max_sklon_promile=25.0, max_hloubka_stanice_m=15.0)
    c = Ceny()
    # stanice 1 má vynucenou hloubku 30 m (> globální max_hloubka_stanice_m = 15 m!)
    st_s = [0.0, 10000.0, 20000.0, 30000.0]
    st_info = [
        (400.0, 1.0, UMISTENI_POVRCH, 0.0),
        (400.0, 1.0, UMISTENI_PODZEMNI, -30.0),
        (400.0, 1.0, UMISTENI_VYVYSENA, 12.0),
        (400.0, 1.0, UMISTENI_POVRCH, 0.0),
    ]
    z = vertical.design_profile(
        s, ter, np.zeros(len(s), dtype=bool), np.zeros(len(s)),
        st_s, n, c, stanice_info=st_info,
    )
    h = z - ter
    sklon = np.gradient(z, s) * 1000.0
    # Hloubka/výška ve stanicích a vodorovnost nástupišť
    i1 = np.abs(s - 10000.0) <= 180.0
    i2 = np.abs(s - 20000.0) <= 180.0
    assert abs(float(np.mean(h[i1])) - (-30.0)) < 1.0
    assert float(np.ptp(z[i1])) < 0.2
    assert abs(float(np.mean(h[i2])) - 12.0) < 1.0
    assert float(np.ptp(z[i2])) < 0.2
    # Maximální sklon nepřekročen
    assert float(np.max(np.abs(sklon))) <= n.max_sklon_promile + 0.15

    # Klasifikace staveb: podzemní stanice -30 m musí být TUNEL (ne ZAREZ), vyvýšená +12 m ESTAKADA
    xy = np.column_stack([s, np.zeros_like(s)])
    st_rez = np.zeros(len(s), dtype=np.int8)
    st_rez[np.abs(s - 10000.0) <= 200.0] = vertical.REZIM_PODZEMNI
    st_rez[np.abs(s - 20000.0) <= 200.0] = vertical.REZIM_VYVYSENA
    st_rez[s <= 200.0] = vertical.REZIM_POVRCH
    st_rez[s >= 29800.0] = vertical.REZIM_POVRCH
    an = structures.analyze(
        xy, s, h, np.zeros(len(s), dtype=bool), [], np.zeros(len(s)),
        OsmData(), n, c, stanice_rezim=st_rez,
    )
    idx_10 = int(np.argmin(np.abs(s - 10000.0)))
    idx_20 = int(np.argmin(np.abs(s - 20000.0)))
    assert an.typy[idx_10] == structures.TUNEL
    assert an.typy[idx_20] == structures.ESTAKADA


def test_hloubena_podzemni_zastavka_klasifikace():
    n = NavrhoveParametry(hloubka_tunelu_pod_mestem_m=12.0)
    s = np.arange(0.0, 4001.0, 20.0)
    h = np.full_like(s, -8.0)  # -8 m pod terénem (mělčí než 12 m)
    st_rez = np.zeros(len(s), dtype=np.int8)
    st_rez[np.abs(s - 2000.0) <= 100.0] = vertical.REZIM_PODZEMNI
    typy = structures.classify(
        h, s, np.zeros(len(s), dtype=bool), np.zeros(len(s)), n, Ceny(),
        stanice_rezim=st_rez,
    )
    idx = int(np.argmin(np.abs(s - 2000.0)))
    assert typy[idx] == structures.HLOUBENY


def test_nedosazitelna_hloubka_stanice_respektuje_sklon():
    # Dvě stanice jen 800 m od sebe, požadavek 0 m -> -40 m při sklonu 12,5 ‰ není fyzikálně možný
    s = np.arange(0.0, 2001.0, 20.0)
    ter = np.full_like(s, 300.0)
    n = NavrhoveParametry(max_sklon_promile=12.5)
    st_s = [200.0, 1000.0]
    st_info = [
        (100.0, 1.0, UMISTENI_POVRCH, 0.0),
        (100.0, 1.0, UMISTENI_PODZEMNI, -40.0),
    ]
    z = vertical.design_profile(
        s, ter, np.zeros(len(s), dtype=bool), np.zeros(len(s)),
        st_s, n, Ceny(), stanice_info=st_info,
    )
    sklon = np.gradient(z, s) * 1000.0
    assert np.all(np.isfinite(z))
    assert float(np.max(np.abs(sklon))) <= n.max_sklon_promile + 0.15


# --------------------------------------------------------------------------- end-to-end a porovnání variant


def test_pipeline_podzemni_stanice_a_porovnani_variant():
    demo_path = Path(__file__).resolve().parent.parent / "projekty" / "demo.yaml"
    p_base = Project.load(demo_path)
    p_base.vypocet.rozliseni_m = 100.0
    p_base.vypocet.vlakna = 1
    r_base = run_project(p_base)

    p_podz = Project.load(demo_path)
    p_podz.vypocet.rozliseni_m = 100.0
    p_podz.vypocet.vlakna = 1
    p_podz.body[1].umisteni = UMISTENI_PODZEMNI
    p_podz.body[1].hloubka_m = 25.0
    r_podz = run_project(p_podz)

    # Skutečná hloubka prostřední stanice odpovídá zadání -25 m
    st_s = r_podz.osa.body_s[1]
    idx = int(np.argmin(np.abs(r_podz.osa.s - st_s)))
    h_st = float(r_podz.z_kolej[idx] - r_podz.z_teren[idx])
    assert abs(h_st - (-25.0)) < 2.0
    assert float(np.max(np.abs(r_podz.sklon_promile()))) <= p_podz.navrh.max_sklon_promile + 0.25

    # Reporty, tabulka stanic a exporty
    ts = report.tab_stanice(r_podz)
    assert len(ts) == sum(b.je_stanice for b in p_podz.body)
    assert any("podzemní" in str(v) for v in ts["Nastavení"])
    assert "podzemní" in report.to_geojson(r_podz)
    assert "absolute" in report.to_kml(r_podz)
    assert "Stanice a zastávky" in report.to_html_report(r_podz)
    assert report.build_map(r_podz, fit=False).get_root().render()
    assert len(report.fig_profil(r_podz).data) > 0

    # Porovnání variant (nová funkce v2.0)
    sn1 = varianty.vytvor_snimek(r_base, "Základní povrchová")
    sn2 = varianty.vytvor_snimek(r_podz, "Podzemní −25 m")
    df_por = varianty.tab_porovnani([sn1, sn2], zaklad_idx=0)
    assert len(df_por) == 2
    assert df_por.iloc[0]["Δ cena [mld.]"] == "výchozí"
    assert df_por.iloc[1]["Δ cena [mld.]"] != "výchozí"

    m_html = varianty.mapa_porovnani([sn1, sn2]).get_root().render()
    assert "Základní povrchová" in m_html and "Podzemní" in m_html
    assert len(varianty.fig_profily_porovnani([sn1, sn2]).data) >= 2
    assert len(varianty.fig_ceny_porovnani([sn1, sn2]).data) == 2
    h_por = varianty.porovnani_html([sn1, sn2], zaklad_idx=0)
    assert "Porovnání variant" in h_por and "Základní povrchová" in h_por


# --------------------------------------------------------------------------- opravy chyb a pomocné funkce


def test_bezpecny_nazev_souboru():
    assert bezpecny_nazev_souboru("Trať A/B: 200*?") == "trať_a_b_200"
    assert bezpecny_nazev_souboru("   ...  ") == "projekt"
    assert bezpecny_nazev_souboru("") == "projekt"


def test_obrat_smer_a_prepni_typ():
    body = [
        Bod("A", 49.0, 14.5, TYP_STANICE, max_rychlost_kmh=120.0, umisteni=UMISTENI_PODZEMNI, hloubka_m=20.0),
        Bod("B", 49.1, 14.7, TYP_STANICE, max_rychlost_kmh=80.0),
        Bod("C", 49.2, 14.9, TYP_STANICE, max_rychlost_kmh=None),
    ]
    rev = body_mod.obrat_smer(body)
    assert [b.nazev for b in rev] == ["C", "B", "A"]
    # Úsek C->B odpovídá původnímu B->C (80 km/h), B->A odpovídá A->B (120 km/h), poslední A má None
    assert [b.max_rychlost_kmh for b in rev] == [80.0, 120.0, None]

    # Přepnutí typu: stanice -> zastávka (zachová hloubku) -> průjezdní bod (vymaže podzemní polohu)
    b1 = body_mod.prepni_typ(body, 0)
    assert b1[0].typ == TYP_ZASTAVKA and b1[0].umisteni == UMISTENI_PODZEMNI and b1[0].hloubka_m == 20.0
    b2 = body_mod.prepni_typ(b1, 0)
    assert b2[0].typ == TYP_PRUJEZD and b2[0].umisteni == UMISTENI_AUTO and b2[0].hloubka_m is None


def test_import_gpx_a_kml():
    gpx = b"""<?xml version="1.0" encoding="UTF-8"?>
    <gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">
      <wpt lat="49.00" lon="14.50"><name>Praha</name></wpt>
      <wpt lat="49.20" lon="15.10"><name>Tabor</name></wpt>
      <wpt lat="49.40" lon="15.60"><name>Jihlava</name></wpt>
    </gpx>"""
    body_gpx = body_mod.import_gpx_kml(gpx, "trasa.gpx")
    assert len(body_gpx) == 3
    assert [b.nazev for b in body_gpx] == ["Praha", "Tabor", "Jihlava"]
    assert all(b.typ == TYP_STANICE for b in body_gpx)

    kml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <kml xmlns="http://www.opengis.net/kml/2.2">
      <Document>
        <Placemark><name>Start</name><Point><coordinates>14.5,49.0,0</coordinates></Point></Placemark>
        <Placemark><name>Cil</name><Point><coordinates>15.6,49.4,0</coordinates></Point></Placemark>
      </Document>
    </kml>"""
    body_kml = body_mod.import_gpx_kml(kml, "trasa.kml")
    assert len(body_kml) == 2 and body_kml[0].lat == 49.0 and body_kml[1].lon == 15.6

    with pytest.raises(ValueError):
        body_mod.import_gpx_kml(b"<neplatne xml", "bad.gpx")


def test_beh_uloha_obnov_odcte_frontu_po_skonceni(tmp_path):
    """Regrese: koncová zpráva ('p', ...) před ('ok',) po skončení procesu nesmí hlásit falešný pád."""
    out_file = tmp_path / "vysledek.pkl"
    with out_file.open("wb") as f:
        pickle.dump({"stav": "ok"}, f)

    class _FakeProc:
        exitcode = 0

        def is_alive(self):
            return False

        def join(self, timeout=None):
            pass

    q: queue.Queue = queue.Queue()
    q.put(("p", 0.99, "Dokončuji"))
    q.put(("ok",))

    u = beh.Uloha(proc=_FakeProc(), fronta=q, soubor=str(out_file))
    u.obnov()
    assert u.hotovo is True
    assert u.chyba is None
    assert u.vysledek == {"stav": "ok"}
    assert not out_file.exists()


def test_osm_corrupt_cache_a_endpoint_cooldown(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANOVAC_DATA", str(tmp_path))
    monkeypatch.setattr(osm, "_EP_COOLDOWN", {})
    monkeypatch.setattr(osm, "_EP_POSLEDNI_OK", None)
    monkeypatch.setattr(osm, "_NEDOSTUPNY_DO", 0.0)

    q = "[out:json];node(1);out;"
    key = hashlib.sha1(q.encode("utf-8")).hexdigest()[:20]
    bad_file = tmp_path / "cache" / "osm" / f"{key}.json"
    bad_file.parent.mkdir(parents=True, exist_ok=True)
    bad_file.write_text("{rozbity json", encoding="utf-8")

    class _OkResp:
        status_code = 200
        text = '{"elements": [{"id": 1}]}'

    class _FakeSess:
        def post(self, url, **kw):
            return _OkResp()

    monkeypatch.setattr(osm, "_http_session", lambda: _FakeSess())
    data = osm.overpass(q, fmt="json")
    assert data["elements"] == [{"id": 1}]
    assert json.loads(bad_file.read_text(encoding="utf-8"))["elements"] == [{"id": 1}]

    # Endpoint v cooldownu je odsunut na konec pořadí, poslední úspěšný je první
    osm._EP_COOLDOWN[osm.OVERPASS_ENDPOINTS[0]] = time.time() + 60.0
    osm._EP_POSLEDNI_OK = osm.OVERPASS_ENDPOINTS[1]
    poradi = osm._serad_endpointy()
    assert poradi[0] == osm.OVERPASS_ENDPOINTS[1]
    assert poradi[-1] == osm.OVERPASS_ENDPOINTS[0]


def test_costsurface_vrstvy_cache_shoda():
    Z = np.full((60, 60), 300.0, dtype=np.float32)
    grid = Grid(x0=0.0, y0=6000.0, res=100.0, nrows=60, ncols=60)
    o = OsmData()
    n, v, c, k = NavrhoveParametry(), Vahy(), Ceny(), Koeficienty()
    st = [(500.0, 500.0), (5500.0, 5500.0)]
    cache: dict = {}
    cs1, _ = costsurface.build_cost_surfaces(grid, Z, o, st, n, v, koef=k, ceny=c, vrstvy_cache=cache)
    cs2, _ = costsurface.build_cost_surfaces(grid, Z, o, st, n, v, koef=k, ceny=c, vrstvy_cache=cache)
    cs_fresh, _ = costsurface.build_cost_surfaces(grid, Z, o, st, n, v, koef=k, ceny=c)
    assert np.allclose(cs1.cost, cs_fresh.cost)
    assert np.allclose(cs2.cost, cs_fresh.cost)
