"""Porovnání více spočítaných variant trati vedle sebe.

Ukládá jen lehký snímek výsledku (:class:`VariantaSnimek`, řádově stovky kB místo stovek MB
celého výškového modelu a nákladového rastru), takže uživatel může snadno srovnat např.:
* povrchovou vs. podzemní stanici (−25 m pod městem),
* 200 km/h vs. 320 km/h,
* 12,5 ‰ (smíšený provoz) vs. 25 ‰ (osobní VRT).

Všechny uložené varianty lze zobrazit současně na jedné mapě, v jednom grafu podélného
profilu, v porovnávací tabulce s rozdíly oproti zvolené výchozí variantě a exportovat do HTML/CSV.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import html

import numpy as np
import pandas as pd

from .geo import CRS_METRIC, VYCHOZI_POHLED_MAPY, xy_array_to_latlon
from .pipeline import Result
from . import report
from .traction import fmt_cas

BARVY_VARIANT = [
    "#1e3c72",  # tmavě modrá
    "#e74c3c",  # červená
    "#16a085",  # tyrkysová
    "#8e44ad",  # fialová
    "#d35400",  # oranžová
    "#2c3e50",  # antracitová
    "#27ae60",  # zelená
    "#c0392b",  # vínová
]


@dataclass
class VariantaSnimek:
    """Kompaktní snímek jednoho výpočtu (bez velkých rastrů DEM/CostSurface)."""

    nazev: str
    cas_vypoctu: str
    souhrn: dict
    parametry: str
    projekt_yaml: str
    latlon: list[list[float]]              # zjednodušená osa [lat, lon] pro mapu
    s_km: np.ndarray                       # zjednodušené staničení [km] pro profil
    z_teren: np.ndarray                    # výška terénu [m n. m.]
    z_kolej: np.ndarray                    # výška nivelety [m n. m.]
    stanice: list[dict]                    # [{nazev, lat, lon, typ, umisteni, km, vyska_rel}]
    polozky_rozpoctu: dict[str, float] = field(default_factory=dict)  # položka -> mil. Kč
    kriterium_J_mld: float = 0.0


def _vychozi_nazev_varianty(r: Result, cislo: int = 1) -> str:
    n = r.project.navrh
    podz = [b for b in r.project.body if b.je_podzemni]
    extra = ""
    if podz:
        extra = f" · podzemní ({len(podz)})"
    return f"{cislo}. {r.project.nazev} ({n.rychlost_kmh:.0f} km/h, {n.max_sklon_promile:g} ‰{extra})"


def vytvor_snimek(r: Result, nazev: str | None = None, cislo: int = 1) -> VariantaSnimek:
    """Vytvoří kompaktní :class:`VariantaSnimek` z plného výsledku ``Result``."""
    S = report.souhrn(r)
    n_pts = len(r.osa.s)
    krok = max(1, n_pts // 1200)
    idx = np.arange(0, n_pts, krok)
    if idx[-1] != n_pts - 1:
        idx = np.append(idx, n_pts - 1)
    crs = getattr(r.grid, "crs", CRS_METRIC)
    latlon = xy_array_to_latlon(r.osa.xy[idx], crs=crs)
    stanice = []
    for b, bs in zip(r.project.body, r.osa.body_s):
        if not b.je_stanice:
            continue
        i = min(int(np.searchsorted(r.osa.s, bs)), len(r.osa.s) - 1)
        stanice.append({
            "nazev": b.nazev,
            "lat": b.lat,
            "lon": b.lon,
            "typ": b.typ,
            "umisteni": b.popis_umisteni(),
            "km": round(bs / 1000.0, 2),
            "vyska_rel": round(float(r.z_kolej[i] - r.z_teren[i]), 1),
        })
    polozky = {p.nazev: round(p.cena_mil, 1) for p in r.rozpocet.polozky if abs(p.cena_mil) > 0.1}
    pen_dem = r.project.vahy.penalizace_demolice_mil * r.project.vahy.budovy * len(r.analyza.demolice_idx)
    hod_cas = r.project.vahy.hodnota_casu_mil_min * r.jizda.celkem_s / 60.0
    J_mld = (r.rozpocet.celkem_mil + pen_dem + hod_cas) / 1000.0
    nav = r.project.navrh
    param = (f"{nav.rychlost_kmh:.0f} km/h · max. sklon {nav.max_sklon_promile:g} ‰ · "
             f"prodloužení {nav.max_prodlouzeni_pct:.0f} % · rastr {r.grid.res:.0f} m")
    return VariantaSnimek(
        nazev=(nazev or "").strip() or _vychozi_nazev_varianty(r, cislo),
        cas_vypoctu=datetime.now().strftime("%H:%M:%S"),
        souhrn=S,
        parametry=param,
        projekt_yaml=r.project.to_yaml(),
        latlon=latlon,
        s_km=(r.osa.s[idx] / 1000.0).astype(np.float32),
        z_teren=r.z_teren[idx].astype(np.float32),
        z_kolej=r.z_kolej[idx].astype(np.float32),
        stanice=stanice,
        polozky_rozpoctu=polozky,
        kriterium_J_mld=J_mld,
    )


def tab_porovnani(snimky: list[VariantaSnimek], zaklad_idx: int = 0) -> pd.DataFrame:
    """Srovnávací tabulka všech uložených variant s rozdíly proti zvolené výchozí variantě."""
    if not snimky:
        return pd.DataFrame()
    zaklad_idx = max(0, min(zaklad_idx, len(snimky) - 1))
    z = snimky[zaklad_idx].souhrn
    rows = []
    for i, sn in enumerate(snimky):
        s = sn.souhrn
        je_z = i == zaklad_idx
        dcena = s["cena_mld"] - z["cena_mld"]
        dcas = (s["jizdni_doba_s"] - z["jizdni_doba_s"]) / 60.0
        ddem = s["demolice"] - z["demolice"]
        rows.append({
            "Varianta": ("⭐ " if je_z else "") + sn.nazev,
            "Délka [km]": round(s["delka_km"], 2),
            "Cena [mld. Kč]": round(s["cena_mld"], 2),
            "Δ cena [mld.]": "výchozí" if je_z else f"{dcena:+.2f}",
            "Cena/km [mil.]": round(s["cena_mil_km"]),
            "Jízdní doba": fmt_cas(s["jizdni_doba_s"]),
            "Δ čas [min]": "výchozí" if je_z else f"{dcas:+.1f}",
            "Expres": fmt_cas(s["express_s"]),
            "Tunely [km]": round(s["tunely_km"] + s["hloubene_km"], 2),
            "Estakády+mosty [km]": round(s["estakady_km"] + s["mosty_km"], 2),
            "Demolice": int(s["demolice"]),
            "Δ demolic": "výchozí" if je_z else f"{ddem:+d}",
            "Podzemní st.": int(s["podzemni_stanice"]),
            "Max. sklon [‰]": round(s["max_sklon"], 1),
            "Kritérium J [mld.]": round(sn.kriterium_J_mld, 2),
        })
    return pd.DataFrame(rows)


def mapa_porovnani(snimky: list[VariantaSnimek]):
    """Interaktivní mapa zobrazující všechny porovnávané varianty současně v odlišných barvách."""
    import folium
    from folium import plugins

    all_lat = [p[0] for sn in snimky for p in sn.latlon]
    all_lon = [p[1] for sn in snimky for p in sn.latlon]
    if not all_lat:
        center, zoom_def = VYCHOZI_POHLED_MAPY
        return folium.Map(location=center, zoom_start=zoom_def)
    span = max(max(all_lon) - min(all_lon), (max(all_lat) - min(all_lat)) * 1.5, 1e-3)
    zoom = int(np.clip(np.floor(np.log2(360.0 / span * 2.6)), 5, 15))
    m = folium.Map(location=[(min(all_lat) + max(all_lat)) / 2, (min(all_lon) + max(all_lon)) / 2],
                   zoom_start=zoom, tiles=None, control_scale=True)
    folium.TileLayer("OpenStreetMap", name="Mapa OSM").add_to(m)
    folium.TileLayer("https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png", name="Topografická",
                     attr="© OpenTopoMap, © OpenStreetMap", max_zoom=17, show=False).add_to(m)
    folium.TileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
                     name="Satelit (Esri)", attr="Tiles © Esri", show=False).add_to(m)

    legend_rows = []
    for i, sn in enumerate(snimky):
        barva = BARVY_VARIANT[i % len(BARVY_VARIANT)]
        s = sn.souhrn
        fg = folium.FeatureGroup(sn.nazev, show=True)
        tip = (f"<b>{html.escape(sn.nazev)}</b><br>"
               f"délka {s['delka_km']:.1f} km · cena {s['cena_mld']:.2f} mld. Kč<br>"
               f"jízdní doba {fmt_cas(s['jizdni_doba_s'])} · demolice {s['demolice']}<br>"
               f"tunely {s['tunely_km'] + s['hloubene_km']:.2f} km · estakády {s['estakady_km'] + s['mosty_km']:.2f} km")
        folium.PolyLine(sn.latlon, color="white", weight=7, opacity=0.75).add_to(fg)
        folium.PolyLine(sn.latlon, color=barva, weight=4.5, opacity=0.92,
                        tooltip=folium.Tooltip(tip)).add_to(fg)
        fg.add_to(m)
        legend_rows.append(
            f'<div><span style="display:inline-block;width:22px;height:5px;background:{barva};'
            f'margin-right:6px;vertical-align:middle;border-radius:2px"></span>{html.escape(sn.nazev)}</div>'
        )

    # stanice z první varianty
    for st in snimky[0].stanice:
        folium.CircleMarker(
            [st["lat"], st["lon"]], radius=6, color="#1e3c72", fill=True, fill_color="#fff",
            fill_opacity=1.0, weight=2.5, tooltip=f"🚉 {st['nazev']}",
        ).add_to(m)

    leg_html = (
        '<div style="position: fixed; bottom: 24px; left: 12px; z-index: 9999; background: rgba(255,255,255,0.94); '
        'padding: 10px 12px; border-radius: 10px; box-shadow: 0 2px 10px rgba(0,0,0,.25); '
        'font: 13px/1.5 system-ui, sans-serif;"><div style="font-weight:600; margin-bottom:4px;">Porovnávané varianty</div>'
        + "".join(legend_rows) + "</div>"
    )
    m.get_root().html.add_child(folium.Element(leg_html))
    plugins.Fullscreen(position="topleft", title="Celá obrazovka", title_cancel="Zavřít").add_to(m)
    folium.LayerControl(collapsed=False).add_to(m)
    m.get_root().script.add_child(folium.Element(
        f"window.addEventListener('resize', function() {{ {m.get_name()}.invalidateSize(); }});"))
    return m


def fig_profily_porovnani(snimky: list[VariantaSnimek]):
    """Podélné profily (nivelety) všech variant v jednom grafu."""
    import plotly.graph_objects as go

    fig = go.Figure()
    if not snimky:
        return fig
    # terén první varianty jako orientační podklad
    fig.add_trace(go.Scatter(
        x=snimky[0].s_km, y=snimky[0].z_teren, name=f"terén ({snimky[0].nazev[:24]})",
        fill="tozeroy", line=dict(color="#b0a096", width=1, dash="dot"),
        fillcolor="rgba(161,136,127,0.22)",
        hovertemplate="km %{x:.2f}<br>terén %{y:.1f} m<extra></extra>",
    ))
    for i, sn in enumerate(snimky):
        barva = BARVY_VARIANT[i % len(BARVY_VARIANT)]
        fig.add_trace(go.Scatter(
            x=sn.s_km, y=sn.z_kolej, name=sn.nazev, mode="lines",
            line=dict(color=barva, width=3),
            hovertemplate="km %{x:.2f}<br>niveleta %{y:.1f} m<extra>" + sn.nazev + "</extra>",
        ))
    fig.update_layout(
        height=400, margin=dict(l=50, r=20, t=30, b=40), hovermode="x unified",
        xaxis_title="staničení [km]", yaxis_title="nadmořská výška [m n. m.]",
        legend=dict(orientation="h", y=-0.22), template="plotly_white",
    )
    return fig


def fig_ceny_porovnani(snimky: list[VariantaSnimek]):
    """Porovnání hlavních nákladových skupin mezi variantami."""
    import plotly.graph_objects as go

    kategorie = [
        ("Trať + technologie", ("Železniční svršek a spodek", "Trakce, zabezpečení (ETCS), napájení")),
        ("Zemní práce + pozemky", ("Násypy", "Výkopy a zářezy", "Výkup pozemků (trvalý zábor)")),
        ("Tunely", ("Tunely ražené", "Tunelové portály", "Tunely hloubené")),
        ("Estakády + mosty", ("Estakády", "Mosty")),
        ("Stanice a zastávky", ("Mezilehlé stanice", "Malé zastávky",
                                "Podzemní stanice / zastávky (příplatek za hloubku)",
                                "Koncové stanice / napojení uzlů")),
        ("Křížení + demolice", ("Křížení silnic (nadjezdy/podjezdy)", "Křížení železnic", "Výkup a demolice budov")),
    ]
    fig = go.Figure()
    for i, sn in enumerate(snimky):
        barva = BARVY_VARIANT[i % len(BARVY_VARIANT)]
        hodnoty = [sum(sn.polozky_rozpoctu.get(k, 0.0) for k in klice) / 1000.0 for _, klice in kategorie]
        fig.add_trace(go.Bar(
            name=sn.nazev, x=[k[0] for k in kategorie], y=hodnoty, marker_color=barva,
            hovertemplate="%{x}: %{y:.2f} mld. Kč<extra>" + sn.nazev + "</extra>",
        ))
    fig.update_layout(
        barmode="group", height=360, margin=dict(l=50, r=20, t=20, b=40),
        yaxis_title="přímé náklady [mld. Kč]", template="plotly_white",
        legend=dict(orientation="h", y=-0.25),
    )
    return fig


def porovnani_html(snimky: list[VariantaSnimek], zaklad_idx: int = 0) -> str:
    """Samostatný HTML report s porovnáním všech variant."""
    df = tab_porovnani(snimky, zaklad_idx)
    m_html = mapa_porovnani(snimky).get_root().render()
    f1 = fig_profily_porovnani(snimky).to_html(full_html=False, include_plotlyjs="cdn")
    f2 = fig_ceny_porovnani(snimky).to_html(full_html=False, include_plotlyjs=False)
    srcdoc = html.escape(m_html, quote=True)
    return f"""<!doctype html><html lang="cs"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Porovnání variant – Plánovač tratí</title>
<style>{report.REPORT_CSS}</style></head><body>
<header><h1>⚖️ Porovnání variant tratí</h1>
<p>Počet porovnávaných variant: {len(snimky)} · vygenerováno {datetime.now():%d. %m. %Y %H:%M} programem Plánovač tratí</p></header>
<main>
<section><h2>Srovnávací tabulka</h2>{df.to_html(index=False, border=0, escape=True)}</section>
<section><h2>Mapa variant</h2><iframe srcdoc="{srcdoc}"></iframe></section>
<section><h2>Porovnání podélných profilů</h2>{f1}</section>
<section><h2>Porovnání nákladů</h2>{f2}</section>
</main><footer>Vygenerováno programem Plánovač tratí. Výsledky jsou orientační studie.</footer></body></html>"""
