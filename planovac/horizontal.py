"""Směrové (půdorysné) řešení: přímé + kružnicové oblouky s R >= R_min.

Postup:
1. Lomené čáry koridorů se zjednoduší (Douglas–Peucker) na vrcholy (PI).
2. Každá mezilehlá stanice / průjezdní bod se nahradí dvojicí vrcholů před
   a za bodem – bod tak leží na přímé (nástupiště je v přímé). Směr přímé se
   volí tak, aby okolní oblouky byly co nejplynulejší, a přepočítá se vždy,
   když se změní sousední vrchol (``_natoc``).
3. Do každého vrcholu se vloží kružnicový oblouk s co největším poloměrem
   (až do doporučeného), který se vejde mezi sousední oblouky. Pokud se
   nevejde ani minimální poloměr, odstraní se vrchol s nejmenší odchylkou od
   spojnice sousedů a postup se opakuje.
4. Výsledná osa se navzorkuje po 10 m (souřadnice, staničení, křivost).

Přechodnice se nemodelují (zjednodušení, vliv na délku i cenu je zanedbatelný).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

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
    mezi: float = 0.0         # nejkratší přímá mezi oblouky
    body: object = None       # ``_Body`` – pro nové natočení přímých u zadaných bodů
    bloky: list | None = None  # bloky (stanice / úsek) pro osy s pevně orientovanými/obloukovými stanicemi

    @property
    def delka(self) -> float:
        return float(self.s[-1])

    def polomer(self) -> np.ndarray:
        with np.errstate(divide="ignore"):
            return np.where(np.abs(self.krivost) > 1e-9, 1.0 / np.abs(self.krivost), np.inf)


@dataclass
class _PI:
    xy: np.ndarray
    fixed: bool = False       # nelze odstranit (koncový bod, okraj přímé u zadaného bodu)
    req_after: float = 0.0    # požadovaná délka přímé za tímto vrcholem
    req_pred: float = 0.0     # požadovaná délka přímé před tímto vrcholem (koncová stanice)
    rmin: float = 0.0         # minimální poloměr v tomto vrcholu (menší v úseku se sníženou rychlostí)
    T_pred: float = np.inf    # nejdelší tečna oblouku směrem k předchozímu vrcholu (aby zadaný bod zůstal na přímé)
    T_po: float = np.inf      # nejdelší tečna oblouku směrem k dalšímu vrcholu
    bod: int = -1             # index mezilehlého zadaného bodu (první vrchol dvojice), jinak -1


def _unit(v):
    n = np.hypot(*v)
    return v / n if n > 1e-12 else np.array([1.0, 0.0])


@dataclass
class _Body:
    """Údaje o zadaných bodech potřebné k natočení přímé u mezilehlých bodů."""

    P: list                   # souřadnice zadaných bodů
    half: list[float]         # polovina nástupiště
    faktor: float             # < 1 zkracuje pomocné úseky kolem bodů (záchrana proti smyčce)

    def meze(self, j: int, soused_xy, soused: int, soused_je_bod: bool) -> tuple[float, float]:
        """(nejmenší, největší) vzdálenost pomocného vrcholu od bodu ``j`` směrem k sousednímu vrcholu."""
        h = self.half[j]
        if soused_je_bod:                     # sousední mezilehlý bod má také pomocný vrchol – mezera se dělí napůl
            lim = 0.45 * float(np.hypot(*(self.P[soused] - self.P[j])))
        else:
            lim = 0.9 * float(np.hypot(*(soused_xy - self.P[j])))
            if soused in (0, len(self.P) - 1) and np.allclose(soused_xy, self.P[soused]):
                lim -= self.half[soused]
        dolni = h + 1.0
        if self.faktor < 1.0:
            lim *= self.faktor
            if self.faktor < 0.5:
                dolni = 2.0                   # nouzově i kratší nástupiště (jinak by vznikla smyčka)
        return dolni, max(lim, dolni)


def _build_pis(points_xy, je_stanice, seg_paths, Lp, tol, Rpref, faktor: float = 1.0) -> tuple[list[_PI], _Body]:
    """Vrcholy lomené čáry; každý mezilehlý zadaný bod je nahrazen dvojicí vrcholů (natočí je ``_natoc``)."""
    n = len(points_xy)
    P = [np.asarray(p, float) for p in points_xy]
    raw: list[tuple[np.ndarray, int | None]] = [(P[0], 0)]
    for i in range(n - 1):
        path = np.asarray(seg_paths[i], dtype=float)
        for k in douglas_peucker(path, tol)[1:-1]:
            raw.append((path[k], None))
        raw.append((P[i + 1], i + 1))

    Lps = list(Lp) if hasattr(Lp, "__len__") else [Lp] * n      # délka nástupiště po bodech
    half = [Lps[j] / 2 if je_stanice[j] else 0.0 for j in range(n)]
    # vrcholy koridoru těsně u mezilehlého bodu zahodit: polovina nástupiště + tečna oblouku
    # (bod rozdělí lom osy na dva oblouky, každý s úhlem ~ Δ/2)
    zona = np.zeros(n)
    idx_of = [k for k, (_, j) in enumerate(raw) if j is not None]
    for j in range(1, n - 1):
        k = idx_of[j]
        u, v = _unit(raw[k][0] - raw[k - 1][0]), _unit(raw[k + 1][0] - raw[k][0])
        delta = np.arccos(np.clip(np.dot(u, v), -1, 1))
        gap = min(float(np.hypot(*(P[j] - P[q]))) for q in (j - 1, j + 1))
        zona[j] = max(half[j], min((half[j] + 1.2 * Rpref * np.tan(delta / 4) + 40.0), 0.45 * gap) * faktor) + 30.0

    out: list[_PI] = []
    for xy, j in raw:
        if j is None:
            if any(np.hypot(*(xy - P[m])) < zona[m] for m in range(1, n - 1)):
                continue
            if out and np.hypot(*(xy - out[-1].xy)) < 1.0:
                continue
            out.append(_PI(xy.copy()))
        elif j == 0:
            out.append(_PI(xy.copy(), fixed=True, req_after=half[0]))
        elif j == n - 1:
            out.append(_PI(xy.copy(), fixed=True, req_pred=half[j]))
        else:
            out.append(_PI(xy.copy(), fixed=True, bod=j))
            out.append(_PI(xy.copy(), fixed=True))
    return out, _Body(P, half, faktor)


def _natoc(pis: list[_PI], a: int, body: _Body, Rpref: float, mezi: float) -> None:
    """Zvolí směr přímé u mezilehlého bodu (dvojice ``a``, ``a+1``) a vzdálenosti jejích vrcholů podle
    *aktuálních* sousedních vrcholů.

    Minimalizuje ohybovou „energii“ oblouků okolo bodu (Σ δ/R) a především porušení minimálních poloměrů. Směr se
    musí přepočítat po každém odebrání sousedního vrcholu – jinak přímá míří k vrcholu, který už neexistuje, a hned
    za stanicí vznikne prudký oblouk.
    """
    j = pis[a].bod
    P, h = body.P[j], body.half[j]
    b = a + 1
    A, B = pis[a - 1], pis[b + 1]
    A_bod = a >= 2 and pis[a - 2].bod > 0
    B_bod = B.bod > 0
    d0a, d1a = body.meze(j, A.xy, pis[a - 2].bod if A_bod else 0, A_bod)
    d0b, d1b = body.meze(j, B.xy, B.bod if B_bod else len(body.P) - 1, B_bod)
    px, py = float(P[0]), float(P[1])
    ax, ay, bx, by = float(A.xy[0]), float(A.xy[1]), float(B.xy[0]), float(B.xy[1])
    # vnější sousedé (jen kvůli lomu ve vrcholech A, B)
    zz = pis[a - 2].xy if a >= 2 else None
    ww = pis[b + 2].xy if b + 2 < len(pis) else None
    smer_z = math.atan2(ay - zz[1], ax - zz[0]) if zz is not None else None
    dz = math.hypot(ax - zz[0], ay - zz[1]) if zz is not None else 0.0
    smer_w = math.atan2(ww[1] - by, ww[0] - bx) if ww is not None else None
    dw = math.hypot(ww[0] - bx, ww[1] - by) if ww is not None else 0.0
    rA, ra, rb, rB = (max(q.rmin, 1.0) for q in (A, pis[a], pis[b], B))
    th1, th2 = math.atan2(py - ay, px - ax), math.atan2(by - py, bx - px)
    turn = math.remainder(th2 - th1, 2 * math.pi)
    reqA, reqb = max(A.req_after, mezi), max(B.req_pred, mezi)
    rem, tan, tau = math.remainder, math.tan, 2 * math.pi

    def strana(th, D, sx, sy, znam, smer_v, d_v, req, r_s, r_p):
        """Porušení + energie na jedné straně bodu (soused v (sx, sy); znam −1 = před bodem, +1 = za ním)."""
        qx, qy = px + znam * D * math.cos(th), py + znam * D * math.sin(th)
        dx, dy = (sx - qx) * znam, (sy - qy) * znam
        L = math.hypot(dx, dy)
        sm = math.atan2(dy, dx)
        dp = abs(rem(sm - th, tau))
        ds_ = abs(rem(sm - smer_v, tau)) if smer_v is not None else 0.0
        tp, ts = tan(min(dp, 3.1) / 2), tan(min(ds_, 3.1) / 2)
        av = max(L - req, 0.0)
        e = 0.0
        if tp > 1e-9:
            R = max(min(Rpref, (D - h) / tp, av / (tp + ts)), 1.0)
            e += dp * Rpref / R + 1e3 * max(0.0, r_p / R - 1.0) + 50.0 * max(0.0, dp - 1.5)
        if ts > 1e-9:
            R = max(min(Rpref, 0.5 * d_v / ts, av / (tp + ts)), 1.0)
            e += ds_ * Rpref / R + 1e3 * max(0.0, r_s / R - 1.0)
        return e

    def pred(th, D):
        return strana(th, D, ax, ay, -1.0, smer_z, dz, reqA, rA, ra)

    def za(th, D):
        return strana(th, D, bx, by, 1.0, smer_w, dw, reqb, rB, rb)

    N = 7
    Das = [d0a * (d1a / d0a) ** (i / (N - 1)) for i in range(N)]
    Dbs = [d0b * (d1b / d0b) ** (i / (N - 1)) for i in range(N)]
    best = None
    stred, krok = 0.5, 0.2
    for kolo in range(4):
        for i in range(-4, 5):
            f = stred + i * krok
            th = th1 + f * turn
            ea, Da = min((pred(th, D), D) for D in Das)
            eb, Db = min((za(th, D), D) for D in Dbs)
            if best is None or ea + eb < best[0] - 1e-9:
                best = (ea + eb, f, Da, Db)
        stred, krok = best[1], krok / 4
    _, f, Da, Db = best
    th = th1 + f * turn
    t = np.array([math.cos(th), math.sin(th)])
    pis[a].xy, pis[b].xy = P - Da * t, P + Db * t
    pis[a].T_po, pis[b].T_pred = max(Da - h, 0.0), max(Db - h, 0.0)


def _natoc_vse(pis: list[_PI], body: _Body, Rpref: float, mezi: float, kolem: int | None = None) -> None:
    """Natočí přímé u všech mezilehlých bodů (nebo jen u těch, které sousedí s vrcholem ``kolem``)."""
    dvojice = [k for k, p in enumerate(pis) if p.bod >= 0]
    if kolem is not None:
        dvojice = [k for k in dvojice if k - 2 <= kolem <= k + 3]
    for _ in range(2 if len(dvojice) > 1 else 1):
        for a in dvojice:
            _natoc(pis, a, body, Rpref, mezi)


TOLERANCE_PRUJEZDU_M = 50.0     # o kolik smí osa minout průjezdní bod, když by jinak vznikl oblouk pod R_min


def _uvolni_prujezdni(pis, body: _Body, je_stanice, Rmin, Rpref, mezi) -> list[_PI]:
    """Průjezdní body naklikané blízko sebe nejdou protnout na metr přesně bez prudkých oblouků. Kde by oblouk vyšel
    pod minimální poloměr, smí osa průjezdní bod minout až o ``TOLERANCE_PRUJEZDU_M`` (stanice nikdy)."""
    prujezdni = [body.P[j] for j in range(1, len(body.P) - 1) if not je_stanice[j]]
    if not prujezdni:
        return pis

    def stav(p):
        R, delta = _fit_radii(p, Rmin, Rpref, mezi)
        rm = np.array([q.rmin for q in p])
        m = (delta[1:-1] > 1e-6) & (R[1:-1] < rm[1:-1] - 1e-6)
        spatne = np.flatnonzero(m) + 1
        return float(np.sum(rm[spatne] / np.maximum(R[spatne], 1.0) - 1.0)), R, delta, spatne

    por, _, _, spatne = stav(pis)
    while por > 1e-6:
        nej = None
        for a, p in enumerate(pis):
            if p.bod < 1 or je_stanice[p.bod] or np.abs(spatne - a - 0.5).min() > 2:   # jen body u špatných oblouků
                continue
            vrchol = _PI(body.P[p.bod].copy(), fixed=True, rmin=min(p.rmin, pis[a + 1].rmin))
            for nahrada in ([], [vrchol]):                # bod vynechat, nebo jím vést jediný vrchol (oblouk ho řízne)
                kand = [replace(q, xy=q.xy.copy()) for q in pis[:a] + nahrada + pis[a + 2:]]
                _natoc_vse(kand, body, Rpref, mezi, kolem=a)
                po, R, delta, sp = stav(kand)
                if po >= (nej[0] if nej else por) - 1e-6:
                    continue
                xy = _generate_xy(kand, R, delta, 20.0)
                if all(np.hypot(*(xy - q).T).min() <= TOLERANCE_PRUJEZDU_M for q in prujezdni) and _bez_smycky(xy):
                    nej = (po, kand, sp)
        if nej is None:
            break
        por, pis, spatne = nej
    return pis


def _deflections(pis: list[_PI]) -> np.ndarray:
    d = np.zeros(len(pis))
    if len(pis) > 2:
        v = np.diff(np.array([p.xy for p in pis]), axis=0)
        a = np.arctan2(v[:, 1], v[:, 0])
        d[1:-1] = np.abs((np.diff(a) + np.pi) % (2 * np.pi) - np.pi)
    return d


def _fit_radii(pis, Rmin, Rpref, mezi: float = 0.0):
    """Největší poloměry (≤ ``Rpref``), které se vejdou mezi sousední vrcholy. ``mezi`` = nejkratší přímá mezi oblouky.

    Přímá mezi vrcholy se nejdřív rozdělí v poměru tečen; co jeden oblouk nevyužije (dosáhl ``Rpref`` nebo ho omezuje
    druhá strana), dostane jeho soused – oblouky jsou tak co nejplynulejší.
    """
    n = len(pis)
    delta = _deflections(pis)
    t = np.tan(np.minimum(delta, np.pi * 0.999) / 2)
    seg = np.hypot(*np.diff(np.array([p.xy for p in pis]), axis=0).T)
    req = np.array([p.req_after + q.req_pred for p, q in zip(pis[:-1], pis[1:])])
    # mezipřímá jen mezi dvěma oblouky (ne u koncových bodů)
    m = np.full(n - 1, float(mezi))
    m[0] = m[-1] = 0.0
    avail = np.maximum(seg - np.maximum(req, np.minimum(m, 0.3 * seg)), 0.0).tolist()
    tl = t.tolist()
    R = [float(Rpref)] * n
    for k in range(1, n - 1):
        if tl[k] > 1e-9:
            podil_l = avail[k - 1] * tl[k] / (tl[k - 1] + tl[k])
            podil_p = avail[k] * tl[k] / (tl[k] + tl[k + 1])
            R[k] = min(Rpref, min(podil_l, podil_p, pis[k].T_pred, pis[k].T_po) / tl[k])
    for _ in range(2):
        zmena = False
        for k in sorted(range(1, n - 1), key=R.__getitem__):
            if tl[k] <= 1e-9 or R[k] >= Rpref:
                continue
            T = min(avail[k - 1] - (R[k - 1] * tl[k - 1]), avail[k] - (R[k + 1] * tl[k + 1]),
                    pis[k].T_pred, pis[k].T_po)
            r = min(Rpref, T / tl[k])
            if r > R[k] * 1.0001:
                R[k], zmena = r, True
        if not zmena:
            break
    return np.array(R), delta


def _vloz_tecny_do_pis(
    pis: list[_PI],
    start_tan: np.ndarray | None,
    end_tan: np.ndarray | None,
    R_turn: float,
    faktor: float,
) -> list[_PI]:
    """Vloží pevné vodicí vrcholy (PI) za začátek / před konec podúseku pro přesnou tečnou návaznost."""
    if len(pis) < 2 or (start_tan is None and end_tan is None):
        return pis

    out = list(pis)
    f_eff = max(faktor, 0.15)
    d_clear = max(50.0, 0.35 * R_turn * f_eff)

    def _pridat_odjezd(seznam: list[_PI], tan: np.ndarray) -> tuple[list[_PI], int]:
        p0 = seznam[0].xy
        # odstranit blízké volné vrcholy těsně za zhlavím, aby netvořily ostré zalomení
        k = 1
        while k < len(seznam) - 1 and not seznam[k].fixed and float(np.hypot(*(seznam[k].xy - p0))) < d_clear:
            k += 1
        rest = seznam[k:]
        Q = rest[0].xy
        gap = float(np.hypot(*(Q - p0)))
        if gap < 5.0:
            return seznam, 0
        v = _unit(Q - p0)
        delta = float(np.arccos(np.clip(np.dot(tan, v), -1.0, 1.0)))
        if delta < np.radians(1.5):
            d = min(40.0, 0.25 * gap)
            guides = [_PI(p0 + d * tan, fixed=True)]
        elif delta <= np.radians(105.0):
            t_need = R_turn * math.tan(delta * 0.5) + 25.0
            cap = (0.45 if (end_tan is not None and len(rest) == 1) else 0.75) * gap
            d = min(t_need, cap)
            if faktor < 1.0:
                d = max(d * faktor, min(15.0, 0.25 * gap))
            d = max(d, min(10.0, 0.25 * gap))
            guides = [_PI(p0 + d * tan, fixed=True)]
        else:
            # stanice míří od cíle (úhel > 105°): plynulá vratná smyčka dvěma 90° oblouky
            cross = float(tan[0] * v[1] - tan[1] * v[0])
            side = 1.0 if cross >= 0.0 else -1.0
            n_side = side * np.array([-tan[1], tan[0]])
            r_u = max(min(R_turn, 0.4 * max(gap, 400.0)) * max(faktor, 0.35), 180.0)
            p1 = p0 + (r_u + 25.0) * tan
            p2 = p1 + (2.0 * r_u + 50.0) * n_side
            guides = [_PI(p1, fixed=True), _PI(p2, fixed=True)]
        seznam[0].req_after = 0.0
        return [seznam[0]] + guides + rest, len(guides)

    n_start_guides = 0
    if start_tan is not None:
        out, n_start_guides = _pridat_odjezd(out, _unit(np.asarray(start_tan, float)))

    if end_tan is not None:
        # symetricky od konce (při pohledu pozpátku ve směru -end_tan)
        rev = [replace(p, xy=p.xy.copy()) for p in reversed(out)]
        # zajistit, aby odstranění blízkých vrcholů neodstranilo vodicí vrcholy začátku (už mají fixed=True)
        rev, n_end_guides = _pridat_odjezd(rev, -_unit(np.asarray(end_tan, float)))
        out = list(reversed(rev))
        out[-1].req_pred = 0.0
        # jedním průchodem upravit délku jednoho vodicího vrcholu začátku, pokud se po vložení konce zvětšil lom
        if start_tan is not None and n_start_guides == 1 and n_end_guides >= 1 and len(out) >= 4:
            tan0 = _unit(np.asarray(start_tan, float))
            p0 = out[0].xy
            q_nxt = out[2].xy
            v_nxt = _unit(q_nxt - p0)
            delta_now = float(np.arccos(np.clip(np.dot(tan0, v_nxt), -1.0, 1.0)))
            if np.radians(1.5) <= delta_now <= np.radians(105.0):
                gap_now = float(np.hypot(*(q_nxt - p0)))
                t_need = R_turn * math.tan(delta_now * 0.5) + 25.0
                d_new = min(t_need, 0.55 * gap_now)
                if faktor < 1.0:
                    d_new = max(d_new * faktor, min(15.0, 0.25 * gap_now))
                out[1] = _PI(p0 + max(d_new, 10.0) * tan0, fixed=True)
    return out


def _sloz_bloky(bloky: list, points_xy, ds: float, varovani: list[str], Rmin: float, Rpref: float,
                mezi: float = 0.0) -> Alignment:
    """Složí výsledný :class:`Alignment` z posloupnosti pevných stanic a otevřených úseků."""
    xs: list[np.ndarray] = []
    ks: list[np.ndarray] = []
    prvky: list[Prvek] = []
    s_cur = 0.0

    def _pridej_prvek(p: Prvek):
        if p.delka < 1e-6:
            return
        if prvky and p.typ == "přímá" and prvky[-1].typ == "přímá":
            prvky[-1].s1 = s_cur + p.delka
        else:
            prvky.append(Prvek(p.typ, s_cur, s_cur + p.delka, p.R, p.smer))

    for blk in bloky:
        if blk[0] == "stanice":
            _, xy_st, k_st, prvek_st = blk
            if xs:
                xs.append(xy_st[1:])
                ks.append(k_st[1:])
            else:
                xs.append(xy_st)
                ks.append(k_st)
            _pridej_prvek(prvek_st)
            s_cur += prvek_st.delka
        else:
            _, pis_u, rm_u, rp_u = blk
            R_u, d_u = _fit_radii(pis_u, rm_u, rp_u, mezi)
            al_u = _generate(pis_u, R_u, d_u, [pis_u[0].xy, pis_u[-1].xy], ds, [])
            if xs:
                xs.append(al_u.xy[1:])
                ks.append(al_u.krivost[1:])
            else:
                xs.append(al_u.xy)
                ks.append(al_u.krivost)
            for p in al_u.prvky:
                _pridej_prvek(p)
                s_cur += p.delka

    xy = np.vstack(xs)
    k_arr = np.concatenate(ks)
    s = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(xy, axis=0).T))])
    body_s = []
    for p in points_xy:
        d = np.hypot(xy[:, 0] - p[0], xy[:, 1] - p[1])
        body_s.append(float(s[int(np.argmin(d))]))
    return Alignment(
        xy=xy,
        s=s,
        krivost=k_arr,
        prvky=prvky,
        body_s=body_s,
        varovani=varovani,
        pis=None,
        Rmin=Rmin,
        Rpref=Rpref,
        mezi=mezi,
        bloky=bloky,
    )


def _bloky_xy(bloky: list, ds: float, mezi: float = 0.0) -> np.ndarray:
    """Rychlá verze složení souřadnic bloků (pro hodnocení kandidátů ve ``zlepsi_osu``)."""
    xs: list[np.ndarray] = []
    for blk in bloky:
        if blk[0] == "stanice":
            xy_st = blk[1]
            xs.append(xy_st[1:] if xs else xy_st)
        else:
            _, pis_u, rm_u, rp_u = blk
            R_u, d_u = _fit_radii(pis_u, rm_u, rp_u, mezi)
            xy_u = _generate_xy(pis_u, R_u, d_u, ds)
            xs.append(xy_u[1:] if xs else xy_u)
    return np.vstack(xs)


def _fit_alignment_s_geometrii(
    points_xy,
    je_stanice,
    seg_paths,
    Rmin,
    Rpref,
    Lp,
    tol,
    ds,
    zony,
    ref_xy,
    rmin_useky,
    stanice_zona,
    stanice_geom,
    faktor: float,
    mezi: float = 0.0,
) -> Alignment:
    """Sestaví osu po blocích (pevné stanice + otevřené úseky s přesnou tečnou návazností)."""
    n = len(points_xy)
    Lps = list(Lp) if hasattr(Lp, "__len__") else [Lp] * n
    fixed_set = {j for j, g in enumerate(stanice_geom) if g is not None and g.pevna}
    bloky = []
    varovani: list[str] = []

    def _station_block(j: int):
        g = stanice_geom[j]
        if g.polomer_m is not None and g.oblouk_smer in ("L", "P"):
            pr = Prvek("oblouk", 0.0, g.delka_m, float(g.polomer_m), g.oblouk_smer)
        else:
            pr = Prvek("přímá", 0.0, g.delka_m)
        return ("stanice", g.xy.copy(), g.krivost.copy(), pr)

    cur = 0
    while cur < n:
        if cur in fixed_set:
            bloky.append(_station_block(cur))
        if cur == n - 1:
            break
        nxt = next((j for j in range(cur + 1, n) if j in fixed_set), n - 1)
        g_start = stanice_geom[cur] if cur in fixed_set else None
        g_end = stanice_geom[nxt] if nxt in fixed_set else None

        sub_pts = [np.asarray(points_xy[j], float) for j in range(cur, nxt + 1)]
        sub_st = [bool(je_stanice[j]) for j in range(cur, nxt + 1)]
        sub_lp = [float(Lps[j]) for j in range(cur, nxt + 1)]
        sub_paths = [np.asarray(seg_paths[j], float).copy() for j in range(cur, nxt)]

        if g_start is not None:
            sub_pts[0] = g_start.p_out.copy()
            sub_st[0] = False
            sub_lp[0] = 0.0
            sub_paths[0] = sub_paths[0].copy()
            sub_paths[0][0] = g_start.p_out.copy()
        if g_end is not None:
            sub_pts[-1] = g_end.p_in.copy()
            sub_st[-1] = False
            sub_lp[-1] = 0.0
            sub_paths[-1] = sub_paths[-1].copy()
            sub_paths[-1][-1] = g_end.p_in.copy()

        sub_rmin_u = rmin_useky[cur:nxt] if rmin_useky else None
        if len(sub_pts) == 2 and float(np.hypot(*(sub_pts[1] - sub_pts[0]))) < 20.0:
            pis_u = [_PI(sub_pts[0], fixed=True, rmin=Rmin), _PI(sub_pts[1], fixed=True, rmin=Rmin)]
            bloky.append(("usek", pis_u, Rmin, Rpref))
        else:
            al_u = _fit_alignment(
                sub_pts,
                sub_st,
                sub_paths,
                Rmin,
                Rpref,
                Lp=sub_lp,
                tol=tol,
                ds=ds,
                zony=zony,
                ref_xy=ref_xy,
                rmin_useky=sub_rmin_u,
                stanice_zona=stanice_zona,
                faktor=faktor,
                mezi=mezi,
                start_tan=g_start.t_out if g_start is not None else None,
                end_tan=g_end.t_in if g_end is not None else None,
            )
            varovani.extend(al_u.varovani)
            bloky.append(("usek", al_u.pis, Rmin, Rpref))
        cur = nxt

    return _sloz_bloky(bloky, points_xy, ds, varovani, Rmin, Rpref, mezi)


def fit_alignment(points_xy, je_stanice, seg_paths, Rmin, Rpref, Lp=400.0, tol=150.0, ds=10.0,
                  zony: list[tuple[float, float, float]] | None = None, ref_xy: np.ndarray | None = None,
                  rmin_useky: list[float] | None = None,
                  stanice_zona: tuple | None = None, mezi: float = 0.0,
                  stanice_geom: list | None = None) -> Alignment:
    """Vloží přímé a oblouky do koridorů (viz ``_fit_alignment``) a zaručí, že se osa nekříží sama se sebou.

    Kdyby se křížila (blízké zadané body, ostré lomy), zkrátí postupně pomocné úseky kolem zadaných bodů,
    nakonec vede osu přímo zadanými body s vepsanými oblouky.
    ``stanice_geom`` – volitelný seznam :class:`planovac.stanice.StaniceGeometrie` (nebo ``None``) pro
    pevně natočené nebo obloukové stanice/zastávky.
    """
    ma_pevne = bool(stanice_geom and any(g is not None and g.pevna for g in stanice_geom))
    al = None
    for faktor in (1.0, 0.6, 0.3, 0.1, 0.0):
        if ma_pevne:
            al = _fit_alignment_s_geometrii(
                points_xy, je_stanice, seg_paths, Rmin, Rpref, Lp, tol, ds,
                zony, ref_xy, rmin_useky, stanice_zona, stanice_geom, faktor, mezi,
            )
        else:
            al = _fit_alignment(points_xy, je_stanice, seg_paths, Rmin, Rpref, Lp, tol, ds, zony, ref_xy, rmin_useky,
                                stanice_zona, faktor, mezi)
        if _bez_smycky(al.xy):
            if faktor < 0.5 and not ma_pevne and any(je_stanice[1:-1]):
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
                  stanice_zona: tuple | None = None, faktor: float = 1.0, mezi: float = 0.0,
                  start_tan: np.ndarray | None = None, end_tan: np.ndarray | None = None) -> Alignment:
    """Vloží přímé a oblouky do koridorů (jeden pokus; ``faktor`` viz ``_build_pis``).

    ``rmin_useky`` – min. poloměr pro každý úsek mezi sousedními zadanými body (ručně snížená rychlost úseku);
    vrchol patří úseku, jehož koridor je mu nejblíž.
    ``zony`` – úseky se sníženou rychlostí [(s0, s1, Rmin_zóny)] ve staničení osy ``ref_xy``;
    vrcholy, které na ni padnou do zóny, smí mít oblouk až s poloměrem Rmin_zóny.
    ``stanice_zona`` – (polohy stanic, vzdálenost, Rmin): vrcholy do této vzdálenosti od stanice smí mít oblouk
    až s poloměrem Rmin (vlak tam stejně brzdí / rozjíždí se). Volitelný 4. prvek = funkce vzdálenost → nejmenší
    poloměr, který vlak při rozjezdu / brzdění ještě neomezí.
    ``mezi`` – nejkratší přímá mezi sousedními oblouky.
    """
    r_st_z = stanice_zona[2] if stanice_zona else None
    pis, body = _build_pis(points_xy, je_stanice, seg_paths, Lp, tol, Rpref, faktor)
    if start_tan is not None or end_tan is not None:
        r_turn = min(Rpref, r_st_z) if r_st_z else Rmin
        if rmin_useky:
            r_turn = min(r_turn, min(rmin_useky))
        pis = _vloz_tecny_do_pis(pis, start_tan, end_tan, r_turn, faktor)
    varovani: list[str] = []
    # odstranit téměř přímé vrcholy
    if len(pis) > 2:
        d0 = _deflections(pis)
        pis = [p for k, p in enumerate(pis) if p.fixed or k in (0, len(pis) - 1) or d0[k] > np.radians(0.05)]
    for k, p in enumerate(pis):
        p.rmin = Rmin
        if rmin_useky and k and (p.bod > 0 or pis[k - 1].bod > 0):   # dvojice u bodu: první vrchol patří úseku před ním
            p.rmin = min(Rmin, rmin_useky[p.bod - 1] if p.bod > 0 else rmin_useky[pis[k - 1].bod])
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
        st_xy, zona, R_st = stanice_zona[:3]
        r_fce = stanice_zona[3] if len(stanice_zona) > 3 else None
        for p in pis:
            d = min((float(np.hypot(*(p.xy - np.asarray(q, float)))) for q in st_xy), default=np.inf)
            if d <= zona:
                p.rmin = min(p.rmin, max(R_st, r_fce(d)) if r_fce else R_st)
    # vrcholy s lomem přes ~115° (vracení osy) – z nich by vznikla smyčka
    if len(pis) > 2:
        d0 = _deflections(pis)
        pis = [p for k, p in enumerate(pis) if p.fixed or k in (0, len(pis) - 1) or d0[k] < 2.0]

    def rmin_arr():
        return np.array([p.rmin for p in pis])

    def dev(q):
        a, b, p = pis[q - 1].xy, pis[q + 1].xy, pis[q].xy
        ab = b - a
        L = np.hypot(*ab)
        if L < 1e-9:
            return 0.0
        return abs(ab[0] * (p[1] - a[1]) - ab[1] * (p[0] - a[0])) / L

    def odeber(q):
        pis.pop(q)
        _natoc_vse(pis, body, Rpref, mezi, kolem=q)      # přímá u stanice nesmí mířit k odebranému vrcholu

    _natoc_vse(pis, body, Rpref, mezi)
    for _ in range(10 * len(pis) + 10):
        R, delta = _fit_radii(pis, Rmin, Rpref, mezi)
        rm = rmin_arr()
        bad = [k for k in range(1, len(pis) - 1) if delta[k] > 1e-6 and R[k] < rm[k] - 1e-6]
        # nejhorší vrchol, u kterého je co odebrat (mezi pevnými body zůstane menší poloměr = rychlostní omezení)
        cand = []
        for k in sorted(bad, key=lambda q: R[q] / rm[q]):
            cand = [q for q in (k - 1, k, k + 1) if 0 < q < len(pis) - 1 and not pis[q].fixed]
            if cand:
                break
        if not cand:
            break
        odeber(min(cand, key=dev))
    pis = _uvolni_prujezdni(pis, body, je_stanice, Rmin, Rpref, mezi)
    R, delta = _fit_radii(pis, Rmin, Rpref, mezi)
    # pojistka proti smyčce: dokud se osa kříží sama se sebou, odebírat volný vrchol s největším lomem
    for _ in range(len(pis)):
        if _bez_smycky(_generate(pis, R, delta, points_xy, max(ds, 20.0), []).xy):
            break
        volne = [k for k in range(1, len(pis) - 1) if not pis[k].fixed]
        if not volne:
            break
        odeber(max(volne, key=lambda k: delta[k]))
        R, delta = _fit_radii(pis, Rmin, Rpref, mezi)
    rm = rmin_arr()
    for k in range(1, len(pis) - 1):
        if delta[k] > 1e-6 and R[k] < rm[k] - 1e-6:
            varovani.append(
                f"Oblouk u vrcholu {k} má poloměr jen {R[k]:.0f} m (< {Rmin:.0f} m) – stanice/průjezdní body "
                "jsou příliš blízko sebe nebo v ostrém úhlu; v oblouku platí snížená rychlost."
            )
    al = _generate(pis, R, delta, points_xy, ds, varovani)
    al.pis, al.Rmin, al.Rpref, al.mezi, al.body = pis, Rmin, Rpref, mezi, body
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
    if al.bloky is not None:
        bloky = [
            (b[0], b[1], b[2], b[3]) if b[0] == "stanice" else (
                "usek",
                [replace(p, xy=p.xy.copy()) for p in b[1]],
                b[2],
                b[3],
            )
            for b in al.bloky
        ]
        puv_bloky = [
            None if b[0] == "stanice" else [p.xy.copy() for p in b[1]]
            for b in bloky
        ]

        def hodnota_bloky(prah: float = np.inf):
            poruseni = 0.0
            for blk in bloky:
                if blk[0] != "usek" or len(blk[1]) < 3:
                    continue
                _, seznam, rm_u, rp_u = blk
                R_u, d_u = _fit_radii(seznam, rm_u, rp_u, al.mezi)
                rm_a = np.array([p.rmin for p in seznam])
                mask = (d_u[1:-1] > 1e-6) & (R_u[1:-1] < rm_a[1:-1] - 1e-6)
                if mask.any():
                    poruseni += float(np.sum((rm_a[1:-1][mask] - R_u[1:-1][mask]) / rm_a[1:-1][mask]))
            xy = _bloky_xy(bloky, ds, al.mezi)
            val = float(objective(xy)) + 1e7 * poruseni
            if val < prah and not _bez_smycky(xy):
                return np.inf
            return val

        best = hodnota_bloky()
        start = best
        for _ in range(sweeps):
            zlepseno = False
            for bi, blk in enumerate(bloky):
                if blk[0] != "usek":
                    continue
                pis_u = blk[1]
                puv_u = puv_bloky[bi]
                for k in range(1, len(pis_u) - 1):
                    if pis_u[k].fixed:
                        continue
                    if vhodne is not None and not vhodne(k, pis_u[k - 1].xy, pis_u[k].xy, pis_u[k + 1].xy):
                        continue
                    t = _unit(pis_u[k + 1].xy - pis_u[k - 1].xy)
                    nrm = np.array([-t[1], t[0]])
                    orig = pis_u[k].xy.copy()
                    lok_best, lok_xy = best, None
                    for off in offsets:
                        novy = orig + off * nrm
                        if np.hypot(*(novy - puv_u[k])) > max_posun:
                            continue
                        pis_u[k].xy = novy
                        h = hodnota_bloky(lok_best - 1e-9)
                        if h < lok_best - 1e-9:
                            lok_best, lok_xy = h, novy
                    pis_u[k].xy = lok_xy if lok_xy is not None else orig
                    if lok_xy is not None:
                        best, zlepseno = lok_best, True
            if not zlepseno:
                break
        if best >= start - 1e-9:
            return al
        return _sloz_bloky(bloky, points_xy, ds, list(al.varovani), al.Rmin, al.Rpref, al.mezi)

    if al.pis is None or len(al.pis) < 3:
        return al
    pis = [replace(p, xy=p.xy.copy()) for p in al.pis]
    puvodni = [p.xy.copy() for p in pis]
    Rmin, Rpref = al.Rmin, al.Rpref
    rm = np.array([p.rmin for p in pis])

    def hodnota(seznam, prah: float = np.inf):
        R, delta = _fit_radii(seznam, Rmin, Rpref, al.mezi)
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
    return _z_vrcholu(pis, al, points_xy, ds)


def _z_vrcholu(pis, al: Alignment, points_xy, ds: float) -> Alignment:
    """Nová osa z upravených vrcholů (ostatní parametry z ``al``)."""
    R, delta = _fit_radii(pis, al.Rmin, al.Rpref, al.mezi)
    novy = _generate(pis, R, delta, points_xy, ds, list(al.varovani))
    novy.pis, novy.Rmin, novy.Rpref, novy.mezi, novy.body = pis, al.Rmin, al.Rpref, al.mezi, al.body
    return novy


def _poruseni(R, delta, rm) -> float:
    mask = (delta[1:-1] > 1e-6) & (R[1:-1] < rm[1:-1] - 1e-6)
    return float(np.sum(1.0 - R[1:-1][mask] / rm[1:-1][mask]))


def vyhlad_osu(al: Alignment, points_xy, objective, ds: float = 10.0, cena_oblouku: float = 25.0,
               cena_ohybu: float = 15.0) -> Alignment:
    """Odebere zbytečné oblouky: vrchol zmizí, když tím náklady podél osy vzrostou méně, než kolik „stojí“ oblouk navíc.

    ``cena_oblouku`` a ``cena_ohybu`` (× δ·Rpref/R) jsou v jednotkách ``objective`` (1 = jedna buňka trati v otevřené
    krajině). Minimální poloměry se nikdy nezhorší.
    """
    if al.pis is None or al.body is None or len(al.pis) < 3:
        return al

    def hodnota(pis):
        R, delta = _fit_radii(pis, al.Rmin, al.Rpref, al.mezi)
        rm = np.array([p.rmin for p in pis])
        d = delta[1:-1]
        ohyb = float(np.sum(d * al.Rpref / np.maximum(R[1:-1], 1.0)))
        xy = _generate_xy(pis, R, delta, ds)
        J = (float(objective(xy)) + cena_oblouku * int((d > 1e-4).sum()) + cena_ohybu * ohyb
             + 1e7 * _poruseni(R, delta, rm))
        return J, xy

    pis = [replace(p, xy=p.xy.copy()) for p in al.pis]
    best = hodnota(pis)[0]
    zmena = False
    while True:
        lok = None
        for k in range(1, len(pis) - 1):
            if pis[k].fixed:
                continue
            kand = [replace(p, xy=p.xy.copy()) for q, p in enumerate(pis) if q != k]
            _natoc_vse(kand, al.body, al.Rpref, al.mezi, kolem=k)
            J, xy = hodnota(kand)
            if J < (lok[0] if lok else best) - 1e-9 and _bez_smycky(xy):
                lok = (J, kand)
        if lok is None:
            break
        best, pis = lok
        zmena = True
    return _z_vrcholu(pis, al, points_xy, ds) if zmena else al

