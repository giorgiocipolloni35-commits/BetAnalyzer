"""Quota presa contro ultima quota prima della partita ("Le mie giocate").

Prova su 73.513 giocate 1X2 (football-data, 2023-27): chi prende una quota oltre il 5% sopra la quota
giusta finale (tolto il margine) ha reso +11% e +8% nei due periodi, chi la prende oltre il 5% sotto
-13% e -12%. È un termometro: la quota finale si conosce solo a partita iniziata.

Da dove viene la quota finale:
  - 1, X, 2, Over/Under, GG/NG: odds_snapshots, ultima rilevazione prima del calcio d'inizio;
  - cartellini e marcatori: prediction_log, la quota media dei bookmaker inglesi salvata con
    l'email (circa 45 minuti prima). C'è solo per i titolari.
"""
import json

# mercato: (colonna, colonne di tutti gli esiti, che servono a togliere il margine)
LINES = {
    "1": ("home_odds", ("home_odds", "draw_odds", "away_odds")),
    "X": ("draw_odds", ("home_odds", "draw_odds", "away_odds")),
    "2": ("away_odds", ("home_odds", "draw_odds", "away_odds")),
    "over25": ("over25", ("over25", "under25")), "under25": ("under25", ("over25", "under25")),
    "gg": ("gg", ("gg", "ng")), "ng": ("ng", ("gg", "ng")),
}
PLAYERS = {"card": ("card_picks_json", "card_odds"), "goal": ("scorer_picks_json", "scorer_odds")}


def _line_closing(conn, bet):
    """(ultima quota, quota giusta senza margine) dei mercati sulla partita."""
    from logic.backtest import _odds_by_time, _parse_dt
    from logic.market_probs import remove_margin
    field, outcomes = LINES[bet["bet_type"]]
    key = f"{bet['home_team']}_vs_{bet['away_team']}_{bet['match_date'][:10]}"
    _, last, _ = _odds_by_time(conn, key, _parse_dt(bet["match_date"]))
    if not last or not last[field] or last[field] <= 1:
        return None, None
    fair = remove_margin([last[c] for c in outcomes])
    return last[field], (1 / fair[outcomes.index(field)] if fair else None)


def _logged_match(conn, home, away, match_date):
    """Riga di prediction_log della partita: stesso giorno e squadre più simili."""
    from scraper.sofascore_details import _team_similarity
    best, best_sim = None, 0.6
    for r in conn.execute("SELECT * FROM prediction_log WHERE substr(match_date, 1, 10) = ?", (match_date[:10],)):
        sim = min(_team_similarity(home, r["home_team"]), _team_similarity(away, r["away_team"]))
        if sim > best_sim:
            best, best_sim = r, sim
    return best


def _player_closing(conn, kind, player, home, away, match_date):
    """(ultima quota, quota giusta). Per i marcatori il margine non è misurato: quota giusta None."""
    from scraper.card_odds import BOOK_K, _norm, _same_person
    row = _logged_match(conn, home, away, match_date)
    column, field = PLAYERS[kind]
    if not row or not row[column] or not player:
        return None, None
    name = _norm(player)
    hits = [p for p in json.loads(row[column]) if _same_person(name, _norm(p.get("player")))]
    if len(hits) != 1 or not hits[0].get(field):
        return None, None
    odds = float(hits[0][field])
    return odds, (odds / BOOK_K if kind == "card" else None)


def _closing(conn, bet):
    kind = bet["bet_type"]
    if kind in LINES:
        return _line_closing(conn, bet)
    if bet.get("legs_json"):  # schedina cartellini: servono le quote di tutti
        odds = fair = 1.0
        for leg in json.loads(bet["legs_json"]):
            o, f = _player_closing(conn, "card", leg.get("player"), leg.get("home_team") or "",
                                   leg.get("away_team") or "", leg.get("match_date") or "")
            if not o:
                return None, None
            odds, fair = odds * o, fair * f
        return odds, fair
    if kind in PLAYERS:
        return _player_closing(conn, kind, bet.get("player_name"), bet["home_team"], bet["away_team"], bet["match_date"])
    return None, None


def add_closing(bets):
    """Aggiunge a ogni giocata closing_odds, clv (% sull'ultima quota) e clv_fair (% sulla quota giusta)."""
    from db.database import _get_conn
    conn = _get_conn()
    try:
        for b in bets:
            last, fair = _closing(conn, b)
            taken = b.get("odds") or 0
            b["closing_odds"] = round(last, 2) if last else None
            b["clv"] = round((taken / last - 1) * 100, 1) if last and taken > 1 else None
            b["closing_fair"] = round(fair, 2) if fair else None
            b["clv_fair"] = round((taken / fair - 1) * 100, 1) if fair and taken > 1 else None
    finally:
        conn.close()
    return bets


def summary(bets):
    """Medie sulle giocate chiuse: quelle aperte possono ancora cambiare quota."""
    done = [b for b in bets if b.get("clv") is not None and b["result"] != "pending"]
    fair = [b["clv_fair"] for b in done if b.get("clv_fair") is not None]
    out = {"total_tracked": len(done), "avg_clv": None, "beats_pct": None, "avg_fair": None, "verdict": None}
    if not done:
        return out
    out["avg_clv"] = round(sum(b["clv"] for b in done) / len(done), 1)
    out["beats_pct"] = round(100 * sum(b["clv"] > 0 for b in done) / len(done))
    if fair:
        out["avg_fair"] = round(sum(fair) / len(fair), 1)
    if len(fair) < 20:
        out["verdict"] = f"Ancora troppo poche per giudicare: {len(fair)} giocate, ne servono almeno 20."
    elif out["avg_fair"] >= 2:
        out["verdict"] = "🟢 Prendi quote più alte di quella giusta: è il segnale che conta di più."
    elif out["avg_fair"] >= -2:
        out["verdict"] = "🟡 Prendi quote vicine a quella giusta: alla lunga circa in pari."
    else:
        out["verdict"] = "🔴 Prendi quote più basse di quella giusta: alla lunga si perde."
    return out
