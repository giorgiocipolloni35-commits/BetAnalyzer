"""
Email con le formazioni: dati della partita → testo (registro avvisi) e HTML (email).

I numeri li scrive questo modulo. Prima li ricopiava l'AI, che perdeva le percentuali
dei cartellini, scriveva "[VOTO: XX]" e dava consigli in contraddizione fra loro.
All'AI resta un commento di poche righe, controllato da clean_comment().
"""
import re
from html import escape

from scraper.card_odds import _norm, _same_person

ROLES = {
    "goalkeeper": "POR", "centre-back": "DC", "left-back": "TS", "right-back": "TD",
    "defence": "DIF", "defender": "DIF", "defensive midfield": "MED", "central midfield": "CC",
    "attacking midfield": "TRQ", "left midfield": "ES", "right midfield": "ED",
    "midfield": "CEN", "midfielder": "CEN", "left winger": "AS", "right winger": "AD",
    "second striker": "SP", "centre-forward": "ATT", "offence": "ATT", "attacker": "ATT", "forward": "ATT",
}
INJURIES = [
    ("cruciate", "crociato"), ("achilles", "tendine d'Achille"), ("hamstring", "muscoli della coscia"),
    ("adductor", "adduttori"), ("groin", "inguine"), ("calf", "polpaccio"), ("thigh", "coscia"),
    ("knee", "ginocchio"), ("ankle", "caviglia"), ("shoulder", "spalla"), ("back", "schiena"),
    ("foot", "piede"), ("ligament", "legamenti"), ("muscle", "problema muscolare"), ("knock", "botta"),
    ("ill", "malattia"), ("unknown", "non specificato"), ("fracture", "frattura"),
]


def _role(position):
    return ROLES.get((position or "").lower(), "")


def _injury(text):
    low = (text or "").lower()
    return next((it for en, it in INJURIES if en in low), text or "non specificato")


def count(n, one, many):
    return f"{n} {one if n == 1 else many}"


def _num(x, digits=2):
    return f"{x:.{digits}f}".replace(".", ",")


def find_player(name, people, key="name"):
    """La persona con quel nome fra quelle della STESSA squadra; None se è dubbio."""
    target = _norm(name)
    exact = [p for p in people if _norm(p[key]) == target]
    if exact:
        return exact[0]
    hits = [p for p in people if _same_person(target, _norm(p[key]))]
    if not hits and target:
        # Solo il cognome, se è di una persona sola
        hits = [p for p in people if (_norm(p[key]).split() or [""])[-1] == target.split()[-1]]
    return hits[0] if len(hits) == 1 else None


def lineup_status(name, starters, bench):
    """'starter', 'bench' o 'out'."""
    for label, people in (("starter", starters), ("bench", bench)):
        if any(_norm(p["name"]) == _norm(name) for p in people):
            return label
    if find_player(name, starters):
        return "starter"
    return "bench" if find_player(name, bench) else "out"


# ── Parti del rapporto ──

def side_picks(picks, starters, squad_absent=()):
    """Pick dei soli titolari, senza portieri, dal più probabile."""
    out = []
    for p in picks:
        if _role(p.get("position")) == "POR":
            continue
        if starters:
            s = find_player(p["player"], starters)
            if not s or _role(s.get("position")) == "POR":
                continue
        elif find_player(p["player"], list(squad_absent)):
            continue
        out.append(p)
    return sorted(out, key=lambda p: -p["probability"])


def lineup_rows(starters, squad, cards, scorers, rating_of):
    """Gli 11 della distinta, sempre tutti, con i dati che abbiamo di ognuno."""
    rows = []
    for s in starters:
        data = find_player(s["name"], squad) or {}
        card = find_player(s["name"], cards, "player") or {}
        goal = find_player(s["name"], scorers, "player") or {}
        rows.append({"name": s["name"], "position": s.get("position") or data.get("position") or "",
                     "rating": rating_of(s["name"]), "apps": data.get("appearances", 0),
                     "goals": data.get("goals", 0), "assists": data.get("assists", 0),
                     "card": card.get("probability"), "goal": goal.get("probability"),
                     "diffidato": bool(card.get("diffidato"))})
    return rows


def absent_rows(squad, in_squad_list):
    """Infortunati e squalificati; chi è in distinta non è assente."""
    out = []
    for p in squad:
        if p.get("status") not in ("Injured", "Suspended") or find_player(p["name"], in_squad_list):
            continue
        reason = "squalificato" if p["status"] == "Suspended" else f"infortunio: {_injury(p.get('status_detail'))}"
        out.append({"name": p["name"], "reason": reason, "apps": p.get("appearances", 0),
                    "goals": p.get("goals", 0), "assists": p.get("assists", 0)})
    return sorted(out, key=lambda p: -p["apps"])[:8]


def match_pairs(pairs, sides, limit=4):
    """Coppie che oggi possono darsi il cambio: una titolare, l'altra in panchina.
    sides: {team_id: {"name", "starters", "bench"}}. Senza formazioni, le più probabili."""
    out = []
    for x in pairs:
        side = sides.get(x["team_id"])
        if not side:
            continue
        people = [dict(p) for p in x["players"]]
        if side["starters"]:
            for p in people:
                p["status"] = lineup_status(p["player"], side["starters"], side["bench"])
            if sorted(p["status"] for p in people) != ["bench", "starter"]:
                continue
            people.sort(key=lambda p: p["status"] != "starter")
        out.append(dict(x, team=side["name"], players=people))
    return sorted(out, key=lambda x: -x["prob"])[:limit]


def market_rows(aggregates, bookmakers):
    """Un mercato per riga: stima e quota migliore. Un posto solo, così
    non può più uscire "gioca GG" accanto a "NG di valore"."""
    rows = []
    for label, key, attr in (("1", "home_win", "home"), ("X", "draw", "draw"), ("2", "away_win", "away"),
                             ("Over 2,5", "over_25", "over25"), ("Under 2,5", "under_25", "under25"),
                             ("Gol (GG)", "gg", "gg"), ("No Gol (NG)", "ng", "ng")):
        prob = aggregates.get(key)
        if not prob:
            continue
        odds = [(getattr(b, attr, None), b.bookmaker) for b in bookmakers or []]
        odds = [o for o in odds if o[0] and o[0] > 1]
        best = max(odds, key=lambda o: o[0]) if odds else (None, None)
        rows.append({"market": label, "prob": prob, "odds": best[0], "book": best[1],
                     "ev": round((prob / 100 * best[0] - 1) * 100, 1) if best[0] else None})
    return rows


# ── Commento dell'AI ──

def comment_prompt(r, notes=""):
    return f"""Scrivi un commento alla partita {r['home']} - {r['away']} per chi segue le scommesse.

DATI (gli unici che puoi usare):
{to_text(r)}
{notes}

REGOLE:
- 4 o 5 frasi, in italiano semplice, un solo paragrafo, senza titoli né elenchi né grassetti.
- Parla di: momento delle due squadre, chi rischia di più il cartellino e perché (falli, arbitro, diffida), assenze che contano.
- Non consigliare giocate: le tabelle sono già nell'email.
- Non calcolare né inventare numeri: usa solo numeri scritti nei dati, uguali.
- Se un dato non c'è, non parlarne."""


_NUM = re.compile(r"\d+(?:[.,]\d+)?")


def clean_comment(comment, source):
    """Toglie formattazione e le frasi con numeri che non sono nei dati."""
    known = {n.replace(",", ".") for n in _NUM.findall(source)}
    text = re.sub(r"[*#`_]+", "", comment or "")
    text = re.sub(r"\s+", " ", text).strip()
    keep = [s for s in re.split(r"(?<=[.!?])\s+(?=[A-ZÀ-Ý])", text)
            if all(n.replace(",", ".") in known for n in _NUM.findall(s))]
    return " ".join(keep[:6])


# ── Testo ──

def _card_note(p):
    bits = [f"{count(p.get('yellows_season', p.get('yellows', 0)), 'giallo', 'gialli')} in {count(p.get('matches', 0), 'partita', 'partite')}"]
    if p.get("fouls_per_game"):
        bits.append(f"{_num(p['fouls_per_game'], 1)} falli a partita")
    if (p.get("h2h_matches") or 0) >= 2 and p.get("h2h_yellows"):
        bits.append(f"{p['h2h_yellows']} in {p['h2h_matches']} contro questa avversaria")
    if (p.get("ref_matches") or 0) >= 2 and p.get("ref_yellows"):
        bits.append(f"{p['ref_yellows']} in {p['ref_matches']} con questo arbitro")
    if p.get("matchup"):
        bits.append(f"di fronte {p['matchup']['name']}, che subisce {_num(p['matchup']['fouled_pg'], 1)} falli ogni 90'")
    if p.get("probability_site") is not None and p["probability_site"] != p["probability"]:
        bits.append(f"sul sito {p['probability_site']}%")
    return " · ".join(bits)


def _goal_note(p):
    bits = [f"{p.get('goals', 0)} gol in {count(p.get('matches', 0), 'partita', 'partite')}"]
    if p.get("shots_per_game"):
        bits.append(f"{_num(p['shots_per_game'], 1)} tiri a partita")
    if p.get("is_penalty_taker"):
        bits.append("rigorista")
    return " · ".join(bits)


def _pair_note(x):
    a, b = x["players"]
    text = f"si sono dati il cambio in {x['swaps']} partite su {x['together']} insieme"
    if a.get("status"):
        text = f"{a['player']} titolare, {b['player']} in panchina · " + text
    won = f"combo vinta {count(x['won'], 'volta', 'volte')}" if x["won"] else "combo mai vinta finora"
    return f"{text} · {won}"


def _referee_text(ref):
    if not ref.get("name"):
        return "Arbitro non ancora comunicato"
    text = f"Arbitro: {ref['name']}"
    if ref.get("cards_pm") is not None and ref.get("matches"):
        text += f", {_num(ref['cards_pm'], 1)} gialli a partita in {ref['matches']} gare"
        if ref.get("league_avg"):
            text += f" (media del campionato {_num(ref['league_avg'], 1)})"
    return text


def _combos(r):
    c = r.get("combos") or {}
    return (c.get("pairs") or []) + (c.get("triples") or [])


def _min_odds(p):
    """Quota sotto la quale il marcatore non conviene (vedi scraper/scorers.py)."""
    return p.get("min_odds") or (_fair(p) or 0) * 1.05 or None


def _fair(p):
    return 100 / p["probability"] if p.get("probability") else None


def _sides(r, key):
    return [(r[s], r[key][s], s) for s in ("home", "away")]


def to_text(r):
    """Versione in testo: registro degli avvisi e dati per il commento. Il formato delle
    formazioni ("### Squadra", "- Nome (Ruolo)", "---") è letto da /api/today-lineups."""
    out = []
    if r.get("comment"):
        out += ["## 📖 Commento", r["comment"], ""]
    out += [_referee_text(r["referee"]), ""]
    tot = r.get("card_totals")
    if tot and tot.get("over"):
        out += [f"## 🟨 Gialli totali: attesi {_num(tot['expected'], 1)} | "
                + " | ".join(f"Over {_num(float(k), 1)} {_num(v, 0)}%" for k, v in tot["over"].items()), ""]
    out += ["## 🟨 Cartellini (titolari)"]
    for team, picks, _ in _sides(r, "cards"):
        out.append(f"**{team}**")
        for i, p in enumerate(picks[:6], 1):
            odds = f" | quota media {_num(p['card_odds'])}" if p.get("card_odds") else ""
            out.append(f"{i}. {p['player']}: {p['probability']}%{odds} | {_card_note(p)}"
                       + (" | DIFFIDATO" if p.get("diffidato") else ""))
        if not picks:
            out.append("Nessun dato")
    combos = _combos(r)
    if combos:
        out += ["", "## 🔗 Multiple nella partita (squadre opposte)"]
        out += [f"{i}. {' + '.join(p['player'] + ' ' + str(p['probability']) + '%' for p in c['players'])}: "
                f"{_num(c['prob'], 1)}% | quota giusta {_num(c['fair_odds'])}"
                + (f" | quote medie moltiplicate {_num(c['odds_product'])}" if c.get("odds_product") else "")
                for i, c in enumerate(combos, 1)]
    if r["pairs"]:
        out += ["", "## 🔁 Coppie che si danno il cambio"]
        out += [f"{i}. {' + '.join(p['player'] for p in x['players'])} ({x['team']}): {_num(x['prob'], 1)}% | {_pair_note(x)}"
                for i, x in enumerate(r["pairs"], 1)]
    out += ["", "## ⚽ Marcatori (titolari)"]
    for team, picks, _ in _sides(r, "scorers"):
        out.append(f"**{team}**")
        out += [f"{i}. {p['player']}: {p['probability']}% | quota minima {_num(_min_odds(p))} | {_goal_note(p)}" for i, p in enumerate(picks[:4], 1)] or ["Nessun dato"]
    if r["markets"]:
        out += ["", "## 📊 Partita"]
        for m in r["markets"]:
            out.append(f"• {m['market']}: stima {_num(m['prob'], 1)}%"
                       + (f" | quota {_num(m['odds'])} ({m['book']})" if m["odds"] else ""))
        if r.get("scores"):
            out.append("• Risultati più probabili: " + ", ".join(r["scores"]))
    if r.get("halves"):
        out += ["", "## ⏱ Primo e secondo tempo"] + [f"• {a}: {b}" for a, b in r["halves"]]
    out += ["", f"## 📋 Formazioni {'ufficiali' if r['official'] else 'NON ufficiali (i più utilizzati)'}"]
    for team, rows, side in _sides(r, "lineups"):
        form = r["formations"].get(side)
        out.append(f"### {team}" + (f" ({form})" if form else ""))
        for p in rows:
            bits = [f"- {p['name']} ({p['position'] or '?'})"]
            if p["rating"]:
                bits.append(f"voto {_num(p['rating'], 1)}")
            if p["goal"]:
                bits.append(f"gol {p['goal']}%")
            if p["card"]:
                bits.append(f"cartellino {p['card']}%")
            out.append(" | ".join(bits))
    out.append("---")
    if any(r["absent"].values()):
        out += ["## 🚑 Assenti"]
        for team, rows, _ in _sides(r, "absent"):
            for p in rows:
                out.append(f"• {p['name']} ({team}): {p['reason']} | {count(p['apps'], 'presenza', 'presenze')}, {p['goals']} gol")
    if r["notes"]:
        out += ["", "## ℹ️ Altre informazioni"] + [f"• {n}" for n in r["notes"]]
    return "\n".join(out)


# ── HTML ──
# Solo tabelle e stili in riga: Gmail e Outlook ignorano il resto.

_MUTED, _TEXT, _LINE = "#94a3b8", "#f1f5f9", "#334155"


def _section(title, body, note=""):
    if not body:
        return ""
    note = f'<div style="font-size:12px;color:{_MUTED};line-height:1.5;padding-top:10px;">{note}</div>' if note else ""
    return (f'<div style="background:#1e293b;border-radius:12px;padding:16px;margin-top:14px;">'
            f'<div style="font-size:17px;font-weight:700;color:{_TEXT};padding-bottom:6px;">{title}</div>{body}{note}</div>')


def _table(head, rows):
    """head: titoli (il primo a sinistra, gli altri a destra); rows: celle già in HTML."""
    th = "".join(f'<td style="padding:6px 0 6px {0 if i == 0 else 10}px;font-size:12px;color:{_MUTED};'
                 f'text-align:{"left" if i == 0 else "right"};">{h}</td>' for i, h in enumerate(head))
    body = "".join("<tr>" + "".join(
        f'<td style="padding:8px 0 8px {0 if i == 0 else 10}px;border-top:1px solid {_LINE};font-size:15px;color:{_TEXT};'
        f'vertical-align:top;text-align:{"left" if i == 0 else "right"};{"" if i == 0 else "white-space:nowrap;"}">{c}</td>'
        for i, c in enumerate(row)) + "</tr>" for row in rows)
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>{th}</tr>{body}</table>'


def _team(name):
    return f'<div style="font-size:14px;font-weight:700;color:#7dd3fc;padding:10px 0 2px;">{escape(name)}</div>'


def _cell(title, sub="", tag=""):
    tag = f' <span style="color:#fbbf24;font-size:12px;font-weight:700;white-space:nowrap;">{tag}</span>' if tag else ""
    sub = f'<div style="font-size:12px;color:{_MUTED};line-height:1.45;">{escape(sub)}</div>' if sub else ""
    return f"<b>{escape(title)}</b>{tag}{sub}"


def _good(text, good):
    return f'<b style="color:#4ade80;">{text}</b>' if good else text


def telegram_text(r, site_url="", top=5):
    """Messaggio breve per il telefono: i titolari più a rischio di giallo della partita."""
    picks = sorted(r["cards"]["home"] + r["cards"]["away"], key=lambda p: -p["probability"])[:top]
    if not picks:
        return ""
    lines = [f"🟨 <b>{escape(r['home'])} - {escape(r['away'])}</b> · {escape(r['date'])} · formazioni ufficiali"]
    for i, p in enumerate(picks, 1):
        bits = [f"{p['probability']}%", f"giusta {_num(_fair(p))}"]
        odds = p.get("card_odds")
        if odds:
            bits.append(f"media {_num(odds)}" + (" ✅" if odds >= _fair(p) else ""))
        line = f"{i}. <b>{escape(p['player'])}</b> ({escape(p.get('team') or '')}) " + " · ".join(bits)
        if p.get("diffidato"):
            line += " · ⚠ diffidato"
        if p.get("matchup"):
            line += f"\n    di fronte {escape(p['matchup']['name'])}, {_num(p['matchup']['fouled_pg'], 1)} falli subiti ogni 90'"
        lines.append(line)
    lines.append("✅ = quota media dei bookmaker inglesi sopra quella giusta. Snai può essere diversa: "
                 "controlla con la schedina.")
    if site_url:
        lines.append(f"{site_url}/cartellini")
    return "\n".join(lines)


def to_html(r, site_url=""):
    body = ""
    if r.get("comment"):
        body += _section("Commento", f'<div style="font-size:15px;line-height:1.6;color:#e2e8f0;">{escape(r["comment"])}</div>')

    cards, has_odds = "", False
    for team, picks, _ in _sides(r, "cards"):
        rows = []
        for p in picks[:6]:
            odds = p.get("card_odds")
            has_odds = has_odds or bool(odds)
            role = _role(p.get("position"))
            rows.append([_cell(p["player"], " · ".join(x for x in (role, _card_note(p)) if x),
                               "⚠ diffidato" if p.get("diffidato") else ""),
                         f"<b>{p['probability']}%</b>", _num(_fair(p)),
                         _good(_num(odds), odds >= _fair(p)) if odds else "–"])
        if rows:
            cards += _team(team) + _table(["Giocatore", "Prob.", "Quota giusta", "Quota media"], rows)
    note = "Probabilità corrette su due stagioni di partite vere. Quota giusta = 100 diviso la probabilità."
    if has_odds:
        note += " Quando c'è la quota, la probabilità è metà nostra e metà dei bookmaker (tolto il loro margine): insieme sbagliano meno."
    if any(p.get("probability_site") is not None for side in ("home", "away") for p in r["cards"][side]):
        note += (" Con le formazioni ufficiali la probabilità conta anche gli avversari in campo:"
                 " se subiscono tanti falli sale, e per i terzini conta l'ala di fronte. Per questo può differire dal sito.")
    note += (" Quota media dei bookmaker inglesi, in verde se è più alta di quella giusta: Snai può essere diversa."
             if has_odds else " Le quote dei bookmaker non sono disponibili per questa partita.")
    body += _section("🟨 Cartellini", cards, note)

    tot = r.get("card_totals")
    if tot and tot.get("over"):
        rows = [[f"<b>Over {_num(float(k), 1)}</b>", f"<b>{_num(v, 0)}%</b>", _num(100 / v) if v else "–"]
                for k, v in tot["over"].items()]
        body += _section(f"🟨 Gialli totali: attesi {_num(tot['expected'], 1)}", _table(["Linea", "Prob.", "Quota giusta"], rows),
                         "Gialli di tutte e due le squadre (un rosso diretto non conta). Modello imparato su 25 anni di partite:"
                         " squadre, arbitro, derby, partita equilibrata o a senso unico, fase della stagione."
                         " Controlla come conta i cartellini la tua giocata.")

    combos = _combos(r)
    if combos:
        rows = [[_cell(" + ".join(p["player"] for p in c["players"]),
                       " · ".join(f"{p['player']} {p['probability']}%" for p in c["players"])),
                 f"<b>{_num(c['prob'], 1)}%</b>", _num(c["fair_odds"]),
                 _good(_num(c["odds_product"]), c["value"]) if c.get("odds_product") else "–"] for c in combos]
        body += _section("🔗 Multiple nella partita", _table(["Giocatori (squadre opposte)", "Prob.", "Quota giusta", "Quote medie ×"], rows),
                         "Quando una partita si accende i falli arrivano da tutte e due le parti: giocatori di squadre opposte"
                         " vengono ammoniti insieme più spesso del semplice prodotto delle probabilità (coppie x1,07, triple"
                         " 2+1 x1,15; misurato su 30.884 partite). Se la quota della tua multipla è più alta della quota giusta,"
                         " paga più del dovuto. Controlla che Snai permetta di combinare giocatori della stessa partita.")

    body += _section("🔁 Coppie che si danno il cambio", _table(
        ["Coppia", "Prob.", "Quota giusta"],
        [[_cell(" + ".join(p["player"] for p in x["players"]), f"{x['team']} · {_pair_note(x)}"),
          f"<b>{_num(x['prob'], 1)}%</b>", _num(x["fair_odds"], 1) if x.get("fair_odds") else "–"] for x in r["pairs"]]
    ) if r["pairs"] else "", "Cartellino a tutti e due, contando anche quello di chi entra al loro posto. "
                             "Vale solo se la regola della tua giocata è questa, e se chi parte in panchina poi entra: "
                             "succede circa 6 volte su 10.")

    goals = ""
    for team, picks, _ in _sides(r, "scorers"):
        rows = [[_cell(p["player"], _goal_note(p)), f"<b>{p['probability']}%</b>", _num(_min_odds(p))] for p in picks[:4]]
        if rows:
            goals += _team(team) + _table(["Giocatore", "Prob.", "Quota minima"], rows)
    body += _section("⚽ Marcatori", goals, "Sotto la quota minima non conviene. Sopra il 50% la stima è ancora un po' ottimista.")

    if r["markets"]:
        rows = [[f"<b>{m['market']}</b>", f"{_num(m['prob'], 1)}%", _num(100 / m["prob"]),
                 _good(_num(m["odds"]), m["ev"] >= 5) if m["odds"] else "–"] for m in r["markets"]]
        extra = f'<div style="font-size:14px;color:{_TEXT};padding-top:10px;">Risultati più probabili: <b>{escape(", ".join(r["scores"]))}</b></div>' if r.get("scores") else ""
        body += _section("📊 Partita", _table(["Esito", "Stima", "Quota giusta", "Quota migliore"], rows) + extra,
                         "Stima ricavata dalle quote di tutti i bookmaker, quando ci sono: sulle partite passate sbaglia meno "
                         "del nostro modello. In verde una quota almeno il 5% sopra la stima: controlla che sia ancora quella.")
    if r.get("halves"):
        body += _section("⏱ Primo e secondo tempo", _table(["Esito", "Prob."], [[escape(a), f"<b>{b}</b>"] for a, b in r["halves"]]),
                         "Calcolate dalle stesse stime della tabella qui sopra.")

    teams = ""
    for team, people, side in _sides(r, "lineups"):
        form = r["formations"].get(side)
        rows = [[_cell(p["name"], "", "⚠ diffidato" if p["diffidato"] else "")
                 + f' <span style="font-size:12px;color:{_MUTED};">{_role(p["position"])}</span>',
                 _num(p["rating"], 1) if p["rating"] else "–", f"{p['goal']}%" if p["goal"] else "–",
                 f"{p['card']}%" if p["card"] else "–"] for p in people]
        if rows:
            teams += _team(team + (f" ({form})" if form else "")) + _table(["Titolare", "Voto", "⚽", "🟨"], rows)
    body += _section("📋 Formazioni ufficiali" if r["official"] else "📋 Formazioni non ufficiali", teams,
                     "" if r["official"] else "La distinta non era ancora uscita: qui ci sono i giocatori più utilizzati.")

    out = ""
    for team, rows, _ in _sides(r, "absent"):
        if rows:
            out += _team(team) + "".join(
                f'<div style="padding:6px 0;border-top:1px solid {_LINE};font-size:15px;color:{_TEXT};">'
                + _cell(p["name"], f"{p['reason']} · {count(p['apps'], 'presenza', 'presenze')}, {p['goals']} gol, {p['assists']} assist") + "</div>" for p in rows)
    body += _section("🚑 Assenti", out)
    body += _section("ℹ️ Altre informazioni", "".join(
        f'<div style="font-size:14px;line-height:1.5;color:#e2e8f0;padding:5px 0;">{escape(n)}</div>' for n in r["notes"]))

    links = ""
    if site_url:
        for label, path in (("Cartellini", "cartellini"), ("Coppie", "coppie-cartellini"), ("Dashboard", "")):
            links += (f'<a href="{escape(site_url.rstrip("/"))}/{path}" style="display:inline-block;margin:6px 4px;padding:11px 18px;'
                      f'background:#38bdf8;color:#0f172a;font-size:14px;font-weight:700;border-radius:8px;text-decoration:none;">{label}</a>')
    head = f"""<div style="font-size:13px;color:{_MUTED};">{escape(r['league'])} · {escape(r['date'])}</div>
<div style="font-size:24px;font-weight:700;color:#ffffff;padding:6px 0;">{escape(r['home'])} – {escape(r['away'])}</div>
<div style="font-size:14px;color:{_MUTED};line-height:1.5;">{escape(_referee_text(r['referee']))}</div>"""
    return wrap_html(head + body + (f'<div style="text-align:center;padding-top:18px;">{links}</div>' if links else ""))


def wrap_html(inner):
    return f"""<!DOCTYPE html>
<html lang="it"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body style="margin:0;padding:0;background:#0f172a;">
<div style="background:#0f172a;padding:20px 12px;">
<div style="max-width:600px;margin:0 auto;font-family:'Segoe UI',Helvetica,Arial,sans-serif;color:{_TEXT};">
{inner}
<div style="font-size:12px;color:{_MUTED};text-align:center;line-height:1.5;padding:22px 0 8px;">BetAnalyzer · avviso automatico, attivo finché il monitoraggio è acceso nella pagina Worker.<br>Le probabilità sono stime, non certezze.</div>
</div></div></body></html>"""


def subject(r):
    what = "formazioni ufficiali" if r["official"] else "formazioni NON ufficiali"
    top = max(r["cards"]["home"] + r["cards"]["away"], key=lambda p: p["probability"], default=None)
    tail = f" · 🟨 {top['player']} {top['probability']}%" if top else ""
    return f"{r['home']} – {r['away']} {r['date'].split(' ')[-1]} · {what}{tail}"
