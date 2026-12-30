"""Plánovač tratí – webové GUI (Streamlit).

Spuštění:  streamlit run app.py   (nebo run.bat / run.sh)
"""
from __future__ import annotations

import copy
from dataclasses import replace as dc_replace
import html
import io
import os
import time
import zipfile
from pathlib import Path

import folium
import numpy as np
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components
from streamlit_folium import st_folium

from planovac import __version__, aktualizace, diagnostika
from planovac.config import (
    PravidloOmezeni,
    TYP_PRUJEZD,
    TYP_STANICE,
    TYP_ZASTAVKA,
    TYPY_BODU,
    UMISTENI_AUTO,
    UMISTENI_PODZEMNI,
    UMISTENI_POVRCH,
    UMISTENI_TYPY,
    UMISTENI_VYVYSENA,
    VLAK_VLASTNI,
    VLAKY,
    VYCHOZI_HLOUBKA_PODZEMNI_M,
    VYCHOZI_VYSKA_VYVYSENA_M,
    Bod,
    Linka,
    Project,
)
from planovac.geo import CRS_METRIC, PODPOROVANE_ZEME, VYCHOZI_POHLED_MAPY, crs_popis, crs_pro_body, to_xy
from planovac.paths import OUTPUT_DIR, PROJECTS_DIR, ROOT, bezpecny_nazev_souboru

st.set_page_config(page_title="Plánovač tratí", page_icon="🚄", layout="wide",
                   menu_items={"About": f"Plánovač tratí {__version__} – návrh osy VRT nad výškovým modelem a OSM (ČR i sousední země)."})

diagnostika.zapni_faulthandler()
diagnostika.hlidej_varovani()


@st.cache_resource(show_spinner=False)
def _log_port():
    i = diagnostika.info()
    diagnostika.zapis(f"start {__version__} · Python {i['python']} · Streamlit {i['streamlit']} · {i['os']}")
    return diagnostika.spust_server()


_port = _log_port()
if _port:      # skrytý skript: chyby prohlížeče (např. bílá obrazovka) se zapíšou do data/gui_chyby.log
    if hasattr(st, "iframe"):
        st.iframe(diagnostika.skript(_port), height=1)
    else:  # starší Streamlit
        components.html(diagnostika.skript(_port), height=0)

CSS = """
<style>
.block-container {padding-top: 1.5rem; padding-bottom: 2rem;}
.hero {background: linear-gradient(120deg,#1e3c72 0%,#2a5298 60%,#3a7bd5 100%); color: white;
       padding: 16px 24px; border-radius: 14px; margin-bottom: 14px;}
.hero h1 {color: white; margin: 0; font-size: 1.85rem;}
.hero p {margin: 4px 0 0; opacity: .9;}
div[data-testid="stMetric"] {background: var(--secondary-background-color); border-radius: 12px; padding: 10px 14px;}
div[data-testid="stMetricValue"] {font-size: 1.5rem;}
.small-note {font-size: .85rem; opacity: .78;}
</style>
"""
st.markdown(CSS, unsafe_allow_html=True)


# =============================================================================== stav

def _default_project() -> Project:
    """Výchozí projekt je prázdný – body se přidávají klikáním do mapy (ukázky jsou v seznamu projektů)."""
    return Project(nazev="Nová trať")


def _spocitej_pohled_mapy(body: list[Bod]):
    if not body:
        return list(VYCHOZI_POHLED_MAPY[0]), VYCHOZI_POHLED_MAPY[1], None
    lats = [b.lat for b in body]
    lons = [b.lon for b in body]
    center = [float(np.mean(lats)), float(np.mean(lons))]
    if len(body) >= 2:
        bounds = [[min(lats), min(lons)], [max(lats), max(lons)]]
        span = max(max(lons) - min(lons), (max(lats) - min(lats)) * 1.5, 1e-3)
        zoom = int(np.clip(np.floor(np.log2(360.0 / span * 2.3)), 5, 14))
        return center, zoom, bounds
    return center, 11, None


def _vycentruj_mapu(body: list[Bod]):
    c, z, b = _spocitej_pohled_mapy(body)
    st.session_state.mapa_center = c
    st.session_state.mapa_zoom = z
    st.session_state.mapa_bounds = b
    st.session_state.mapa_ver = st.session_state.get("mapa_ver", 0) + 1


def _init_state():
    ss = st.session_state
    if "projekt" not in ss:
        ss.projekt = _default_project()
    ss.setdefault("vysledek", None)
    ss.setdefault("body_ver", 0)
    ss.setdefault("widget_ver", 0)
    ss.setdefault("mapa_ver", 0)
    ss.setdefault("mapa_center", list(VYCHOZI_POHLED_MAPY[0]))
    ss.setdefault("mapa_zoom", VYCHOZI_POHLED_MAPY[1])
    ss.setdefault("mapa_bounds", None)
    ss.setdefault("hledani", [])
    ss.setdefault("posledni_klik", None)
    ss.setdefault("snimky_variant", [])
    ss.setdefault("auto_porovnani", True)
    ss.setdefault("posledni_ulozene_id", None)
    ss.setdefault("natocit_klikem", False)
    ss.setdefault("pokladani_stred", None)
    ss.setdefault("pokl_2kliky", True)
    ss.setdefault("pokl_delka_rezim", "auto")
    ss.setdefault("pokl_delka_vlastni", 800.0)
    ss.setdefault("pokl_tvar", "")
    ss.setdefault("pokl_rychlost", 160.0)
    ss.setdefault("pokl_polomer_m", 1450.0)
    ss.setdefault("pokl_umisteni", UMISTENI_AUTO)
    ss.setdefault("pokl_hloubka_m", VYCHOZI_HLOUBKA_PODZEMNI_M)
    ss.setdefault("pokl_vyska_m", VYCHOZI_VYSKA_VYVYSENA_M)


def _set_project(p: Project):
    st.session_state.projekt = p
    st.session_state.vysledek = None
    st.session_state.vybrany = None
    st.session_state.presun = False
    st.session_state.natocit_klikem = False
    st.session_state.pokladani_stred = None
    st.session_state.body_ver += 1
    st.session_state.widget_ver += 1
    _vycentruj_mapu(p.body)


def _prejmenuj_v_linkach(stary: str, novy: str):
    if not stary or stary == novy:
        return
    for li in P.linky:
        li.zastavky = [novy if z == stary else z for z in li.zastavky]


_init_state()
P: Project = st.session_state.projekt
WV = st.session_state.widget_ver


def w(obj, attr, label, kind="number", **kw):
    """Widget svázaný s atributem dataclassu (hodnota se rovnou zapíše zpět)."""
    key = f"w{WV}_{type(obj).__name__}_{attr}"
    val = getattr(obj, attr)
    if kind == "slider":
        new = st.slider(label, value=type(kw.get("min_value", val))(val), key=key, **kw)
    elif kind == "check":
        new = st.checkbox(label, value=bool(val), key=key, **kw)
    elif kind == "text":
        new = st.text_input(label, value=str(val), key=key, **kw)
    elif kind == "select":
        opts = kw.pop("options")
        new = st.selectbox(label, opts, index=opts.index(val) if val in opts else 0, key=key, **kw)
    elif isinstance(val, int) and not isinstance(val, bool):
        new = int(st.number_input(label, value=val, key=key, step=1, **kw))
    else:
        new = st.number_input(label, value=float(val), key=key, **kw)
    setattr(obj, attr, new)
    return new


@st.cache_data(ttl=600, show_spinner=False)
def _verze_gitu() -> str:
    return aktualizace.verze_gitu()          # spouští git – nesmí běžet při každém kliku


@st.cache_data(ttl=120, show_spinner=False)
def _cache_mb() -> float:
    return aktualizace.velikost_cache_mb()   # prochází celou cache na disku


def odhad_rastru(P: Project) -> str:
    """Odhad velikosti rastru a paměti podle zadaných bodů a rozlišení."""
    try:
        if len(P.body) < 2:
            return ""
        from planovac.pipeline import _area_bounds

        crs = crs_pro_body([b.lon for b in P.body], [b.lat for b in P.body])
        pts = [to_xy(b.lon, b.lat, crs=crs) for b in P.body]
        x0, y0, x1, y1 = _area_bounds(pts, 1 + P.navrh.max_prodlouzeni_pct / 100.0, P.vypocet.okraj_km * 1000)
        n = (x1 - x0) * (y1 - y0) / P.vypocet.rozliseni_m ** 2 / 1e6
        return (f"📐 Oblast {(x1 - x0) / 1000:.0f} × {(y1 - y0) / 1000:.0f} km → ≈ {n:.1f} mil. buněk, "
                f"paměť ≈ {0.35 * n:.1f} GB · {crs_popis(crs)}"
                + (" ⚠️ nad pojistkou, rozlišení se zhrubí" if n > P.vypocet.max_bunek_mil else ""))
    except Exception:
        return ""


from planovac import beh

_bezi_uloha = beh.aktualni()
_vypocet_bezi = _bezi_uloha is not None and not _bezi_uloha.hotovo

# Předvolby návrhových parametrů pro rychlý start
_PREDVOLBY_TRATI = {
    "VRT 320 km/h (osobní, 30 ‰)": dict(rychlost_kmh=320.0, max_sklon_promile=30.0, max_prodlouzeni_pct=15.0),
    "Rychlá trať 200 km/h (25 ‰)": dict(rychlost_kmh=200.0, max_sklon_promile=25.0, max_prodlouzeni_pct=20.0),
    "Smíšená trať 160 km/h (12,5 ‰)": dict(rychlost_kmh=160.0, max_sklon_promile=12.5, max_prodlouzeni_pct=25.0),
    "Příměstská / metro-VRT 120 km/h (35 ‰)": dict(rychlost_kmh=120.0, max_sklon_promile=35.0, max_prodlouzeni_pct=20.0),
}


# ============================================================================ sidebar

with st.sidebar:
    st.markdown("## 🚄 Plánovač tratí")
    st.caption(f"verze {__version__}")

    with st.expander("📁 Projekt", expanded=True):
        soubory = sorted(PROJECTS_DIR.glob("*.yaml"))
        if soubory:
            vyber = st.selectbox("Uložené projekty", soubory, format_func=lambda p: p.stem)
            if st.button("Načíst projekt", width="stretch"):
                try:
                    _set_project(Project.load(vyber))
                    st.rerun()
                except Exception as e:
                    st.error(f"Projekt nelze načíst: {e}")
        up = st.file_uploader("…nebo nahrát YAML", type=["yaml", "yml"])
        if up is not None and st.button("Načíst nahraný soubor", width="stretch"):
            try:
                _set_project(Project.from_yaml(up.getvalue().decode("utf-8")))
                st.rerun()
            except Exception as e:
                st.error(f"Soubor nelze načíst: {e}")
        P.nazev = st.text_input("Název projektu", P.nazev, key=f"w{WV}_nazev")
        vychozi_soubor = bezpecny_nazev_souboru(P.nazev)
        nazev_souboru = bezpecny_nazev_souboru(
            st.text_input("Uložit jako (projekty/…yaml)", value=vychozi_soubor, key=f"w{WV}_soubor")
        )
        c1, c2 = st.columns(2)
        if c1.button("💾 Uložit", width="stretch"):
            PROJECTS_DIR.mkdir(exist_ok=True)
            P.save(PROJECTS_DIR / f"{nazev_souboru}.yaml")
            st.toast(f"Uloženo do projekty/{nazev_souboru}.yaml", icon="💾")
        c2.download_button("⬇️ YAML", P.to_yaml().encode("utf-8"), file_name=f"{nazev_souboru}.yaml",
                           mime="text/yaml", width="stretch")

    spustit = st.button(
        "⏳ Výpočet běží …" if _vypocet_bezi else "🚀 Navrhnout trať",
        type="primary",
        width="stretch",
        disabled=_vypocet_bezi,
    )

    with st.expander("⚙️ Návrhové parametry", expanded=True):
        n = P.navrh
        pr_col1, pr_col2 = st.columns([3, 1])
        predvolba = pr_col1.selectbox(
            "Rychlá předvolba",
            ["— vlastní —"] + list(_PREDVOLBY_TRATI),
            label_visibility="collapsed",
            key=f"w{WV}_predvolba_trati",
        )
        if pr_col2.button("Použít", width="stretch", disabled=predvolba not in _PREDVOLBY_TRATI,
                          help="Nastaví rychlost, max. sklon a povolené prodloužení podle zvoleného typu trati"):
            for attr, val in _PREDVOLBY_TRATI[predvolba].items():
                setattr(n, attr, val)
            st.session_state.widget_ver += 1
            st.rerun()
        w(n, "rychlost_kmh", "Návrhová rychlost [km/h]", "slider", min_value=80.0, max_value=360.0, step=10.0, format="%.0f")
        w(n, "max_sklon_promile", "Max. podélný sklon [‰]", "slider", min_value=5.0, max_value=40.0, step=0.5, format="%.1f",
          help="VRT pro osobní dopravu běžně 25–35 ‰, smíšený provoz 12,5–18 ‰.")
        w(n, "max_prodlouzeni_pct", "Max. prodloužení proti vzdušné čáře [%]", "slider", min_value=1.0,
          max_value=60.0, step=1.0, format="%.0f", help="Platí pro každý úsek mezi sousedními body trasy.")
        st.caption(f"➡️ min. poloměr oblouku **{n.min_polomer():,.0f} m**, doporučený "
                   f"**{n.doporuceny_polomer():,.0f} m**".replace(",", " "))
        with st.popover("Pokročilé", width="stretch"):
            w(n, "max_sklon_stanice_promile", "Max. sklon ve stanici [‰]", min_value=0.0, max_value=10.0, step=0.5)
            w(n, "delka_nastupiste_m", "Délka nástupiště (přímá, vodorovná) [m]", min_value=0.0, max_value=1000.0, step=50.0)
            w(n, "prevyseni_mm", "Převýšení D [mm]", min_value=0.0, max_value=180.0, step=5.0)
            w(n, "nedostatek_prevyseni_mm", "Nedostatek převýšení I [mm]", min_value=0.0, max_value=180.0, step=5.0)
            w(n, "vyska_nasypu_max_m", "Max. výška násypu [m]", min_value=3.0, max_value=40.0, step=1.0)
            w(n, "hloubka_zarezu_max_m", "Max. hloubka zářezu [m]", min_value=3.0, max_value=40.0, step=1.0)
            w(n, "vyska_estakady_min_m", "Estakáda od výšky [m]", min_value=3.0, max_value=30.0, step=1.0)
            w(n, "vyska_estakady_max_m", "Max. výška estakády / mostu [m] (0 = bez omezení)", min_value=0.0,
              max_value=150.0, step=5.0, help="Výška nivelety nad terénem. Vyšší estakádu program nepostaví – údolí "
              "obejde, přejde násypem nebo zvolí jinou niveletu.")
            w(n, "hloubka_tunelu_min_m", "Ražený tunel od hloubky [m]", min_value=5.0, max_value=40.0, step=1.0)
            w(n, "min_delka_tunelu_m", "Min. délka raženého tunelu [m]", min_value=0.0, max_value=2000.0, step=50.0)
            w(n, "zona_stanice_m", "Menší oblouky do vzdálenosti od koncové stanice [m] (0 = vypnuto)", min_value=0.0,
              max_value=5000.0, step=100.0, help="U první a poslední stanice se vlak rozjíždí a brzdí, takže "
              "tam oblouk smí být menší – ale jen tak, aby rozjíždějící se vlak nezpomalil. U mezilehlých stanic "
              "platí vždy plný poloměr (projíždějí tudy expresy). Použije se, jen když varianta vyjde lépe.")
            w(n, "rychlost_u_stanice_kmh", "…nejméně však pro rychlost [km/h]", min_value=30.0, max_value=200.0, step=10.0)
            w(n, "polomer_stanice_m", "Okruh kolem stanice bez penalizace zástavby [m]", min_value=0.0,
              max_value=6000.0, step=250.0)

    with st.expander("🚆 Vlak a jízdní doby"):
        t = P.vlak
        moznosti = list(VLAKY) + [VLAK_VLASTNI]
        akt = t.nazev if t.nazev in VLAKY else VLAK_VLASTNI
        volba = st.selectbox("Vlak", moznosti, index=moznosti.index(akt), key=f"w{WV}_vlak_volba",
                             help="Předvolby mají orientační reálné parametry (výkon, hmotnost, zrychlení, brzdění). "
                                  "Jízdní doby všech vlaků uvidíte po výpočtu na kartě ⏱️ Jízdní doby.")
        if volba != akt:
            if volba == VLAK_VLASTNI:
                t.nazev = "Vlastní vlak"
            else:
                t.nastav_predvolbu(volba)
            st.session_state.widget_ver += 1
            st.rerun()
        if volba == VLAK_VLASTNI:
            w(t, "nazev", "Název vozidla", "text")
        w(t, "pobyt_stanice_s", "Pobyt v zastávce [s]", min_value=0.0, max_value=900.0, step=10.0)
        w(t, "rezerva_pct", "Přirážka k jízdní době [%]", min_value=0.0, max_value=30.0, step=1.0)
        with st.popover("Parametry vozidla", width="stretch"):
            st.caption("Změnou parametru se z předvolby stane vlastní vlak.")
            puvodni = {k: getattr(t, k) for k in VLAKY.get(t.nazev, {})}
            w(t, "hmotnost_t", "Hmotnost [t]", min_value=50.0, step=10.0)
            w(t, "vykon_kw", "Výkon [kW]", min_value=500.0, step=100.0)
            w(t, "max_tazna_sila_kn", "Max. tažná síla [kN]", min_value=50.0, step=10.0)
            w(t, "max_rychlost_kmh", "Max. rychlost vozidla [km/h]", min_value=60.0, step=10.0)
            w(t, "max_zrychleni_ms2", "Max. zrychlení [m/s²]", min_value=0.1, max_value=2.0, step=0.05)
            w(t, "brzdne_zpomaleni_ms2", "Provozní brzdění [m/s²]", min_value=0.1, max_value=2.0, step=0.05)
            w(t, "nedostatek_prevyseni_mm", "Nedostatek převýšení [mm] (0 = podle trati)", min_value=0.0,
              max_value=300.0, step=10.0, help="Naklápěcí vlaky (Pendolino) až 270 mm – projedou oblouky rychleji.")
            w(t, "odpor_a_kn", "Odpor A [kN]", min_value=0.0, step=0.1, format="%.2f")
            w(t, "odpor_b_kn", "Odpor B [kN/(km/h)]", min_value=0.0, step=0.001, format="%.4f")
            w(t, "odpor_c_kn", "Odpor C [kN/(km/h)²]", min_value=0.0, step=0.00001, format="%.5f")
            if puvodni and any(abs(getattr(t, k) - v) > 1e-9 for k, v in puvodni.items()):
                t.nazev = f"{t.nazev} (upraveno)"
                st.session_state.widget_ver += 1
                st.rerun()

    with st.expander("🚉 Linky – kde vlaky zastavují"):
        stanice_nazvy = [b.nazev for b in P.body if b.je_stanice]
        st.caption("První a poslední stanice jsou vždy. Jízdní doby všech linek uvidíte na kartě ⏱️ Jízdní doby.")
        smazat = None
        for i, li in enumerate(P.linky):
            with st.container(border=True):
                li.nazev = st.text_input("Název linky", li.nazev, key=f"w{WV}_linka_n{i}")
                li.vsechny = st.checkbox("Zastavuje ve všech stanicích", li.vsechny, key=f"w{WV}_linka_v{i}")
                if not li.vsechny:
                    mezilehle = list(dict.fromkeys(stanice_nazvy[1:-1]))
                    li.zastavky = st.multiselect("Zastavuje v (prázdné = expres bez zastavení)", mezilehle,
                                                 default=[z for z in li.zastavky if z in mezilehle],
                                                 key=f"w{WV}_linka_z{i}")
                if st.button("🗑️ Odebrat linku", key=f"w{WV}_linka_x{i}", disabled=len(P.linky) <= 1):
                    smazat = i
        if smazat is not None:
            P.linky.pop(smazat)
            st.session_state.widget_ver += 1
            st.rerun()
        if st.button("➕ Přidat linku", width="stretch"):
            P.linky.append(Linka(f"Linka {len(P.linky) + 1}", []))
            st.session_state.widget_ver += 1
            st.rerun()

    with st.expander("🖥️ Výpočet a data"):
        vy = P.vypocet
        w(vy, "rozliseni_m", "Rozlišení rastru [m]", "select", options=[100.0, 75.0, 50.0, 35.0, 25.0, 20.0, 15.0, 10.0],
          help="100 m = rychlý náhled, 50 m = rychlý výpočet, 20 m = doporučeno (detail), 10–15 m = vyžaduje hodně RAM")
        w(vy, "vlakna", "Počet vláken (0 = všechna)", min_value=0, max_value=64,
          help="Koridory úseků a zkoušky úseků se sníženou rychlostí běží souběžně.")
        w(vy, "max_bunek_mil", "Pojistka velikosti rastru [mil. buněk]", min_value=5.0, max_value=300.0, step=5.0,
          help="Větší rastr se automaticky zhrubí. Hrubý odhad paměti: ~0,35 GB na 1 mil. buněk.")
        w(vy, "demo", "Demo režim (syntetický terén, bez internetu)", "check")
        w(vy, "stahovat_budovy", "Stahovat budovy v celé oblasti (velmi pomalé)", "check",
          help="Vypnuto: budovy se stáhnou v pásu 1,2 km kolem první varianty trasy a návrh se zopakuje – "
               "rychlejší a obvykle stejně dobré.")
        w(vy, "zdroj_dat", "Zdroj dat", "select", options=["auto", "overpass", "overture"],
          format_func={"auto": "Automaticky (Overpass → Overture Maps)", "overpass": "Jen Overpass (OSM)",
                       "overture": "Jen Overture Maps"}.get,
          help="Overpass bývá přetížený – v automatickém režimu se při jeho výpadku data načtou z Overture Maps "
               "(budovy, silnice, železnice, voda, zástavba, sídla). Chráněná území má jen Overpass.")
        w(vy, "zpresneni_osy", "Zpřesnit osu kolem budov (odtlačit od domů)", "check",
          help="Po vložení oblouků lokálně posune vrcholy osy tak, aby zasáhla méně budov.")
        w(vy, "chranena_uzemi", "Stahovat chráněná území", "check")
        w(vy, "okraj_km", "Okraj oblasti [km]", min_value=0.0, max_value=30.0, step=1.0)
        w(vy, "tolerance_zjednoduseni_m", "Tolerance zjednodušení osy [m]", min_value=20.0, max_value=1000.0, step=10.0)
        w(vy, "vlastni_dem", "Vlastní DEM (cesta ke GeoTIFF, nepovinné)", "text",
          help="GeoTIFF v libovolné projekci (např. DMR 5G ČÚZK, DMR 5.0 SK, DGM DE, ALS AT, NMT PL). "
               "Prázdné = automaticky Copernicus DEM GLO-30.")

    st.caption(odhad_rastru(P))

    with st.expander("⚙️ Aplikace"):
        gv = _verze_gitu()
        st.caption(f"Verze {__version__}" + (f" ({gv})" if gv else ""))
        if st.button("🔍 Zkontrolovat aktualizace", width="stretch"):
            with st.spinner("Kontaktuji GitHub …"):
                st.session_state.akt_stav = aktualizace.zkontroluj()
        stav = st.session_state.get("akt_stav")
        if stav:
            n_akt, popis = stav
            (st.success if n_akt == 0 else st.info if n_akt else st.warning)(popis)
            if n_akt:
                if st.button("⬇️ Aktualizovat a restartovat", type="primary", width="stretch"):
                    with st.spinner("Stahuji novou verzi a knihovny …"):
                        ok, protokol = aktualizace.aktualizuj()
                    if ok:
                        st.session_state.pop("akt_stav", None)
                        st.success("Hotovo – restartuji aplikaci, stránka se za chvíli obnoví.")
                        time.sleep(1.5)
                        aktualizace.restartuj()
                    else:
                        st.error(protokol)
        c1, c2 = st.columns(2)
        if c1.button("🔄 Restartovat", width="stretch", help="Znovu načte program (např. po ruční změně souborů)."):
            st.info("Restartuji …")
            time.sleep(1)
            aktualizace.restartuj()
        if c2.button("⏻ Ukončit", width="stretch", help="Zastaví program; okno prohlížeče pak můžete zavřít."):
            st.warning("Program byl ukončen, toto okno můžete zavřít.")
            time.sleep(1)
            aktualizace.ukonci()
        mb = _cache_mb()
        if st.button(f"🗑️ Smazat stažená data ({mb:.0f} MB)", width="stretch",
                     help="Smaže cache OSM/Overture/DEM; příští výpočet je stáhne znovu."):
            st.success(f"Uvolněno {aktualizace.smaz_cache():.0f} MB.")
            _cache_mb.clear()
        with st.expander("🩺 Diagnostika"):
            info_d = diagnostika.info()
            st.caption(f"Python {info_d['python']} · Streamlit {info_d['streamlit']} · {info_d['os']}")
            chyby = diagnostika.posledni_chyby()
            st.code(chyby or "Žádné zaznamenané chyby.", language="text")
            st.download_button("⬇️ Stáhnout diagnostiku (.zip)", diagnostika.zip_diagnostiky(), "diagnostika.zip",
                               width="stretch", help="Pošlete při hlášení problému (bílá obrazovka apod.).")
        if st.button("📂 Otevřít složku výstupů", width="stretch", help="Funguje při lokálním běhu."):
            if not aktualizace.otevri_slozku(OUTPUT_DIR):
                st.info(f"Složka výstupů: {OUTPUT_DIR}")
    st.markdown('<p class="small-note">Data: Copernicus DEM GLO-30, © OpenStreetMap. '
                'Výsledky jsou orientační studie.</p>', unsafe_allow_html=True)


def koeficienty_tab():
    """Podstránka se všemi koeficienty, cenami a váhami optimalizace."""
    st.markdown("Všechny koeficienty výpočtu na jednom místě. Změny se projeví při dalším stisknutí "
                "**🚀 Navrhnout trať**.")
    c1, c2 = st.columns([4, 1])
    if c2.button("↩️ Obnovit výchozí", width="stretch", help="Vrátí váhy, ceny, koeficienty, souběh i úseky "
                                                              "se sníženou rychlostí na výchozí hodnoty"):
        from planovac.config import Ceny, Koeficienty, Omezeni, Soubeh, Vahy

        P.vahy, P.ceny, P.koef, P.omezeni, P.soubeh = Vahy(), Ceny(), Koeficienty(), Omezeni(), Soubeh()
        st.session_state.widget_ver += 1
        st.rerun()
    with st.expander("⏱️ Čas, tunely a demolice", expanded=True):
        v, c, n = P.vahy, P.ceny, P.navrh
        a, b = st.columns(2)
        with a:
            w(v, "hodnota_casu_mil_min", "Hodnota 1 minuty jízdní doby [mil. Kč/min]", min_value=0.0, max_value=5000.0,
              step=50.0, help="Kolik se vyplatí zaplatit za zkrácení jízdní doby o minutu. Rozhoduje obchvat × tunel "
                              "pod městem i úseky se sníženou rychlostí. Do rozpočtu se nezapočítává.")
            w(v, "tunel_pod_mestem", "Zvažovat tunel pod městem místo obchvatu", "check")
            w(v, "penalizace_demolice_mil", "Penalizace zbourání domu [mil. Kč/dům]", min_value=0.0, max_value=500.0,
              step=5.0, help="Přičte se k ceně výkupu jen při hledání trasy (do rozpočtu se nezapočítá). "
                             "Násobí se posuvníkem „Nebourat domy“.")
            w(c, "zastavba_prirazka_mil_km", "Příplatek za vedení po povrchu zástavbou [mil. Kč/km]", min_value=0.0,
              step=100.0)
            w(c, "rychlost_razeni_km_rok", "Postup ražby na jednu čelbu [km/rok]", min_value=0.1, max_value=3.0,
              step=0.1, help="Jen orientační odhad doby výstavby nejdelšího tunelu.")
        with b:
            w(n, "hloubka_tunelu_pod_mestem_m", "Hloubka nivelety pod ulicemi u tunelu pod zástavbou [m]",
              min_value=5.0, max_value=40.0, step=1.0)
            w(n, "max_hloubka_stanice_m", "Auto-stanice smí být až [m] pod terénem", min_value=0.0, max_value=60.0, step=1.0,
              help="Platí pro stanice v režimu „auto“. U konkrétní stanice/zastávky můžete nastavit libovolnou "
                   "hloubku (3–150 m) přímo na kartě Trasa a zastávky.")
            w(c, "podzemni_stanice_mil_m", "Podzemní stanice – příplatek za metr hloubky [mil. Kč]", min_value=0.0,
              step=5.0)
            w(c, "zastavka_mil", "Malá zastávka [mil. Kč]", min_value=0.0, step=25.0)
            w(n, "delka_nastupiste_zastavky_m", "Nástupiště zastávky (přímá, vodorovná) [m]", min_value=50.0,
              max_value=600.0, step=25.0)
            w(n, "polomer_zastavky_m", "Okruh kolem zastávky bez penalizace zástavby [m]", min_value=0.0,
              max_value=4000.0, step=100.0)
    k = P.koef
    with st.expander("🗺️ Nákladová mapa (relativní penalizace za metr, 1 = otevřená krajina)"):
        a, b, c3 = st.columns(3)
        with a:
            st.markdown("**Zástavba a budovy**")
            w(k, "pen_zastavba_uvnitr", "Uvnitř zástavby", min_value=0.0, step=1.0)
            w(k, "pen_zastavba_pas", "Pás 300 m kolem zástavby", min_value=0.0, step=0.5)
            w(k, "pen_budovy", "Hustota budov (samoty, chaty)", min_value=0.0, step=0.5)
            w(k, "pen_budovy_u_stanic", "Penalizace budov v okruhu stanic (0–1)", min_value=0.0, max_value=1.0, step=0.1,
              help="1 = i u stanic se domům vyhýbáme stejně jako jinde (doporučeno); 0 = v okruhu stanice se domy "
                   "nepenalizují (trať smí do města bourat).")
            w(k, "demolice_nasobek", "Zpřesnění osy: váha demolice (×)", min_value=0.0, max_value=20.0, step=0.5,
              help="Po vložení oblouků se vrcholy osy lokálně posouvají, aby se osa vyhnula domům. Čím vyšší váha, "
                   "tím víc se osa domům vyhýbá (i za cenu delší či dražší trati).")
            w(k, "demolice_polomer_m", "Zpřesnění osy: zasažená budova do [m] od osy", min_value=5.0, max_value=60.0,
              step=1.0)
            w(k, "tunel_ekvivalent", "Tunel pod městem – ekvivalent (0 = z cen)", min_value=0.0, step=0.5)
            w(k, "tunel_min_sirka_mesta_m", "Min. šířka města pro tunel [m]", min_value=100.0, step=50.0)
        with b:
            st.markdown("**Terén a voda**")
            w(k, "pen_teren_sklon", "Strmý terén", min_value=0.0, step=0.1)
            w(k, "pen_teren_relief", "Členitost (převýšení v okně 600 m)", min_value=0.0, step=0.1)
            w(k, "pen_voda", "Vodní plocha", min_value=0.0, step=0.5)
            w(k, "pen_reka", "Vodní tok", min_value=0.0, step=0.1)
        with c3:
            st.markdown("**Chráněná území a souběh**")
            w(k, "pen_chranena_np", "NP, NPR", min_value=0.0, step=0.5)
            w(k, "pen_chranena_rez", "Rezervace, Natura 2000", min_value=0.0, step=0.5)
            w(k, "pen_chranena_chko", "CHKO / přírodní park a ostatní", min_value=0.0, step=0.1)
            w(k, "pen_soubeh_koleje_zbytek", "Penalizace podél stávající koleje (podíl)", min_value=0.0,
              max_value=1.0, step=0.05)

    with st.expander("⚖️ Priority optimalizace", expanded=True):
        st.caption("1 = výchozí důležitost, 0 = ignorovat, 5 = velmi důležité")
        v = P.vahy
        w(v, "obce", "🏘️ Vyhýbat se obcím bez zastávky", "slider", min_value=0.0, max_value=5.0, step=0.25, format="%.2f")
        w(v, "budovy", "🏠 Nebourat domy (samoty, chaty)", "slider", min_value=0.0, max_value=5.0, step=0.25, format="%.2f")
        w(v, "teren", "⛰️ Šetřit tunely, estakády a zemní práce", "slider", min_value=0.0, max_value=5.0, step=0.25, format="%.2f")
        w(v, "voda", "🌊 Vyhýbat se vodním plochám", "slider", min_value=0.0, max_value=5.0, step=0.25, format="%.2f")
        w(v, "chranena_uzemi", "🌲 Šetřit chráněná území", "slider", min_value=0.0, max_value=5.0, step=0.25, format="%.2f")
        w(v, "delka", "📏 Co nejkratší trasa", "slider", min_value=0.1, max_value=5.0, step=0.1, format="%.1f")

    with st.expander("💰 Jednotkové ceny"):
        c = P.ceny
        st.caption("mil. Kč, není-li uvedeno jinak (cenová úroveň ~2025)")
        w(c, "trat_zaklad_mil_km", "Svršek + spodek [mil./km]", min_value=0.0, step=10.0)
        w(c, "technologie_mil_km", "Trakce + zabezpečení [mil./km]", min_value=0.0, step=10.0)
        w(c, "tunel_mil_km", "Ražený tunel [mil./km]", min_value=0.0, step=50.0)
        w(c, "portal_mil", "Portály tunelu [mil./tunel]", min_value=0.0, step=10.0)
        w(c, "hloubeny_tunel_mil_km", "Hloubený tunel [mil./km]", min_value=0.0, step=50.0)
        w(c, "estakada_mil_km", "Estakáda [mil./km]", min_value=0.0, step=25.0)
        w(c, "estakada_vyska_zaklad_m", "Estakáda/most: základní cena do výšky [m]", min_value=0.0, step=5.0)
        w(c, "estakada_prirazka_pct_m", "Estakáda/most: přirážka za každý metr nad tím [%]", min_value=0.0, step=0.5)
        w(c, "most_mil_km", "Most přes vodu [mil./km]", min_value=0.0, step=25.0)
        w(c, "nasyp_kc_m3", "Násyp [Kč/m³]", min_value=0.0, step=25.0)
        w(c, "vykop_kc_m3", "Výkop [Kč/m³]", min_value=0.0, step=25.0)
        w(c, "krizeni_silnice_mil", "Křížení silnice [mil./ks]", min_value=0.0, step=5.0)
        w(c, "krizeni_zeleznice_mil", "Křížení železnice [mil./ks]", min_value=0.0, step=5.0)
        w(c, "stanice_mil", "Mezilehlá stanice [mil.]", min_value=0.0, step=50.0)
        w(c, "koncova_stanice_mil", "Koncová stanice / uzel [mil.]", min_value=0.0, step=100.0)
        w(c, "demolice_mil_budova", "Výkup + demolice budovy [mil./ks]", min_value=0.0, step=0.5)
        w(c, "pozemky_kc_m2", "Pozemky [Kč/m²]", min_value=0.0, step=25.0)
        w(c, "projekt_pct", "Projekce a inženýring [%]", min_value=0.0, max_value=50.0, step=1.0)
        w(c, "rezerva_pct", "Rezerva [%]", min_value=0.0, max_value=100.0, step=5.0)

    with st.expander("🐢 Úseky se sníženou rychlostí"):
        o = P.omezeni
        st.caption("Optimalizace smí na krátkých úsecích snížit rychlost (menší oblouky), když tím výrazně "
                   "ušetří nebo zachrání domy. Pravidel může být libovolně mnoho – každý řádek v tabulce: "
                   "do jaké délky, na jakou nejnižší rychlost, kolikrát a při jaké úspoře se použije.")
        w(o, "povolit", "Povolit úseky se sníženou rychlostí", "check")
        w(o, "max_pocet", "Max. počet úseků celkem (všechna pravidla)", min_value=0, max_value=30)
        radky = pd.DataFrame([{"Aktivní": r.aktivni, "Název": r.nazev, "Max. délka [m]": r.max_delka_m,
                               "Nejnižší rychlost [km/h]": r.min_rychlost_kmh, "Max. počet": r.max_pocet,
                               "Úspora ≥ [mil. Kč]": r.min_uspora_mil, "…nebo zachrání ≥ [domů]": r.min_uspora_demolic}
                              for r in o.pravidla])
        ed = st.data_editor(
            radky, num_rows="dynamic", hide_index=True, width="stretch", key=f"w{WV}_pravidla_omezeni",
            column_config={
                "Aktivní": st.column_config.CheckboxColumn(default=True),
                "Název": st.column_config.TextColumn(default="Nové pravidlo"),
                "Max. délka [m]": st.column_config.NumberColumn(min_value=100, max_value=20000, step=100, default=2000),
                "Nejnižší rychlost [km/h]": st.column_config.NumberColumn(min_value=40, max_value=300, step=5, default=80),
                "Max. počet": st.column_config.NumberColumn(min_value=0, max_value=30, step=1, default=2),
                "Úspora ≥ [mil. Kč]": st.column_config.NumberColumn(min_value=0, step=50, default=500),
                "…nebo zachrání ≥ [domů]": st.column_config.NumberColumn(min_value=0, max_value=1000, step=1, default=10),
            })
        nova = []
        for _, rw in ed.iterrows():
            try:
                nova.append(PravidloOmezeni(
                    str(rw["Název"] or "Pravidlo"), bool(rw["Aktivní"]) if not pd.isna(rw["Aktivní"]) else True,
                    float(rw["Max. délka [m]"]), float(rw["Nejnižší rychlost [km/h]"]), int(rw["Max. počet"]),
                    float(rw["Úspora ≥ [mil. Kč]"]), int(rw["…nebo zachrání ≥ [domů]"])))
            except (TypeError, ValueError):
                continue                      # nedokončený řádek
        o.pravidla = nova
        st.caption("Příklad: „do 2 km až 80 km/h, jen když to ušetří ≥ 500 mil. Kč nebo zachrání ≥ 10 domů“. "
                   "Rychlost nikdy neklesne pod nejnižší hodnotu pravidla; nikdy nepřibude žádná demolice.")

    with st.expander("🛤️ Souběh se stávající tratí a silnicí"):
        sb = P.soubeh
        st.caption("Kde nová trať vede těsně podél stávající koleje nebo hlavní silnice, je stavba levnější.")
        w(sb, "povolit", "Počítat se souběhem", "check")
        w(sb, "zeleznice_tolerance_m", "Stávající trať: osa do ± [m]", min_value=0.0, max_value=50.0, step=1.0)
        w(sb, "zeleznice_sleva_pct", "Stávající trať: sleva [%] (bez penalizací a demolic)", min_value=0.0,
          max_value=100.0, step=5.0)
        w(sb, "silnice_vzdalenost_m", "Silnice: osa do [m] od okraje vozovky", min_value=0.0, max_value=100.0,
          step=1.0, help="Dálnice, silnice pro motorová vozidla a silnice I. třídy.")
        w(sb, "silnice_sleva_pct", "Silnice: sleva [%]", min_value=0.0, max_value=100.0, step=5.0)
        w(sb, "pritahovat", "Přitahovat trasu k souběhu už při hledání koridoru", "check",
          help="Sleva na výsledné ose platí vždy. Přitahování v rastru 50 m nezaručí přesný souběh (±4 m) "
               "a trasu se zvýhodněním vedenou podél silnic a tratí přes obce může i zhoršit – zkuste porovnat.")


# ============================================================================= hlavička

podz_pocet = sum(1 for b in P.body if b.je_podzemni)
podz_info = f" · ⬇️ {podz_pocet} podzemní" if podz_pocet else ""
st.markdown(
    f"""<div class="hero"><h1>🚄 {html.escape(P.nazev)}</h1>
<p>Automatický návrh osy trati nad výškovým modelem a mapou – {P.navrh.rychlost_kmh:.0f} km/h ·
max. sklon {P.navrh.max_sklon_promile:g} ‰ · prodloužení max. {P.navrh.max_prodlouzeni_pct:.0f} %{podz_info}</p></div>""",
    unsafe_allow_html=True,
)


# =============================================================================== výpočet

if spustit:
    chyby = P.validate()
    if chyby:
        for ch in chyby:
            st.error(ch)
    elif (_u := beh.aktualni()) is not None and not _u.hotovo:
        st.warning("Výpočet už běží.")
    else:
        beh.spust(copy.deepcopy(P))
        st.rerun()


def _uloz_snimek_varianty(res, nazev: str | None = None):
    from planovac import varianty as var_mod

    snimky = st.session_state.snimky_variant
    sn = var_mod.vytvor_snimek(res, nazev=nazev, cislo=len(snimky) + 1)
    snimky.append(sn)
    if len(snimky) > 12:
        del snimky[:-12]
    st.session_state.posledni_ulozene_id = id(res)
    return sn


def _prubeh_vypoctu():
    u = beh.aktualni()
    if u is None:
        return
    if u.hotovo:
        if u.chyba is None:
            st.session_state.vysledek = u.vysledek
            if st.session_state.get("auto_porovnani", True) and u.vysledek is not None:
                try:
                    _uloz_snimek_varianty(u.vysledek)
                except Exception:  # noqa: BLE001
                    diagnostika.zapis_vyjimku("uložení snímku varianty")
            st.session_state["karta"] = "🚄 Výsledek"
            st.session_state["_job_hotovo"] = f"Hotovo za {u.t1 - u.t0:.0f} s ✅"
        else:
            st.session_state["_job_chyba"] = (u.chyba, u.tb)
        beh.uvolni(u)
        st.rerun()
        return
    # pevná struktura prvků (žádné přibývající řádky) – frontend dostává jen změny obsahu
    st.progress(u.frac, text=u.msg)
    with st.status(f"Navrhuji trať … ({time.time() - u.t0:.0f} s)", expanded=True):
        st.code("\n".join(u.log[-12:]) or u.msg, language=None)
        if st.button("⏹️ Zastavit výpočet"):
            u.zastav()


if beh.aktualni() is not None:
    st.fragment(run_every=1)(_prubeh_vypoctu)()
if st.session_state.get("_job_hotovo"):
    st.success(st.session_state.pop("_job_hotovo"))
if st.session_state.get("_job_chyba"):
    _chyba, _tb = st.session_state.pop("_job_chyba")
    if _chyba == beh.ZASTAVENO:
        st.info(f"⏹️ {_chyba}")
    else:
        st.error(f"Výpočet selhal ❌ {_chyba}")
    if _tb:
        with st.expander("Podrobnosti chyby"):
            st.code(_tb, language=None)

R = st.session_state.vysledek


def mapa_do_souboru(html_txt: str, prefix: str = "mapa") -> str | None:
    """Uloží HTML mapy do ``static/`` (UTF-8!) a vrátí URL, ze které ji načte iframe; None = nepodařilo se."""
    import hashlib

    try:
        d = ROOT / "static"
        d.mkdir(exist_ok=True)
        f = d / f"{prefix}_{hashlib.sha1(html_txt.encode('utf-8')).hexdigest()[:12]}.html"
        if not f.exists():
            for stara in d.glob(f"{prefix}_*.html"):
                try:
                    stara.unlink()
                except OSError:
                    pass
            f.write_text(html_txt, encoding="utf-8")
        return f"/app/static/{f.name}"
    except Exception:                                      # noqa: BLE001
        diagnostika.zapis_vyjimku("zápis mapy do static/")
        return None


def vysl_cache(klic, fn):
    """Výsledek drahé funkce (mapa, graf, export) se pro daný výpočet spočítá jen jednou – rerun je okamžitý."""
    c = st.session_state.setdefault("_vc", {})
    if c.get("_id") != id(R):
        c.clear()
        c["_id"] = id(R)
    if klic not in c:
        c[klic] = fn()
    return c[klic]


# Karty se vykreslují líně (jen aktivní) – st.tabs by při každém kliku spouštěl kód všech karet.
KARTY = [
    "🗺️ Trasa a zastávky",
    "🚄 Výsledek",
    "📈 Profil a rychlost",
    "🏗️ Stavby",
    "💰 Rozpočet",
    "⏱️ Jízdní doby",
    "⚖️ Porovnání",
    "🎛️ Koeficienty",
    "⬇️ Export",
    "❓ Nápověda",
]
if st.session_state.get("karta") not in KARTY:
    st.session_state["karta"] = KARTY[0]
_vyber = st.segmented_control("Karta", KARTY, key="karta", label_visibility="collapsed", width="stretch")
karta = _vyber or KARTY[0]


# ========================================================================= tab: zadání

if karta == KARTY[0]:
    from planovac import body as body_mod, stanice as stanice_mod
    from planovac.geo import xy_array_to_latlon

    ss = st.session_state
    ss.setdefault("rezim", "🚉 Stanice")
    ss.setdefault("vybrany", None)
    ss.setdefault("historie", [])
    ss.setdefault("presun", False)
    ss.setdefault("natocit_klikem", False)
    ss.setdefault("pokladani_stred", None)
    ss.setdefault("klik_id", None)
    ss.setdefault("objekt_id", None)

    def zmen_body(nove, vybrany=None, vycentrovat=False):
        """Uloží změnu bodů (s historií pro „Zpět“) a překreslí."""
        ss.historie = (ss.historie + [copy.deepcopy(P.body)])[-30:]
        P.body = nove
        ss.vybrany = vybrany if (vybrany is not None and 0 <= vybrany < len(nove)) else None
        ss.natocit_klikem = False
        ss.pokladani_stred = None
        ss.body_ver += 1
        if vycentrovat:
            _vycentruj_mapu(nove)
        st.rerun()

    # Rychlý start pro prázdný projekt
    if not P.body:
        with st.container(border=True):
            q1, q2, q3, q4 = st.columns([2.4, 1.2, 1.4, 1.5])
            q1.markdown("👋 **Začněte klikáním do mapy** (ČR i sousední země), nebo načtěte ukázku:")
            demo_f = PROJECTS_DIR / "demo.yaml"
            jizni_f = PROJECTS_DIR / "priklad_jizni_cechy.yaml"
            drazd_f = PROJECTS_DIR / "priklad_praha_drazdany.yaml"
            if q2.button("⚡ Rychlé Demo", width="stretch", disabled=not demo_f.exists(),
                         help="Syntetický terén bez stahování dat – hotovo za pár sekund"):
                _set_project(Project.load(demo_f))
                st.rerun()
            if q3.button("🇨🇿 Jižní Čechy", width="stretch", disabled=not jizni_f.exists(),
                         help="Reálná trasa České Budějovice – Třeboň – J. Hradec – Jihlava"):
                _set_project(Project.load(jizni_f))
                st.rerun()
            if q4.button("🇪🇺 Praha – Drážďany", width="stretch", disabled=not drazd_f.exists(),
                         help="Přeshraniční VRT Praha – Ústí n. L. – Drážďany (ČR / Německo)"):
                _set_project(Project.load(drazd_f))
                st.rerun()

    left, right = st.columns([3, 2], gap="medium")
    with left:
        c1, c2, c3 = st.columns([3.2, 0.9, 1.0])
        with c1:
            rezim = st.segmented_control(
                "Klik do mapy",
                ["🚉 Stanice", "🚏 Zastávka", "◆ Průjezdní bod", "✋ Vybrat bod"],
                default=ss.rezim,
                key=f"rezim_{ss.body_ver}",
                help="🚉 stanice (čára/oblouk o reálné délce dle předpisů) · 🚏 zastávka (kratší nástupiště) · "
                     "◆ průjezdní bod (trať jím povede, vlak nezastaví) · ✋ klikem na stanici/bod ji vyberete",
            )
            if rezim and rezim != ss.rezim:
                ss.rezim = rezim
                ss.pokladani_stred = None
                ss.natocit_klikem = False
        with c2:
            if st.button("↩️ Zpět", width="stretch", disabled=not ss.historie, help="Vrátit poslední změnu bodů"):
                P.body = ss.historie.pop()
                ss.vybrany = None
                ss.pokladani_stred = None
                ss.natocit_klikem = False
                ss.body_ver += 1
                st.rerun()
        with c3:
            if st.button("🎯 Vycentrovat", width="stretch", disabled=not P.body,
                         help="Přiblíží mapu na zadané body trasy"):
                _vycentruj_mapu(P.body)
                st.rerun()

        # Rychlé přiblížení mapy na ČR nebo některou ze sousedních zemí
        z_cols = st.columns(len(PODPOROVANE_ZEME) + 1)
        if z_cols[0].button("🇪🇺 Region", width="stretch", help="Celý pohled ČR + sousední země"):
            ss.mapa_center = list(VYCHOZI_POHLED_MAPY[0])
            ss.mapa_zoom = VYCHOZI_POHLED_MAPY[1]
            ss.mapa_bounds = None
            ss.mapa_ver += 1
            st.rerun()
        for col_z, (kod_z, info_z) in zip(z_cols[1:], PODPOROVANE_ZEME.items()):
            if col_z.button(f"{info_z['vlajka']} {kod_z.upper()}", width="stretch",
                            help=f"Přiblížit mapu na {info_z['nazev']}"):
                ss.mapa_center = list(info_z["center"])
                ss.mapa_zoom = info_z["zoom"]
                ss.mapa_bounds = None
                ss.mapa_ver += 1
                st.rerun()

        # Parametry pokládání nové stanice / zastávky (délka dle předpisů, zakřivení dle rychlosti, výška/hloubka)
        pokl_typ = (TYP_STANICE if ss.rezim.startswith("🚉") else TYP_ZASTAVKA if ss.rezim.startswith("🚏") else None)
        pokl_delka_ef = None
        pokl_polomer_ef = None
        pokl_smer_ef = ""
        pokl_um_ef = UMISTENI_AUTO
        pokl_hl_ef = None

        if pokl_typ is not None:
            predpisy = (stanice_mod.PREDPIS_DELKY_STANICE if pokl_typ == TYP_STANICE
                        else stanice_mod.PREDPIS_DELKY_ZASTAVKA)
            delka_auto = stanice_mod.predpisova_delka_m(pokl_typ, P.navrh)
            popis_auto = stanice_mod.popis_predpisove_delky(pokl_typ, P.navrh)
            with st.expander(
                f"📐 Nastavení pokládané {'stanice' if pokl_typ == TYP_STANICE else 'zastávky'} "
                f"(čára / oblouk, délka, výška/hloubka)",
                expanded=True,
            ):
                p1, p2 = st.columns([1.35, 1.65])
                with p1:
                    zpusob = st.radio(
                        "Způsob položení",
                        ["🎯 2 kliky (střed → směr)", "⚡ 1 klik (auto směr)"],
                        index=0 if ss.pokl_2kliky else 1,
                        horizontal=True,
                        key="pokl_zpusob_radio",
                        help="2 kliky: 1. klik umístí střed stanice, 2. klik určí natočení osy ve směru jízdy.",
                    )
                    ss.pokl_2kliky = zpusob.startswith("🎯")
                with p2:
                    moznosti_dl = ["auto"] + [k for k, _, _, _ in predpisy] + ["vlastni"]
                    popisy_dl = {"auto": f"Podle předpisu ({delka_auto:.0f} m)", "vlastni": "Vlastní délka [m]"}
                    for k, pop, _, _ in predpisy:
                        popisy_dl[k] = pop
                    akt_dl = ss.pokl_delka_rezim if ss.pokl_delka_rezim in moznosti_dl else "auto"
                    vyb_dl = st.selectbox(
                        "Délka dle předpisů",
                        moznosti_dl,
                        index=moznosti_dl.index(akt_dl),
                        format_func=popisy_dl.get,
                        key=f"pokl_dl_sel_{pokl_typ}",
                        help=f"Automatická délka: {popis_auto}",
                    )
                    ss.pokl_delka_rezim = vyb_dl
                    if vyb_dl == "auto":
                        pokl_delka_ef = None
                    elif vyb_dl == "vlastni":
                        vychozi_v = float(np.clip(ss.pokl_delka_vlastni or delka_auto, 50.0, 2500.0))
                        ss.pokl_delka_vlastni = float(st.number_input(
                            "Vlastní délka [m]", min_value=50.0, max_value=2500.0, value=vychozi_v, step=25.0,
                            key=f"pokl_dl_num_{pokl_typ}",
                        ))
                        pokl_delka_ef = ss.pokl_delka_vlastni
                    else:
                        pokl_delka_ef = next(d for k, _, d, _ in predpisy if k == vyb_dl)

                q1, q2 = st.columns([1.35, 1.65])
                with q1:
                    tvar_map = {"": "Přímá", "L": "↶ Oblouk vlevo", "P": "↷ Oblouk vpravo"}
                    tvar_list = ["", "L", "P"]
                    tvar_sel = st.selectbox(
                        "Tvar osy stanice / zastávky",
                        tvar_list,
                        index=tvar_list.index(ss.pokl_tvar) if ss.pokl_tvar in tvar_list else 0,
                        format_func=tvar_map.get,
                        key="pokl_tvar_sel",
                        help="Mírný oblouk dle ČSN 73 4959 (min. R = 300 m, u nástupišť max. převýšení 110 mm).",
                    )
                    ss.pokl_tvar = tvar_sel
                    if tvar_sel in ("L", "P"):
                        v_max_p = float(max(P.navrh.rychlost_kmh, 80.0))
                        v_init = float(np.clip(ss.pokl_rychlost, 40.0, v_max_p))
                        v_st = float(st.slider(
                            "Průjezdná rychlost pro poloměr [km/h]",
                            min_value=40.0,
                            max_value=v_max_p,
                            value=v_init,
                            step=10.0,
                            format="%.0f km/h",
                            key="pokl_rychlost_sl",
                        ))
                        if abs(v_st - ss.pokl_rychlost) > 1e-6:
                            ss.pokl_rychlost = v_st
                            ss.pokl_polomer_m = stanice_mod.min_polomer_stanice(v_st, P.navrh)
                            ss["pokl_polomer_num"] = ss.pokl_polomer_m
                        r_min_st = stanice_mod.min_polomer_stanice(v_st, P.navrh)
                        r_dop_st = stanice_mod.doporuceny_polomer_stanice(v_st, P.navrh)
                        r_val = float(np.clip(ss.pokl_polomer_m or r_min_st, 300.0, 50000.0))
                        ss.pokl_polomer_m = float(st.number_input(
                            "Poloměr oblouku R [m]",
                            min_value=300.0,
                            max_value=50000.0,
                            value=r_val,
                            step=50.0,
                            key="pokl_polomer_num",
                        ))
                        v_max_r = stanice_mod.max_rychlost_v_oblouku_stanice(ss.pokl_polomer_m, P.navrh)
                        st.caption(
                            f"Min. R pro {v_st:.0f} km/h: **{r_min_st:,.0f} m**, doporučený **{r_dop_st:,.0f} m** "
                            f"· zvolený oblouk dovolí **{v_max_r:.0f} km/h**".replace(",", " ")
                        )
                        pokl_polomer_ef = ss.pokl_polomer_m
                        pokl_smer_ef = tvar_sel
                with q2:
                    um_popis_p = {
                        UMISTENI_AUTO: "Automaticky",
                        UMISTENI_POVRCH: "Povrchová (0 m)",
                        UMISTENI_PODZEMNI: "⬇️ Podzemní (pod terénem)",
                        UMISTENI_VYVYSENA: "⬆️ Vyvýšená (nad terénem)",
                    }
                    um_sel = st.selectbox(
                        "Výška / hloubka vůči terénu",
                        list(UMISTENI_TYPY),
                        index=list(UMISTENI_TYPY).index(ss.pokl_umisteni) if ss.pokl_umisteni in UMISTENI_TYPY else 0,
                        format_func=um_popis_p.get,
                        key="pokl_um_sel",
                    )
                    ss.pokl_umisteni = um_sel
                    pokl_um_ef = um_sel
                    if um_sel == UMISTENI_PODZEMNI:
                        ss.pokl_hloubka_m = float(st.slider(
                            "Hloubka pod terénem [m]",
                            min_value=3.0,
                            max_value=150.0,
                            value=float(np.clip(ss.pokl_hloubka_m, 3.0, 150.0)),
                            step=1.0,
                            format="−%.0f m",
                            key="pokl_hl_sl",
                        ))
                        pokl_hl_ef = ss.pokl_hloubka_m
                        typ_p = "ražená podzemní" if pokl_hl_ef >= P.navrh.hloubka_tunelu_pod_mestem_m else "hloubená"
                        st.caption(f"⬇️ Koleje **−{pokl_hl_ef:.0f} m pod terénem** ({typ_p}).")
                    elif um_sel == UMISTENI_VYVYSENA:
                        ss.pokl_vyska_m = float(st.slider(
                            "Výška nad terénem [m]",
                            min_value=3.0,
                            max_value=80.0,
                            value=float(np.clip(ss.pokl_vyska_m, 3.0, 80.0)),
                            step=1.0,
                            format="+%.0f m",
                            key="pokl_vy_sl",
                        ))
                        pokl_hl_ef = ss.pokl_vyska_m
                        st.caption(f"⬆️ Koleje **+{pokl_hl_ef:.0f} m nad terénem** (na estakádě).")
                    else:
                        pokl_hl_ef = None

        # Informační lišta aktuální akce v mapě
        if ss.presun and ss.vybrany is not None and ss.vybrany < len(P.body):
            b_ac1, b_ac2 = st.columns([4, 1])
            b_ac1.info(f"📍 Klikněte do mapy na nové místo pro bod **{P.body[ss.vybrany].nazev}**.")
            if b_ac2.button("✖ Zrušit", key="zrus_presun", width="stretch"):
                ss.presun = False
                st.rerun()
        elif ss.natocit_klikem and ss.vybrany is not None and ss.vybrany < len(P.body):
            b_ac1, b_ac2 = st.columns([4, 1])
            b_ac1.info(f"🧭 Klikněte do mapy ve směru osy (odjezdu) pro **{P.body[ss.vybrany].nazev}**.")
            if b_ac2.button("✖ Zrušit", key="zrus_natoc", width="stretch"):
                ss.natocit_klikem = False
                st.rerun()
        elif ss.pokladani_stred is not None:
            lat0, lon0, typ0 = ss.pokladani_stred
            b_ac1, b_ac2, b_ac3 = st.columns([3.0, 1.3, 0.9])
            b_ac1.info(f"🧭 **2. klik v mapě** určí natočení {'stanice' if typ0 == TYP_STANICE else 'zastávky'} "
                       f"(kruh ukazuje její skutečnou délku).")
            if b_ac2.button("Auto směr", key="pokl_auto_btn", width="stretch",
                            help="Položit rovnou s automatickým natočením podél trasy"):
                from planovac.osm import nejblizsi_obec

                with st.spinner("Přidávám bod …"):
                    obec = nejblizsi_obec(lat0, lon0)
                nove, i_new = body_mod.pridej(
                    P.body, lat0, lon0, typ0, obec=obec,
                    umisteni=pokl_um_ef, hloubka_m=pokl_hl_ef,
                    azimut_deg=None, delka_m=pokl_delka_ef,
                    polomer_m=pokl_polomer_ef, oblouk_smer=pokl_smer_ef,
                )
                zmen_body(nove, i_new)
            if b_ac3.button("✖ Zrušit", key="zrus_pokl", width="stretch"):
                ss.pokladani_stred = None
                st.rerun()
        elif ss.rezim.startswith("✋"):
            st.caption("Klikněte na značku nebo čáru stanice v mapě – vpravo upravíte délku, natočení, oblouk i hloubku/výšku.")
        elif pokl_typ is not None and ss.pokl_2kliky:
            st.caption("1. klik do mapy = střed stanice/zastávky, 2. klik = směr natočení osy (čára se vykreslí ve skutečné délce).")
        else:
            st.caption("Každý klik do mapy přidá bod (přiblížení mapy zůstane zachováno). Program bod sám zařadí "
                       "do pořadí a pojmenuje podle nejbližší obce (funguje v ČR i sousedních zemích).")

        # Podkladová mapa se nepřemontuje při každém kliku – dynamické prvky jsou v feature_group_to_add,
        # takže zoom a posun mapy zůstávají zachovány.
        m = folium.Map(location=ss.mapa_center, zoom_start=ss.mapa_zoom, tiles=None, control_scale=True)
        folium.TileLayer("OpenStreetMap", name="Mapa OSM").add_to(m)
        folium.TileLayer("https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png", name="Topografická",
                         attr="© OpenTopoMap, © OpenStreetMap", max_zoom=17, show=False).add_to(m)
        folium.TileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
                         name="Satelit (Esri)", attr="Tiles © Esri", show=False).add_to(m)
        folium.LayerControl(collapsed=True).add_to(m)
        if ss.mapa_bounds:
            m.fit_bounds(ss.mapa_bounds, padding=(40, 40))

        fg = folium.FeatureGroup(name="Zadané body a trasa")
        if len(P.body) >= 2:
            folium.PolyLine([[b.lat, b.lon] for b in P.body], color="#555", weight=2, dash_array="8 8").add_to(fg)
        if R is not None and R.project.body == P.body:
            folium.PolyLine(xy_array_to_latlon(R.osa.xy[::5], crs=getattr(R.grid, "crs", CRS_METRIC)),
                            color="#c0392b", weight=4, tooltip="navržená trať").add_to(fg)

        # Náhled 1. kliku při dvoukrokovém pokládání stanice/zastávky
        if ss.pokladani_stred is not None:
            lat0, lon0, typ0 = ss.pokladani_stred
            dl_prev = pokl_delka_ef or stanice_mod.predpisova_delka_m(typ0, P.navrh)
            folium.Circle(
                [lat0, lon0],
                radius=dl_prev / 2.0,
                color="#e74c3c",
                weight=2,
                dash_array="6 6",
                fill=True,
                fill_color="#e74c3c",
                fill_opacity=0.08,
                tooltip=f"Střed nové {'stanice' if typ0 == TYP_STANICE else 'zastávky'} (délka {dl_prev:.0f} m) – klikněte pro směr",
            ).add_to(fg)
            folium.CircleMarker(
                [lat0, lon0], radius=7, color="#fff", weight=2, fill=True, fill_color="#e74c3c", fill_opacity=1.0,
            ).add_to(fg)
        crs_v = crs_pro_body([x.lon for x in P.body], [x.lat for x in P.body]) if P.body else CRS_METRIC
        for i, b in enumerate(P.body, 1):
            vybran = ss.vybrany == i - 1
            okraj = "#e74c3c" if vybran else "#fff"
            vel = 30 if vybran else 24
            border_style = "dashed" if b.je_podzemni else "solid"
            if b.je_zastavka:
                bg = "#6c3483" if b.je_podzemni else ("#d35400" if b.je_vyvysena else "#27ae60")
                tvar = (f"background:{bg};border-radius:4px;width:{vel - 2}px;height:{vel - 2}px;"
                        f"line-height:{vel - 6}px")
                obsah = str(i)
            elif b.je_stanice:
                bg = "#6c3483" if b.je_podzemni else ("#d35400" if b.je_vyvysena else "#1e3c72")
                tvar = (f"background:{bg};border-radius:50%;width:{vel}px;height:{vel}px;"
                        f"line-height:{vel - 4}px")
                obsah = str(i)
            else:
                bg = "#f39c12"
                tvar = (f"background:{bg};width:{vel - 4}px;height:{vel - 4}px;transform:rotate(45deg);"
                        f"line-height:{vel - 8}px")
                obsah = f'<span style="display:inline-block;transform:rotate(-45deg)">{i}</span>'

            um_tip = f" · {b.popis_umisteni()}" if b.je_stanice and b.umisteni != UMISTENI_AUTO else ""
            geom_tip = ""
            if b.je_stanice:
                g = stanice_mod.geometrie_stanice(b, P.body, i - 1, P.navrh, pro_vizualizaci=True, ds=15.0, crs=crs_v)
                if g is not None:
                    ll_st = xy_array_to_latlon(g.xy, crs=crs_v)
                    geom_tip = f" · {g.delka_m:.0f} m ({b.popis_geometrie()})"
                    halo_col = "#e74c3c" if vybran else "#ffffff"
                    folium.PolyLine(
                        ll_st, color=halo_col, weight=13 if vybran else 10, opacity=0.9,
                    ).add_to(fg)
                    folium.PolyLine(
                        ll_st,
                        color=bg,
                        weight=7 if b.typ == TYP_STANICE else 6,
                        opacity=0.95,
                        dash_array="10 6" if b.je_podzemni else None,
                        tooltip=f"{i}. {b.nazev} – {b.typ}{geom_tip}{um_tip}",
                    ).add_to(fg)
                    # začátek (vjezd) a směrová šipka konce (odjezd)
                    folium.CircleMarker(
                        ll_st[0], radius=4, color="#fff", weight=1.5, fill=True, fill_color=bg, fill_opacity=1.0,
                    ).add_to(fg)
                    az_out = stanice_mod.azimut_z_vektoru(float(g.t_out[0]), float(g.t_out[1]))
                    folium.Marker(
                        ll_st[-1],
                        icon=folium.DivIcon(
                            icon_size=(16, 16),
                            icon_anchor=(8, 8),
                            html=f'<div style="width:16px;height:16px;line-height:16px;text-align:center;'
                                 f'color:{bg};font-size:14px;text-shadow:0 0 2px #fff,0 0 3px #fff;'
                                 f'transform:rotate({az_out:.0f}deg)">▲</div>',
                        ),
                    ).add_to(fg)

            folium.Marker(
                [b.lat, b.lon],
                tooltip=f"{i}. {b.nazev} – {b.typ}{geom_tip}{um_tip}",
                icon=folium.DivIcon(
                    icon_size=(vel, vel),
                    icon_anchor=(vel // 2, vel // 2),
                    html=f'<div style="{tvar};color:#fff;border:3px {border_style} {okraj};text-align:center;'
                         f'font:700 12px system-ui;box-shadow:0 1px 5px rgba(0,0,0,.55);cursor:pointer">{obsah}</div>',
                ),
            ).add_to(fg)

        out = st_folium(
            m,
            height=560,
            use_container_width=True,
            feature_group_to_add=fg,
            returned_objects=["last_clicked", "last_object_clicked"],
            key=f"mapa_vstup_{ss.mapa_ver}",
        )
        st.markdown(
            '<span class="small-note">🔵 stanice (čára/oblouk dle předpisů) · 🟩 zastávka · 🟣 podzemní (přerušovaně) · '
            '🟠 vyvýšená · 🔶 průjezdní bod · ▲ směr jízdy · červeně navržená trať</span>',
            unsafe_allow_html=True,
        )

        out = out or {}
        objekt = out.get("last_object_clicked")
        klik = out.get("last_clicked")
        oid = (round(objekt["lat"], 6), round(objekt["lng"], 6)) if objekt else None
        kid = (round(klik["lat"], 6), round(klik["lng"], 6)) if klik else None
        ceka_smer_nebo_presun = bool(ss.presun or ss.natocit_klikem or ss.pokladani_stred is not None)

        if oid and oid != ss.objekt_id and not ceka_smer_nebo_presun:
            ss.objekt_id = oid
            if kid:
                ss.klik_id = kid          # klik na značku zároveň neaktivuje přidání nového bodu
            i_hit = body_mod.nejblizsi_bod(P.body, *oid, max_m=1500, navrh=P.navrh)
            if i_hit is not None:
                ss.vybrany, ss.presun, ss.natocit_klikem = i_hit, False, False
                ss.rezim = "✋ Vybrat bod"
                ss.body_ver += 1
                st.rerun()
        elif kid and kid != ss.klik_id:
            ss.klik_id = kid
            if oid:
                ss.objekt_id = oid
            lat, lon = kid
            if ss.presun and ss.vybrany is not None and ss.vybrany < len(P.body):
                nove = list(P.body)
                nove[ss.vybrany] = dc_replace(nove[ss.vybrany], lat=round(lat, 5), lon=round(lon, 5))
                ss.presun = False
                zmen_body(nove, ss.vybrany)
            elif ss.natocit_klikem and ss.vybrany is not None and ss.vybrany < len(P.body):
                b_cur = P.body[ss.vybrany]
                az_new = round(stanice_mod.azimut_z_bodu(b_cur.lat, b_cur.lon, lat, lon, crs=crs_v), 1)
                nove = list(P.body)
                nove[ss.vybrany] = dc_replace(b_cur, azimut_deg=az_new)
                ss.natocit_klikem = False
                zmen_body(nove, ss.vybrany)
            elif ss.pokladani_stred is not None:
                lat0, lon0, typ0 = ss.pokladani_stred
                crs_2k = crs_pro_body([lon0, lon], [lat0, lat])
                x0, y0 = to_xy(lon0, lat0, crs=crs_2k)
                x1, y1 = to_xy(lon, lat, crs=crs_2k)
                az_new = round(stanice_mod.azimut_z_vektoru(float(x1 - x0), float(y1 - y0)), 1) if np.hypot(x1 - x0, y1 - y0) >= 5.0 else None
                from planovac.osm import nejblizsi_obec

                with st.spinner("Přidávám stanici / zastávku …"):
                    obec = nejblizsi_obec(lat0, lon0)
                nove, i_new = body_mod.pridej(
                    P.body, lat0, lon0, typ0, obec=obec,
                    umisteni=pokl_um_ef, hloubka_m=pokl_hl_ef,
                    azimut_deg=az_new, delka_m=pokl_delka_ef,
                    polomer_m=pokl_polomer_ef, oblouk_smer=pokl_smer_ef,
                )
                zmen_body(nove, i_new)
            elif not ss.rezim.startswith("✋"):
                typ = (TYP_STANICE if ss.rezim.startswith("🚉") else TYP_ZASTAVKA if ss.rezim.startswith("🚏")
                       else TYP_PRUJEZD)
                if typ in (TYP_STANICE, TYP_ZASTAVKA) and ss.pokl_2kliky:
                    ss.pokladani_stred = (round(lat, 5), round(lon, 5), typ)
                    st.rerun()
                else:
                    from planovac.osm import nejblizsi_obec

                    with st.spinner("Přidávám bod …"):
                        obec = nejblizsi_obec(lat, lon)
                    nove, i_new = body_mod.pridej(
                        P.body, lat, lon, typ, obec=obec,
                        umisteni=pokl_um_ef if typ != TYP_PRUJEZD else UMISTENI_AUTO,
                        hloubka_m=pokl_hl_ef if typ != TYP_PRUJEZD else None,
                        azimut_deg=None,
                        delka_m=pokl_delka_ef if typ != TYP_PRUJEZD else None,
                        polomer_m=pokl_polomer_ef if typ != TYP_PRUJEZD else None,
                        oblouk_smer=pokl_smer_ef if typ != TYP_PRUJEZD else "",
                    )
                    zmen_body(nove, i_new)

    with right:
        if ss.vybrany is not None and ss.vybrany < len(P.body):
            i = ss.vybrany
            b = P.body[i]
            with st.container(border=True):
                ik = "🚏" if b.je_zastavka else ("🚉" if b.je_stanice else "🔶")
                st.markdown(f"**{ik} Vybraný bod {i + 1}:** {b.lat:.5f}, {b.lon:.5f} · {b.typ}")
                novy_nazev = st.text_input("Název", b.nazev, key=f"vyb_nazev_{i}_{ss.body_ver}")
                if novy_nazev != b.nazev:
                    stary_nazev = b.nazev
                    P.body[i] = dc_replace(b, nazev=novy_nazev)
                    b = P.body[i]
                    _prejmenuj_v_linkach(stary_nazev, novy_nazev)

                # Geometrie stanice / zastávky (délka dle předpisů, natočení, zakřivení podle rychlosti)
                if b.je_stanice:
                    st.markdown("**📐 Délka, natočení a oblouk**")
                    predp_v = (stanice_mod.PREDPIS_DELKY_STANICE if b.typ == TYP_STANICE
                               else stanice_mod.PREDPIS_DELKY_ZASTAVKA)
                    dl_auto_v = stanice_mod.predpisova_delka_m(b.typ, P.navrh)
                    moz_v = ["auto"] + [k for k, _, _, _ in predp_v] + ["vlastni"]
                    pop_v = {"auto": f"Podle předpisu ({dl_auto_v:.0f} m)", "vlastni": "Vlastní délka [m]"}
                    for k_p, txt_p, _, _ in predp_v:
                        pop_v[k_p] = txt_p
                    if b.delka_m is None:
                        akt_k = "auto"
                    else:
                        shoda = next((k_p for k_p, _, d_p, _ in predp_v if abs(d_p - b.delka_m) < 0.5), "vlastni")
                        akt_k = shoda
                    vyb_k = st.selectbox(
                        "Délka stanice / zastávky",
                        moz_v,
                        index=moz_v.index(akt_k),
                        format_func=pop_v.get,
                        key=f"vyb_dl_sel_{i}_{ss.body_ver}",
                        help=stanice_mod.popis_predpisove_delky(b.typ, P.navrh),
                    )
                    if vyb_k == "auto":
                        dl_new = None
                    elif vyb_k == "vlastni":
                        dl_new = float(st.number_input(
                            "Vlastní délka [m]",
                            min_value=50.0,
                            max_value=2500.0,
                            value=float(b.delka_m if b.delka_m is not None else dl_auto_v),
                            step=25.0,
                            key=f"vyb_dl_num_{i}_{ss.body_ver}",
                        ))
                    else:
                        dl_new = next(d_p for k_p, _, d_p, _ in predp_v if k_p == vyb_k)

                    # Natočení (azimut)
                    auto_az = round(stanice_mod.automaticky_azimut(P.body, i), 1)
                    pevny_az = st.checkbox(
                        f"Pevné natočení osy (azimut) – auto podle trasy je {auto_az:.0f}°",
                        value=b.azimut_deg is not None,
                        key=f"vyb_az_on_{i}_{ss.body_ver}",
                    )
                    az_new = b.azimut_deg
                    if pevny_az:
                        az_cur = float(b.azimut_deg if b.azimut_deg is not None else auto_az) % 360.0
                        az_new = float(st.slider(
                            "Azimut osy ve směru jízdy [°] (0° = S, 90° = V, 180° = J, 270° = Z)",
                            min_value=0.0,
                            max_value=359.0,
                            value=float(round(az_cur) % 360),
                            step=1.0,
                            format="%.0f°",
                            key=f"vyb_az_sl_{i}_{ss.body_ver}",
                        ))
                        rc = st.columns(6)
                        if rc[0].button("−15°", key=f"az_m15_{i}", width="stretch"):
                            az_new = (az_cur - 15.0) % 360.0
                        if rc[1].button("−5°", key=f"az_m5_{i}", width="stretch"):
                            az_new = (az_cur - 5.0) % 360.0
                        if rc[2].button("+5°", key=f"az_p5_{i}", width="stretch"):
                            az_new = (az_cur + 5.0) % 360.0
                        if rc[3].button("+15°", key=f"az_p15_{i}", width="stretch"):
                            az_new = (az_cur + 15.0) % 360.0
                        if rc[4].button("⇅180°", key=f"az_180_{i}", width="stretch", help="Obrátit směr o 180°"):
                            az_new = (az_cur + 180.0) % 360.0
                        if rc[5].button("🧭", key=f"az_klik_{i}", width="stretch", help="Natočit klikem do mapy"):
                            ss.natocit_klikem = True
                            ss.presun = False
                            st.rerun()
                    else:
                        az_new = None
                        if st.button("🧭 Natočit klikem do mapy", key=f"az_klik_auto_{i}", width="stretch"):
                            ss.natocit_klikem = True
                            ss.presun = False
                            st.rerun()

                    # Zakřivení (oblouk podle rychlosti)
                    tvar_opts = ["", "L", "P"]
                    tvar_labels = {"": "Přímá (R = ∞)", "L": "↶ Oblouk vlevo", "P": "↷ Oblouk vpravo"}
                    akt_tvar = b.oblouk_smer if b.je_v_oblouku else ""
                    tvar_new = st.selectbox(
                        "Tvar osy (přímá / mírný oblouk)",
                        tvar_opts,
                        index=tvar_opts.index(akt_tvar),
                        format_func=tvar_labels.get,
                        key=f"vyb_tvar_{i}_{ss.body_ver}",
                    )
                    r_new = b.polomer_m
                    if tvar_new in ("L", "P"):
                        v_max_sl = float(max(P.navrh.rychlost_kmh, 80.0))
                        v_ref_def = float(np.clip(min(P.navrh.rychlost_kmh, 160.0), 40.0, v_max_sl))
                        v_cur_st = (float(np.clip(stanice_mod.max_rychlost_v_oblouku_stanice(b.polomer_m, P.navrh), 40.0, v_max_sl))
                                    if b.je_v_oblouku else v_ref_def)
                        v_ref_st = float(st.slider(
                            "Rychlost pro výpočet poloměru [km/h]",
                            min_value=40.0,
                            max_value=v_max_sl,
                            value=v_cur_st,
                            step=10.0,
                            format="%.0f km/h",
                            key=f"vyb_v_obl_{i}_{ss.body_ver}",
                        ))
                        r_min_v = stanice_mod.min_polomer_stanice(v_ref_st, P.navrh)
                        r_dop_v = stanice_mod.doporuceny_polomer_stanice(v_ref_st, P.navrh)
                        rb1, rb2 = st.columns(2)
                        r_cur_val = float(b.polomer_m if (b.je_v_oblouku and b.polomer_m) else r_min_v)
                        r_new = float(st.number_input(
                            "Poloměr oblouku R [m]",
                            min_value=300.0,
                            max_value=50000.0,
                            value=float(np.clip(r_cur_val, 300.0, 50000.0)),
                            step=50.0,
                            key=f"vyb_r_obl_{i}_{ss.body_ver}",
                        ))
                        if rb1.button(f"Min. R ({r_min_v:,.0f} m)".replace(",", " "), key=f"vyb_rmin_{i}", width="stretch"):
                            r_new = r_min_v
                        if rb2.button(f"Dop. R ({r_dop_v:,.0f} m)".replace(",", " "), key=f"vyb_rdop_{i}", width="stretch"):
                            r_new = r_dop_v
                        v_dovol = stanice_mod.max_rychlost_v_oblouku_stanice(r_new, P.navrh)
                        st.caption(f"ČSN 73 4959: zvolený R = **{r_new:,.0f} m** → max. průjezdná rychlost **{v_dovol:.0f} km/h**."
                                   .replace(",", " "))
                    else:
                        r_new = None

                    if (dl_new != b.delka_m or az_new != b.azimut_deg
                            or r_new != b.polomer_m or tvar_new != b.oblouk_smer):
                        P.body[i] = dc_replace(
                            b,
                            delka_m=dl_new,
                            azimut_deg=(round(az_new % 360.0, 1) if az_new is not None else None),
                            polomer_m=r_new,
                            oblouk_smer=tvar_new,
                        )
                        b = P.body[i]
                        ss.body_ver += 1
                        st.rerun()

                # Výškové umístění stanice / zastávky (podzemní, vyvýšená, povrchová, auto)
                if b.je_stanice:
                    st.markdown("**⛰️ Hloubka pod terénem / výška nad terénem**")
                    um_popis = {
                        UMISTENI_AUTO: "Automaticky",
                        UMISTENI_POVRCH: "Povrchová (0 m)",
                        UMISTENI_PODZEMNI: "⬇️ Podzemní",
                        UMISTENI_VYVYSENA: "⬆️ Vyvýšená",
                    }
                    um_new = st.selectbox(
                        "Výškové umístění stanice / zastávky",
                        list(UMISTENI_TYPY),
                        index=list(UMISTENI_TYPY).index(b.umisteni) if b.umisteni in UMISTENI_TYPY else 0,
                        format_func=um_popis.get,
                        key=f"vyb_um_{i}_{ss.body_ver}",
                        help="Automaticky = niveleta rozhodne podle ceny · Podzemní = stanice/zastávka pod terénem "
                             "v zadané hloubce (trať přichází v tunelu bez bourání domů nad ní) · Vyvýšená = na estakádě.",
                    )
                    hl_new = b.hloubka_m
                    if um_new == UMISTENI_PODZEMNI:
                        vychozi_hl = float(b.hloubka_m if (b.umisteni == UMISTENI_PODZEMNI and b.hloubka_m)
                                           else VYCHOZI_HLOUBKA_PODZEMNI_M)
                        hl_new = float(st.slider(
                            "Hloubka pod terénem [m]",
                            min_value=3.0,
                            max_value=150.0,
                            value=float(np.clip(vychozi_hl, 3.0, 150.0)),
                            step=1.0,
                            format="−%.0f m",
                            key=f"vyb_hl_{i}_{ss.body_ver}",
                            help="Hloubka kolejí pod povrchem terénu (3–150 m). Od 12 m hloubky se stanice řeší jako "
                                 "ražená podzemní (bez povrchových demolic), mělčí jako hloubená.",
                        ))
                        typ_podz = "ražená podzemní (0 demolic na povrchu)" if hl_new >= P.navrh.hloubka_tunelu_pod_mestem_m else "hloubená podzemní"
                        st.caption(f"⬇️ Koleje **−{hl_new:.0f} m pod terénem** ({typ_podz}).")
                    elif um_new == UMISTENI_VYVYSENA:
                        vychozi_vy = float(b.hloubka_m if (b.umisteni == UMISTENI_VYVYSENA and b.hloubka_m)
                                           else VYCHOZI_VYSKA_VYVYSENA_M)
                        hl_new = float(st.slider(
                            "Výška nad terénem [m]",
                            min_value=3.0,
                            max_value=80.0,
                            value=float(np.clip(vychozi_vy, 3.0, 80.0)),
                            step=1.0,
                            format="+%.0f m",
                            key=f"vyb_vy_{i}_{ss.body_ver}",
                        ))
                        st.caption(f"⬆️ Koleje **+{hl_new:.0f} m nad terénem** (stanice na estakádě).")
                    else:
                        hl_new = None
                    if um_new != b.umisteni or hl_new != b.hloubka_m:
                        P.body[i] = dc_replace(b, umisteni=um_new, hloubka_m=hl_new)
                        b = P.body[i]
                        st.rerun()

                if i < len(P.body) - 1:
                    lv = st.number_input("Max. rychlost k dalšímu bodu [km/h] (0 = globální)", min_value=0,
                                         max_value=int(P.navrh.rychlost_kmh), step=5,
                                         value=int(b.max_rychlost_kmh or 0), key=f"vyb_lim_{i}_{ss.body_ver}",
                                         help="Limit platí v úseku od tohoto bodu k následujícímu; "
                                              "v něm se zmenší i nejmenší povolený poloměr oblouků.")
                    nv = float(lv) if lv >= 40 else None
                    if nv != b.max_rychlost_kmh:
                        P.body[i] = dc_replace(P.body[i], max_rychlost_kmh=nv)
                c = st.columns(3)
                if c[0].button("🔁 Změnit typ", width="stretch", help="stanice → zastávka → průjezdní bod"):
                    zmen_body(body_mod.prepni_typ(P.body, i), i)
                if c[1].button("📍 Přesunout", width="stretch", help="Další klik do mapy bod přesune"):
                    ss.presun = True
                    ss.natocit_klikem = False
                    st.rerun()
                if c[2].button("🗑️ Smazat", width="stretch"):
                    zmen_body(body_mod.smaz(P.body, i), None)
                c = st.columns(3)
                if c[0].button("⬆️ Dřív", width="stretch", disabled=i == 0):
                    zmen_body(*body_mod.posun(P.body, i, -1))
                if c[1].button("⬇️ Později", width="stretch", disabled=i >= len(P.body) - 1):
                    zmen_body(*body_mod.posun(P.body, i, +1))
                if c[2].button("✖ Zrušit výběr", width="stretch"):
                    ss.vybrany, ss.presun, ss.natocit_klikem = None, False, False
                    ss.body_ver += 1
                    st.rerun()

        with st.container(border=True):
            st.markdown("🔎 **Hledat místo podle názvu** (ČR, SK, AT, DE, PL)")
            stat_moznosti = ["vse"] + list(PODPOROVANE_ZEME)
            stat_popis = {"vse": "🇪🇺 Vše (ČR + sousední)",
                          **{k: f"{v['vlajka']} {v['nazev']}" for k, v in PODPOROVANE_ZEME.items()}}
            c0, c1, c2 = st.columns([1.4, 2.2, 0.9])
            stat_filtr = c0.selectbox("Země", stat_moznosti, format_func=stat_popis.get,
                                      label_visibility="collapsed", key="hledat_stat")
            dotaz = c1.text_input("Hledat", placeholder="např. Vídeň, Drážďany, Bratislava, Krakov…",
                                  label_visibility="collapsed")
            if c2.button("Hledat", width="stretch") and dotaz:
                try:
                    from planovac.osm import geocode

                    cc = None if stat_filtr == "vse" else stat_filtr
                    ss.hledani = geocode(dotaz, countrycodes=cc)
                    if not ss.hledani:
                        st.warning("Nic nenalezeno.")
                except Exception as e:
                    st.error(f"Vyhledávání selhalo: {e}")
            if ss.hledani:
                def _fmt_vysl(d: dict) -> str:
                    fl = PODPOROVANE_ZEME.get(d.get("stat", ""), {}).get("vlajka", "📍")
                    return f"{fl} {d['nazev'][:90]}"

                vysl = st.selectbox("Výsledky", ss.hledani, format_func=_fmt_vysl)
                c1, c2, c3 = st.columns(3)
                for col, typ, popis in ((c1, TYP_STANICE, "🚉 Stanice"), (c2, TYP_ZASTAVKA, "🚏 Zastávka"),
                                        (c3, TYP_PRUJEZD, "🔶 Průjezdní")):
                    if col.button(popis, width="stretch", key=f"hl_{typ}"):
                        nazev = vysl["nazev"].split(",")[0]
                        je_s = typ != TYP_PRUJEZD
                        nove, i_new = body_mod.pridej(
                            P.body, vysl["lat"], vysl["lon"], typ,
                            nazev=nazev if typ == TYP_STANICE else None, obec=nazev,
                            umisteni=pokl_um_ef if je_s else UMISTENI_AUTO,
                            hloubka_m=pokl_hl_ef if je_s else None,
                            delka_m=pokl_delka_ef if (je_s and typ == pokl_typ) else None,
                            polomer_m=pokl_polomer_ef if je_s else None,
                            oblouk_smer=pokl_smer_ef if je_s else "",
                        )
                        ss.hledani = []
                        zmen_body(nove, i_new, vycentrovat=len(nove) <= 2)

        with st.expander("📥 Importovat body z GPX / KML (např. z Mapy.cz)"):
            gpx_up = st.file_uploader("Soubor GPX nebo KML", type=["gpx", "kml"], key=f"gpx_up_{ss.body_ver}")
            if gpx_up is not None and st.button("Načíst body ze souboru", width="stretch"):
                try:
                    imp_body = body_mod.import_gpx_kml(gpx_up.getvalue(), gpx_up.name)
                    zmen_body(imp_body, None, vycentrovat=True)
                except Exception as e:
                    st.error(f"Import selhal: {e}")

        st.markdown("**Body trasy** (v pořadí jízdy; lze přímo editovat délku, azimut, oblouk i hloubku/výšku)")
        DL = "Délka [m]"
        AZ = "Azimut [°]"
        ROBL = "Oblouk R [m]"
        SOBL = "Směr obl."
        LIM = "Max. rychl. [km/h]"
        HL = "Hloubka/výška [m]"
        df = pd.DataFrame([{
            "Název": b.nazev,
            "Typ": b.typ,
            DL: b.delka_m if b.je_stanice else None,
            AZ: b.azimut_deg if b.je_stanice else None,
            ROBL: b.polomer_m if b.je_v_oblouku else None,
            SOBL: b.oblouk_smer if b.je_v_oblouku else "",
            "Umístění": b.umisteni if b.je_stanice else UMISTENI_AUTO,
            HL: b.hloubka_m if b.je_stanice else None,
            LIM: b.max_rychlost_kmh,
            "Šířka (lat)": b.lat,
            "Délka (lon)": b.lon,
        } for b in P.body])
        if df.empty:
            df = pd.DataFrame(columns=["Název", "Typ", DL, AZ, ROBL, SOBL, "Umístění", HL, LIM, "Šířka (lat)", "Délka (lon)"])
        for col_num in (DL, AZ, ROBL, LIM, HL):
            df[col_num] = pd.to_numeric(df[col_num], errors="coerce")
        ed = st.data_editor(
            df,
            num_rows="dynamic",
            hide_index=False,
            width="stretch",
            key=f"body_editor_{st.session_state.body_ver}",
            column_config={
                "Typ": st.column_config.SelectboxColumn(options=list(TYPY_BODU), default=TYP_STANICE, required=True),
                DL: st.column_config.NumberColumn(
                    format="%.0f", min_value=50, max_value=2500, step=25,
                    help="Délka stanice/zastávky [m] (prázdné = automaticky podle předpisů).",
                ),
                AZ: st.column_config.NumberColumn(
                    format="%.0f", min_value=0, max_value=359, step=1,
                    help="Natočení osy stanice/zastávky ve směru jízdy [°] (0=S, 90=V; prázdné = automaticky).",
                ),
                ROBL: st.column_config.NumberColumn(
                    format="%.0f", min_value=300, max_value=50000, step=50,
                    help="Poloměr oblouku stanice/zastávky [m] (ČSN 73 4959 min. 300 m; prázdné = přímá).",
                ),
                SOBL: st.column_config.SelectboxColumn(
                    options=["", "L", "P"], default="",
                    help="Směr oblouku ve směru jízdy: prázdné = přímá, L = vlevo, P = vpravo.",
                ),
                "Umístění": st.column_config.SelectboxColumn(
                    options=list(UMISTENI_TYPY),
                    default=UMISTENI_AUTO,
                    help="auto = výškové řešení rozhodne samo · povrchová · podzemní · vyvýšená",
                ),
                HL: st.column_config.NumberColumn(
                    format="%.0f",
                    min_value=3,
                    max_value=150,
                    step=1,
                    help="Pro podzemní stanici/zastávku: hloubka pod terénem [m] (zadání čísla u ‚auto‘ ji rovnou "
                         "přepne na podzemní). Pro vyvýšenou: výška nad terénem [m].",
                ),
                LIM: st.column_config.NumberColumn(
                    format="%d",
                    min_value=40,
                    max_value=int(P.navrh.rychlost_kmh),
                    step=5,
                    help="Ruční limit rychlosti úseku od tohoto bodu k dalšímu (prázdné = globální rychlost "
                         f"{P.navrh.rychlost_kmh:.0f} km/h).",
                ),
                "Šířka (lat)": st.column_config.NumberColumn(format="%.5f", min_value=-90, max_value=90),
                "Délka (lon)": st.column_config.NumberColumn(format="%.5f", min_value=-180, max_value=180),
            },
        )
        nove = []
        for _, row in ed.iterrows():
            if pd.isna(row["Šířka (lat)"]) or pd.isna(row["Délka (lon)"]):
                continue
            typ_r = row["Typ"] if row["Typ"] in TYPY_BODU else TYP_STANICE
            um_r = row["Umístění"] if row["Umístění"] in UMISTENI_TYPY else UMISTENI_AUTO
            hl_r = None if pd.isna(row[HL]) else float(row[HL])
            dl_r = None if pd.isna(row[DL]) else float(row[DL])
            az_r = None if pd.isna(row[AZ]) else round(float(row[AZ]) % 360.0, 1)
            r_obl_r = None if pd.isna(row[ROBL]) else float(row[ROBL])
            s_obl_r = str(row[SOBL] or "") if not pd.isna(row[SOBL]) else ""
            if typ_r == TYP_PRUJEZD:
                um_r, hl_r, dl_r, az_r, r_obl_r, s_obl_r = UMISTENI_AUTO, None, None, None, None, ""
            else:
                if hl_r is not None and um_r == UMISTENI_AUTO:
                    um_r = UMISTENI_PODZEMNI
                elif um_r == UMISTENI_PODZEMNI and hl_r is None:
                    hl_r = VYCHOZI_HLOUBKA_PODZEMNI_M
                elif um_r == UMISTENI_VYVYSENA and hl_r is None:
                    hl_r = VYCHOZI_VYSKA_VYVYSENA_M
                elif um_r in (UMISTENI_AUTO, UMISTENI_POVRCH):
                    hl_r = None
                if r_obl_r is not None and r_obl_r > 0:
                    if s_obl_r not in ("L", "P"):
                        s_obl_r = "L"
                else:
                    r_obl_r = None
                    if s_obl_r in ("L", "P"):
                        r_obl_r = stanice_mod.min_polomer_stanice(P.navrh.rychlost_kmh, P.navrh)
                    else:
                        s_obl_r = ""
            nove.append(Bod(
                str(row["Název"] or "Bod"),
                float(row["Šířka (lat)"]),
                float(row["Délka (lon)"]),
                typ_r,
                None if pd.isna(row[LIM]) else float(row[LIM]),
                um_r,
                hl_r,
                az_r,
                dl_r,
                r_obl_r,
                s_obl_r,
            ))
        if nove != P.body:
            # synchronizace přejmenování stanic v linkách, pokud se nezměnil počet bodů
            if len(nove) == len(P.body):
                for stary_b, novy_b in zip(P.body, nove):
                    if stary_b.nazev != novy_b.nazev:
                        _prejmenuj_v_linkach(stary_b.nazev, novy_b.nazev)
            ss.historie = (ss.historie + [copy.deepcopy(P.body)])[-30:]
            P.body = nove
            if ss.vybrany is not None and ss.vybrany >= len(nove):
                ss.vybrany = None
            st.rerun()

        c1, c2 = st.columns(2)
        if c1.button("⇅ Obrátit směr", width="stretch", disabled=len(P.body) < 2):
            zmen_body(body_mod.obrat_smer(P.body))
        if c2.button("🗑️ Smazat vše", width="stretch", disabled=not P.body):
            zmen_body([])

        if len(P.body) >= 2:
            crs_b = crs_pro_body([b.lon for b in P.body], [b.lat for b in P.body])
            xy = [to_xy(b.lon, b.lat, crs=crs_b) for b in P.body]
            d = [float(np.hypot(b[0] - a[0], b[1] - a[1])) / 1000 for a, b in zip(xy[:-1], xy[1:])]
            n_podz = sum(b.je_podzemni for b in P.body)
            n_vyv = sum(b.je_vyvysena for b in P.body)
            n_orient = sum(b.ma_pevnou_geometrii for b in P.body)
            extra_st = ""
            if n_orient:
                extra_st += f", s pevně zadanou osou: {n_orient}"
            if n_podz:
                extra_st += f", podzemních: {n_podz}"
            if n_vyv:
                extra_st += f", vyvýšených: {n_vyv}"
            st.info(f"Vzdušnou čarou přes všechny body: **{sum(d):.1f} km** "
                    f"(max. délka trati ≈ {sum(d) * (1 + P.navrh.max_prodlouzeni_pct / 100):.1f} km). "
                    f"Stanic: {sum(b.typ == TYP_STANICE for b in P.body)}, zastávek: "
                    f"{sum(b.je_zastavka for b in P.body)}, průjezdních bodů: "
                    f"{sum(b.typ == TYP_PRUJEZD for b in P.body)}{extra_st} · {crs_popis(crs_b)}.")
        for ch in P.validate():
            st.warning(ch)


# ======================================================================== výsledky

def metric(col, label, value, delta=None):
    """Metrika s popiskem pod hodnotou (bez šipky a barvy)."""
    try:
        col.metric(label, value, delta, delta_color="off", delta_arrow="off")
    except TypeError:  # starší Streamlit bez delta_arrow
        col.metric(label, value, delta)


def _no_result():
    st.info("Zatím není nic spočítáno. Nastavte body trasy a parametry a stiskněte **🚀 Navrhnout trať** vlevo.")


if R is not None:
    from planovac import report
    from planovac.traction import fmt_cas

    try:
        S = report.souhrn(R)
    except Exception:                                      # noqa: BLE001
        diagnostika.zapis_vyjimku("souhrn výsledku")
        raise

if karta == KARTY[1]:
    if R is None:
        _no_result()
    else:
        if R.project.to_dict() != P.to_dict():
            st.caption("ℹ️ Parametry se od posledního výpočtu změnily – zobrazený výsledek odpovídá původnímu zadání.")
        c = st.columns(4)
        metric(c[0], "Délka trati", f"{S['delka_km']:.1f} km", f"+{S['prodlouzeni_pct']:.1f} % proti vzdušné")
        metric(c[1], "Odhad ceny", f"{S['cena_mld']:.1f} mld. Kč", f"{S['cena_mil_km']:.0f} mil. Kč/km")
        metric(c[2], f"Jízdní doba ({S['vlak'].split(' (')[0]})", fmt_cas(S["jizdni_doba_s"]),
               f"bez zastavení {fmt_cas(S['express_s'])}")
        metric(c[3], "Průměrná rychlost", f"{S['prumerna_kmh']:.0f} km/h", f"max. sklon {S['max_sklon']:.1f} ‰")
        c = st.columns(6)
        metric(c[0], "Tunely", f"{S['tunely_ks'] + S['hloubene_ks']} ks", f"{S['tunely_km'] + S['hloubene_km']:.2f} km")
        metric(c[1], "Estakády a mosty", f"{S['estakady_ks'] + S['mosty_ks']} ks",
               f"{S['estakady_km'] + S['mosty_km']:.2f} km")
        metric(c[2], "Demolice budov", f"{S['demolice']}", f"{S['hluk_budovy']} budov do 100 m")
        metric(c[3], "Zemní práce", f"{S['nasyp_mil_m3'] + S['vykop_mil_m3']:.1f} mil. m³",
               f"násypy {S['nasyp_mil_m3']:.1f} / výkopy {S['vykop_mil_m3']:.1f}")
        metric(c[4], "Snížená rychlost", f"{S['omezeni_ks']} úseků", f"{S['omezeni_km']:.1f} km"
               + (f" · ušetří {S['omezeni_uspora_mil']:,.0f} mil.".replace(",", " ") if S["omezeni_ks"] else ""))
        metric(c[5], "Souběh", f"{S['soubeh_zel_km'] + S['soubeh_sil_km']:.1f} km",
               f"trať {S['soubeh_zel_km']:.1f} / silnice {S['soubeh_sil_km']:.1f} · −{S['sleva_soubeh_mil']:,.0f} mil."
               .replace(",", " "))

        # Rychlé uložení do porovnání variant
        pc1, pc2, pc3 = st.columns([3, 1.5, 1.5])
        vlastni_nazev_var = pc1.text_input(
            "Název pro porovnání variant",
            value="",
            placeholder="volitelný popisek varianty (např. „Podzemní Brno −25 m“)",
            label_visibility="collapsed",
            key=f"snimek_nazev_{id(R)}",
        )
        if pc2.button("📌 Uložit do porovnání", width="stretch",
                      help="Přidá tento výsledek na kartu ⚖️ Porovnání pro srovnání s jinými variantami"):
            sn = _uloz_snimek_varianty(R, nazev=vlastni_nazev_var or None)
            st.toast(f"Varianta „{sn.nazev}“ uložena do porovnání ({len(st.session_state.snimky_variant)} celkem).", icon="📌")
        pc3.caption(f"⚖️ V porovnání: **{len(st.session_state.snimky_variant)}** variant")

        if R.varovani:
            with st.expander(f"⚠️ Upozornění k výpočtu ({len(R.varovani)})", expanded=len(R.varovani) <= 3):
                for wmsg in R.varovani:
                    st.warning(wmsg)
        naklad = st.checkbox("Zobrazit nákladovou mapu (načítání může chvíli trvat)", value=False, key="mapa_naklad")
        try:
            with st.spinner("Kreslím mapu …"):
                html_mapa = vysl_cache(("mapa", naklad),
                                       lambda: report.build_map(R, cost_layer=naklad, fit=False).get_root().render())
                url_mapy = vysl_cache(("mapa_url", naklad), lambda: mapa_do_souboru(html_mapa))
            if url_mapy and hasattr(st, "iframe"):
                st.iframe(url_mapy, height=680)          # načte se ze serveru, ne přes websocket
                st.markdown(f"[↗ Otevřít mapu v novém okně]({url_mapy})")
            elif hasattr(st, "iframe"):
                st.iframe(html_mapa, height=680)
            else:  # starší Streamlit
                components.html(html_mapa, height=680)
        except Exception as e_mapa:           # noqa: BLE001 – místo bílé obrazovky ukázat důvod
            diagnostika.zapis_vyjimku("mapa výsledku")
            st.error(f"Mapu se nepodařilo vykreslit: {e_mapa}")
        st.caption(f"Výpočet trval {R.trvani_s:.1f} s · rastr {R.grid.ncols} × {R.grid.nrows} buněk po {R.grid.res:.0f} m "
                   f"· {crs_popis(getattr(R.grid, 'crs', CRS_METRIC))} "
                   "· v mapě lze přepínat podklady i vrstvy (vpravo nahoře), včetně nákladové mapy.")

if karta == KARTY[2]:
    if R is None:
        _no_result()
    else:
        st.subheader("Podélný profil")
        st.plotly_chart(vysl_cache("fig_profil", lambda: report.fig_profil(R)), width="stretch", key="pl_profil")
        st.subheader("📍 Stanice a zastávky – výškové umístění")
        st.dataframe(report.tab_stanice(R), hide_index=True, width="stretch")
        st.subheader("Sklony nivelety")
        st.plotly_chart(vysl_cache("fig_sklon", lambda: report.fig_sklon(R)), width="stretch", key="pl_sklon")
        st.subheader("Rychlostní profil")
        st.plotly_chart(vysl_cache("fig_rychlost", lambda: report.fig_rychlost(R)), width="stretch", key="pl_rychlost1")

if karta == KARTY[3]:
    if R is None:
        _no_result()
    else:
        c1, c2 = st.columns([3, 2])
        with c1:
            st.subheader("Souhrn objektů")
            st.dataframe(report.tab_objekty_souhrn(R), hide_index=True, width="stretch")
            st.subheader("Rozdělení délky trati")
            st.dataframe(report.tab_useky_typy(R), hide_index=True, width="stretch")
        with c2:
            st.plotly_chart(vysl_cache("fig_objekty", lambda: report.fig_objekty(R)), width="stretch", key="pl_objekty")
        st.subheader("🏙️ Varianty koridoru: obchvat měst × tunel pod městem")
        if len(R.varianty) > 1:
            st.dataframe(report.tab_varianty(R), hide_index=True, width="stretch")
            st.caption(f"Rozhoduje kritérium J = cena + penalizace demolic + {R.project.vahy.hodnota_casu_mil_min:.0f} "
                       "mil. Kč za každou minutu jízdní doby (nastavení na kartě 🎛️ Koeficienty).")
        else:
            st.write("V oblasti není dost velká zástavba, nebo je tunel pod městem vypnutý – porovnání se neprovádí.")
        if R.vystavba_tunelu_let > 0:
            st.info(f"⏳ Orientační doba výstavby nejdelšího tunelu ≈ {R.vystavba_tunelu_let:.1f} roku "
                    "(informativní, do rozhodování nevstupuje).")
        st.subheader("🛤️ Souběh se stávající tratí a silnicemi")
        if R.soubeh:
            st.dataframe(report.tab_soubeh(R), hide_index=True, width="stretch")
            st.caption(f"Sleva za souběh: {R.sleva_soubeh_mil:,.0f} mil. Kč (už započtena v rozpočtu).".replace(",", " "))
        else:
            st.write("Trať nikde nevede v souběhu se stávající tratí ani hlavní silnicí.")
        st.subheader("🐢 Úseky se sníženou rychlostí")
        if R.omezeni:
            st.dataframe(report.tab_omezeni(R), hide_index=True, width="stretch")
            st.caption(f"Bez těchto úseků by trať stála {R.zaklad_cena_mil / 1000:.2f} mld. Kč a bouralo by se "
                       f"{R.zaklad_demolice} budov.")
        else:
            st.write("Žádné – snížení rychlosti se nikde dostatečně nevyplatilo (nebo je vypnuto).")
        with st.expander("Protokol hledání úseků se sníženou rychlostí"):
            st.text("\n".join(R.omezeni_protokol) or "—")
        st.subheader("Seznam tunelů, estakád a mostů")
        df_o = report.tab_objekty(R)
        if len(df_o):
            st.dataframe(df_o, hide_index=True, width="stretch")
        else:
            st.success("Trasa nepotřebuje žádné tunely, estakády ani mosty. 🎉")
        c1, c2 = st.columns(2)
        with c1:
            st.subheader("Křížení")
            st.dataframe(report.tab_krizeni(R), hide_index=True, width="stretch", height=300)
        with c2:
            st.subheader("Obce v blízkosti trati (bez zastávky)")
            st.dataframe(report.tab_obce(R), hide_index=True, width="stretch", height=300)
        st.subheader("Chráněná území")
        df_ch = report.tab_chranena(R)
        if len(df_ch):
            st.dataframe(df_ch, hide_index=True, width="stretch")
        else:
            st.write("Trať neprotíná chráněná území.")
        st.subheader("Směrové oblouky")
        st.dataframe(report.tab_oblouky(R), hide_index=True, width="stretch", height=300)
        st.subheader("Prodloužení úseků proti vzdušné čáře")
        st.dataframe(report.tab_prodlouzeni(R), hide_index=True, width="stretch")

if karta == KARTY[4]:
    if R is None:
        _no_result()
    else:
        c = st.columns(3)
        metric(c[0], "Celkem vč. rezerv", f"{R.rozpocet.celkem_mil / 1000:.2f} mld. Kč")
        metric(c[1], "Přímé náklady", f"{R.rozpocet.primé_naklady_mil / 1000:.2f} mld. Kč")
        metric(c[2], "Na kilometr", f"{R.rozpocet.na_km_mil:.0f} mil. Kč/km")
        st.plotly_chart(vysl_cache("fig_rozpocet", lambda: report.fig_rozpocet(R)), width="stretch", key="pl_rozpocet")
        st.dataframe(report.tab_rozpocet(R), hide_index=True, width="stretch")
        st.caption("Ceny jsou orientační (±40 %), vhodné pro porovnání variant. Jednotkové ceny lze upravit na kartě 🎛️ Koeficienty.")


@st.fragment
def auto_sekce_gui(R, RJ, J):
    """Porovnání s autem – fragment, aby kliknutí nepřepnulo kartu a nepřepočítávalo zbytek stránky."""
    st.subheader("🚗 Porovnání s autem")
    from planovac import auto as auto_mod

    cz = st.columns([2, 2, 1])
    zdroj_auto = cz[0].selectbox("Zdroj času autem", ["auto", "mapy", "osrm"], key="auto_zdroj",
                                 format_func={"auto": "Automaticky (Mapy.cz s klíčem, jinak OSRM)",
                                              "mapy": "Mapy.cz (API klíč)", "osrm": "OSRM (bez klíče)"}.get)
    klic_in = cz[1].text_input("Mapy.cz API klíč", value=auto_mod.nacti_klic(), type="password",
                               help="Zdarma na developer.mapy.com → Routing API. Uloží se trvale jen na tomto počítači "
                                    "(~/.planovac), nebo nastavte proměnnou MAPY_API_KEY.")
    if klic_in != auto_mod.nacti_klic() and not os.environ.get("MAPY_API_KEY"):
        auto_mod.uloz_klic(klic_in)
        st.toast("API klíč uložen trvale.")
    if auto_mod.nacti_klic() and not os.environ.get("MAPY_API_KEY"):
        st.caption(f"🔑 Klíč je uložen trvale v `{auto_mod.nastaveni_soubor()}` – zůstane i po aktualizaci "
                   "(smazat: vymažte pole).")
    cz[2].write("")
    if cz[2].button("🚗 Načíst", width="stretch", help="Zjistí dobu jízdy autem mezi stanicemi"):
        with st.spinner("Ptám se routovací služby …"):
            R.auto, R.auto_varovani = auto_mod.jizda_autem(report.stanice_pro_auto(R), zdroj_auto)
    if R.auto:
        ta = report.tab_auto(RJ, R.auto, J)
        st.dataframe(ta, hide_index=True, width="stretch")
        st.caption("Zdroj: " + ", ".join(sorted({a.zdroj for a in R.auto})) + ". Čas autem je bez dopravní "
                   "situace (orientační); vlak = vybraný vlak a linka výše. Kladný rozdíl = vlak je rychlejší.")
        try:
            import plotly.graph_objects as go

            cel = ta[ta["Z"] != "CELKEM"]
            fig = go.Figure([go.Bar(name="Vlak", x=cel["Z"] + " → " + cel["Do"],
                                    y=[report.cas_min(x) for x in cel["Vlak"]], marker_color="#1d4ed8"),
                             go.Bar(name="Auto", x=cel["Z"] + " → " + cel["Do"],
                                    y=[report.cas_min(x) for x in cel["Auto"]], marker_color="#9ca3af")])
            fig.update_layout(barmode="group", height=300, margin=dict(l=10, r=10, t=10, b=10),
                              yaxis_title="minut")
            st.plotly_chart(fig, width="stretch", key="pl_auto")
        except Exception:
            pass
    for w_ in R.auto_varovani:
        st.warning(w_)


if karta == KARTY[5]:
    if R is None:
        _no_result()
    else:
        from planovac.pipeline import jizda_pro, matice_pro

        klic = (id(R), repr([(li.nazev, li.vsechny, tuple(li.zastavky)) for li in P.linky]))
        if st.session_state.get("matice_klic") != klic:
            st.session_state.matice = matice_pro(R, P.linky)
            st.session_state.matice_klic = klic
        RM = copy.copy(R)
        RM.matice = st.session_state.matice
        st.subheader("Jízdní doby: vlak × linka")
        st.dataframe(report.tab_matice(RM), hide_index=True, width="stretch")
        st.caption("Linky (kde vlak zastavuje) nastavíte vlevo v „🚉 Linky“ – tabulka se přepočítá hned, "
                   "bez nového návrhu trati.")
        volby = list(VLAKY)
        if R.project.vlak.nazev not in volby:
            volby = [R.project.vlak.nazev] + volby
        c1, c2 = st.columns(2)
        vyber = c1.selectbox("Vlak", volby, index=volby.index(R.project.vlak.nazev))
        vyber_li = c2.selectbox("Linka", list(range(len(P.linky))), format_func=lambda idx: P.linky[idx].nazev)
        J = jizda_pro(R, vyber, P.linky[vyber_li])
        c = st.columns(3)
        metric(c[0], "Celková jízdní doba", fmt_cas(J.celkem_s))
        metric(c[1], "Zastavení", f"{sum(1 for x in J.jizdni_rad[1:-1] if x[3])}")
        metric(c[2], "Průměrná rychlost", f"{R.delka_m / 1000 / max(J.celkem_s / 3600, 1e-9):.0f} km/h")
        RJ = copy.copy(R)
        RJ.jizda = J
        st.subheader("Jízdní řád")
        st.dataframe(report.tab_jizdni_rad(RJ), hide_index=True, width="stretch")
        st.subheader("Úseky mezi zastaveními")
        st.dataframe(
            report.tab_useky_jizdy(RJ), hide_index=True, width="stretch",
            column_config={
                "Délka [km]": st.column_config.NumberColumn("Délka", format="%.1f km"),
                "Jízdní doba": st.column_config.TextColumn("Jízdní doba"),
                "Průměrná rychlost [km/h]": st.column_config.NumberColumn(
                    "Ø rychlost", format="%d km/h",
                    help="Délka úseku / jízdní doba (vč. rozjezdu, brzdění a provozní rezervy)"),
            })
        st.plotly_chart(report.fig_rychlost(R, J), width="stretch", key="pl_rychlost2")
        st.caption(f"Jízdní doby obsahují přirážku {R.project.vlak.rezerva_pct:.0f} % a pobyt v každé zastávce "
                   f"{R.project.vlak.pobyt_stanice_s:.0f} s. Žluté pásy = úseky se sníženou rychlostí.")
        auto_sekce_gui(R, RJ, J)
        st.subheader("Porovnání vlaků (všechny zastávky / bez zastavení)")
        st.dataframe(report.tab_porovnani_vlaku(R), hide_index=True, width="stretch")


# ========================================================================= tab: porovnání variant

if karta == KARTY[6]:
    from planovac import varianty as var_mod

    snimky = st.session_state.snimky_variant
    h1, h2 = st.columns([3, 1.5])
    h1.markdown("Srovnejte více spočítaných variant vedle sebe – např. **povrchová vs. podzemní stanice**, "
                "**200 vs. 320 km/h** nebo **12,5 ‰ vs. 25 ‰** – na jedné mapě i v jednom profilu.")
    st.session_state.auto_porovnani = h2.checkbox(
        "Automaticky ukládat každý výpočet",
        value=st.session_state.get("auto_porovnani", True),
        help="Po každém dokončeném výpočtu automaticky přidá lehký snímek do porovnání.",
    )
    if not snimky:
        st.info("Zatím tu není žádná uložená varianta. Spočítejte trasu (výsledek se uloží automaticky), "
                "pak upravte parametry – např. přepněte stanici na **podzemní** nebo změňte rychlost – a spočítejte ji znovu.")
        if R is not None and st.button("📌 Přidat aktuální výsledek do porovnání", type="primary"):
            _uloz_snimek_varianty(R)
            st.rerun()
    else:
        c_top = st.columns([2.5, 1.2, 1.2])
        zaklad_idx = c_top[0].selectbox(
            "Výchozí varianta pro rozdíly (Δ)",
            list(range(len(snimky))),
            format_func=lambda idx: snimky[idx].nazev,
            key="porovnani_zaklad",
        )
        df_por = var_mod.tab_porovnani(snimky, zaklad_idx)
        c_top[1].download_button(
            "⬇️ Porovnání CSV",
            df_por.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
            "porovnani_variant.csv",
            "text/csv",
            width="stretch",
        )
        if c_top[2].button("🗑️ Vyčistit vše", width="stretch"):
            st.session_state.snimky_variant = []
            st.rerun()

        st.subheader("Srovnávací tabulka")
        st.dataframe(df_por, hide_index=True, width="stretch")

        por_sig = tuple((id(s), s.nazev) for s in snimky)
        por_cache = st.session_state.setdefault("porovnani_cache", {})
        if por_cache.get("_sig") != por_sig:
            por_cache.clear()
            por_cache["_sig"] = por_sig

        st.subheader("🗺️ Společná mapa všech variant")
        try:
            if "mapa_html" not in por_cache:
                por_cache["mapa_html"] = var_mod.mapa_porovnani(snimky).get_root().render()
                por_cache["mapa_url"] = mapa_do_souboru(por_cache["mapa_html"], prefix="porovnani")
            por_html_mapa = por_cache["mapa_html"]
            por_url = por_cache["mapa_url"]
            if por_url and hasattr(st, "iframe"):
                st.iframe(por_url, height=580)
                st.markdown(f"[↗ Otevřít srovnávací mapu v novém okně]({por_url})")
            elif hasattr(st, "iframe"):
                st.iframe(por_html_mapa, height=580)
            else:
                components.html(por_html_mapa, height=580)
        except Exception as e_pm:  # noqa: BLE001
            st.error(f"Srovnávací mapu se nepodařilo vykreslit: {e_pm}")

        st.subheader("📈 Porovnání podélných profilů (nivelet)")
        st.plotly_chart(var_mod.fig_profily_porovnani(snimky), width="stretch", key="pl_por_profily")

        st.subheader("💰 Porovnání nákladů po kategoriích")
        st.plotly_chart(var_mod.fig_ceny_porovnani(snimky), width="stretch", key="pl_por_ceny")

        with st.expander("🔧 Správa uložených variant a export HTML"):
            html_klic = ("html", zaklad_idx)
            if html_klic not in por_cache:
                por_cache[html_klic] = var_mod.porovnani_html(snimky, zaklad_idx).encode("utf-8")
            st.download_button(
                "📄 Stáhnout srovnávací HTML report",
                por_cache[html_klic],
                "porovnani_variant.html",
                "text/html",
            )
            smaz_v = None
            prejmenovano = False
            for idx, sn in enumerate(snimky):
                vc1, vc2, vc3, vc4 = st.columns([3, 2.5, 1.3, 0.8])
                nn = vc1.text_input(f"Varianta {idx + 1}", sn.nazev, label_visibility="collapsed",
                                    key=f"var_nm_{idx}_{len(snimky)}")
                if nn and nn != sn.nazev:
                    sn.nazev = nn
                    prejmenovano = True
                vc2.caption(f"{sn.cas_vypoctu} · {sn.parametry}")
                if vc3.button("↩️ Načíst zadání", key=f"var_load_{idx}", width="stretch",
                              help="Obnoví parametry a body této varianty do editoru"):
                    _set_project(Project.from_yaml(sn.projekt_yaml))
                    st.session_state["karta"] = KARTY[0]
                    st.rerun()
                if vc4.button("🗑️", key=f"var_del_{idx}", width="stretch"):
                    smaz_v = idx
            if smaz_v is not None:
                snimky.pop(smaz_v)
                st.rerun()
            elif prejmenovano:
                st.rerun()

if karta == KARTY[7]:
    koeficienty_tab()

if karta == KARTY[8]:
    if R is None:
        _no_result()
    else:
        stem = bezpecny_nazev_souboru(R.project.nazev)
        # Všechny exporty jsou kešované na aktuální výsledek – kliknutí na libovolné tlačítko je okamžité
        with st.spinner("Připravuji exporty …"):
            html_rep = vysl_cache("exp_html", lambda: report.to_html_report(R))
            geojson_txt = vysl_cache("exp_geojson", lambda: report.to_geojson(R))
            kml_txt = vysl_cache("exp_kml", lambda: report.to_kml(R))
            csv_txt = vysl_cache("exp_csv", lambda: report.to_csv(R))
            yaml_txt = vysl_cache("exp_yaml", lambda: R.project.to_yaml())
            souhrn_txt = vysl_cache("exp_souhrn", lambda: report.souhrn_text(R))

            def _build_zip():
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                    zf.writestr("report.html", html_rep)
                    zf.writestr("trasa.geojson", geojson_txt)
                    zf.writestr("trasa.kml", kml_txt)
                    zf.writestr("profil.csv", csv_txt.encode("utf-8-sig"))
                    zf.writestr("projekt.yaml", yaml_txt)
                    zf.writestr("souhrn.txt", souhrn_txt)
                return buf.getvalue()

            zip_bytes = vysl_cache("exp_zip", _build_zip)

        c = st.columns(3)
        c[0].download_button("📄 HTML report", html_rep.encode("utf-8"), f"{stem}_report.html", "text/html",
                             width="stretch")
        c[1].download_button("🗺️ GeoJSON", geojson_txt.encode("utf-8"), f"{stem}.geojson",
                             "application/geo+json", width="stretch")
        c[2].download_button("🌍 KML (Google Earth)", kml_txt.encode("utf-8"), f"{stem}.kml",
                             "application/vnd.google-earth.kml+xml", width="stretch")
        c = st.columns(3)
        c[0].download_button("📊 Profil CSV (Excel)", csv_txt.encode("utf-8-sig"), f"{stem}_profil.csv",
                             "text/csv", width="stretch")
        c[1].download_button("⚙️ Projekt YAML", yaml_txt.encode("utf-8"), f"{stem}.yaml", "text/yaml",
                             width="stretch")
        c[2].download_button("📦 Vše v ZIP", zip_bytes, f"{stem}.zip", "application/zip", width="stretch",
                             type="primary")
        if st.button("💾 Uložit výstupy do složky vystupy/"):
            files = report.export_all(R, OUTPUT_DIR / stem)
            st.success(f"Uloženo do {files['report'].parent}")
        st.subheader("Souhrn")
        st.code(souhrn_txt, language=None)

if karta == KARTY[9]:
    navod = ROOT / "docs" / "NAVOD.md"
    st.markdown(navod.read_text(encoding="utf-8") if navod.exists() else "Návod nenalezen (docs/NAVOD.md).")
