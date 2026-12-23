"""Formazione tipo: chi parte più spesso titolare, posto per posto.

Il modulo è quello più usato in stagione. In ogni partita i titolari sono salvati in ordine di
campo, reparto per reparto, da destra a sinistra: si conta chi occupa ogni posto, così non
finiscono in campo due terzini destri solo perché hanno più presenze del terzino sinistro.
"""
from collections import Counter
from itertools import permutations

LINES = {
    "Goalkeeper": "G",
    "Defence": "D", "Defender": "D", "Centre-Back": "D", "Left-Back": "WB", "Right-Back": "WB",
    "Midfield": "M", "Midfielder": "M", "Central Midfield": "M", "Defensive Midfield": "M",
    "Left Midfield": "M", "Right Midfield": "M",
    "Offence": "A", "Attacker": "A", "Attacking Midfield": "A", "Centre-Forward": "A",
    "Left Winger": "A", "Right Winger": "A", "Second Striker": "A",
}
MAX_CANDIDATES = 8   # per reparto: oltre, il conto delle combinazioni diventa lento


def _lineup(match, team_id):
    """{"G": [id], "D": [...], "M": [...], "A": [...]} da destra a sinistra, o None se incompleta."""
    players = match.get("players") or {}
    lines = {"G": [], "D": [], "M": [], "A": []}
    raw = []
    for pid in match.get("lineup_ids") or []:
        info = players.get(str(pid)) or {}
        if info.get("team_id") == team_id:
            raw.append((pid, LINES.get(info.get("position"))))
    back = "M" if sum(1 for _, line in raw if line == "D") >= 3 else "D"   # difesa a 3: terzini larghi a centrocampo
    for pid, line in raw:
        if line:
            lines[back if line == "WB" else line].append(pid)
    return lines if len(lines["G"]) == 1 and sum(map(len, lines.values())) == 11 else None


def usual_xi(matches, team_id, key_of):
    """{"formation", "used", "matches", "lines": {"G"/"D"/"M"/"A": [(giocatore, volte titolare)]}},
    con i reparti da sinistra a destra. key_of: id nella partita -> giocatore della rosa; chi non è
    più in rosa resta fuori. None se non ci sono formazioni complete."""
    lineups = [x for x in (_lineup(m, team_id) for m in matches) if x]
    if not lineups:
        return None

    def shape(x):
        return tuple(len(x[line]) for line in "DMA")

    main, used = Counter(map(shape, lineups)).most_common(1)[0]
    starts, slots, line_of = Counter(), Counter(), {}
    for x in lineups:
        for line, pids in x.items():
            for i, pid in enumerate(pids):
                key = key_of.get(pid)
                if key is None:
                    continue
                starts[key] += 1
                line_of.setdefault(key, Counter())[line] += 1
                if shape(x) == main:
                    slots[key, line, i] += 1

    out = {}
    for line, size in zip("GDMA", (1,) + main):
        mine = [k for k, _ in starts.most_common() if line_of[k].most_common(1)[0][0] == line][:MAX_CANDIDATES]
        if len(mine) < size:
            chosen = mine
        else:   # la combinazione con più presenze nel posto giusto; contano anche tutte le altre da titolare
            chosen = max(permutations(mine, size),
                         key=lambda c: sum(slots[k, line, i] + starts[k] for i, k in enumerate(c)))
        out[line] = [(k, starts[k]) for k in reversed(chosen)]
    return {"formation": "-".join(map(str, main)), "used": used, "matches": len(lineups), "lines": out}
