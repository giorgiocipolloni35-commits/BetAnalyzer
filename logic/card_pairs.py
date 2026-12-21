"""
Coppie di compagni che si danno il cambio, per la combo "cartellino + sostituto"
(Snai la chiama Ultra): A & B tutti cartellino.

Regola usata qui, da confrontare con quella scritta sulla scommessa: ogni
giocatore "vale" se viene ammonito o espulso lui oppure chi lo sostituisce
direttamente. Quindi, se B entra per A, il cartellino di B basta per tutti e due;
quello del solo A no.
"""
import math
from collections import defaultdict

FULL_MATCH = 95           # minuti medi di una partita, recupero compreso
PREV_SEASON_WEIGHT = 0.5  # come negli altri modelli: la stagione scorsa conta metà
# I due valori sotto sono tarati sulla stagione 2025/26 (SA, PL, PD, BL1) e verificati
# su FL1, DED, PPL, ELC: 230 combo vinte previste, 218 vere. Con valori più bassi le
# coppie in cima alla lista risultavano molto sovrastimate.
PRIOR_NINETIES = 30       # partite intere "medie del ruolo" aggiunte a ogni giocatore
PRIOR_NO_SWAP = 6         # partite senza cambio in più: chi si è alternato spesso poi lo fa meno


def _role(position):
    p = (position or "").lower()
    if "keeper" in p:
        return "GK"
    if "back" in p or "defen" in p and "midfield" not in p:
        return "DEF"
    if "midfield" in p:
        return "MID"
    return "ATT"


def read_match(d):
    """Chi ha giocato e quando: {id: {team, start, end, card, sub_in, sub_out}}.
    card = minuto del primo cartellino di qualsiasi colore, o None.
    Vuoto se mancano le formazioni."""
    info = d.get("players") or {}
    seen = {}

    def team_of(pid):
        v = info.get(str(pid))
        return v.get("team_id") if isinstance(v, dict) else None

    for pid in d.get("lineup_ids") or []:
        if pid is not None:
            seen[pid] = {"team": team_of(pid), "start": 0, "end": FULL_MATCH,
                         "card": None, "sub_in": None, "sub_out": None}
    if len(seen) < 22:
        return {}
    for s in sorted(d.get("substitutions") or [], key=lambda s: s.get("minute") or 0):
        a, b, minute = s.get("player_out_id"), s.get("player_in_id"), s.get("minute")
        if a is None or b is None or minute is None or a == b:
            continue
        minute = min(minute, FULL_MATCH - 1)
        seen.setdefault(b, {"team": None, "start": minute, "end": FULL_MATCH,
                            "card": None, "sub_in": None, "sub_out": None})
        seen[b].update(team=s.get("team_id"), sub_in=a)
        if a in seen:
            seen[a].update(team=s.get("team_id"), end=minute, sub_out=b)
    for c in d.get("cards") or []:
        p = seen.get(c.get("player_id"))
        if not p:
            continue  # allenatore o panchina mai entrata
        p["team"] = p["team"] or c.get("team_id")
        minute = c.get("minute") or 0
        if p["card"] is None or minute < p["card"]:
            p["card"] = minute
        if c.get("card") != "YELLOW":
            p["end"] = min(p["end"], max(minute, p["start"] + 1))
    return seen


def combo_won(match, a, b):
    """La combo A & B, contando anche il cartellino del sostituto diretto."""
    def leg(x):
        p = match[x]
        sub = match.get(p["sub_out"])
        return p["card"] is not None or (sub is not None and sub["card"] is not None)
    return leg(a) and leg(b)


class CardRates:
    """Cartellini attesi al minuto di ogni giocatore, tirati verso la media del ruolo."""

    def __init__(self, matches):
        """matches: elenco di (peso, partita letta, posizioni)."""
        role_c, role_m = defaultdict(float), defaultdict(float)
        self.cards, self.minutes, self.role = defaultdict(float), defaultdict(float), {}
        for w, m, positions in matches:
            for pid, p in m.items():
                if positions.get(str(pid)):
                    self.role[pid] = _role(positions[str(pid)])
                # il tempo conta fino al primo cartellino: dopo, quello è già preso
                end = p["end"] if p["card"] is None else min(p["end"], p["card"])
                mins = max(1, end - p["start"])
                carded = w if p["card"] is not None else 0
                self.minutes[pid] += w * mins
                self.cards[pid] += carded
                r = self.role.get(pid, "MID")
                role_m[r] += w * mins
                role_c[r] += carded
        tot = sum(role_c.values()) / max(1, sum(role_m.values()))
        self.role_rate = {r: role_c[r] / role_m[r] if role_m[r] > 5000 else tot for r in ("GK", "DEF", "MID", "ATT")}
        # Chi entra viene ammonito più spesso a parità di minuti (partite tirate, fine gara)
        got = exp = 0.0
        for w, m, _ in matches:
            for pid, p in m.items():
                if p["sub_in"] is not None:
                    got += w * (p["card"] is not None)
                    exp += w * (1 - math.exp(-self.rate(pid) * (p["end"] - p["start"])))
        self.sub_factor = got / exp if exp > 20 else 1.0

    def rate(self, pid):
        prior = self.role_rate[self.role.get(pid, "MID")]
        k = PRIOR_NINETIES * 90
        return (self.cards[pid] + prior * k) / (self.minutes[pid] + k)

    def prob(self, pid, minutes, from_bench=False):
        """Probabilità di almeno un cartellino in quei minuti."""
        return 1 - math.exp(-self.rate(pid) * minutes * (self.sub_factor if from_bench else 1))


def build_pairs(cache, current_ids=None, min_swaps=2):
    """Coppie che si sono date il cambio almeno min_swaps volte in questa stagione."""
    weighted, read = [], {}
    names, last_team = {}, {}
    order = sorted(cache, key=lambda k: (current_ids is None or str(k) in current_ids,
                                         cache[k].get("matchday") or 0))
    for mid in order:
        d = cache[mid]
        cur = current_ids is None or str(mid) in current_ids
        m = read_match(d)
        for pid, v in (d.get("players") or {}).items():
            if isinstance(v, dict) and str(pid).lstrip("-").isdigit():
                names[int(pid)] = v.get("name") or names.get(int(pid))
                if cur and v.get("team_id"):
                    last_team[int(pid)] = v["team_id"]
        if not m:
            continue
        read[mid] = (cur, m)
        if cur:
            last_team.update({pid: p["team"] for pid, p in m.items() if p["team"]})
        weighted.append((1.0 if cur else PREV_SEASON_WEIGHT, m, d.get("player_positions") or {}))
    if not weighted:
        return []
    rates = CardRates(weighted)

    swaps_now = defaultdict(int)
    for cur, m in read.values():
        if cur:
            for pid, p in m.items():
                if p["sub_in"] is not None:
                    swaps_now[frozenset((pid, p["sub_in"]))] += 1

    out = []
    for pair, n in swaps_now.items():
        if n < min_swaps:
            continue
        a, b = sorted(pair)
        if last_team.get(a) is None or last_team.get(a) != last_team.get(b):
            continue  # uno dei due ha cambiato squadra
        out.append(_pair_stats(a, b, read, rates, names, last_team[a]))
    out.sort(key=lambda x: (-x["prob"], -x["swaps"]))
    return out


def _pair_stats(a, b, read, rates, names, team_id):
    cnt = {True: defaultdict(int), False: defaultdict(int)}
    enters = {a: [], b: []}   # minuto di ingresso quando uno entra per l'altro
    swaps_w = {a: 0.0, b: 0.0}
    mins_w = {a: 0.0, b: 0.0}
    other_w = other_p = 0.0
    people = {x: defaultdict(int) for x in (a, b)}
    for cur, m in read.values():
        for x in (a, b):
            if x in m and cur:
                people[x]["matches"] += 1
                people[x]["cards"] += m[x]["card"] is not None
                people[x]["started"] += m[x]["start"] == 0
                if m[x]["sub_in"] is not None:
                    people[x]["sub_matches"] += 1
                    people[x]["sub_cards"] += m[x]["card"] is not None
        if a not in m or b not in m or m[a]["team"] != m[b]["team"]:
            continue
        w = 1.0 if cur else PREV_SEASON_WEIGHT
        c = cnt[cur]
        c["together"] += 1
        c["won"] += combo_won(m, a, b)
        c["both_carded"] += m[a]["card"] is not None and m[b]["card"] is not None
        incoming = a if m[a]["sub_in"] == b else b if m[b]["sub_in"] == a else None
        if incoming is not None:
            c["swaps"] += 1
            c["incoming_carded"] += m[incoming]["card"] is not None
            if cur:
                enters[incoming].append(m[incoming]["start"])
            swaps_w[incoming] += w
            mins_w[incoming] += w * (FULL_MATCH - m[incoming]["start"])
        else:
            # Tutti e due in campo senza darsi il cambio: servono due cartellini
            other_w += w
            p = 1.0
            for x in (a, b):
                p *= rates.prob(x, FULL_MATCH - m[x]["start"], m[x]["start"] > 0)
            other_p += w * p

    p_enter = {x: rates.prob(x, mins_w[x] / swaps_w[x], True) if swaps_w[x] else None for x in (a, b)}
    both = rates.prob(a, 70) * rates.prob(b, 70)
    total = swaps_w[a] + swaps_w[b] + other_w + PRIOR_NO_SWAP
    prob = (sum(swaps_w[x] * (p_enter[x] or 0) for x in (a, b)) + other_p + PRIOR_NO_SWAP * both) / total

    def person(x):
        s = people[x]
        return {"id": x, "player": names.get(x) or "?", "role": rates.role.get(x), "matches": s["matches"], "started": s["started"],
                "cards": s["cards"], "sub_matches": s["sub_matches"], "sub_cards": s["sub_cards"],
                "enters_for_other": len(enters[x]),
                "enter_minute": round(sum(enters[x]) / len(enters[x])) if enters[x] else None,
                "prob_entering": round(p_enter[x] * 100, 1) if p_enter[x] else None}

    # Prima chi di solito parte titolare, poi chi entra
    first, second = (a, b) if len(enters[b]) >= len(enters[a]) else (b, a)
    now, prev = cnt[True], cnt[False]
    return {
        "team_id": team_id, "players": [person(first), person(second)],
        "together": now["together"], "swaps": now["swaps"], "won": now["won"],
        "incoming_carded": now["incoming_carded"], "both_carded": now["both_carded"],
        "together_prev": prev["together"], "swaps_prev": prev["swaps"], "won_prev": prev["won"],
        "prob": round(prob * 100, 1), "fair_odds": round(1 / prob, 1) if prob > 0 else None,
    }
