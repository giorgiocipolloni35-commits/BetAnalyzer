"""Cartellini e avversari in campo, solo con le formazioni ufficiali.

Prova su circa 69.000 titolari di 7 campionati (2024/25 e 2025/26), calcolata su
una stagione e provata sull'altra, con i falli subiti della stagione precedente:
- chi gioca contro 11 avversari che subiscono tanti falli viene ammonito un po' di più;
- i terzini contro un'ala che subisce tanti falli ancora di più (21% contro 17%).
Centrali contro punte e mediani contro trequartisti: nessun effetto che si ripeta.
I pesi sono quelli trovati nella prova, sulla scala logit della probabilità già corretta.
"""
import logging
import math
import time

logger = logging.getLogger(__name__)

TEAM_COEF = 0.153      # per fallo subito ogni 90' sopra la media, media degli 11 avversari
TEAM_MEAN = 1.05
FULLBACK_COEF = 0.092  # per fallo subito ogni 90' dall'ala di fronte, sopra la media delle ali
WINGER_MEAN = 1.53
MIN_MINUTES = 450      # sotto, il numero di falli subiti è troppo incerto e si usa la media
STRONG_WINGER = 2.0    # da qui in su l'ala si nomina nell'email

_rates = {}  # tournament → (rates, timestamp)
_FIELDS = "wasFouled%2CminutesPlayed"


def fouled_rates(tournament):
    """{id giocatore Sofascore: (falli subiti, minuti)} di questa stagione più la scorsa,
    nello stesso campionato. Pochi accessi: 100 giocatori per richiesta."""
    cached = _rates.get(tournament)
    if cached and time.time() - cached[1] < 6 * 3600:
        return cached[0]
    from scraper.sofascore_details import _ss_get
    seasons = (_ss_get(f"/unique-tournament/{tournament}/seasons") or {}).get("seasons") or []
    rates = {}
    for season in seasons[:2]:
        offset = 0
        while offset < 1500:
            page = (_ss_get(f"/unique-tournament/{tournament}/season/{season['id']}/statistics?limit=100"
                            f"&offset={offset}&order=-wasFouled&accumulation=total&fields={_FIELDS}") or {}).get("results") or []
            for r in page:
                pid = (r.get("player") or {}).get("id")
                if pid:
                    f, m = rates.get(pid, (0, 0))
                    rates[pid] = (f + (r.get("wasFouled") or 0), m + (r.get("minutesPlayed") or 0))
            if len(page) < 100:
                break
            offset += 100
    if rates:
        _rates[tournament] = (rates, time.time())
    return rates


def per90(rates, pid):
    f, m = rates.get(pid, (0, 0))
    return f / m * 90 if m >= MIN_MINUTES else None


def lines(starters, formation):
    """Gli 10 di movimento divisi per reparto, ognuno da destra a sinistra
    (Sofascore li elenca così: prima il terzino destro, ultimo l'esterno sinistro)."""
    outfield = [p for p in starters if p.get("position") != "Goalkeeper"]
    try:
        sizes = [int(x) for x in (formation or "").split("-")]
    except ValueError:
        return []
    if sum(sizes) != len(outfield) or len(sizes) < 2:
        return []
    out, i = [], 0
    for n in sizes:
        out.append(outfield[i:i + n])
        i += n
    return out


def fullbacks(ls):
    """{'right': terzino destro, 'left': terzino sinistro}: estremi della difesa a 4 o 5,
    con la difesa a 3 gli esterni del reparto dopo, se ha almeno 4 giocatori."""
    if not ls:
        return {}
    line = ls[0] if len(ls[0]) >= 4 else (ls[1] if len(ls[0]) == 3 and len(ls) > 2 and len(ls[1]) >= 4 else None)
    return {"right": line[0], "left": line[-1]} if line else {}


def wide(ls):
    """Gli esterni offensivi: {'right': [...], 'left': [...]}. Reparti dopo la difesa con
    almeno 4 giocatori, oppure da 3 se sono il reparto più avanzato o hanno davanti una punta sola."""
    out = {"right": [], "left": []}
    for k, line in enumerate(ls[1:], 1):
        after = ls[k + 1:]
        if len(line) >= 4 or (len(line) == 3 and k > 1 and sum(len(x) for x in after) <= 1):
            out["right"].append(line[0])
            out["left"].append(line[-1])
    return out


def _logit(p):
    p = min(max(p, 0.001), 0.999)
    return math.log(p / (1 - p))


def adjust(card_picks, starters, formations, find_player, rates):
    """Ricalcola la probabilità dei titolari con gli avversari in campo.
    Restituisce nuove liste: le pick originali (quelle del sito) restano come sono."""
    out = {}
    for side, other in (("home", "away"), ("away", "home")):
        opp = starters.get(other) or []
        known = [r for r in (per90(rates, p.get("id")) for p in opp) if r is not None]
        team = sum(known) / len(known) if len(known) >= 6 else None
        mine_fb = fullbacks(lines(starters.get(side) or [], formations.get(side)))
        opp_wide = wide(lines(opp, formations.get(other)))
        new = []
        for p in card_picks.get(side) or []:
            q = dict(p)
            shift = TEAM_COEF * (team - TEAM_MEAN) if team is not None else 0.0
            s = find_player(p["player"], starters.get(side) or [])
            for flank, faces in (("right", "left"), ("left", "right")):
                fb = mine_fb.get(flank)
                if s and fb and fb.get("name") == s.get("name"):
                    facing = [(per90(rates, w.get("id")), w) for w in opp_wide.get(faces, [])]
                    facing = [(r, w) for r, w in facing if r is not None]
                    if facing:
                        r, w = max(facing, key=lambda x: x[0])
                        shift += FULLBACK_COEF * (r - WINGER_MEAN)
                        if r >= STRONG_WINGER:
                            q["matchup"] = {"name": w["name"], "fouled_pg": round(r, 1)}
            if shift:
                prob = p["probability"] / 100
                q["probability_site"] = p["probability"]
                q["probability"] = max(1, round(100 / (1 + math.exp(-(_logit(prob) + shift)))))
            new.append(q)
        out[side] = sorted(new, key=lambda p: -p["probability"])
        if team is not None:
            out[f"{side}_opp_fouled"] = round(team, 2)
    return out
