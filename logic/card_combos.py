"""Multiple di cartellini nella stessa partita: giocatori di squadre opposte.

Quando una partita si accende i falli arrivano da tutte e due le parti, quindi due giocatori di
squadre opposte vengono ammoniti insieme più spesso di quanto dice la moltiplicazione delle loro
probabilità. Misurato su 30.884 partite (Transfermarkt 2013-2025, 7 campionati), sui 3 giocatori più a
rischio di ogni squadra: coppie di squadre opposte x1,08, triple "2 di una squadra + 1 dell'altra"
x1,18; tra compagni di squadra nessun effetto (x1,00).
Qui si usano valori un po' più prudenti. tools/studio_cartellini/tm_arbitro_multiple.py
"""
from itertools import combinations

LIFT_PAIR = 1.07
LIFT_TRIPLE = 1.15
CANDIDATES = 3  # i più a rischio di ogni squadra


def _usable(p):
    if p.get("absent") or p.get("doubtful") or p.get("lineup_status") in ("bench", "out"):
        return False
    if (p.get("position") or "").lower() in ("goalkeeper", "portiere", "por"):
        return False
    return (p.get("probability") or 0) > 0


def _combo(players, lift):
    prob = lift
    for p in players:
        prob *= p["probability"] / 100
    prob = min(prob, 0.99)
    odds = [p.get("card_odds") for p in players]
    product = None
    if all(odds):
        product = 1.0
        for o in odds:
            product *= o
    return {
        "players": [{"player": p["player"], "team": p.get("team"), "probability": p["probability"],
                     "card_odds": p.get("card_odds")} for p in players],
        "prob": round(prob * 100, 1),
        "fair_odds": round(1 / prob, 2),
        "odds_product": round(product, 2) if product else None,
        "value": product is not None and product * prob > 1,
    }


def best_combos(home, away, pairs=2, triples=1):
    """home, away: pick dei giocatori delle due squadre (con 'probability' in %). Coppie una per
    squadra e triple 2+1, le più probabili."""
    H = sorted((p for p in home if _usable(p)), key=lambda p: -p["probability"])[:CANDIDATES]
    A = sorted((p for p in away if _usable(p)), key=lambda p: -p["probability"])[:CANDIDATES]
    out_pairs = sorted((_combo([h, a], LIFT_PAIR) for h in H for a in A), key=lambda c: -c["prob"])[:pairs]
    tri = [_combo([*two, one], LIFT_TRIPLE) for side, other in ((H, A), (A, H))
           for two in combinations(side, 2) for one in other]
    out_triples = sorted(tri, key=lambda c: -c["prob"])[:triples]
    return {"pairs": out_pairs, "triples": out_triples}


def match_combos(match, **kw):
    """Per una partita della pagina Cartellini (top_picks con is_home)."""
    picks = match.get("top_picks") or []
    return best_combos([p for p in picks if p.get("is_home")], [p for p in picks if not p.get("is_home")], **kw)
