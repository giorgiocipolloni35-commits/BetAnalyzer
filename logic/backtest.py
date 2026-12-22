"""
Backtest: chiusura delle previsioni e misura del vantaggio del modello.

- settle_pending(): collega ogni previsione aperta alla partita giocata
  (elenco football-data + cache dei dettagli) e registra risultato,
  marcatori e ammoniti.
- build_report(): resa simulata dei cartellini alle quote registrate, taratura per mercato (quando il modello dice 60%, succede
  davvero 6 volte su 10?), resa simulata delle value bet sul 1X2 / Over /
  GG con le quote di apertura, confronto con la quota di chiusura (CLV) e
  resa delle scommesse vere in "Le mie scommesse".
"""

import json
import logging
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

# Una previsione conta come "value bet" se probabilità × quota supera questa soglia
VALUE_THRESHOLD = 1.05
# Da questa versione le probabilità dei cartellini sono corrette sui dati veri (vedi scraper/cards.py)
CARD_MODEL_OK = 2
OLD = ", modello vecchio"
# Dopo quanti giorni una partita senza dettagli si chiude solo col risultato
DETAILS_GRACE_DAYS = 4


def _parse_dt(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        try:
            return datetime.strptime(str(value)[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            return None


# ─────────────────────────────────────────────
# Chiusura delle previsioni
# ─────────────────────────────────────────────
class _Finder:
    """Trova la partita finita su football-data (una richiesta per campionato)
    e i suoi dettagli nella cache dei rigori: usata da previsioni e giocate."""

    def __init__(self, pa=None):
        from scraper.penalties import PenaltyAnalyzer
        self.pa = pa or PenaltyAnalyzer(os.getenv("FOOTBALL_DATA_API_KEY"))
        self.finished, self.prev_finished, self.caches = {}, {}, {}

    def finished_list(self, code):
        if code not in self.finished:
            data = self.pa._get(f"/competitions/{code}/matches", params={"status": "FINISHED"}) or {}
            self.finished[code] = data.get("matches", [])
        return self.finished[code]

    def season_start(self, code):
        """Inizio della stagione in corso (dalla prima partita della lista)."""
        lst = self.finished_list(code)
        sd = ((lst[0].get("season") or {}).get("startDate")) if lst else None
        return _parse_dt(sd + "T00:00:00Z") if sd else None

    def prev_finished_list(self, code):
        """Stagione precedente: una richiesta per campionato, solo se serve."""
        if code not in self.prev_finished:
            start = self.season_start(code)
            self.prev_finished[code] = []
            if start:
                data = self.pa._get(f"/competitions/{code}/matches",
                                    params={"status": "FINISHED", "season": start.year - 1}) or {}
                self.prev_finished[code] = data.get("matches", [])
        return self.prev_finished[code]

    def cache_for(self, code):
        from scraper.penalties import CACHE_DIR
        if code not in self.caches:
            try:
                with open(os.path.join(CACHE_DIR, f"{code}_matches.json")) as f:
                    self.caches[code] = json.load(f)
            except Exception:
                self.caches[code] = {}
        return self.caches[code]

    def find(self, home, away, league, kickoff, only=None):
        """(codice, partita) oppure None. only: cerca solo in quel campionato (codice)."""
        from scraper.penalties import LEAGUE_CODES
        from scraper.sofascore_details import _team_similarity
        best, best_sim = None, 0.0
        # Prima il campionato indicato ("Serie A" → italy_serie_a): di solito basta una richiesta
        hint = (league or "").lower().replace(" ", "_")
        ordered = sorted(LEAGUE_CODES.items(), key=lambda kv: not (hint and hint in kv[0]))
        for league_key, code in ordered:
            if only and code != only:
                continue
            # Partite di prima dell'inizio stagione: lista della stagione precedente
            start = self.season_start(code)
            candidates = (self.prev_finished_list(code) if (kickoff and start and kickoff < start)
                          else self.finished_list(code))
            for m in candidates:
                mdt = _parse_dt(m.get("utcDate"))
                if kickoff and mdt and abs((mdt - kickoff).total_seconds()) > 36 * 3600:
                    continue
                sim = (_team_similarity(home, m["homeTeam"].get("name", "")) +
                       _team_similarity(away, m["awayTeam"].get("name", ""))) / 2
                if sim > best_sim:
                    best, best_sim = (code, m), sim
            if best_sim >= 0.95:
                break
        return best if best and best_sim >= 0.75 else None


def settle_pending(pa=None, fetch_details=False):
    """Chiude le previsioni di partite già giocate. Ritorna quante ne ha chiuse.
    fetch_details: scarica prima i dettagli (ammoniti, marcatori, rigori) delle partite
    appena finite che non li hanno ancora; il worker lo usa per non aspettare la notte."""
    from db.database import settle_prediction_log, _get_conn

    conn = _get_conn()
    rows = conn.execute("""SELECT match_key, home_team, away_team, league, match_date
                           FROM prediction_log WHERE settled_at IS NULL""").fetchall()
    conn.close()
    if not rows:
        logger.info("Backtest: nessuna previsione da chiudere")
        return 0

    now = datetime.now(timezone.utc)
    pending = [r for r in rows if (_parse_dt(r["match_date"]) or now) < now - timedelta(hours=2)]
    if fetch_details:
        # Dal worker solo le partite recenti: quelle vecchie e non trovate restano al nightly,
        # altrimenti ogni 20 minuti costerebbero richieste a football-data
        pending = [r for r in pending if (_parse_dt(r["match_date"]) or now) > now - timedelta(days=DETAILS_GRACE_DAYS)]
    if not pending:
        logger.info(f"Backtest: {len(rows)} previsioni aperte, nessuna partita ancora finita")
        return 0

    finder = _Finder(pa)
    settled = 0
    refreshed = set()
    for r in pending:
        found = finder.find(r["home_team"], r["away_team"], r["league"], _parse_dt(r["match_date"]))
        if not found:
            continue
        code, m = found
        if fetch_details and code not in refreshed and not finder.cache_for(code).get(str(m["id"])):
            # Una volta per campionato: scarica solo le partite che mancano nella cache
            refreshed.add(code)
            try:
                finder.pa._fetch_match_details(code, finder.finished_list(code))
            except Exception as e:
                logger.warning(f"Backtest: dettagli {code} non scaricati: {e}")
            finder.caches.pop(code, None)
        ft = (m.get("score") or {}).get("fullTime") or {}
        if ft.get("home") is None:
            continue
        detail = finder.cache_for(code).get(str(m["id"]))
        has_details = bool(detail and (detail.get("lineup_ids") or detail.get("goals") or detail.get("cards")))
        if has_details:
            scorers = sorted({g.get("scorer") for g in detail.get("goals", [])
                              if g.get("scorer") and g.get("type") != "OWN"})
            # Qualsiasi cartellino (giallo, doppio giallo, rosso): così si paga il mercato "ammonito"
            cards = sorted({c.get("player") for c in detail.get("cards", []) if c.get("player")})
        else:
            match_dt = _parse_dt(m.get("utcDate")) or now
            if now - match_dt < timedelta(days=DETAILS_GRACE_DAYS):
                continue  # aspetta i dettagli, altrimenti marcatori/cartellini risultano tutti sbagliati
            scorers = cards = None
        yellows = (sum(1 for c in detail.get("cards", []) if c.get("card") in ("YELLOW", "YELLOW_RED"))
                   if has_details and detail.get("lineup_ids") else None)
        penalties = None
        # Solo i dettagli Sofascore nuovi hanno anche i rigori sbagliati: dagli altri sembrerebbero meno
        if has_details and detail.get("ss_version", 1) >= 2:
            from scraper.penalties import penalties_awarded
            given = penalties_awarded(detail)
            penalties = {side: sum(1 for p in given if p.get("team_id") == m[f"{side}Team"].get("id"))
                         for side in ("home", "away")}
        settle_prediction_log(r["match_key"], ft["home"], ft["away"], scorers, cards, penalties, yellows)
        settled += 1
        logger.info(f"  ✅ Chiusa: {r['home_team']} - {r['away_team']} {ft['home']}-{ft['away']}"
                    f"{'' if has_details else ' (senza dettagli)'}")

    logger.info(f"Backtest: chiuse {settled} previsioni su {len(pending)} di partite finite")
    return settled


def settle_predictions(pa=None):
    """Chiude i consigli della Dashboard (pagina Statistiche) coi risultati di football-data.
    Prima usava Sportmonks, che non è più disponibile: restavano aperti per sempre."""
    from db.database import _get_conn, determine_result, reopen_wrong_settlements
    reopened = reopen_wrong_settlements()
    if reopened:
        logger.info(f"Consigli: {reopened} chiusi per errore come persi, da ricontrollare")
    conn = _get_conn()
    rows = conn.execute("""SELECT id, home_team, away_team, league, match_date, market
                           FROM predictions WHERE result IS NULL""").fetchall()
    conn.close()
    now = datetime.now(timezone.utc)
    by_match = defaultdict(list)
    for r in rows:
        kickoff = _parse_dt(r["match_date"])
        # Superliga e Premiership non sono su football-data: restano aperti
        if kickoff and kickoff < now - timedelta(hours=3) and r["league"] in PREDICTION_LEAGUES:
            by_match[(r["home_team"], r["away_team"], r["league"], r["match_date"])].append(r)
    finder, updates = _Finder(pa), []
    for (home, away, league, date), preds in by_match.items():
        found = finder.find(home, away, league, _parse_dt(date), only=PREDICTION_LEAGUES[league])
        ft = ((found[1].get("score") or {}).get("fullTime") or {}) if found else {}
        if ft.get("home") is None or ft.get("away") is None:
            continue
        for p in preds:
            result = determine_result(p["market"], ft["home"], ft["away"])
            if result:
                updates.append((result, now.strftime("%Y-%m-%dT%H:%M:%SZ"), p["id"]))
    if updates:
        conn = _get_conn()
        conn.executemany("UPDATE predictions SET result = ?, settled_at = ? WHERE id = ?", updates)
        conn.commit()
        conn.close()
    logger.info(f"Consigli: chiusi {len(updates)} su {len(rows)} aperti")
    return len(updates)


PREDICTION_LEAGUES = {"Serie A": "SA", "Premier League": "PL", "La Liga": "PD", "Bundesliga": "BL1", "Ligue 1": "FL1"}
RESULT_MARKETS = {"1": "1", "X": "X", "2": "2", "over25": "OVER 2.5", "under25": "UNDER 2.5", "gg": "GG", "ng": "NG"}


def _single_result(bet, finder):
    """Esito di una giocata singola: (True vinta, False persa, None da aspettare o controllare, nota).
    Giocatore: si perde solo se è partito titolare; se non ha giocato Snai di solito rimborsa."""
    from db.database import determine_result
    from logic.match_report import find_player
    found = finder.find(bet["home_team"], bet["away_team"], bet.get("league"), _parse_dt(bet["match_date"]))
    if not found:
        return None, None
    code, m = found
    if bet["bet_type"] in RESULT_MARKETS:
        ft = (m.get("score") or {}).get("fullTime") or {}
        if ft.get("home") is None or ft.get("away") is None:
            return None, None
        return determine_result(RESULT_MARKETS[bet["bet_type"]], ft["home"], ft["away"]) == "W", None
    if bet["bet_type"] not in ("card", "goal") or not bet.get("player_name"):
        return None, None
    d = finder.cache_for(code).get(str(m["id"]))
    if not d or not d.get("lineup_ids"):
        return None, None
    if bet["bet_type"] == "card":
        done = [{"name": c["player"]} for c in d.get("cards", []) if c.get("player")]
    else:
        done = [{"name": g["scorer"]} for g in d.get("goals", [])
                if g.get("scorer") and g.get("type") not in ("OWN", "OWN_GOAL")]
    done = list({x["name"]: x for x in done}.values())  # chi segna due volte è una persona sola
    if find_player(bet["player_name"], done):
        return True, None
    starters = [{"name": (d.get("players") or {}).get(str(i), {}).get("name", "")} for i in d["lineup_ids"]]
    if find_player(bet["player_name"], starters):
        return False, None
    return None, f"{bet['player_name']} non risulta titolare: da controllare"


def settle_single_bets(pa=None):
    """Chiude da sole le giocate singole di "Le mie giocate": risultato, cartellino, marcatore."""
    from db.database import get_bets, settle_bet, _get_conn
    now = datetime.now(timezone.utc)
    bets = [b for b in get_bets(status="pending") if not b.get("legs_json")
            and (_parse_dt(b["match_date"]) or now) < now - timedelta(hours=3)]
    if not bets:
        return 0
    finder, closed = _Finder(pa), 0
    for b in bets:
        won, note = _single_result(b, finder)
        if won is None:
            if note and note != b.get("note"):
                conn = _get_conn()
                conn.execute("UPDATE my_bets SET note = ? WHERE id = ?", (note, b["id"]))
                conn.commit()
                conn.close()
            continue
        settle_bet(b["id"], "won" if won else "lost",
                   round(b["stake"] * (b["odds"] - 1), 2) if won else -b["stake"], "chiusa in automatico")
        closed += 1
    logger.info(f"Giocate singole: chiuse {closed} su {len(bets)} aperte")
    return closed


def settle_card_bets(pa=None):
    """Chiude da sole le giocate cartellini registrate dalla schedina.
    Vinta se tutti i giocatori sono stati ammoniti; persa se almeno uno è partito
    titolare e non è stato ammonito. Chi non risulta titolare resta da controllare a mano:
    Snai di solito rimborsa quella parte, e la quota cambia. Ritorna quante ne ha chiuse."""
    from db.database import get_bets, settle_bet
    from logic.match_report import find_player
    bets = [b for b in get_bets(status="pending") if b.get("legs_json")]
    if not bets:
        return 0
    now = datetime.now(timezone.utc)
    finder = _Finder(pa)
    closed = 0
    for b in bets:
        legs = json.loads(b["legs_json"])
        outcome, notes = [], []
        for leg in legs:
            kickoff = _parse_dt(leg.get("match_date"))
            if not kickoff or kickoff > now - timedelta(hours=2):
                outcome.append(None)
                continue
            found = finder.find(leg["home_team"], leg["away_team"], leg.get("league"), kickoff)
            detail = finder.cache_for(found[0]).get(str(found[1]["id"])) if found else None
            if not detail or not detail.get("lineup_ids"):
                outcome.append(None)
                continue
            booked = [{"name": c["player"]} for c in detail.get("cards", []) if c.get("player")]
            starters = [{"name": (detail.get("players") or {}).get(str(i), {}).get("name", "")}
                        for i in detail["lineup_ids"]]
            if find_player(leg["player"], booked):
                outcome.append(True)
            elif find_player(leg["player"], starters):
                outcome.append(False)
            else:
                outcome.append(None)
                notes.append(f"{leg['player']} non risulta titolare")
        if False in outcome:
            settle_bet(b["id"], "lost", -b["stake"], "chiusa in automatico")
        elif outcome and all(o is True for o in outcome):
            settle_bet(b["id"], "won", round(b["stake"] * (b["odds"] - 1), 2), "chiusa in automatico")
        else:
            if notes:
                from db.database import _get_conn
                conn = _get_conn()
                conn.execute("UPDATE my_bets SET note = ? WHERE id = ?", ("; ".join(notes) + ": da controllare", b["id"]))
                conn.commit()
                conn.close()
            continue
        closed += 1
    logger.info(f"Giocate cartellini: chiuse {closed} su {len(bets)} aperte")
    return closed


# ─────────────────────────────────────────────
# Report
# ─────────────────────────────────────────────
def _calibration(points):
    """points: [(probabilità %, 0/1)] → fasce da 10 punti con previsto vs reale."""
    buckets = defaultdict(lambda: [0, 0, 0.0])  # n, successi, somma prob
    for prob, hit in points:
        b = min(int(prob // 10) * 10, 90)
        buckets[b][0] += 1
        buckets[b][1] += hit
        buckets[b][2] += prob
    rows = []
    for b in sorted(buckets):
        n, hits, psum = buckets[b]
        rows.append({"bucket": f"{b}-{b + 10}%", "count": n,
                     "predicted": round(psum / n, 1), "actual": round(hits / n * 100, 1)})
    n = len(points)
    expected = sum(p for p, _ in points) / 100
    hits = sum(h for _, h in points)
    return {
        "rows": rows,
        "count": n,
        "expected_hits": round(expected, 1),
        "actual_hits": hits,
        # Brier: 0 perfetto, 0.25 = tirare a indovinare su eventi 50/50
        "brier": round(sum((p / 100 - h) ** 2 for p, h in points) / n, 3) if n else None,
    }


def _name_hit(name, actual_names):
    name = (name or "").lower().strip()
    if not name:
        return False
    surname = name.split()[-1]
    for a in actual_names:
        a = a.lower().strip()
        if name in a or a in name:
            return True
        if len(name.split()) >= 2 and len(a.split()) >= 2 and a.split()[-1] == surname:
            return True
    return False


def _was_booked(player, booked):
    """Nomi della stessa fonte: basta il confronto stretto. Il solo cognome no
    (nell'Espanyol giocano insieme Marcos e Roberto Fernández)."""
    from scraper.card_odds import _norm, _same_person
    name = _norm(player)
    return bool(name) and any(_same_person(name, _norm(b)) for b in booked)


def _card_bets_summary(bets):
    """Puntata di 1 alla quota media registrata: solo quote in verde e, per confronto, tutte."""
    rows = []
    for label, group in (("Quote in verde", [b for b in bets if b["green"]]), ("Tutte le quote", bets)):
        if not group:
            continue
        n, won = len(group), sum(b["won"] for b in group)
        profit = sum(b["odds"] - 1 if b["won"] else -1 for b in group)
        rows.append({"label": label, "bets": n, "won": won,
                     "expected": round(sum(b["prob"] for b in group) / 100, 1),
                     "avg_odds": round(sum(b["odds"] for b in group) / n, 2),
                     "profit": round(profit, 2), "roi": round(profit / n * 100, 1)})
    return rows


def _odds_by_time(conn, match_key, kickoff):
    """Quote di apertura e di chiusura (ultima prima del calcio d'inizio).
    Preferisce Pinnacle, il riferimento più affidabile per la chiusura."""
    for bk in ("Pinnacle", "Betfair Exchange", None):
        if bk:
            snaps = conn.execute("""SELECT * FROM odds_snapshots WHERE match_key = ? AND bookmaker = ?
                                    ORDER BY snapshot_at""", (match_key, bk)).fetchall()
        else:
            top = conn.execute("""SELECT bookmaker FROM odds_snapshots WHERE match_key = ?
                                  GROUP BY bookmaker ORDER BY COUNT(*) DESC LIMIT 1""", (match_key,)).fetchone()
            if not top:
                return None, None, None
            snaps = conn.execute("""SELECT * FROM odds_snapshots WHERE match_key = ? AND bookmaker = ?
                                    ORDER BY snapshot_at""", (match_key, top["bookmaker"])).fetchall()
        if kickoff:
            snaps = [s for s in snaps if (_parse_dt(s["snapshot_at"]) or kickoff) <= kickoff]
        if snaps:
            return snaps[0], snaps[-1], (bk or top["bookmaker"])
    return None, None, None


MARKETS = [
    # mercato, colonna probabilità modello, colonna quota, esito vinto?
    ("1", "model_home_win", "home_odds", lambda h, a: h > a),
    ("X", "model_draw", "draw_odds", lambda h, a: h == a),
    ("2", "model_away_win", "away_odds", lambda h, a: h < a),
    ("Over 2.5", "model_over25", "over25", lambda h, a: h + a > 2),
    ("Under 2.5", None, "under25", lambda h, a: h + a <= 2),
    ("GG", "model_gg", "gg", lambda h, a: h > 0 and a > 0),
    ("NG", None, "ng", lambda h, a: not (h > 0 and a > 0)),
]


def build_report():
    from db.database import _get_conn
    conn = _get_conn()
    try:
        rows = conn.execute("""SELECT * FROM prediction_log
                               WHERE settled_at IS NOT NULL AND actual_home_goals IS NOT NULL
                               ORDER BY match_date""").fetchall()
        open_count = conn.execute("SELECT COUNT(*) FROM prediction_log WHERE settled_at IS NULL").fetchone()[0]

        calib = {"1X2": [], "Over 2.5": [], "GG": [], "Cartellini": [], "Marcatori": [],
                 "1X2" + OLD: [], "Over 2.5" + OLD: [], "GG" + OLD: [], "Cartellini" + OLD: []}
        value_bets = defaultdict(lambda: {"bets": 0, "won": 0, "staked": 0.0, "profit": 0.0,
                                          "clv_sum": 0.0, "clv_n": 0, "beat_close": 0})
        value_list = []
        card_bets = []
        for r in rows:
            h, a = r["actual_home_goals"], r["actual_away_goals"]
            old = "" if r["model_version"] else OLD  # prima le stime non partivano dalle quote
            probs = {"1": r["model_home_win"], "X": r["model_draw"], "2": r["model_away_win"]}
            if all(v is not None for v in probs.values()):
                for k, won in (("1", h > a), ("X", h == a), ("2", h < a)):
                    calib["1X2" + old].append((probs[k], int(won)))
            if r["model_over25"] is not None:
                calib["Over 2.5" + old].append((r["model_over25"], int(h + a > 2)))
            if r["model_gg"] is not None:
                calib["GG" + old].append((r["model_gg"], int(h > 0 and a > 0)))

            if r["card_picks_json"] and r["actual_cards"] is not None:
                actual = json.loads(r["actual_cards"])
                for p in json.loads(r["card_picks_json"]):
                    if p.get("probability") is None:
                        continue
                    prob = float(p["probability"])
                    if (p.get("model") or 1) < CARD_MODEL_OK:
                        calib["Cartellini" + OLD].append((prob, int(_name_hit(p.get("player"), actual))))
                        continue
                    if not p.get("starter"):
                        continue
                    won = _was_booked(p.get("player"), actual)
                    calib["Cartellini"].append((prob, int(won)))
                    odds = p.get("card_odds")
                    if odds:
                        card_bets.append({
                            "match": f"{r['home_team']} - {r['away_team']}", "date": (r["match_date"] or "")[:10],
                            "player": p["player"], "prob": prob, "odds": odds, "books": p.get("card_odds_books"),
                            "green": prob / 100 * odds >= 1, "won": won})
            if r["scorer_picks_json"] and r["actual_scorers"] is not None:
                actual = json.loads(r["actual_scorers"])
                for p in json.loads(r["scorer_picks_json"]):
                    if p.get("probability") is not None:
                        calib["Marcatori"].append((float(p["probability"]), int(_name_hit(p.get("player"), actual))))

            # Value bet simulate: puntata 1 alla quota di apertura quando prob × quota > soglia
            kickoff = _parse_dt(r["match_date"])
            first, last, bookmaker = _odds_by_time(conn, r["match_key"], kickoff)
            if not first:
                continue
            for market, prob_col, odds_col, won_fn in MARKETS:
                if prob_col is None:
                    base = {"Under 2.5": "model_over25", "NG": "model_gg"}[market]
                    prob = None if r[base] is None else 100 - r[base]
                else:
                    prob = r[prob_col]
                odds_open, odds_close = first[odds_col], last[odds_col]
                if prob is None or not odds_open or odds_open <= 1:
                    continue
                if prob / 100 * odds_open < VALUE_THRESHOLD:
                    continue
                won = won_fn(h, a)
                if old and market in ("GG", "NG"):
                    continue  # quote non vere: il programma le stimava dall'Over 2.5
                v = value_bets[market]
                v["bets"] += 1
                v["won"] += int(won)
                v["staked"] += 1
                v["profit"] += (odds_open - 1) if won else -1
                clv = None
                if odds_close and odds_close > 1:
                    clv = odds_open / odds_close - 1
                    v["clv_sum"] += clv
                    v["clv_n"] += 1
                    v["beat_close"] += int(odds_open > odds_close)
                value_list.append({
                    "match": f"{r['home_team']} - {r['away_team']}", "date": (r["match_date"] or "")[:10],
                    "market": market, "prob": round(prob, 1), "odds_open": odds_open,
                    "odds_close": odds_close, "clv": None if clv is None else round(clv * 100, 1),
                    "won": won, "score": f"{h}-{a}", "bookmaker": bookmaker,
                })

        value_summary = []
        tot = {"bets": 0, "won": 0, "staked": 0.0, "profit": 0.0, "clv_sum": 0.0, "clv_n": 0, "beat_close": 0}
        for market, *_ in MARKETS:
            v = value_bets.get(market)
            if not v:
                continue
            for k in tot:
                tot[k] += v[k]
            value_summary.append(_value_row(market, v))
        if tot["bets"]:
            value_summary.append(_value_row("Totale", tot))

        # Scommesse vere
        mine = conn.execute("""SELECT bet_type, COUNT(*) n, SUM(stake) staked, SUM(profit) profit,
                                      SUM(result = 'won') won
                               FROM my_bets WHERE result IN ('won', 'lost')
                               GROUP BY bet_type ORDER BY n DESC""").fetchall()
        my_bets = [{"bet_type": m["bet_type"], "count": m["n"], "won": m["won"] or 0,
                    "staked": round(m["staked"] or 0, 2), "profit": round(m["profit"] or 0, 2),
                    "roi": round((m["profit"] or 0) / m["staked"] * 100, 1) if m["staked"] else None}
                   for m in mine]

        return {
            "settled": len(rows),
            "open": open_count,
            "calibration": {k: _calibration(v) for k, v in calib.items() if v},
            "value_summary": value_summary,
            "value_bets": list(reversed(value_list))[:100],
            "my_bets": my_bets,
            "value_threshold": VALUE_THRESHOLD,
            "card_bets_summary": _card_bets_summary(card_bets),
            "card_bets": list(reversed([b for b in card_bets if b["green"]]))[:100],
        }
    finally:
        conn.close()


def _value_row(market, v):
    return {
        "market": market,
        "bets": v["bets"],
        "won": v["won"],
        "profit": round(v["profit"], 2),
        "roi": round(v["profit"] / v["staked"] * 100, 1) if v["staked"] else None,
        "clv": round(v["clv_sum"] / v["clv_n"] * 100, 1) if v["clv_n"] else None,
        "beat_close_pct": round(v["beat_close"] / v["clv_n"] * 100) if v["clv_n"] else None,
    }


# ─────────────────────────────────────────────
# Controlli: proposto nelle email e uscito davvero, partita per partita
# ─────────────────────────────────────────────
TOP_PICKS = 3


def _top(picks_json, n=TOP_PICKS):
    """I primi n dell'email per probabilità, le due squadre insieme."""
    picks = [p for p in json.loads(picks_json or "[]") if p.get("probability") is not None]
    return sorted(picks, key=lambda p: -float(p["probability"]))[:n]


def _summary(points):
    """points: [(probabilità %, 0/1)] → presi, attesi, percentuali."""
    n = len(points)
    if not n:
        return None
    hits = sum(h for _, h in points)
    expected = sum(p for p, _ in points) / 100
    return {"count": n, "hits": hits, "expected": round(expected, 1),
            "hit_rate": round(hits / n * 100), "predicted_rate": round(expected / n * 100)}


def _picks_rows(picks, actual, hit_fn):
    return [{"player": p.get("player"), "prob": round(float(p["probability"])),
             "odds": p.get("card_odds"), "hit": None if actual is None else hit_fn(p.get("player"), actual)}
            for p in picks]


def _rome(value):
    """Data e ora italiane, come nelle email (nel database sono in UTC)."""
    from zoneinfo import ZoneInfo
    dt = _parse_dt(value)
    return dt.astimezone(ZoneInfo("Europe/Rome")).strftime("%d/%m %H:%M") if dt else (value or "")


def _auc(points):
    """Probabilità che un ammonito abbia un numero più alto di un non ammonito (0,5 = a caso).
    Non dipende dal margine del bookmaker: conta solo l'ordine."""
    pos = [x for x, h in points if h]
    neg = [x for x, h in points if not h]
    if not pos or not neg:
        return None
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def _logloss(points):
    import math
    return sum(-math.log(min(max(p if h else 1 - p, 1e-6), 1)) for p, h in points) / len(points)


def _cards_vs_odds(rows):
    """rows: [(partita, nostra prob 0-1, quota media, 0/1)] solo titolari con la quota.
    Confronta le nostre probabilità con quelle che si ricavano dalle quote."""
    if not rows:
        return None
    hits = sum(h for *_, h in rows)
    ours = [(p, h) for _, p, _, h in rows]
    book_raw = [(1 / o, h) for _, _, o, h in rows]
    # Le quote hanno il margine dentro: un solo fattore le riporta alla media vera
    k = hits / sum(p for p, _ in book_raw) if hits else 1.0
    book = [(min(p * k, 0.95), h) for p, h in book_raw]
    from scraper.card_odds import BLEND_MODEL as W
    blend = [(W * a + (1 - W) * b, h) for (a, h), (b, _) in zip(ours, book)]
    base = hits / len(rows)
    ll_base = _logloss([(base, h) for _, h in ours])

    def score(points):
        return {"auc": round(_auc(points) * 100, 1) if _auc(points) is not None else None,
                "gain": round((1 - _logloss(points) / ll_base) * 100, 1) if ll_base else None,
                "expected": round(sum(p for p, _ in points), 1)}

    # Primi 3 per partita, tra i giocatori che hanno la quota
    by_match = {}
    for m, p, o, h in rows:
        by_match.setdefault(m, []).append((p, o, h))
    top_ours = top_book = n_top = 0
    for picks in by_match.values():
        if len(picks) < 3:
            continue
        n_top += 3
        top_ours += sum(h for _, _, h in sorted(picks, key=lambda x: -x[0])[:3])
        top_book += sum(h for _, _, h in sorted(picks, key=lambda x: x[1])[:3])
    return {"players": len(rows), "matches": len(by_match), "hits": hits,
            "margin": round((1 / k - 1) * 100) if hits else None,
            "ours": score(ours), "book": score(book), "blend": score(blend),
            "book_raw_expected": round(sum(p for p, _ in book_raw), 1),
            "top": {"count": n_top, "ours": top_ours, "book": top_book}}


def repair_card_odds():
    """Le email fino al 19/12 mettevano nella media anche le quote a 1,01 (segnaposto di un
    bookmaker). Ricalcola card_odds dalla cache delle quote di ogni bookmaker, solo per i
    giocatori che avevano un 1,01. Si può rifare: il risultato non cambia. Ritorna i giocatori corretti."""
    import glob
    from scraper.card_odds import MIN_PRICE, CACHE_DIR, _norm, _same_person, _read
    from db.database import _get_conn
    caches = []
    for path in glob.glob(str(CACHE_DIR / "card_odds_*.json")):
        data, _ = _read(path)
        if data:
            caches.append([(_norm(n), v) for n, v in data.items() if isinstance(v, list)])
    if not caches:
        return 0

    def prices(name, cache):
        hits = [v for n, v in cache if _same_person(name, n)]
        return hits[0] if len(hits) == 1 else None  # due nomi simili: meglio non toccare

    fixed = 0
    conn = _get_conn()
    try:
        rows = conn.execute("SELECT id, card_picks_json FROM prediction_log WHERE card_picks_json LIKE '%card_odds%'").fetchall()
        for r in rows:
            picks = json.loads(r["card_picks_json"] or "[]")
            names = [_norm(p.get("player")) for p in picks if p.get("card_odds")]
            if not names:
                continue
            # La partita giusta è il file con quasi tutti i giocatori dell'email
            best = max(caches, key=lambda c: sum(prices(n, c) is not None for n in names))
            if sum(prices(n, best) is not None for n in names) < max(2, 0.6 * len(names)):
                continue
            changed = False
            for p in picks:
                if not p.get("card_odds"):
                    continue
                v = prices(_norm(p.get("player")), best)
                if not v or min(v) >= MIN_PRICE:
                    continue
                good = [q for q in v if q >= MIN_PRICE]
                if good:
                    new, books = round(sum(good) / len(good), 2), len(good)
                    if new != p["card_odds"] or books != p.get("card_odds_books"):
                        p["card_odds"], p["card_odds_books"] = new, books
                        changed = True
                        fixed += 1
                else:  # solo il segnaposto: la quota non c'era
                    p.pop("card_odds"); p.pop("card_odds_books", None)
                    changed = True
                    fixed += 1
            if changed:
                conn.execute("UPDATE prediction_log SET card_picks_json = ? WHERE id = ?",
                             (json.dumps(picks, ensure_ascii=False), r["id"]))
        conn.commit()
    finally:
        conn.close()
    return fixed


def build_checks(days=30):
    """Per ogni partita con l'email: i primi 3 cartellini e marcatori proposti, il pareggio,
    e com'è andata. In cima i totali del periodo. days=None: tutto lo storico."""
    from db.database import _get_conn
    conn = _get_conn()
    try:
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat() if days else ""
        rows = conn.execute("""SELECT * FROM prediction_log WHERE match_date >= ?
                               ORDER BY match_date DESC""", (since,)).fetchall()
    finally:
        conn.close()

    matches = []
    pts = {"cards": [], "scorers": [], "draws": [], "penalties": []}
    triples = {"cards": [0, 0, 0.0], "scorers": [0, 0, 0.0]}  # partite, uscite, attese
    card_bets = []
    vs_odds = []  # titolari con la quota: noi contro i bookmaker
    vs_scorers = []
    totals = {"3.5": [], "4.5": [], "exp": 0.0, "act": 0, "n": 0}
    for r in rows:
        settled = r["settled_at"] is not None and r["actual_home_goals"] is not None
        h, a = r["actual_home_goals"], r["actual_away_goals"]
        cards_actual = json.loads(r["actual_cards"]) if settled and r["actual_cards"] is not None else None
        scorers_actual = json.loads(r["actual_scorers"]) if settled and r["actual_scorers"] is not None else None

        card_top = _top(r["card_picks_json"])
        # Le probabilità vecchie non erano tarate e senza formazioni ufficiali chi non gioca viene rimborsato
        official = bool(card_top) and all(p.get("starter") for p in card_top)
        card_ok = official and all((p.get("model") or 1) >= CARD_MODEL_OK for p in card_top)
        m = {"match": f"{r['home_team']} - {r['away_team']}", "league": r["league"],
             "date": _rome(r["match_date"]), "settled": settled,
             "score": f"{h}-{a}" if settled else None,
             "cards": _picks_rows(card_top, cards_actual, _was_booked), "cards_official": official,
             "cards_actual": cards_actual,
             "scorers": _picks_rows(_top(r["scorer_picks_json"]), scorers_actual, _name_hit),
             "scorers_actual": scorers_actual,
             "draw_prob": round(r["model_draw"]) if r["model_draw"] is not None else None,
             "draw": (h == a) if settled else None,
             "penalties": [], "totals": None}
        tot = json.loads(r["card_totals_json"]) if "card_totals_json" in r.keys() and r["card_totals_json"] else None
        if tot:
            act = r["actual_yellows"] if settled and "actual_yellows" in r.keys() else None
            m["totals"] = {"expected": tot.get("expected"), "over": tot.get("over") or {}, "actual": act}
        # Rigori: una riga per squadra, probabilità di averne almeno uno e rigori avuti
        pen_pred = json.loads(r["penalty_json"]) if "penalty_json" in r.keys() and r["penalty_json"] else {}
        pen_actual = (json.loads(r["actual_penalties"])
                      if settled and "actual_penalties" in r.keys() and r["actual_penalties"] else None)
        for side, team in (("home", r["home_team"]), ("away", r["away_team"])):
            pred = pen_pred.get(side)
            if pred and pred.get("prob") is not None:
                got = None if pen_actual is None else pen_actual.get(side, 0)
                m["penalties"].append({"team": team, "prob": round(pred["prob"]), "taker": pred.get("taker"),
                                       "got": got, "hit": None if got is None else got > 0})
        matches.append(m)
        if not settled:
            continue

        for key, rows_, ok in (("cards", m["cards"], card_ok), ("scorers", m["scorers"], True)):
            if not ok or not rows_ or rows_[0]["hit"] is None:
                continue
            pts[key] += [(p["prob"], int(p["hit"])) for p in rows_]
            if len(rows_) == TOP_PICKS:
                t = triples[key]
                t[0] += 1
                t[1] += all(p["hit"] for p in rows_)
                prob = 1.0
                for p in rows_:
                    prob *= p["prob"] / 100
                t[2] += prob
            if key == "cards":
                card_bets += [p for p in rows_ if p["odds"]]
                for p in json.loads(r["card_picks_json"] or "[]"):
                    # "Nostre" = il modello da solo, anche quando l'email mostrava la miscela con le quote
                    ours = p.get("probability_model", p.get("probability"))
                    if p.get("starter") and p.get("card_odds") and ours is not None:
                        vs_odds.append((r["match_key"], float(ours) / 100, float(p["card_odds"]),
                                        int(_was_booked(p.get("player"), cards_actual))))
        if scorers_actual is not None:
            for p in json.loads(r["scorer_picks_json"] or "[]"):
                if p.get("scorer_odds") and p.get("probability") is not None:
                    vs_scorers.append((r["match_key"], float(p["probability"]) / 100, float(p["scorer_odds"]),
                                       int(_name_hit(p.get("player"), scorers_actual))))
        if m["draw_prob"] is not None:
            pts["draws"].append((m["draw_prob"], int(m["draw"])))
        t = m["totals"]
        if t and t["actual"] is not None:
            totals["n"] += 1; totals["exp"] += t["expected"] or 0; totals["act"] += t["actual"]
            for line in ("3.5", "4.5"):
                if t["over"].get(line) is not None:
                    totals[line].append((t["over"][line], int(t["actual"] > float(line))))
        pts["penalties"] += [(p["prob"], int(p["hit"])) for p in m["penalties"] if p["hit"] is not None]

    summary = {k: _summary(v) for k, v in pts.items()}
    for key, (n, won, exp) in triples.items():
        if summary[key] and n:
            summary[key]["triples"] = {"matches": n, "won": won, "expected": round(exp, 2)}
    if summary["cards"] and card_bets:
        profit = sum(p["odds"] - 1 if p["hit"] else -1 for p in card_bets)
        summary["cards"]["bets"] = {"count": len(card_bets), "profit": round(profit, 2),
                                    "roi": round(profit / len(card_bets) * 100, 1)}
    summary["cards_vs_odds"] = _cards_vs_odds(vs_odds)
    summary["scorers_vs_odds"] = _cards_vs_odds(vs_scorers)
    summary["totals"] = ({"matches": totals["n"], "expected": round(totals["exp"], 1), "actual": totals["act"],
                          "over35": _summary(totals["3.5"]), "over45": _summary(totals["4.5"])} if totals["n"] else None)
    return {"matches": matches, "summary": summary, "days": days,
            "settled": sum(m["settled"] for m in matches), "open": sum(not m["settled"] for m in matches)}
