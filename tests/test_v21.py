"""v2.1: žádné prudké oblouky u mezilehlých stanic a méně stahování."""
import json
import zlib

import numpy as np
import pytest
from shapely.geometry import LineString, Point, Polygon

from planovac import dem, omezeni, osm, pipeline, zdroje
from planovac.config import NavrhoveParametry, Project
from planovac.horizontal import fit_alignment, vyhlad_osu

RMIN, RPREF = 1900.0, 3000.0


def _nahodna_trat(rng, n):
    """Stanice 9–35 km od sebe a klikaté koridory mezi nimi."""
    p, ang, body = np.zeros(2), rng.uniform(0, 6.28), [np.zeros(2)]
    for _ in range(n - 1):
        ang += rng.normal(0, 0.35)
        p = p + rng.uniform(9000, 35000) * np.array([np.cos(ang), np.sin(ang)])
        body.append(p.copy())
    kor = []
    for a, b in zip(body[:-1], body[1:]):
        L = np.hypot(*(b - a))
        m = int(L / 900) + 2
        t = np.linspace(0, 1, m)
        off = np.cumsum(rng.normal(0, 250, m))
        off -= off[0] + (off[-1] - off[0]) * t
        kor.append(np.outer(1 - t, a) + np.outer(t, b) + np.outer(off, [-(b - a)[1] / L, (b - a)[0] / L]))
    return body, kor


def test_u_stanic_zadny_oblouk_pod_minimem():
    """Dříve měla čtvrtina takových tratí hned za stanicí oblouk o poloměru stovek metrů."""
    rng = np.random.default_rng(1)
    for _ in range(80):
        n = int(rng.integers(3, 6))
        body, kor = _nahodna_trat(rng, n)
        al = fit_alignment(body, [True] * n, kor, RMIN, RPREF, Lp=400.0, tol=150.0, mezi=100.0)
        assert min(p.R for p in al.prvky if p.typ == "oblouk") >= RMIN - 1e-6
        assert LineString(al.xy).is_simple
        for q, s in zip(body, al.body_s):
            assert np.hypot(*(al.xy - q).T).min() < 8
            assert np.allclose(al.krivost[np.abs(al.s - s) <= 185], 0)      # nástupiště v přímé


def test_husty_shluk_prujezdnich_bodu_bez_prudkych_oblouku():
    """Body naklikané po ~150 m s nepřesností desítek metrů: osa je smí minout o pár desítek metrů, stanice protne."""
    body = [np.array(q, float) for q in [(0, 0), (9000, 0), (9150, 25), (9300, -10), (9450, 20), (20000, 0)]]
    st = [True, False, False, False, False, True]
    kor = [np.array([a, b]) for a, b in zip(body[:-1], body[1:])]
    al = fit_alignment(body, st, kor, RMIN, RPREF, Lp=[400.0 if s else 0.0 for s in st], tol=100.0, mezi=100.0)
    assert all(p.R >= RMIN - 1 for p in al.prvky if p.typ == "oblouk")
    assert max(np.hypot(*(al.xy - q).T).min() for q in body) <= 50.0


def test_vyhlazeni_odebere_zbytecne_oblouky():
    body, kor = _nahodna_trat(np.random.default_rng(3), 4)
    al = fit_alignment(body, [True] * 4, kor, RMIN, RPREF, tol=150.0, mezi=100.0)
    hl = vyhlad_osu(al, body, lambda xy: float(np.hypot(*np.diff(xy, axis=0).T).sum()) / 20.0)
    obl = [[p.R for p in o.prvky if p.typ == "oblouk"] for o in (al, hl)]
    assert len(obl[1]) < len(obl[0]) and min(obl[1]) >= RMIN - 1e-6


def test_oblouk_u_konce_nezpomali_rozjizdejici_se_vlak():
    nav = NavrhoveParametry()
    v = [omezeni.rychlost_u_konce(d) for d in (0, 300, 1000)]
    assert v[0] < v[1] < v[2]
    # vlak se zrychlením 0,6 m/s² má 700 m od stanice ~104 km/h; oblouk tam musí dovolit aspoň tolik
    R = omezeni.polomer_pro_rychlost(omezeni.rychlost_u_konce(700), nav)
    assert omezeni.rychlost_pro_polomer(R, nav) >= 3.6 * np.sqrt(2 * 0.6 * 700)


def test_demo_bez_propadu_rychlosti():
    p = Project.load(pipeline.__file__.replace("planovac/pipeline.py", "projekty/demo.yaml")
                     .replace("planovac\\pipeline.py", "projekty\\demo.yaml"))
    p.omezeni.povolit = False
    r = pipeline.run_project(p)
    Rmin = p.navrh.min_polomer()
    for q in r.osa.prvky:
        if q.typ == "oblouk" and 2000 < q.s0 and q.s1 < r.osa.delka - 2000:
            assert q.R >= Rmin - 1


# ------------------------------------------------------------------ stahování

def test_dlazdice_jen_v_oblasti():
    uhlopricka = Polygon([(14.0, 48.0), (14.1, 48.0), (16.0, 49.9), (16.0, 50.0), (15.9, 50.0), (14.0, 48.1)])
    vse = osm.dlazdice((14.0, 48.0, 16.0, 50.0))
    jen = osm.dlazdice_oblasti((14.0, 48.0, 16.0, 50.0), uhlopricka)
    assert len(vse) == 16 and len(jen) < 12 and set(jen) <= set(vse)


def test_oblast_dat_obsahuje_celou_elipsu():
    pts = [(450000.0, 5400000.0), (500000.0, 5440000.0)]
    obl = pipeline._oblast_dat(pts, 1.2, 5000.0)
    import shapely

    for e in pipeline._elipsy(pts, 1.2):
        lo, la = pipeline.to_lonlat(e[:, 0], e[:, 1])
        assert shapely.contains_xy(obl, lo, la).all()


def test_spolecny_dotaz_naplni_cache_vsech_vrstev(monkeypatch):
    prvky = [
        {"type": "way", "id": 1, "tags": {"landuse": "residential"},
         "geometry": [{"lat": 49, "lon": 14.7}, {"lat": 49, "lon": 14.71}, {"lat": 49.01, "lon": 14.71},
                      {"lat": 49, "lon": 14.7}]},
        {"type": "node", "id": 2, "lat": 49.0, "lon": 14.77, "tags": {"place": "town", "name": "Třeboň"}},
        {"type": "way", "id": 3, "tags": {"waterway": "river"}, "geometry": [{"lat": 49, "lon": 14.7}, {"lat": 49, "lon": 14.8}]},
        {"type": "way", "id": 4, "tags": {"railway": "rail"}, "geometry": [{"lat": 49, "lon": 14.7}, {"lat": 49, "lon": 14.8}]},
    ]
    dotazy = []

    class Odpoved:
        status_code = 200
        text = json.dumps({"elements": prvky})

    class Sess:
        def post(self, url, data, timeout):
            dotazy.append(data["data"])
            return Odpoved()

    monkeypatch.setattr(osm, "_http_session", Sess)
    monkeypatch.setattr(osm, "_NEDOSTUPNY_DO", 0.0)
    for _ in range(2):                       # podruhé už vše z cache
        o = osm.fetch_area((14.6, 49.0, 14.9, 49.1), budovy=False)
        assert [len(x) for x in (o.zastavba, o.obce, o.reky, o.zeleznice, o.silnice, o.chranena)] == [1, 1, 1, 1, 0, 0]
        assert len(dotazy) == 1 and not o.varovani


def test_index_overture_cte_jen_soubory_kolem_oblasti(monkeypatch):
    rozl = zdroje._rozlozeni()["buildings_building"]
    klice = [f"soubor{i:04d}" for i in range(len(rozl))]
    cteno = []

    def stat(k):
        cteno.append(k)
        x0, x1, y0, y1 = rozl[int(k[-4:])]
        return [[x0, x1, y0, y1, 1]], 10

    monkeypatch.setattr(zdroje, "_soubory", lambda *a: klice)
    monkeypatch.setattr(zdroje, "_stat_soubor", stat)
    bbox = (14.0, 48.5, 16.0, 50.0)
    idx, _ = zdroje._index("buildings", "building", "test", None, bbox)
    assert 0 < len(cteno) < 30 and set(idx) == set(cteno)
    cteno.clear()
    zdroje._index("buildings", "building", "test", None, bbox)
    assert not cteno                                                   # index je na disku
    # jiné rozložení souborů, než jaké nápověda zná → přečte se celý index
    monkeypatch.setattr(zdroje, "_soubory", lambda *a: klice[:-1])
    zdroje._index("buildings", "building", "jine", None, bbox)
    assert len(cteno) == len(klice) - 1


def test_dekodovani_bloku_vyskoveho_modelu(tmp_path):
    import rasterio
    import tifffile

    a = np.random.default_rng(0).uniform(200, 900, (64, 64)).astype(np.float32)
    f = tmp_path / "a.tif"
    with rasterio.open(f, "w", driver="GTiff", width=64, height=64, count=1, dtype="float32", tiled=True, blockxsize=64,
                       blockysize=64, compress="deflate", predictor=3) as d:
        d.write(a, 1)
    with tifffile.TiffFile(f) as t:
        p = t.pages[0]
        data = f.read_bytes()[p.dataoffsets[0]:p.dataoffsets[0] + p.databytecounts[0]]
    assert np.array_equal(dem._dekoduj_blok(data, 64, 64), a)
    assert zlib.decompress(data)


# --------------------------------------------------------------------------- spolu s podporou sousedních zemí


@pytest.mark.parametrize("a,b", [((11.558, 48.140), (12.120, 47.856)), ((19.948, 50.068), (20.985, 50.012))])
def test_data_se_stahuji_ve_spravne_zemi(a, b):
    """Elipsy se musí převádět ze zóny výpočtu, jinak by se stahovalo území o stovky km vedle."""
    from planovac import geo

    crs = geo.crs_pro_body([a[0], b[0]], [a[1], b[1]])
    assert crs != geo.CRS_METRIC
    pts = [tuple(map(float, geo.to_xy(*p, crs=crs))) for p in (a, b)]
    obl = pipeline._oblast_dat(pts, 1.2, 1000.0, crs)
    assert obl.contains(Point(a)) and obl.contains(Point(b))


def test_spolecny_dotaz_zna_znacky_sousednich_zemi():
    assert osm._vrstvy_prvku({"type": "way", "tags": {"waterway": "riverbank"}}) == {"vodstvo"}
    assert osm._vrstvy_prvku({"type": "relation", "tags": {"waterway": "riverbank"}}) == {"vodstvo"}
    assert osm._vrstvy_prvku({"type": "way", "tags": {"boundary": "national_park"}}) == {"chráněná území"}
