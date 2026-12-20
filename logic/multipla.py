"""
Schedine della pagina Multipla.

Prima ogni quota mostrata era inventata (probabilità nostra → quota giusta − 8%): sembravano
quote dei bookmaker ma non lo erano, e ogni schedina perdeva per costruzione (4 eventi: resa
media 72%). Ora:
- quota vera (media o mediana dei bookmaker) dove c'è: 1X2, Over/Under 2,5, GG/NG, cartellini,
  marcatori; altrove la "quota giusta" (100 / probabilità), segnata come stimata: la schedina
  conviene solo se il bookmaker paga di più;
- VALUE = solo eventi con quota vera e probabilità × quota sopra 1 (valore reale);
- RISCHIO = eventi davvero a quota alta (probabilità 20-40%);
- mai due eventi della stessa partita (non sono indipendenti e la probabilità sarebbe sbagliata).
"""
from statistics import median

MIN_VALUE = 1.03  # sotto, il "valore" sta nell'errore delle stime


def odds_from_books(bookmakers, attr):
    """Quota mediana dei bookmaker per un mercato (home, away, over25, gg…) o None."""
    vals = [getattr(b, attr, None) for b in bookmakers or []]
    vals = [v for v in vals if v and v > 1]
    return round(median(vals), 2) if vals else None


def finish_pick(p):
    """Quota stimata dove manca, e valore atteso (probabilità × quota) dove la quota è vera."""
    if p.get("odds"):
        p["odds_real"] = True
        p["value"] = round(p["prob"] / 100 * p["odds"], 3)
    else:
        p["odds_real"] = False
        p["odds"] = round(100 / p["prob"], 2) if p["prob"] > 0 else None
        p["value"] = None
    return p


def _pick_distinct(pool, n):
    """Primi n del pool, una sola pick per partita."""
    out, seen = [], set()
    for p in pool:
        if p["match"] in seen or not p.get("odds"):
            continue
        out.append(p)
        seen.add(p["match"])
        if len(out) >= n:
            break
    return out


def combo_stats(picks):
    odds, prob = 1.0, 1.0
    for p in picks:
        odds *= p["odds"]
        prob *= p["prob"] / 100
    all_real = all(p["odds_real"] for p in picks)
    return {
        "picks": sorted(picks, key=lambda x: x.get("date") or "9999-12-31"),
        "combined_odds": round(odds, 2),
        "combined_prob": round(prob * 100, 2),
        "odds_real": all_real,
        # resa media per 1 € giocato: ha senso solo con quote vere
        "expected_return": round(prob * odds, 3) if all_real else None,
    }


def build_combos(all_picks):
    picks = [finish_pick(p) for p in all_picks if p.get("prob", 0) > 0]
    picks.sort(key=lambda x: x.get("date") or "9999-12-31")

    by_prob = sorted(picks, key=lambda x: -x["prob"])
    sicura = _pick_distinct(by_prob, 4)

    value_pool = sorted((p for p in picks if p["odds_real"] and p["value"] >= MIN_VALUE), key=lambda x: -x["value"])
    value = _pick_distinct(value_pool, 4)

    # quota alta: probabilità 20-40%; prima quelle con quota vera e più valore
    risk_pool = sorted((p for p in picks if 20 <= p["prob"] <= 40),
                       key=lambda x: (not x["odds_real"], -(x["value"] or 0), -x["prob"]))
    rischio = _pick_distinct(risk_pool, 4)

    return {
        "sicura": combo_stats(sicura) if len(sicura) >= 2 else None,
        "value": combo_stats(value) if value else None,
        "value_count": len(value_pool),
        "rischio": combo_stats(rischio) if len(rischio) >= 3 else None,
        "all_picks": picks,
        "sources_used": sorted({p["source"] for p in picks}),
        "total_picks": len(picks),
        "real_odds_picks": sum(p["odds_real"] for p in picks),
    }
