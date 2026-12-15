"""
Probabilità della partita ricavate dalle quote dei bookmaker.

Su 9.449 partite (7 campionati, dal 2022/23 al 2025/26) le quote hanno sbagliato molto
meno del nostro modello su 1X2, Over 2,5 e GG, e mescolarle col modello non migliorava.
Le "value bet" del modello avrebbero perso il 9,7%. Quindi: se le quote ci sono la stima
è quella; altrimenti il modello, con la correzione di calibrate_model().
"""
import math
from datetime import datetime, timezone
from statistics import median

# Segna le previsioni nel registro: il Backtest non mescola quelle di prima
MATCH_MODEL = 2
RHO = -0.13  # come nel modello dei risultati esatti (Dixon-Coles)


# ── Dalle quote alle probabilità ──

def remove_margin(odds):
    """Toglie il margine con una potenza: pesa di più sugli sfavoriti, che i bookmaker
    pagano peggio. None se una quota manca."""
    if not odds or any(not o or o <= 1 for o in odds):
        return None
    low, high = 0.3, 4.0
    for _ in range(50):
        k = (low + high) / 2
        if sum((1 / o) ** k for o in odds) > 1:
            low = k
        else:
            high = k
    p = [(1 / o) ** k for o in odds]
    total = sum(p)
    return [x / total for x in p]


def consensus(bookmakers):
    """(probabilità 1X2, probabilità Over 2,5) dalla quota mediana dei bookmaker."""
    def probs(*names):
        rows = [[getattr(b, n, None) for n in names] for b in bookmakers or []]
        rows = [r for r in rows if all(x and x > 1 for x in r)]
        return remove_margin([median(c) for c in zip(*rows)]) if rows else None

    over = probs("over25", "under25")
    return probs("home", "draw", "away"), over[0] if over else None


# ── Gol attesi ──

def _score_grid(lam, mu, size=11):
    g = [[math.exp(-lam - mu) * lam ** i * mu ** j / (math.factorial(i) * math.factorial(j))
          for j in range(size)] for i in range(size)]
    g[0][0] *= 1 - lam * mu * RHO
    g[0][1] *= 1 + lam * RHO
    g[1][0] *= 1 + mu * RHO
    g[1][1] *= 1 - RHO
    total = sum(map(sum, g))
    return [[x / total for x in row] for row in g]


def _summary(lam, mu):
    """(vantaggio casa, Over 2,5, GG) con quei gol attesi."""
    g = _score_grid(lam, mu)
    n = range(len(g))
    edge = sum(g[i][j] * ((i > j) - (i < j)) for i in n for j in n)
    return edge, sum(g[i][j] for i in n for j in n if i + j > 2), sum(g[i][j] for i in n for j in n if i and j)


def expected_goals(p1, p2, over):
    """Gol attesi di casa e ospiti che danno quelle probabilità."""
    total, diff = 2.6, 0.0
    for _ in range(4):
        low, high = 0.4, 7.0            # più gol in tutto → più Over
        for _ in range(22):
            total = (low + high) / 2
            d = max(-total + 0.1, min(diff, total - 0.1))
            if _summary((total + d) / 2, (total - d) / 2)[1] < over:
                low = total
            else:
                high = total
        low, high = -total + 0.1, total - 0.1
        for _ in range(22):
            diff = (low + high) / 2
            if _summary((total + diff) / 2, (total - diff) / 2)[0] < p1 - p2:
                low = diff
            else:
                high = diff
    return (total + diff) / 2, (total - diff) / 2


# ── Modello senza quote ──

def calibrate_model(agg):
    """Corregge 1X2, Over e GG del modello (valori calcolati sulle stesse 9.449 partite):
    troppi pareggi, favoriti troppo bassi, Over e GG troppo lontani dalla media."""
    out = dict(agg)
    raw = [max(agg.get(k) or 0, 0.5) / 100 for k in ("home_win", "draw", "away_win")]
    z = [math.exp(1.2 * math.log(p) + x) for p, x in zip(raw, (0.05, 0.0, 0.2))]
    for k, v in zip(("home_win", "draw", "away_win"), z):
        out[k] = round(100 * v / sum(z), 1)
    for yes, no, a, b in (("over_25", "under_25", 0.158, 0.647), ("gg", "ng", 0.094, 0.443)):
        p = min(max((agg.get(yes) or 0) / 100, 0.02), 0.98)
        q = 1 / (1 + math.exp(-(a + b * math.log(p / (1 - p)))))
        out[yes], out[no] = round(100 * q, 1), round(100 * (1 - q), 1)
    return out


def apply_odds(match, bookmakers, grid_of):
    """La partita del modello risultati con le stime prese dalle quote. Senza quote 1X2
    resta com'è. grid_of(casa, ospiti) → griglia dei risultati in percentuale."""
    p, over = consensus(bookmakers)
    if not p:
        return match
    agg = dict(match.get("aggregates") or {})
    if over is None:
        over = (agg.get("over_25") or 52) / 100
    lam, mu = expected_goals(p[0], p[2], over)
    gg = _summary(lam, mu)[2]
    agg.update(home_win=round(100 * p[0], 1), draw=round(100 * p[1], 1), away_win=round(100 * p[2], 1),
               over_25=round(100 * over, 1), under_25=round(100 * (1 - over), 1),
               gg=round(100 * gg, 1), ng=round(100 * (1 - gg), 1))
    grid = grid_of(lam, mu)
    cells = [{"score": f"{i}-{j}", "home": i, "away": j, "prob": x} for i, row in enumerate(grid) for j, x in enumerate(row)]
    for name, odd in (("even", 0), ("odd", 1)):
        agg[name] = round(sum(c["prob"] for c in cells if (c["home"] + c["away"]) % 2 == odd), 1)
    return dict(match, aggregates=agg, lambda_home=round(lam, 2), lambda_away=round(mu, 2),
                grid=grid, top_scores=sorted(cells, key=lambda c: -c["prob"])[:8],
                prob_source="quote", prob_books=sum(bool(b.home and b.draw and b.away) for b in bookmakers))


# ── Quote già scaricate ──

def _when(iso):
    return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()


def saved_odds(league_key):
    """Partite con quote dall'ultimo scaricamento di The Odds API. Solo lettura da disco:
    non consuma richieste. Anche se vecchie di giorni sono più precise del modello."""
    from scraper.odds_api import CACHE_DIR, LEAGUES, OddsAPIClient
    if league_key not in LEAGUES:
        return []
    sport_key, name = LEAGUES[league_key]
    client = OddsAPIClient("")
    return client._parse_response(client._load_cache(CACHE_DIR / f"{sport_key}.json", ignore_ttl=True) or [], name)


# Nomi che la somiglianza da sola confonde (Inter col Milan, Paris FC col PSG…) o non riconosce
_SAME_TEAM = {
    "internazionale milano": "inter", "internazionale": "inter", "inter milan": "inter",
    "espanyol barcelona": "espanyol", "paris saint germain": "psg",
    "stade rennais 1901": "rennes", "stade rennais": "rennes",
    "sporting clube portugal": "sporting", "sporting cp": "sporting", "sporting lisbon": "sporting",
    "twente '65": "twente", "twente enschede": "twente",
    "paranaense": "athletico", "athletico paranaense": "athletico",
    "sporting clube braga": "braga", "sporting braga": "braga",
}


def _similarity(a, b):
    from scraper.sofascore_details import _norm_team, _team_similarity
    a, b = (_SAME_TEAM.get(_norm_team(x), x) for x in (a, b))
    return _team_similarity(a, b)


def find_match(home, away, utc_date, matches):
    """La stessa partita in un altro elenco: stesso orario (±3 ore) e nomi quasi uguali.
    None se è dubbio: meglio nessuna quota che quella di un'altra partita."""
    try:
        kickoff = _when(utc_date)
    except (TypeError, ValueError):
        return None
    best, best_sim = None, 0.8
    for m in matches:
        try:
            if abs(_when(m.commence_time) - kickoff) > 3 * 3600:
                continue
        except (TypeError, ValueError):
            continue
        h, a = _similarity(home, m.home_team), _similarity(away, m.away_team)
        if min(h, a) >= 0.6 and (h + a) / 2 >= best_sim:
            best, best_sim = m, (h + a) / 2
    return best


def find_odds(home, away, utc_date, matches):
    m = find_match(home, away, utc_date, matches)
    return m.odds if m else []


# ── Primo tempo / finale ──
# Prima venivano dalle percentuali di 7-8 partite per squadra e sbagliavano più di una
# percentuale fissa: X/1 dato al 40% o più usciva il 19% delle volte. Ora dagli stessi
# gol attesi della tabella 1X2. Valori dalle 9.447 partite (2022/23-2025/26, 7 campionati).
HALF_SHARE = 0.41          # parte dei gol attesi nel primo tempo, nel conto primo tempo/finale
HTFT_FIX = {"1/1": 1.0, "1/X": 1.147, "1/2": 1.23, "X/1": 0.916, "X/X": 1.001,
            "X/2": 0.957, "2/1": 1.206, "2/X": 1.122, "2/2": 0.979}
GG_HALF_FIX = (1.174, 0.937)  # gol di entrambe nel primo e nel secondo tempo


def _goal_diff(lam, mu):
    out = {}
    pa = [math.exp(-lam) * lam ** k / math.factorial(k) for k in range(10)]
    pb = [math.exp(-mu) * mu ** k / math.factorial(k) for k in range(10)]
    for i, x in enumerate(pa):
        for j, y in enumerate(pb):
            out[i - j] = out.get(i - j, 0) + x * y
    return out


def halves(agg):
    """{"htft": {"1/1": %, ...}, "gg_ht": %, "gg_st": %} dalle stime 1X2 e Over della partita."""
    p1, px, p2 = (agg[k] / 100 for k in ("home_win", "draw", "away_win"))
    lam, mu = expected_goals(p1, p2, agg["over_25"] / 100)
    sign = lambda d: "1" if d > 0 else "X" if d == 0 else "2"
    htft = dict.fromkeys(HTFT_FIX, 0.0)
    second = _goal_diff(lam * (1 - HALF_SHARE), mu * (1 - HALF_SHARE))
    for a, v in _goal_diff(lam * HALF_SHARE, mu * HALF_SHARE).items():
        for b, w in second.items():
            htft[f"{sign(a)}/{sign(a + b)}"] += v * w
    htft = {k: v * HTFT_FIX[k] for k, v in htft.items()}
    for end, p in zip("1X2", (p1, px, p2)):  # il finale resta quello della tabella 1X2
        total = sum(v for k, v in htft.items() if k[2] == end)
        for k in htft:
            if k[2] == end:
                htft[k] *= p / total
    both = lambda share: (1 - math.exp(-lam * share)) * (1 - math.exp(-mu * share))
    return {"htft": {k: round(100 * v, 1) for k, v in htft.items()},
            "gg_ht": round(min(100 * both(HALF_SHARE) * GG_HALF_FIX[0], 95), 1),
            "gg_st": round(min(100 * both(1 - HALF_SHARE) * GG_HALF_FIX[1], 95), 1)}
