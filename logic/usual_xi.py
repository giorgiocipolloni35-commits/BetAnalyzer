"""Formazione tipo: chi parte più spesso titolare, posto per posto.

Il modulo è quello più usato in stagione. I titolari di una partita sono salvati in ordine di
campo: portiere, poi reparto per reparto da destra a sinistra. Col modulo ufficiale ("3-4-2-1")
ogni titolare ha quindi il suo posto: trequartisti dietro, punta davanti.
"""
from collections import Counter

LINES = {
    "Goalkeeper": "G",
    "Defence": "D", "Defender": "D", "Centre-Back": "D", "Left-Back": "WB", "Right-Back": "WB",
    "Midfield": "M", "Midfielder": "M", "Central Midfield": "M", "Defensive Midfield": "M",
    "Left Midfield": "M", "Right Midfield": "M",
    "Offence": "A", "Attacker": "A", "Attacking Midfield": "A", "Centre-Forward": "A",
    "Left Winger": "A", "Right Winger": "A", "Second Striker": "A",
}
MIN_OFFICIAL = 5   # sotto, i moduli ufficiali sono troppo pochi: si usano i reparti


def _rows(formation):
    """"3-4-2-1" -> (3, 4, 2, 1); None se non è un modulo da 10 giocatori di movimento."""
    try:
        rows = tuple(int(n) for n in formation.split("-"))
    except (AttributeError, ValueError):
        return None
    return rows if sum(rows) == 10 and all(rows) else None


def _lineup(match, team_id):
    """[(id, reparto)] degli 11 titolari in ordine di campo, o None se incompleta."""
    players, out = match.get("players") or {}, []
    for pid in match.get("lineup_ids") or []:
        info = players.get(str(pid)) or {}
        if info.get("team_id") == team_id:
            out.append((pid, LINES.get(info.get("position"))))
    ok = len(out) == 11 and all(line for _, line in out) and [line for _, line in out].count("G") == 1
    return out if ok else None


def _by_line(lineup):
    """Senza modulo ufficiale: solo difesa, centrocampo e attacco."""
    back = "M" if sum(1 for _, line in lineup if line == "D") >= 3 else "D"   # difesa a 3: terzini a centrocampo
    groups = {"G": [], "D": [], "M": [], "A": []}
    for pid, line in lineup:
        groups[back if line == "WB" else line].append(pid)
    return tuple(len(groups[k]) for k in "DMA"), [pid for k in "GDMA" for pid in groups[k]]


def _assign(slots, starts, size):
    """Per ogni posto un giocatore diverso, con la somma più alta di presenze in quel posto e
    presenze totali. Conta solo chi in quel posto, o nella stessa fila, ha già giocato."""
    best = {0: (0, ())}
    for player in starts:
        new = dict(best)
        for mask, (score, picks) in best.items():
            for i in range(size):
                if not mask & (1 << i) and slots.get((player, i)) is not None:
                    value = (score + slots[player, i] + starts[player], picks + ((i, player),))
                    key = mask | (1 << i)
                    if key not in new or value[0] > new[key][0]:
                        new[key] = value
        best = new
    full = max(best, key=lambda mask: (bin(mask).count("1"), best[mask][0]))
    return dict(best[full][1])


def usual_xi(matches, team_id, key_of, formations=None):
    """{"formation", "used", "matches", "official", "rows"}: rows dal portiere all'attacco, ogni fila
    da sinistra a destra. matches: [(id partita, partita)]. key_of: id nella partita -> giocatore
    della rosa; chi non è più in rosa resta fuori. None se non ci sono formazioni complete."""
    official, lines = [], []
    for mid, m in matches:
        lineup = _lineup(m, team_id)
        if not lineup:
            continue
        side = "home" if m.get("home_id") == team_id else "away"
        rows = _rows(((formations or {}).get(str(mid)) or {}).get(side))
        if rows and lineup[0][1] == "G":
            official.append((rows, [pid for pid, _ in lineup]))
        lines.append(_by_line(lineup))
    used_list = official if len(official) >= min(MIN_OFFICIAL, len(lines)) else lines
    if not used_list:
        return None

    main, used = Counter(rows for rows, _ in used_list).most_common(1)[0]
    spans, first = [(0, 1)], 1
    for n in main:
        spans.append((first, n))
        first += n
    starts, slots = Counter(), Counter()
    for rows, pids in used_list:
        for i, pid in enumerate(pids):
            key = key_of.get(pid)
            if key is None:
                continue
            starts[key] += 1
            if rows == main or i == 0:   # il portiere non dipende dal modulo
                slots[key, i] += 1
                begin, n = next(s for s in spans if s[0] <= i < s[0] + s[1])
                for j in range(begin, begin + n):   # la stessa fila è ammessa, ma vale meno
                    slots.setdefault((key, j), 0)

    chosen = _assign(slots, starts, 11)
    return {"formation": "-".join(map(str, main)), "used": used, "matches": len(used_list),
            "official": used_list is official,
            "rows": [[chosen[i] for i in reversed(range(b, b + n)) if i in chosen] for b, n in spans]}


# Pezzi di cognome che non si leggono da soli: "van Dijk", "Di Lorenzo", "De Winter"
_PARTICLES = {"van", "von", "vom", "zu", "der", "den", "de", "del", "della", "dello", "dell", "di", "da", "do", "dos",
              "das", "du", "des", "el", "al", "la", "le", "lo", "ten", "ter", "te", "st", "st.", "mac", "ben", "bin", "e", "kolo"}
# Finali che non bastano: "Vinícius Júnior", "Vitor Neto"
_SUFFIXES = {"junior", "júnior", "jr", "jr.", "neto", "filho", "ii", "iii"}


def _surname(words) -> int:
    """Da quale parola comincia il cognome."""
    i = len(words) - 1
    if i > 0 and words[i].lower() in _SUFFIXES:
        i -= 1
    while i > 1 and words[i - 1].lower() in _PARTICLES:
        i -= 1
    # Anche come prima parola: "Di Lorenzo" senza nome di battesimo. Ma Ben (White) è un nome
    return 0 if i == 1 and words[0].lower() in _PARTICLES - {"ben"} else i


def shirt_names(names) -> list:
    """Il nome da scrivere sotto la maglia, per ogni giocatore in campo. Con due cognomi uguali
    si aggiunge l'iniziale, e se non basta il nome intero."""
    split = [n.split() for n in names]
    short = [" ".join(w[_surname(w):]) for w in split]
    short = [s[:1].upper() + s[1:] for s in short]   # "Van Dijk"
    initial = [f"{w[0][0]}. {s}" if _surname(w) else s for w, s in zip(split, short)]
    return [s if short.count(s) == 1 else i if initial.count(i) == 1 else n
            for n, s, i in zip(names, short, initial)]
