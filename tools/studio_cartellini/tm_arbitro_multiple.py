"""Due prove sull'archivio Transfermarkt (2012-2025, 7 campionati, arbitro per ogni partita).

1) ARBITRO: quanto deve pesare? Gialli di ogni squadra-partita contro un atteso fatto solo con dati
   precedenti (squadra, avversaria, casa/trasferta, livello del campionato), poi un moltiplicatore
   arbitro elevato alla potenza beta. beta imparato 2013-2019, provato 2020-2025.
   Due modi di misurare l'arbitro:
   - "come il sito": gialli a partita dell'arbitro / media del campionato, 5 partite di prudenza;
   - "corretto per le squadre": gialli veri / attesi nelle sue partite (un arbitro che dirige spesso
     partite tese non è per forza severo).
   Il sito oggi mette l'arbitro prima della taratura (pendenza 0,40): in pratica beta circa 0,35.

2) MULTIPLE NELLA STESSA PARTITA: due giocatori della stessa partita vengono ammoniti insieme più
   spesso di quanto dice la moltiplicazione delle loro probabilità? Si confrontano le coppie (e le
   triple) vere con quelle previste, stessa squadra e squadre opposte, con l'arbitro nel modello e
   senza. Solo chi ha giocato almeno 60 minuti.
Uso, dalla cartella del progetto: venv/bin/python tools/studio_cartellini/tm_arbitro_multiple.py"""
import csv, gzip, math, os, sys
from collections import defaultdict
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tm_load import TM_DIR, LEAGUES, Dec

rd = lambda n: csv.DictReader(gzip.open(os.path.join(TM_DIR, f"{n}.csv.gz"), "rt", encoding="utf-8"))

G = {}
for x in rd("games"):
    if x["competition_id"] in LEAGUES and x["date"]:
        G[x["game_id"]] = dict(d=date.fromisoformat(x["date"]), season=int(x["season"]), lg=x["competition_id"],
                               h=int(x["home_club_id"]), a=int(x["away_club_id"]), ref=(x["referee"] or "").strip())
APPS = defaultdict(list)
for x in rd("appearances"):
    if x["game_id"] in G:
        m = int(x["minutes_played"] or 0)
        if m > 0:
            APPS[x["game_id"]].append((int(x["player_id"]), int(x["player_club_id"]), m, int(x["yellow_cards"] or 0)))

taken, drawn, lvl = defaultdict(Dec), defaultdict(Dec), defaultdict(Dec)
home_adv = defaultdict(lambda: [0.0, 0.0])
ref_raw, ref_res = defaultdict(Dec), defaultdict(lambda: [0.0, 0.0])  # come il sito / corretto
ref_raw_lg = defaultdict(Dec)
ref_hist = defaultdict(list)  # (stagione, gialli) per lo storico corto
player = defaultdict(Dec)
plg = defaultdict(Dec)

TEAM, MATCH = [], []
for gid in sorted(G, key=lambda g: G[g]["d"]):
    g = G[gid]; ap = APPS.get(gid)
    if not ap:
        continue
    d, lg, ref = g["d"], g["lg"], g["ref"]
    le, ln = lvl[lg].get(d); L = le / ln if ln > 30 else 2.0
    hy, ay = home_adv[lg]; hf = math.sqrt(hy / ay) if hy > 100 and ay > 100 else 0.95
    # arbitro "come il sito": gialli a partita (le ultime stagioni contano di più) / campionato, K=5
    rle, rln = ref_raw_lg[lg].get(d); RL = rle / rln if rln > 30 else 2 * L
    if ref:
        re_, rn = ref_raw[ref].get(d)
        refA = ((re_ + RL * 5) / (rn + 5)) / RL
        ry, rx = ref_res[ref]
        refB = (ry + 20) / (rx + 20)
        known = rn
        h_ = [y_ for s_, y_ in ref_hist[ref] if s_ >= g["season"] - 1]
        refC = ((sum(h_) + RL * 5) / (len(h_) + 5)) / RL
    else:
        refA = refB = refC = 1.0; known = 0
    exps, ys = {}, {}
    by_club = defaultdict(int)
    for _, club, _, y in ap:
        by_club[club] += min(y, 1)
    for club, opp, is_home in ((g["h"], g["a"], True), (g["a"], g["h"], False)):
        te, tn = taken[club].get(d); de, dn = drawn[opp].get(d)
        exps[club] = L * (te + L * 6) / (tn + 6) / L * (de + L * 6) / (dn + 6) / L * (hf if is_home else 1 / hf)
        ys[club] = by_club[club]
        if g["season"] >= 2013 and tn > 5:
            TEAM.append((g["season"], ys[club], exps[club], refA, refB, known, refC))
    # giocatori (almeno 60 minuti), probabilità senza arbitro
    ple, plm = plg[lg].get(d); rate_lg = ple / plm if plm > 50 else 0.17
    pl = []
    for pid, club, mins, y in ap:
        pe, pm = player[pid].get(d)
        if mins >= 60 and pm > 5:
            opp = g["a"] if club == g["h"] else g["h"]
            de, dn = drawn[opp].get(d)
            oppf = (de + L * 6) / (dn + 6) / L
            rate = (pe + rate_lg * 8) / (pm + 8)
            pl.append((club == g["h"], rate * oppf, min(y, 1)))
    if g["season"] >= 2013 and len(pl) >= 10:
        MATCH.append((g["season"], refA, refB, known, pl))
    # aggiornamenti dopo la partita
    tot_y, tot_e = sum(ys.values()), sum(exps.values())
    for club, opp in ((g["h"], g["a"]), (g["a"], g["h"])):
        taken[club].a += ys[club]; taken[club].b += 1
        drawn[opp].a += ys[club]; drawn[opp].b += 1
        lvl[lg].a += ys[club]; lvl[lg].b += 1
    home_adv[lg][0] += ys[g["h"]]; home_adv[lg][1] += ys[g["a"]]
    if ref:
        ref_raw[ref].a += tot_y; ref_raw[ref].b += 1
        ref_hist[ref].append((g["season"], tot_y))
        r = ref_res[ref]; f = 0.5 ** (1 / 60)  # corretto: pesa di più le ultime ~60 partite
        r[0] = r[0] * f + tot_y; r[1] = r[1] * f + tot_e
    ref_raw_lg[lg].a += tot_y; ref_raw_lg[lg].b += 1
    for pid, club, mins, y in ap:
        player[pid].a += min(y, 1); player[pid].b += mins / 90
        plg[lg].a += min(y, 1); plg[lg].b += mins / 90

# ─────────────────────────── 1) arbitro ───────────────────────────
TR = [r for r in TEAM if r[0] <= 2019]; TE = [r for r in TEAM if r[0] >= 2020]


def nll(R, col, beta):
    k = sum(r[1] for r in R) / sum(r[2] * r[col] ** beta for r in R)  # taratura generale
    return sum(k * r[2] * r[col] ** beta - r[1] * math.log(k * r[2] * r[col] ** beta) for r in R) / len(R)


def best_beta(R, col):
    lo, hi = -0.5, 2.5
    for _ in range(40):  # ricerca a sezione aurea
        m1, m2 = lo + (hi - lo) * 0.382, lo + (hi - lo) * 0.618
        if nll(R, col, m1) < nll(R, col, m2):
            hi = m2
        else:
            lo = m1
    return (lo + hi) / 2


print(f"1) ARBITRO — squadre-partita {len(TEAM)} (impara {len(TR)}, prova {len(TE)}), "
      f"con arbitro noto {sum(r[5] > 0 for r in TEAM)}")
base = nll(TE, 3, 0.0)
print(f"   senza arbitro                                   log loss {base:.5f}")
for col, name in ((6, "sito, 1-2 stagioni"), (3, "sito, storico lungo"), (4, "corretto, storico lungo")):
    b = best_beta(TR, col)
    for beta, lab in ((0.35, "peso attuale del sito (~0,35)"), (1.0, "peso pieno (1)"), (b, f"peso migliore {b:.2f}")):
        l = nll(TE, col, beta)
        print(f"   {name:24s} {lab:32s} log loss {l:.5f}  guadagno {100 * (base - l) / base:+.3f}%")

# quanto sono diversi gli arbitri (corretto, almeno 40 partite di storia)
spread = sorted(r[4] for r in TE if r[5] >= 40)
if spread:
    q = lambda f: spread[int(f * (len(spread) - 1))]
    pass

# ─────────────────────── 2) multiple nella stessa partita ───────────────────────


def sym(ps):
    s1 = sum(ps); s2 = sum(p * p for p in ps); s3 = sum(p ** 3 for p in ps)
    return s1, (s1 * s1 - s2) / 2, (s1 ** 3 - 3 * s1 * s2 + 2 * s3) / 6


def lifts(rows, beta_ref, col):
    # taratura: la somma delle probabilità = gialli veri, così si misura solo l'effetto "insieme"
    allp = [(1 - math.exp(-lam * (r[col] ** beta_ref))) for r in rows for _, lam, _ in r[4]]
    ally = sum(y for r in rows for _, _, y in r[4])
    kscale = ally / sum(allp)
    acc = defaultdict(float)
    for r in rows:
        m = r[col] ** beta_ref
        H = [(min(0.95, kscale * (1 - math.exp(-lam * m))), y) for home, lam, y in r[4] if home]
        A = [(min(0.95, kscale * (1 - math.exp(-lam * m))), y) for home, lam, y in r[4] if not home]
        for side in (H, A):
            s1, e2, _ = sym([p for p, _ in side]); k = sum(y for _, y in side)
            acc["same_pred"] += e2; acc["same_true"] += k * (k - 1) / 2
        ph, pa = sum(p for p, _ in H), sum(p for p, _ in A)
        kh, ka = sum(y for _, y in H), sum(y for _, y in A)
        acc["opp_pred"] += ph * pa; acc["opp_true"] += kh * ka
        _, e2, e3 = sym([p for p, _ in H + A]); k = kh + ka
        acc["any_pred"] += e2; acc["any_true"] += k * (k - 1) / 2
        acc["tri_pred"] += e3; acc["tri_true"] += k * (k - 1) * (k - 2) / 6
    return {x: acc[x + "_true"] / acc[x + "_pred"] for x in ("same", "opp", "any", "tri")}


print(f"\n2) MULTIPLE NELLA STESSA PARTITA — partite {len(MATCH)}")
for rows, per in (([r for r in MATCH], "2013-2025"), ([r for r in MATCH if r[0] >= 2020], "2020-2025")):
    for beta, col, lab in ((0.0, 1, "senza arbitro"), (1.0, 2, "con arbitro corretto")):
        L_ = lifts(rows, beta, col)
        print(f"   {per} {lab:22s} coppie stessa squadra x{L_['same']:.3f}   squadre opposte x{L_['opp']:.3f}   "
              f"qualsiasi coppia x{L_['any']:.3f}   triple x{L_['tri']:.3f}")


# Le combinazioni che il sito propone: i 3 più a rischio di ogni squadra; coppie di squadre opposte
# e triple "2 di una squadra + 1 dell'altra"
def lifts_top(rows, top=3):
    allp = [(1 - math.exp(-lam)) for r in rows for _, lam, _ in r[4]]
    kscale = sum(y for r in rows for _, _, y in r[4]) / sum(allp)
    acc = defaultdict(float)
    for r in rows:
        side = {True: [], False: []}
        for home, lam, y in r[4]:
            side[home].append((min(0.95, kscale * (1 - math.exp(-lam))), y))
        H = sorted(side[True], key=lambda t: -t[0])[:top]; A = sorted(side[False], key=lambda t: -t[0])[:top]
        for p_, y_ in H + A:
            acc["mp"] += p_; acc["mt"] += y_
        for ph, yh in H:
            for pa, ya in A:
                acc["pp"] += ph * pa; acc["pt"] += yh * ya; acc["sp"] += ph; acc["st"] += yh
        for two, one in ((H, A), (A, H)):
            for i in range(len(two)):
                for j in range(i + 1, len(two)):
                    for p3, y3 in one:
                        acc["tp"] += two[i][0] * two[j][0] * p3; acc["tt"] += two[i][1] * two[j][1] * y3
    rm = acc["mt"] / acc["mp"]  # i più a rischio sono un po' sopravvalutati: si toglie dal confronto
    return rm, acc["pt"] / acc["pp"] / rm ** 2, acc["tt"] / acc["tp"] / rm ** 3


for rows, per in ((MATCH, "2013-2025"), ([r for r in MATCH if r[0] >= 2020], "2020-2025")):
    rm, lp, lt = lifts_top(rows)
    print(f"   {per} i 3 più a rischio per squadra (singoli veri/previsti {rm:.2f}): coppie di squadre opposte x{lp:.3f}   triple 2+1 x{lt:.3f}")
