"""Směrové (půdorysné) řešení: přímé + kružnicové oblouky s R >= R_min.

Postup:
1. Lomené čáry koridorů se zjednoduší (Douglas–Peucker) na vrcholy (PI).
2. Každá mezilehlá stanice / průjezdní bod se nahradí dvojicí vrcholů před
   a za bodem ve směru osy – bod tak leží na přímé (nástupiště je v přímé).
3. Do každého vrcholu se vloží kružnicový oblouk s co největším poloměrem
   (až do doporučeného), který se vejde mezi sousední oblouky. Pokud se
   nevejde ani minimální poloměr, odstraní se vrchol s nejmenší odchylkou od
   spojnice sousedů a postup se opakuje.
4. Výsledná osa se navzorkuje po 10 m (souřadnice, staničení, křivost).

Přechodnice se nemodelují (zjednodušení, vliv na délku i cenu je zanedbatelný).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .geo import douglas_peucker


@dataclass
class Prvek:
    typ: str          # "přímá" | "oblouk"
    s0: float
    s1: float
    R: float = 0.0
    smer: str = ""    # "L" / "P"

    @property
    def delka(self) -> float:
        return self.s1 - self.s0


@dataclass
class Alignment:
    xy: np.ndarray            # vzorky osy (N×2)
    s: np.ndarray             # staničení (m)
    krivost: np.ndarray       # 1/R se znaménkem (+ vlevo)
    prvky: list[Prvek]
    body_s: list[float]       # staničení zadaných bodů trasy
    varovani: list[str] = field(default_factory=list)
    pis: list | None = None   # vrcholy lomené čáry (pro další zpřesnění osy), viz ``zlepsi_osu``
    Rmin: float = 0.0
    Rpref: float = 0.0

    @property
    def delka(self) -> float:
        return float(self.s[-1])

    def polomer(self) -> np.ndarray:
        with np.errstate(divide="ignore"):
            return np.where(np.abs(self.krivost) > 1e-9, 1.0 / np.abs(self.krivost), np.inf)


@dataclass
class _PI:
    xy: np.ndarray
    fixed: bool = False       # nelze odstranit (koncový bod, okraj nástupiště)
    req_after: float = 0.0    # požadovaná délka přímé za tímto vrcholem
    sym_after: bool = False   # přímá za vrcholem musí být symetrická kolem bodu (nástupiště)
    rmin: float = 0.0         # minimální poloměr v tomto vrcholu (menší v úseku se sníženou rychlostí)


def _unit(v):
    n = np.hypot(*v)
    return v / n if n > 1e-12 else np.array([1.0, 0.0])


def _build_pis(points_xy, je_stanice, seg_paths, Lp, tol, Rpref, R_stanice=None, faktor: float = 1.0) -> list[_PI]:
    """``faktor`` < 1 zkrátí pomocné úseky kolem zadaných bodů (nouzově i nástupiště) – záchrana proti smyčce."""
    n = len(points_xy)
    # 1) surová posloupnost vrcholů: (xy, index zadaného bodu nebo None)
    raw: list[tuple[np.ndarray, int | None]] = [(np.asarray(points_xy[0], float), 0)]
    for i in range(n - 1):
        path = np.asarray(seg_paths[i], dtype=float)
        keep = douglas_peucker(path, tol)
        for k in keep[1:-1]:
            raw.append((path[k], None))
        raw.append((np.asarray(points_xy[i + 1], float), i + 1))

    Lps = list(Lp) if hasattr(Lp, "__len__") else [Lp] * n      # délka nástupiště po bodech
    half = [Lps[j] / 2 if je_stanice[j] else 0.0 for j in range(n)]
    # vzdálenost pomocných vrcholů od bodu: polovina nástupiště + tečna oblouku
    # (bod rozdělí lom osy na dva oblouky, každý s úhlem ~ Δ/2)
    idx_of = [k for k, (_, j) in enumerate(raw) if j is not None]
    dist_D = []
    for j in range(n):
        if j in (0, n - 1):
            dist_D.append(half[j])
            continue
        k = idx_of[j]
        u = _unit(raw[k][0] - raw[k - 1][0])
        v = _unit(raw[k + 1][0] - raw[k][0])
        delta = np.arccos(np.clip(np.dot(u, v), -1, 1))
        R_j = min(Rpref, R_stanice) if (R_stanice and je_stanice[j]) else Rpref
        dist_D.append(half[j] + 1.2 * R_j * np.tan(delta / 4) + 40.0)
    # pomocné vrcholy nesmí přesáhnout sousední zadaný bod: mezeru k sousednímu mezilehlému bodu si dělí napůl
    # (bez toho se u blízkých průjezdních bodů pomocné vrcholy překříží a vznikne spirála)
    P = [np.asarray(p, float) for p in points_xy]
    D_pred, D_za = list(dist_D), list(dist_D)
    for j in range(1, n - 1):
        for sous, cil in ((j - 1, D_pred), (j + 1, D_za)):
            gap = float(np.hypot(*(P[sous] - P[j])))
            lim = 0.45 * gap if 0 < sous < n - 1 else 0.9 * gap - half[sous]
            cil[j] = min(cil[j], max(lim, half[j]))
        if faktor < 1.0:
            # nouzově: kratší pomocné úseky; při faktor < 0,5 i kratší nástupiště (jinak by vznikla smyčka)
            spodni = half[j] if faktor >= 0.5 else 0.0
            D_pred[j] = max(D_pred[j] * faktor, spodni, 2.0)
            D_za[j] = max(D_za[j] * faktor, spodni, 2.0)
        if je_stanice[j]:                      # nástupiště je symetrické kolem bodu
            D_pred[j] = D_za[j] = min(D_pred[j], D_za[j])
        dist_D[j] = max(D_pred[j], D_za[j])
    # 2) vrcholy uvnitř zóny mezilehlého bodu (nástupiště) zahodit
    keep_raw = []
    for xy, j in raw:
        if j is None and any(
            np.hypot(*(xy - np.asarray(points_xy[m], float))) < dist_D[m] + 30.0 for m in range(1, n - 1)
        ):
            continue
        keep_raw.append((xy, j))

    out: list[_PI] = []
    for idx, (xy, j) in enumerate(keep_raw):
        if j is None:
            out.append(_PI(xy))
        elif j == 0:
            out.append(_PI(xy, fixed=True, req_after=half[0]))
        elif j == n - 1:
            if out:
                out[-1].req_after = max(out[-1].req_after, half[j])
            out.append(_PI(xy, fixed=True))
        else:
            t = _unit(keep_raw[idx + 1][0] - keep_raw[idx - 1][0])
            out.append(_PI(xy - D_pred[j] * t, fixed=True, req_after=2 * half[j], sym_after=True))
            out.append(_PI(xy + D_za[j] * t, fixed=True))
    cleaned: list[_PI] = []
    for p in out:
        if cleaned and np.hypot(*(p.xy - cleaned[-1].xy)) < 1.0 and not p.fixed:
            continue
        cleaned.append(p)
    return cleaned


def _deflections(pis: list[_PI]) -> np.ndarray:
    n = len(pis)
    d = np.zeros(n)
    for k in range(1, n - 1):
        u = _unit(pis[k].xy - pis[k - 1].xy)
        v = _unit(pis[k + 1].xy - pis[k].xy)
        d[k] = np.arccos(np.clip(np.dot(u, v), -1.0, 1.0))
    return d


def _fit_radii(pis, Rmin, Rpref):
    n = len(pis)
    delta = _deflections(pis)
    t = np.tan(np.minimum(delta, np.pi * 0.999) / 2)
    seg_len = np.array([np.hypot(*(pis[j + 1].xy - pis[j].xy)) for j in range(n - 1)])
    avail = np.array([seg_len[j] - max(pis[j].req_after, 0.0) for j in range(n - 1)])
    T_max = np.full(n, np.inf)
    for j in range(n - 1):
        a, b = t[j], t[j + 1]
        tot = a + b
        if tot <= 1e-12:
            continue
        if pis[j].sym_after:
            # nástupiště uprostřed přímé – každý oblouk smí zabrat jen svou polovinu rezervy
            fa = fb = 0.5
        else:
            fa, fb = a / tot, b / tot
        T_max[j] = min(T_max[j], max(avail[j], 0) * fa)
        T_max[j + 1] = min(T_max[j + 1], max(avail[j], 0) * fb)
    R = np.full(n, Rpref)
    for k in range(1, n - 1):
        if t[k] > 1e-9:
            R[k] = min(Rpref, T_max[k] / t[k])
    return R, delta


def fit_alignment(points_xy, je_stanice, seg_paths, Rmin, Rpref, Lp=400.0, tol=150.0, ds=10.0,
                  zony: list[tuple[float, float, float]] | None = None, ref_xy: np.ndarray | None = None,
                  rmin_useky: list[float] | None = None,
                  stanice_zona: tuple[list, float, float] | None = None) -> Alignment:
    """Vloží přímé a oblouky do koridorů (viz ``_fit_alignment``) a zaručí, že se osa nekříží sama se sebou.

    Kdyby se křížila (blízké zadané body, ostré lomy), zkrátí postupně pomocné úseky kolem zadaných bodů,
    nakonec vede osu přímo zadanými body s vepsanými oblouky.
    """
    al = None
    for faktor in (1.0, 0.6, 0.3, 0.1, 0.0):
        al = _fit_alignment(points_xy, je_stanice, seg_paths, Rmin, Rpref, Lp, tol, ds, zony, ref_xy, rmin_useky,
                            stanice_zona, faktor)
        if _bez_smycky(al.xy):
            if faktor < 0.5 and any(je_stanice[1:-1]):
                al.varovani.append("Zadané body jsou příliš blízko sebe nebo v ostrém úhlu – aby osa netvořila "
                                   "smyčku, bylo u některé mezilehlé stanice zkráceno nástupiště.")
            return al
    if _bez_smycky(np.asarray(points_xy, float)):
        al.varovani.append("Osa se kříží sama se sebou – zadané body jsou příliš blízko sebe nebo se trasa mezi nimi "
                           "vrací; upravte jejich polohu.")
    else:
        al.varovani.append("Osa se kříží sama se sebou – kříží se už samotná spojnice zadaných bodů, upravte jejich pořadí.")
    return al


def _fit_alignment(points_xy, je_stanice, seg_paths, Rmin, Rpref, Lp=400.0, tol=150.0, ds=10.0,
                  zony: list[tuple[float, float, float]] | None = None, ref_xy: np.ndarray | None = None,
                  rmin_useky: list[float] | None = None,
                  stanice_zona: tuple[list, float, float] | None = None, faktor: float = 1.0) -> Alignment:
    """Vloží přímé a oblouky do koridorů (jeden pokus; ``faktor`` viz ``_build_pis``).

    ``rmin_useky`` – min. poloměr pro každý úsek mezi sousedními zadanými body (ručně snížená rychlost úseku);
    vrchol patří úseku, jehož koridor je mu nejblíž.
    ``zony`` – úseky se sníženou rychlostí [(s0, s1, Rmin_zóny)] ve staničení osy ``ref_xy``;
    vrcholy, které na ni padnou do zóny, smí mít oblouk až s poloměrem Rmin_zóny.
    ``stanice_zona`` – (polohy stanic, vzdálenost, Rmin): vrcholy do této vzdálenosti od stanice smí mít oblouk
    až s poloměrem Rmin (vlak tam stejně brzdí / rozjíždí se) a přímá u nástupiště se počítá pro tento poloměr.
    """
    pis = _build_pis(points_xy, je_stanice, seg_paths, Lp, tol, Rpref,
                     stanice_zona[2] if stanice_zona else None, faktor)
    varovani: list[str] = []
    # odstranit téměř přímé vrcholy
    if len(pis) > 2:
        d0 = _deflections(pis)
        pis = [p for k, p in enumerate(pis) if p.fixed or k in (0, len(pis) - 1) or d0[k] > np.radians(0.05)]
    for p in pis:
        p.rmin = Rmin
    if rmin_useky and any(r < Rmin - 1e-6 for r in rmin_useky):
        from shapely.geometry import LineString, Point

        cesty = [LineString(np.asarray(sp, float)) for sp in seg_paths]
        for p in pis:
            if p.fixed:
                continue
            pt = Point(p.xy)
            i = int(np.argmin([c.distance(pt) for c in cesty]))
            p.rmin = min(p.rmin, rmin_useky[i])
    if zony and ref_xy is not None and len(ref_xy) > 1:
        from shapely.geometry import LineString, Point

        ref = LineString(ref_xy)
        for p in pis:
            if p.fixed:
                continue
            sp = ref.project(Point(p.xy))
            for s0, s1, rz in zony:
                if s0 <= sp <= s1:
                    p.rmin = min(p.rmin, rz)

    if stanice_zona:
        st_xy, zona, R_st = stanice_zona
        for p in pis:
            if any(np.hypot(*(p.xy - np.asarray(q, float))) <= zona for q in st_xy):
                p.rmin = min(p.rmin, R_st)
    # vrcholy s lomem přes ~115° (vracení osy) – z nich by vznikla smyčka
    if len(pis) > 2:
        d0 = _deflections(pis)
        pis = [p for k, p in enumerate(pis) if p.fixed or k in (0, len(pis) - 1) or d0[k] < 2.0]

    def rmin_arr():
        return np.array([p.rmin for p in pis])

    for _ in range(10 * len(pis) + 10):
        R, delta = _fit_radii(pis, Rmin, Rpref)
        rm = rmin_arr()
        bad = [k for k in range(1, len(pis) - 1) if delta[k] > 1e-6 and R[k] < rm[k] - 1e-6]
        if not bad:
            break
        k = min(bad, key=lambda q: R[q] / rm[q])
        cand = [q for q in (k - 1, k, k + 1) if 0 < q < len(pis) - 1 and not pis[q].fixed]
        if not cand:
            # všechny okolní vrcholy jsou pevné – ponecháme menší poloměr (rychlostní omezení)
            others = [q for q in bad if any(0 < z < len(pis) - 1 and not pis[z].fixed for z in (q - 1, q, q + 1))]
            if not others:
                break
            k = min(others, key=lambda q: R[q] / rm[q])
            cand = [q for q in (k - 1, k, k + 1) if 0 < q < len(pis) - 1 and not pis[q].fixed]

        def dev(q):
            a, b, p = pis[q - 1].xy, pis[q + 1].xy, pis[q].xy
            ab = b - a
            L = np.hypot(*ab)
            if L < 1e-9:
                return 0.0
            return abs(ab[0] * (p[1] - a[1]) - ab[1] * (p[0] - a[0])) / L

        q = min(cand, key=dev)
        pis.pop(q)
    R, delta = _fit_radii(pis, Rmin, Rpref)
    # pojistka proti smyčce: dokud se osa kříží sama se sebou, odebírat volný vrchol s největším lomem
    for _ in range(len(pis)):
        if _bez_smycky(_generate(pis, R, delta, points_xy, max(ds, 20.0), []).xy):
            break
        volne = [k for k in range(1, len(pis) - 1) if not pis[k].fixed]
        if not volne:
            break
        pis.pop(max(volne, key=lambda k: delta[k]))
        R, delta = _fit_radii(pis, Rmin, Rpref)
    rm = rmin_arr()
    for k in range(1, len(pis) - 1):
        if delta[k] > 1e-6 and R[k] < rm[k] - 1e-6:
            varovani.append(
                f"Oblouk u vrcholu {k} má poloměr jen {R[k]:.0f} m (< {Rmin:.0f} m) – stanice/průjezdní body "
                "jsou příliš blízko sebe nebo v ostrém úhlu; v oblouku platí snížená rychlost."
            )
    al = _generate(pis, R, delta, points_xy, ds, varovani)
    al.pis, al.Rmin, al.Rpref = pis, Rmin, Rpref
    return al


def _bez_smycky(xy: np.ndarray) -> bool:
    """True, když se osa nikde nekříží sama se sebou."""
    from shapely.geometry import LineString

    return len(xy) < 4 or LineString(xy).is_simple


def _generate(pis, R, delta, points_xy, ds, varovani) -> Alignment:
    n = len(pis)
    xs: list[np.ndarray] = []
    ks: list[np.ndarray] = []
    prvky: list[Prvek] = []
    s_cur = 0.0
    cur = pis[0].xy.copy()

    def add_line(p, q):
        nonlocal s_cur
        L = float(np.hypot(*(q - p)))
        if L < 1e-6:
            return
        m = max(1, int(np.ceil(L / ds)))
        tt = np.linspace(0, 1, m + 1)[1:]
        xs.append(p + np.outer(tt, q - p))
        ks.append(np.zeros(m))
        if prvky and prvky[-1].typ == "přímá":
            prvky[-1].s1 = s_cur + L
        else:
            prvky.append(Prvek("přímá", s_cur, s_cur + L))
        s_cur += L

    xs.append(cur[None, :])
    ks.append(np.zeros(1))
    for k in range(1, n - 1):
        if delta[k] < 1e-6 or not np.isfinite(R[k]) or R[k] < 1.0:
            add_line(cur, pis[k].xy)
            cur = pis[k].xy.copy()
            continue
        u = _unit(pis[k].xy - pis[k - 1].xy)
        v = _unit(pis[k + 1].xy - pis[k].xy)
        T = R[k] * np.tan(delta[k] / 2)
        tc = pis[k].xy - T * u
        ct = pis[k].xy + T * v
        add_line(cur, tc)
        left = (u[0] * v[1] - u[1] * v[0]) > 0
        nrm = np.array([-u[1], u[0]]) if left else np.array([u[1], -u[0]])
        c = tc + R[k] * nrm
        a0 = np.arctan2(tc[1] - c[1], tc[0] - c[0])
        sweep = delta[k] if left else -delta[k]
        La = R[k] * delta[k]
        m = max(2, int(np.ceil(La / ds)))
        ang = a0 + sweep * np.linspace(0, 1, m + 1)[1:]
        xs.append(np.column_stack([c[0] + R[k] * np.cos(ang), c[1] + R[k] * np.sin(ang)]))
        ks.append(np.full(m, (1 if left else -1) / R[k]))
        prvky.append(Prvek("oblouk", s_cur, s_cur + La, float(R[k]), "L" if left else "P"))
        s_cur += La
        cur = ct
    add_line(cur, pis[-1].xy)
    xy = np.vstack(xs)
    k_arr = np.concatenate(ks)
    s = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(xy, axis=0).T))])
    # staničení zadaných bodů = nejbližší vzorek
    body_s = []
    for p in points_xy:
        d = np.hypot(xy[:, 0] - p[0], xy[:, 1] - p[1])
        body_s.append(float(s[int(np.argmin(d))]))
    return Alignment(xy=xy, s=s, krivost=k_arr, prvky=prvky, body_s=body_s, varovani=varovani)


def _generate_xy(pis, R, delta, ds: float) -> np.ndarray:
    """Rychlá verze ``_generate`` vracející pouze souřadnice osy (pro hodnocení kandidátů ve ``zlepsi_osu``)."""
    n = len(pis)
    xs: list[np.ndarray] = [pis[0].xy[None, :]]
    cur = pis[0].xy

    def add_line(p, q):
        dx, dy = q[0] - p[0], q[1] - p[1]
        L = float(np.hypot(dx, dy))
        if L < 1e-6:
            return
        m = max(1, int(np.ceil(L / ds)))
        tt = np.linspace(0.0, 1.0, m + 1)[1:]
        xs.append(np.column_stack([p[0] + dx * tt, p[1] + dy * tt]))

    for k in range(1, n - 1):
        dk = delta[k]
        rk = R[k]
        if dk < 1e-6 or not np.isfinite(rk) or rk < 1.0:
            add_line(cur, pis[k].xy)
            cur = pis[k].xy
            continue
        u = _unit(pis[k].xy - pis[k - 1].xy)
        v = _unit(pis[k + 1].xy - pis[k].xy)
        T = rk * np.tan(dk * 0.5)
        tc = pis[k].xy - T * u
        ct = pis[k].xy + T * v
        add_line(cur, tc)
        left = (u[0] * v[1] - u[1] * v[0]) > 0
        if left:
            cx, cy = tc[0] - rk * u[1], tc[1] + rk * u[0]
            sweep = dk
        else:
            cx, cy = tc[0] + rk * u[1], tc[1] - rk * u[0]
            sweep = -dk
        a0 = np.arctan2(tc[1] - cy, tc[0] - cx)
        La = rk * dk
        m = max(2, int(np.ceil(La / ds)))
        ang = a0 + sweep * np.linspace(0.0, 1.0, m + 1)[1:]
        xs.append(np.column_stack([cx + rk * np.cos(ang), cy + rk * np.sin(ang)]))
        cur = ct
    add_line(cur, pis[-1].xy)
    return np.vstack(xs)


# ----------------------------------------------------------------- zpřesnění osy proti hustému okolí

def zlepsi_osu(al: Alignment, points_xy, objective, ds: float = 10.0, offsets=(-250.0, -120.0, -60.0, -30.0, -12.0, 12.0, 30.0, 60.0, 120.0, 250.0),
               sweeps: int = 6, max_posun: float = 600.0, vhodne=None) -> Alignment:
    """Lokální zpřesnění osy: posouvá vrcholy (PI) kolmo na trať tak, aby klesla hodnota ``objective(xy)``
    (součet nákladů podél osy + pokuta za zasažené budovy), a to jen při zachování minimálních poloměrů.

    Koridor vzniká bez ohledu na zakřivení; vložení oblouků jej pak „narovná“ a osa může zasáhnout domy, kterým se
    koridor vyhnul. Tento krok je po vložení oblouků znovu odtlačí. Nikdy nezhorší hodnotu ``objective``.
    ``vhodne(k, xy_okoli) -> bool`` (volitelné) – přeskočí vrcholy, kde nic nehrozí.
    """
    if al.pis is None or len(al.pis) < 3:
        return al
    pis = [_PI(p.xy.copy(), p.fixed, p.req_after, p.sym_after, p.rmin) for p in al.pis]
    puvodni = [p.xy.copy() for p in pis]
    Rmin, Rpref = al.Rmin, al.Rpref
    rm = np.array([p.rmin for p in pis])

    def hodnota(seznam, prah: float = np.inf):
        R, delta = _fit_radii(seznam, Rmin, Rpref)
        # porušení minimálního poloměru (už původní osa je může mít) se silně penalizuje – nesmí přibýt
        mask = (delta[1:-1] > 1e-6) & (R[1:-1] < rm[1:-1] - 1e-6)
        poruseni = float(np.sum((rm[1:-1][mask] - R[1:-1][mask]) / rm[1:-1][mask])) if mask.any() else 0.0
        xy = _generate_xy(seznam, R, delta, ds)
        val = float(objective(xy)) + 1e7 * poruseni
        # kontrolu samokřížení (Shapely is_simple) děláme líně jen pro kandidáty, kteří skutečně zlepšují výsledek
        if val < prah and not _bez_smycky(xy):
            return np.inf
        return val

    best = hodnota(pis)
    start = best
    for _ in range(sweeps):
        zlepseno = False
        for k in range(1, len(pis) - 1):
            if pis[k].fixed:
                continue
            if vhodne is not None and not vhodne(k, pis[k - 1].xy, pis[k].xy, pis[k + 1].xy):
                continue
            t = _unit(pis[k + 1].xy - pis[k - 1].xy)
            nrm = np.array([-t[1], t[0]])
            orig = pis[k].xy.copy()
            lok_best, lok_xy = best, None
            for off in offsets:
                novy = orig + off * nrm
                if np.hypot(*(novy - puvodni[k])) > max_posun:
                    continue
                pis[k].xy = novy
                h = hodnota(pis, lok_best - 1e-9)
                if h < lok_best - 1e-9:
                    lok_best, lok_xy = h, novy
            pis[k].xy = lok_xy if lok_xy is not None else orig
            if lok_xy is not None:
                best, zlepseno = lok_best, True
        if not zlepseno:
            break
    if best >= start - 1e-9:
        return al
    R, delta = _fit_radii(pis, Rmin, Rpref)
    novy = _generate(pis, R, delta, points_xy, ds, list(al.varovani))
    novy.pis, novy.Rmin, novy.Rpref = pis, Rmin, Rpref
    return novy

