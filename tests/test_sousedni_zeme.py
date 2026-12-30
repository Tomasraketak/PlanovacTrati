"""Podpora sousedních zemí ČR (SK, AT, DE, PL): automatická UTM zóna, DEM, OSM, cache budov a exporty."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from shapely.geometry import LineString, Polygon

from planovac import body as body_mod, dem, geo, osm, report, varianty, zdroje
from planovac.config import Bod, Project, TYP_STANICE, VLAKY, Vlak
from planovac.pipeline import run_project

ROOT = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------------------- projekce UTM


def test_automaticka_utm_zona_pro_cr_a_sousedy():
    # ČR → UTM 33N
    assert geo.utm_crs(14.43, 50.08) == "EPSG:32633"          # Praha
    assert geo.utm_crs(16.61, 49.19) == "EPSG:32633"          # Brno
    # Německo & západní Rakousko → UTM 32N (i 31N na západě DE)
    assert geo.utm_crs(11.58, 48.14) == "EPSG:32632"          # Mnichov
    assert geo.utm_crs(8.68, 50.11) == "EPSG:32632"           # Frankfurt
    assert geo.utm_crs(11.40, 47.27) == "EPSG:32632"          # Innsbruck
    assert geo.utm_crs(5.90, 50.77) == "EPSG:32631"           # Cáchy (západní okraj DE)
    # Východní Rakousko & západní Slovensko & západní Polsko → UTM 33N
    assert geo.utm_crs(16.37, 48.21) == "EPSG:32633"          # Vídeň
    assert geo.utm_crs(17.11, 48.15) == "EPSG:32633"          # Bratislava
    assert geo.utm_crs(17.04, 51.11) == "EPSG:32633"          # Vratislav
    # Střední/východní Slovensko & Polsko → UTM 34N (i 35N na východě PL)
    assert geo.utm_crs(21.26, 48.72) == "EPSG:32634"          # Košice
    assert geo.utm_crs(19.95, 50.07) == "EPSG:32634"          # Krakov
    assert geo.utm_crs(21.01, 52.23) == "EPSG:32634"          # Varšava
    assert geo.utm_crs(24.10, 50.80) == "EPSG:32635"          # východní hranice PL

    # Přeshraniční trasy – jedna optimální zóna podle středu
    assert geo.crs_pro_body([14.43, 13.73], [50.08, 51.04]) == "EPSG:32633"   # Praha – Drážďany
    assert geo.crs_pro_body([18.27, 19.02, 19.95], [49.85, 50.26, 50.07]) == "EPSG:32634"  # Ostrava – Krakov
    assert geo.crs_pro_body([11.58, 11.40], [48.14, 47.27]) == "EPSG:32632"   # Mnichov – Innsbruck
    assert geo.crs_pro_body([]) == geo.CRS_METRIC

    assert geo.utm_zona("EPSG:32632") == 32
    assert geo.utm_zona("EPSG:32634") == 34
    assert geo.crs_popis("EPSG:32632") == "UTM 32N (EPSG:32632)"
    assert geo.crs_popis("EPSG:32634") == "UTM 34N (EPSG:32634)"


def test_prevod_souradnic_a_grid_bbox_v_ruznych_zonach():
    for lon, lat, crs in [
        (11.58, 48.14, "EPSG:32632"),  # Mnichov (DE)
        (19.95, 50.07, "EPSG:32634"),  # Krakov (PL)
        (21.26, 48.72, "EPSG:32634"),  # Košice (SK)
        (11.40, 47.27, "EPSG:32632"),  # Innsbruck (AT)
    ]:
        x, y = geo.to_xy(lon, lat, crs=crs)
        lo2, la2 = geo.to_lonlat(x, y, crs=crs)
        assert abs(lo2 - lon) < 1e-6 and abs(la2 - lat) < 1e-6
        g = geo.Grid.from_bounds(x - 5000, y - 5000, x + 5000, y + 5000, 100.0, crs=crs)
        w, s, e, n = g.bbox_lonlat()
        assert w < lon < e and s < lat < n
        assert abs((w + e) / 2 - lon) < 0.01 and abs((s + n) / 2 - lat) < 0.01


# --------------------------------------------------------------------------- DEM v jiných UTM zónách


def test_dem_load_vlastni_geotiff_do_utm32_a_utm34(tmp_path):
    import rasterio
    from rasterio.transform import from_bounds

    for lon, lat, crs, vyska in [
        (11.58, 48.14, "EPSG:32632", 520.0),   # Německo
        (21.26, 48.72, "EPSG:32634", 215.0),   # Slovensko
    ]:
        tif = tmp_path / f"dem_{crs.replace(':', '_')}.tif"
        arr = np.full((40, 40), vyska, dtype=np.float32)
        tr = from_bounds(lon - 0.2, lat - 0.2, lon + 0.2, lat + 0.2, 40, 40)
        with rasterio.open(tif, "w", driver="GTiff", height=40, width=40, count=1,
                           dtype="float32", crs="EPSG:4326", transform=tr) as dst:
            dst.write(arr, 1)
        x, y = geo.to_xy(lon, lat, crs=crs)
        g = geo.Grid.from_bounds(x - 2000, y - 2000, x + 2000, y + 2000, 100.0, crs=crs)
        z = dem.load_dem(g, custom_path=str(tif))
        assert z.shape == g.shape
        assert np.allclose(z, vyska, atol=0.5)


# --------------------------------------------------------------------------- OSM: chráněná území, vodstvo, CRS, cache budov


def test_klasifikace_chranenych_uzemi_sousednich_zemi():
    # Stupeň 1 (NP / NPR)
    assert osm._protect_level({"boundary": "national_park", "name": "Nationalpark Bayerischer Wald"}) == 1
    assert osm._protect_level({"boundary": "protected_area", "protect_class": "2", "name": "Tatrzański Park Narodowy"}) == 1
    assert osm._protect_level({"boundary": "protected_area", "name": "Národný park Vysoké Tatry"}) == 1
    assert osm._protect_level({"boundary": "protected_area", "protect_class": "1a"}) == 1
    # Stupeň 2 (rezervace, přírodní památky, Natura 2000 / FFH / Europaschutzgebiet / CHVÚ)
    assert osm._protect_level({"leisure": "nature_reserve", "name": "NSG Isarauen"}) == 2
    assert osm._protect_level({"boundary": "protected_area", "protect_class": "3", "name": "Naturdenkmal"}) == 2
    assert osm._protect_level({"boundary": "protected_area", "protect_class": "4", "name": "Rezerwat przyrody"}) == 2
    assert osm._protect_level({"boundary": "protected_area", "protect_class": "97", "name": "FFH-Gebiet"}) == 2
    assert osm._protect_level({"boundary": "protected_area", "protection_title": "Europaschutzgebiet"}) == 2
    assert osm._protect_level({"boundary": "protected_area", "name": "CHVÚ Volovské vrchy"}) == 2
    assert osm._protect_level({"boundary": "protected_area", "name": "Obszar Natura 2000 Dolina Wisły"}) == 2
    # Stupeň 3 (CHKO / LSG / Naturpark / Park Krajobrazowy)
    assert osm._protect_level({"boundary": "protected_area", "protect_class": "5", "name": "Landschaftsschutzgebiet"}) == 3
    assert osm._protect_level({"boundary": "protected_area", "protect_class": "5", "name": "Park Krajobrazowy"}) == 3
    assert osm._protect_level({"boundary": "protected_area", "name": "Naturpark Altmühltal"}) == 3


def test_fetch_area_v_utm32_a_riverbank_a_overture_broad_gauge(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANOVAC_DATA", str(tmp_path))

    def fake_overpass(query, fmt="json", progress=None, label="", jen_cache=False):
        if jen_cache:
            raise osm.OverpassError("není v cache")
        if "waterway" in query:
            return {"elements": [
                {"type": "way", "id": 10, "tags": {"waterway": "river", "name": "Isar"},
                 "bounds": {"minlat": 48.10, "minlon": 11.55, "maxlat": 48.15, "maxlon": 11.60},
                 "geometry": [{"lat": 48.10, "lon": 11.55}, {"lat": 48.15, "lon": 11.60}]},
                {"type": "way", "id": 11, "tags": {"waterway": "riverbank", "name": "Isar"},
                 "bounds": {"minlat": 48.11, "minlon": 11.55, "maxlat": 48.12, "maxlon": 11.57},
                 "geometry": [
                     {"lat": 48.11, "lon": 11.55}, {"lat": 48.11, "lon": 11.57},
                     {"lat": 48.12, "lon": 11.57}, {"lat": 48.12, "lon": 11.55},
                     {"lat": 48.11, "lon": 11.55},
                 ]},
            ]}
        if "place" in query:
            return {"elements": [
                {"type": "node", "id": 20, "lat": 48.14, "lon": 11.58, "tags": {"place": "city", "name": "München"}},
            ]}
        return {"elements": []}

    monkeypatch.setattr(osm, "overpass", fake_overpass)
    data = osm.fetch_area((11.50, 48.05, 11.65, 48.20), budovy=False, chranena=False, crs="EPSG:32632")
    assert data.crs == "EPSG:32632"
    assert len(data.reky) == 1 and data.reky[0][0] == "Isar"
    assert len(data.voda_plochy) == 1               # riverbank skončil jako vodní plocha, ne linie řeky
    assert len(data.obce) == 1 and data.obce[0][0] == "München"
    mx, my = geo.to_xy(11.58, 48.14, crs="EPSG:32632")
    assert data.obce[0][2].distance(LineString([(mx, my), (mx + 1, my)])) < 1.0

    # Overture širokorozchodná trať (východní SK / PL) v UTM 34N
    monkeypatch.setattr(zdroje, "geometrie", lambda *a, **k: [
        ({"id": "bg1", "subtype": "rail", "class": "broad_gauge", "names": None},
         LineString([(21.20, 48.70), (21.30, 48.72)])),
    ])
    o_ov = osm.OsmData(crs="EPSG:32634")
    osm._ov_doprava(o_ov, (21.1, 48.6, 21.4, 48.8), None, crs="EPSG:32634")
    assert len(o_ov.zeleznice) == 1
    x0, y0 = o_ov.zeleznice[0].coords[0]
    lo0, la0 = geo.to_lonlat(x0, y0, crs="EPSG:32634")
    assert abs(lo0 - 21.20) < 1e-5 and abs(la0 - 48.70) < 1e-5


def test_budovy_store_wgs84_sdilena_napric_utm_zonami_a_migrace(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANOVAC_DATA", str(tmp_path))

    # 1) Legacy budovy_store.npz v UTM 33N (Praha) -> převede se do WGS84 a funguje i v jiném CRS
    px, py = geo.to_xy(14.43, 50.08, crs="EPSG:32633")
    store = tmp_path / "cache" / "osm" / "budovy_store.npz"
    store.parent.mkdir(parents=True, exist_ok=True)
    # 0.05° dlaždice obsahující (14.43, 50.08) je (14.400, 50.050)
    np.savez(store, body=np.array([[px, py]]), dlazdice=np.array(["14.400,50.050"]))

    stahovano = []

    def fake_overpass(q, fmt="json", progress=None, label="", jen_cache=False):
        if jen_cache:
            raise osm.OverpassError("není v cache")
        stahovano.append(q)
        # vrátí budovu v Mnichově (11.58, 48.14) nebo v Krakově (19.95, 50.07)
        if "48.1" in q:
            return "48.140000\t11.580000\n"
        if "50.05" in q:
            return "50.070000\t19.950000\n"
        return ""

    monkeypatch.setattr(osm, "overpass", fake_overpass)

    # Stáhnout v Mnichově (UTM 32N)
    poly_de = [(11.57, 48.13), (11.59, 48.13), (11.59, 48.15), (11.57, 48.15), (11.57, 48.13)]
    b_de = osm.fetch_buildings_corridor(poly_de, crs="EPSG:32632")
    assert len(b_de) == 1
    lo, la = geo.to_lonlat(b_de[0, 0], b_de[0, 1], crs="EPSG:32632")
    assert abs(lo - 11.58) < 1e-4 and abs(la - 48.14) < 1e-4

    # Stáhnout v Krakově (UTM 34N) do TÉŽE cache
    poly_pl = [(19.94, 50.06), (19.96, 50.06), (19.96, 50.08), (19.94, 50.08), (19.94, 50.06)]
    b_pl = osm.fetch_buildings_corridor(poly_pl, crs="EPSG:32634")
    assert len(b_pl) == 1
    lo2, la2 = geo.to_lonlat(b_pl[0, 0], b_pl[0, 1], crs="EPSG:32634")
    assert abs(lo2 - 19.95) < 1e-4 and abs(la2 - 50.07) < 1e-4

    # Znovu dotázat Krakov, ale tentokrát v UTM 33N -> BEZ síťového volání (z cache!) a přesné souřadnice
    stahovano.clear()
    b_pl_33 = osm.fetch_buildings_corridor(poly_pl, crs="EPSG:32633")
    assert not stahovano
    assert len(b_pl_33) == 1
    lo3, la3 = geo.to_lonlat(b_pl_33[0, 0], b_pl_33[0, 1], crs="EPSG:32633")
    assert abs(lo3 - 19.95) < 1e-4 and abs(la3 - 50.07) < 1e-4

    # A původní migrovaný bod z Prahy (legacy 'body') zůstal v cache zachovaný
    poly_cz = [(14.42, 50.07), (14.44, 50.07), (14.44, 50.09), (14.42, 50.09), (14.42, 50.07)]
    b_cz = osm.fetch_buildings_corridor(poly_cz, crs="EPSG:32633")
    assert not stahovano and len(b_cz) == 1


def test_geocode_a_nejblizsi_obec_sousedni_zeme(tmp_path, monkeypatch):
    monkeypatch.setenv("PLANOVAC_DATA", str(tmp_path))
    volani = []

    class _Resp:
        def __init__(self, data):
            self._d = data

        def raise_for_status(self):
            pass

        def json(self):
            return self._d

    class _Sess:
        def get(self, url, params=None, timeout=None):
            volani.append((url, params))
            if "search" in url:
                return _Resp([{
                    "display_name": "Vídeň, Rakousko",
                    "lat": "48.2082",
                    "lon": "16.3738",
                    "address": {"country_code": "at"},
                }])
            return _Resp({"address": {"borough": "Mitte"}})

    monkeypatch.setattr(osm, "_http_session", lambda: _Sess())
    res = osm.geocode("Vídeň")
    assert len(res) == 1 and res[0]["stat"] == "at"
    assert volani[-1][1]["countrycodes"] == "cz,sk,at,de,pl"

    osm.geocode("München", countrycodes="de")
    assert volani[-1][1]["countrycodes"] == "de"

    assert osm.nejblizsi_obec(52.52, 13.40) == "Mitte"


# --------------------------------------------------------------------------- end-to-end v sousedních zemích


@pytest.mark.parametrize("nazev,body,ocekavane_crs,xcol", [
    (
        "Německo-Rakousko (Mnichov – Rosenheim, UTM 32N)",
        [Bod("Mnichov", 48.140, 11.558, TYP_STANICE), Bod("Rosenheim", 47.856, 12.120, TYP_STANICE)],
        "EPSG:32632",
        "x_utm32",
    ),
    (
        "Polsko-Slovensko (Krakov – Tarnów, UTM 34N)",
        [Bod("Krakov", 50.068, 19.948, TYP_STANICE), Bod("Tarnów", 50.012, 20.985, TYP_STANICE)],
        "EPSG:32634",
        "x_utm34",
    ),
])
def test_pipeline_a_exporty_v_sousednich_zemich(tmp_path, nazev, body, ocekavane_crs, xcol):
    p = Project(nazev=nazev, body=body)
    p.vypocet.demo = True
    p.vypocet.rozliseni_m = 200.0
    p.vypocet.vlakna = 1
    r = run_project(p)

    assert r.grid.crs == ocekavane_crs
    assert r.crs == ocekavane_crs
    assert r.osm.crs == ocekavane_crs

    # Nákladový overlay PNG musí ležet ve správné zemi (ne posunutý do UTM 33N!)
    uri, bounds = report._cost_overlay_png(r)
    assert uri.startswith("data:image/png;base64,")
    south, west = bounds[0]
    north, east = bounds[1]
    for b in body:
        assert west <= b.lon <= east and south <= b.lat <= north

    # GeoJSON, KML, CSV, HTML report, mapa a snímek varianty – všechny souřadnice zpět ve správné zemi
    gj = json.loads(report.to_geojson(r))
    line_coords = [
        c for f in gj["features"]
        if f["geometry"]["type"] == "LineString"
        and not str(f["properties"].get("typ", "")).startswith(("souběh", "snížená", "stanice", "zastávka"))
        for c in f["geometry"]["coordinates"]
    ]
    assert line_coords
    lons_gj = [c[0] for c in line_coords]
    lats_gj = [c[1] for c in line_coords]
    assert abs(lons_gj[0] - body[0].lon) < 0.002 and abs(lats_gj[0] - body[0].lat) < 0.002
    assert abs(lons_gj[-1] - body[-1].lon) < 0.002 and abs(lats_gj[-1] - body[-1].lat) < 0.002

    csv_txt = report.to_csv(r)
    header = csv_txt.splitlines()[0]
    assert xcol in header and ocekavane_crs in csv_txt

    assert ocekavane_crs in report.souhrn_text(r)
    assert ocekavane_crs in report.to_html_report(r)
    assert report.build_map(r, cost_layer=True, fit=False).get_root().render()
    assert "<kml" in report.to_kml(r)

    sn = varianty.vytvor_snimek(r)
    assert abs(sn.latlon[0][1] - body[0].lon) < 0.02
    assert abs(sn.latlon[-1][1] - body[-1].lon) < 0.02


def test_body_pomucky_v_sousednich_zemich():
    # Body v Německu (UTM 32N) i na východním Slovensku (UTM 34N)
    for b_list, lat_mid, lon_mid in [
        ([Bod("Mnichov", 48.14, 11.56), Bod("Augsburg", 48.37, 10.90)], 48.25, 11.23),
        ([Bod("Poprad", 49.06, 20.30), Bod("Košice", 48.72, 21.26)], 48.90, 20.78),
    ]:
        assert body_mod.nejlepsi_pozice(b_list, lat_mid, lon_mid) == 1
        assert body_mod.nejblizsi_bod(b_list, b_list[0].lat + 0.001, b_list[0].lon + 0.001) == 0


def test_profil_se_zapornou_nadmorskou_vyskou():
    # Severní Německo / pobřeží Polska (poldery pod 0 m n. m.)
    p = Project(
        nazev="Poldery sever",
        body=[Bod("Hamburk", 53.55, 10.00), Bod("Brémy", 53.08, 8.81)],
    )
    p.vypocet.demo = True
    p.vypocet.rozliseni_m = 300.0
    p.vypocet.vlakna = 1
    r = run_project(p)
    r.z_teren = r.z_teren - float(r.z_teren.max()) - 2.0
    r.z_kolej = r.z_kolej - float(r.z_kolej.max()) - 1.0
    fig = report.fig_profil(r)
    assert any(tr.fill == "tonexty" for tr in fig.data)


def test_preshranicni_priklady_yaml_a_pkp_vlak():
    for fname in ("priklad_praha_drazdany.yaml", "priklad_ostrava_krakov.yaml"):
        p = Project.load(ROOT / "projekty" / fname)
        assert not p.validate()
        assert Project.from_yaml(p.to_yaml()).to_dict() == p.to_dict()
    assert "Pendolino PKP (ED250, 7 vozů)" in VLAKY
    v = Vlak.z_predvolby("Pendolino PKP (ED250, 7 vozů)")
    assert v.max_rychlost_kmh == 250.0
