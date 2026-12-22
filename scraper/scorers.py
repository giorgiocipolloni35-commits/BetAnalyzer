"""
Anytime Goalscorer probability analyzer.

Uses cached match details from PenaltyAnalyzer to build player goal stats.
Crosses player scoring rate with opponent defense weakness to find value picks.
"""

import logging
import math
from scraper.penalties import PenaltyAnalyzer, penalties_awarded, latest_teams, LEAGUE_CODES, still_in_team as _still_in_team
from scraper.cards import _load_tm_positions, _normalize_name

logger = logging.getLogger(__name__)


from typing import Optional

def _fuzzy_name_match(fd_name: str, sm_names: dict) -> Optional[str]:
    """Match football-data.org name to Sportmonks name.
    Tries: exact, surname match, initial+surname match."""
    fd_low = fd_name.lower().strip()
    if fd_low in sm_names:
        return fd_low

    fd_parts = fd_low.replace(".", "").split()
    if len(fd_parts) < 2:
        # Single-word name: try substring match
        candidates = [k for k in sm_names if fd_low in k or k in fd_low]
        return candidates[0] if len(candidates) == 1 else None

    fd_surname = fd_parts[-1]
    candidates = [k for k in sm_names if k.split()[-1] == fd_surname]

    if len(candidates) == 1:
        return candidates[0]

    # Multiple candidates with same surname: check first initial
    if candidates:
        fd_initial = fd_parts[0][0] if fd_parts[0] else ""
        for c in candidates:
            c_parts = c.split()
            if c_parts and c_parts[0][0] == fd_initial:
                return c
    return None


# ── Modello dei marcatori (22/12/2026) ──
# Probabilità che un TITOLARE segni almeno un gol: gol, tiri e xG per 90 minuti in parti uguali,
# tirati verso la media del ruolo quando i minuti sono pochi, per i minuti che gioca di solito
# quando parte, per i gol attesi della sua squadra in quella partita (dalle quote, se ci sono).
# Misurato su 10.220 titolari di cinque campionati (stagione 2026/27), ogni campionato stimato
# senza guardarlo: quando dice 40-50% succede il 45% (prima il 35%), oltre il 50% ancora un po'
# ottimista (61% contro 54%, 65 casi). Il primo nome della lista segna il 37%.
# Provati e tolti perché non aiutano: astinenza, arbitro, falli subiti, rigorista a parte.
ROLE_RATES = {"D": (0.035, 0.45, 0.04), "M": (0.10, 1.1, 0.09), "F": (0.33, 2.4, 0.31)}  # gol, tiri, xG per 90'
PRIOR_GOALS, PRIOR_SHOTS, PRIOR_PREV = 16, 4, 12  # partite intere "di ruolo" aggiunte
START_MINUTES = 78
TEAM_POWER, SCALE, CURVE = 0.7, 0.82, 0.9
# Quota minima: 5% sopra la quota giusta, perché la stima non è perfetta
MIN_ODDS_MARGIN = 1.05


DB_LEAGUES = {
    "england_premier_league": "premier_league", "italy_serie_a": "serie_a", "spain_la_liga": "la_liga",
    "germany_bundesliga": "bundesliga", "france_ligue_1": "ligue_1", "netherlands_eredivisie": "eredivisie",
    "england_championship": "championship", "portugal_primeira_liga": "primeira_liga",
    "brazil_serie_a": "brasileirao",
}


def _role(position):
    p = (position or "").lower()
    if "goalkeeper" in p:
        return None
    if "back" in p or "defence" in p or "defender" in p:
        return "D"
    if any(x in p for x in ("wing", "forward", "striker", "offence", "attacker")):
        return "F"
    return "M"


def goal_probability(p, position, team_goals, league_goals):
    """p: goals, min90, goals_prev, min90_prev, shots, xg, stats_min90, starts, start_minutes."""
    role = _role(position)
    if role is None:
        return 0.0
    g_role, s_role, x_role = ROLE_RATES[role]
    # la stagione scorsa, tirata verso il ruolo, è il punto di partenza di quest'anno
    base = (p["goals_prev"] + g_role * PRIOR_PREV) / (p["min90_prev"] + PRIOR_PREV)
    rates = [(p["goals"] + base * PRIOR_GOALS) / (p["min90"] + PRIOR_GOALS)]
    n = p.get("stats_min90") or 0
    for value, mean in ((p.get("shots"), s_role), (p.get("xg"), x_role)):
        if n and value is not None:
            rates.append((value * g_role / mean + base * PRIOR_SHOTS) / (n + PRIOR_SHOTS))
    minutes = (p["start_minutes"] + START_MINUTES * 3) / (p["starts"] + 3) / 90
    mu = sum(rates) / len(rates) * minutes * (team_goals / league_goals) ** TEAM_POWER
    return 1 - math.exp(-SCALE * mu ** CURVE)


class ScorerAnalyzer:

    def __init__(self, api_key: str):
        self.pa = PenaltyAnalyzer(api_key)
        self._tm_positions = _load_tm_positions()

    def analyze_league(self, league_key: str, top: int = 10) -> dict:
        code = LEAGUE_CODES.get(league_key)
        if not code:
            raise ValueError(f"Unknown league: {league_key}")

        logger.info("Analyzing scorers for %s (%s)", league_key, code)

        cache = self.pa._load_cache(code)
        if not cache:
            return {"matches": [], "error": "Nessuna cache disponibile. Lancia prima il precache."}

        # Check if cache has goals data (at least 50% of matches)
        has_goals = sum(1 for d in cache.values() if "goals" in d)
        if has_goals < len(cache) * 0.5:
            return {"matches": [], "error": f"Cache non aggiornata ({has_goals}/{len(cache)} con dati gol). Rilancia il precache."}

        # Partite della stagione in corso: la cache tiene anche la stagione scorsa
        current_ids = self.pa.current_season_ids(code)
        # L'astinenza dal gol segue le date, non il numero di giornata
        from scraper.penalties import in_calendar_order
        cache = in_calendar_order(cache, code)

        def _is_cur(mid):
            return current_ids is None or str(mid) in current_ids

        # Build player goal stats
        from scraper.sofascore_missing import current_squads
        player_stats = self._build_player_goal_stats(cache, current_ids, current_squads(league_key),
                                                       DB_LEAGUES.get(league_key))
        team_goals = self._team_goals(league_key)

        # Build player positions
        player_positions = self.pa._build_player_positions(cache)

        # Get standings for team info + defense stats
        standings = self.pa._get_standings(code)
        team_names = {s["team_id"]: s["name"] for s in standings}
        team_positions = {s["team_id"]: s["position"] for s in standings}
        num_teams = len(standings) or 1

        # Team defense stats (goals conceded per match)
        team_ga_pm: dict[int, float] = {}
        for s in standings:
            if s["played"] > 0:
                team_ga_pm[s["team_id"]] = s["goals_against"] / s["played"]

        played_total = sum(s["played"] for s in standings)
        league_avg_ga = sum(s["goals_against"] for s in standings) / played_total if played_total > 0 else 1.2

        # Team match count from cache
        team_match_count: dict[int, int] = {}
        for mid, detail in cache.items():
            if not _is_cur(mid):
                continue
            for tid in (detail.get("home_id"), detail.get("away_id")):
                if tid is not None:
                    team_match_count[tid] = team_match_count.get(tid, 0) + 1

        # Get scheduled matches + today's live (for referee data)
        scheduled_data = self.pa._get(f"/competitions/{code}/matches",
                                       params={"status": "SCHEDULED,TIMED"})

        # Also fetch live/finished for referee fallback
        today_live = self.pa._get(f"/competitions/{code}/matches",
                                   params={"status": "IN_PLAY,PAUSED,FINISHED"})

        # Build referee map from live matches
        live_referee_map = {}
        if today_live:
            from datetime import datetime, timedelta
            today_str = datetime.utcnow().strftime("%Y-%m-%d")
            yesterday_str = (datetime.utcnow() - timedelta(days=1)).strftime("%Y-%m-%d")
            for m in today_live.get("matches", []):
                match_date = (m.get("utcDate") or "")[:10]
                if match_date not in (today_str, yesterday_str):
                    continue
                h_id = m["homeTeam"]["id"]
                a_id = m["awayTeam"]["id"]
                for ref in m.get("referees", []):
                    if ref.get("type") == "REFEREE":
                        live_referee_map[(h_id, a_id)] = ref.get("name")
                        break

        # Use live matches as fallback if no scheduled
        if not scheduled_data or not scheduled_data.get("matches"):
            from scraper.penalties import under_way
            live_now = under_way(today_live)
            if live_now and live_now.get("matches"):
                scheduled_data = live_now
            else:
                return {"matches": [], "error": "Nessuna partita programmata"}

        # Build referee stats from cache (same approach as penalties.py)
        ref_stats_map = {}
        for detail in cache.values():
            ref = detail.get("referee")
            if not ref:
                continue
            if ref not in ref_stats_map:
                ref_stats_map[ref] = {"matches": 0, "penalties": 0, "yellows": 0, "reds": 0}
            ref_stats_map[ref]["matches"] += 1
            ref_stats_map[ref]["penalties"] += len(penalties_awarded(detail))
            ref_stats_map[ref]["yellows"] += sum(1 for c in detail.get("cards", []) if c.get("card") == "YELLOW")
            ref_stats_map[ref]["reds"] += sum(1 for c in detail.get("cards", []) if c.get("card") != "YELLOW")

        # League average cards per match (for referee tendency)
        total_cache_matches = len(cache)
        total_cards = sum(rs["yellows"] + rs["reds"] for rs in ref_stats_map.values())
        league_avg_cpm = round(total_cards / total_cache_matches, 2) if total_cache_matches > 0 else 4.0

        # Process scheduled matches
        match_results = []
        seen_matches = set()

        for m in scheduled_data.get("matches", []):
            home = m.get("homeTeam", {})
            away = m.get("awayTeam", {})
            home_id = home.get("id")
            away_id = away.get("id")
            matchday = m.get("matchday")

            # Extract referee from scheduled match, fallback to live
            match_referee = None
            for ref in m.get("referees", []):
                if ref.get("type") == "REFEREE":
                    match_referee = ref.get("name")
                    break
            if not match_referee:
                match_referee = live_referee_map.get((home_id, away_id))

            match_key = f"{home_id}_{away_id}"
            if match_key in seen_matches:
                continue
            seen_matches.add(match_key)

            home_pos = team_positions.get(home_id, num_teams // 2)
            away_pos = team_positions.get(away_id, num_teams // 2)

            # Opponent defense weakness multiplier
            home_opp_ga = team_ga_pm.get(away_id, league_avg_ga)  # away team concedes
            away_opp_ga = team_ga_pm.get(home_id, league_avg_ga)  # home team concedes
            home_def_mult = home_opp_ga / league_avg_ga if league_avg_ga > 0 else 1.0
            away_def_mult = away_opp_ga / league_avg_ga if league_avg_ga > 0 else 1.0

            # Get scorers for both teams
            home_scorers = self._get_team_scorers(player_stats, home_id)
            away_scorers = self._get_team_scorers(player_stats, away_id)

            # Gol attesi delle due squadre in questa partita
            expected = team_goals.get((home_id, away_id)) or (
                league_avg_ga * 1.1 * home_def_mult, league_avg_ga * 0.9 * away_def_mult)

            picks = []
            for p in home_scorers + away_scorers:
                # Campione minimo su due stagioni (a inizio stagione i titolari
                # hanno poche presenze quest'anno ma molte l'anno scorso)
                if p.get("matches_total", p["matches"]) < 5:
                    continue

                is_home = p["team_id"] == home_id

                # Ruolo: prima quello preciso di Transfermarkt
                position = ""
                player_name_s = p.get("player", "")
                cache_pos = player_positions.get(p.get("player_id"), "")
                # Un nome solo ("Vitinha") può essere di un altro: vale il ruolo della partita
                if player_name_s and self._tm_positions and not (cache_pos and len(player_name_s.split()) < 2):
                    tm_key = _normalize_name(player_name_s)
                    tm_info = self._tm_positions.get(tm_key)
                    if tm_info:
                        position = tm_info.get("position", "")
                # Fallback to FD generic position
                if not position:
                    position = cache_pos
                # Rigorista (solo indicazione): conta quest'anno; se quest'anno non ha ancora
                # tirato, vale la stagione scorsa. I suoi rigori sono già dentro gol e xG.
                penalty_goals = p.get("penalty_goals", 0)
                taker_pens = penalty_goals if penalty_goals > 0 else p.get("penalty_goals_prev", 0)
                is_penalty_taker = taker_pens >= 2 or (penalty_goals >= 1 and p.get("penalty_goals_prev", 0) >= 1)

                # Astinenza: solo informazione, non cambia la probabilità
                drought_md = p.get("drought", 0)
                total_team_m = team_match_count.get(p["team_id"], 0)
                attendance_rate = min(1.0, p["matches"] / total_team_m) if total_team_m > 0 and p["matches"] > 0 else 1.0
                eff_drought = round(drought_md * attendance_rate)

                adjusted_prob = goal_probability(p, position, expected[0 if is_home else 1], league_avg_ga)

                # Soglia differenziata: difensori/terzini possono entrare con prob più bassa
                # (segnano raramente ma da piazzato — vedi caso Diks 3% che segna)
                is_defender = position in ("Centre-Back", "Defence", "Left-Back", "Right-Back")
                threshold = 0.03 if is_defender else 0.05
                if adjusted_prob < threshold:
                    continue

                score = round(adjusted_prob * 100)
                team_name = team_names.get(p["team_id"], "?")

                # Position-based label for sorting context
                pos_order = self._position_order(position)

                # Transfer flag: goals scored for different team than current
                is_transfer = p.get("goals_team_id") != p.get("team_id")

                picks.append({
                    "player": p["player"],
                    "team": team_name,
                    "team_id": p["team_id"],
                    "is_home": is_home,
                    "is_transfer": is_transfer,
                    "is_penalty_taker": is_penalty_taker,
                    "penalty_goals": penalty_goals,
                    "matches": p["matches"],
                    "goals": p["goals"],
                    "goals_per_match": round(p["goals_per_match"], 2),
                    "goals_prev": p.get("goals_prev", 0),
                    "matches_prev": p.get("matches_prev", 0),
                    "probability": score,
                    "min_odds": round(MIN_ODDS_MARGIN / adjusted_prob, 2),
                    "xg": p.get("xg"),
                    # parte titolare in meno di metà delle sue partite, o quest'anno non ha mai giocato
                    "usually_bench": p["starts"] * 2 < p["matches"] or (not p["matches"] and total_team_m >= 5),
                    "position": position,
                    "pos_order": pos_order,
                    "last_goal_md": p.get("last_goal_md"),
                    "drought": drought_md,
                    "eff_drought": eff_drought,
                    # Advanced Sportmonks stats
                    "shots_per_game": p.get("shots_per_game"),
                    "shots_on_target_pct": p.get("shots_on_target_pct"),
                    "big_chances_created": p.get("big_chances_created"),
                    "key_passes_per_game": p.get("key_passes_per_game"),
                    "fouls_drawn_per_game": p.get("fouls_drawn_per_game"),
                    "dribbles_per_game": p.get("dribbles_per_game"),
                    "assists_total": p.get("assists_total"),
                    "avg_minutes": p.get("avg_minutes"),
                    "minutes_ratio": p.get("minutes_ratio"),
                })

            picks.sort(key=lambda x: x["min_odds"])  # come per probabilità, ma senza arrotondare

            # Remove pos_order from output
            for p in picks:
                del p["pos_order"]

            # Build referee info for this match
            ref_info = {"referee": match_referee, "has_referee": False}
            if match_referee and match_referee in ref_stats_map:
                rs = ref_stats_map[match_referee]
                if rs["matches"] >= 3:
                    ref_info["has_referee"] = True
                    ref_info["referee_matches"] = rs["matches"]
                    ref_info["referee_cards_pm"] = round((rs["yellows"] + rs["reds"]) / rs["matches"], 1)
                    ref_info["referee_penalties_pm"] = round(rs["penalties"] / rs["matches"], 2)
                    eff_cpm = (ref_info["referee_cards_pm"] * rs["matches"] + league_avg_cpm * 5) / (rs["matches"] + 5)
                    ratio = eff_cpm / league_avg_cpm if league_avg_cpm > 0 else 1.0
                    ref_info["referee_multiplier"] = round(ratio, 2)
                    ref_info["referee_tendency"] = "SEVERO" if ratio > 1.15 else ("PERMISSIVO" if ratio < 0.85 else "NELLA MEDIA")

            match_results.append({
                "home_id": home_id,
                "away_id": away_id,
                "home_team": home.get("name", "?"),
                "away_team": away.get("name", "?"),
                "utcDate": m.get("utcDate"),
                "home_position": home_pos,
                "away_position": away_pos,
                "matchday": matchday,
                "home_def_weakness": round(home_def_mult, 2),
                "away_def_weakness": round(away_def_mult, 2),
                "top_picks": picks[:top],
                **ref_info,
            })

        match_results.sort(key=lambda x: x.get("utcDate") or "")

        return {"matches": match_results}

    def _team_goals(self, league_key) -> dict:
        """{(casa, ospiti): (gol attesi casa, ospiti)} dalla pagina Risultato Esatto."""
        try:
            from scraper.correct_score import CorrectScoreAnalyzer
            cs = object.__new__(CorrectScoreAnalyzer)
            cs.pa = self.pa
            return {(m["home_id"], m["away_id"]): (m["lambda_home"], m["lambda_away"])
                    for m in cs.analyze_league(league_key).get("matches", [])
                    if m["lambda_home"] > 0 and m["lambda_away"] > 0}
        except Exception as e:
            logger.warning("Marcatori, gol attesi delle squadre non disponibili: %s", e)
            return {}

    @staticmethod
    def _build_player_goal_stats(cache: dict, current_ids: set = None, squads: dict = None,
                                 db_league: str = None) -> dict:
        """Build per-player goal stats from cache.
        Gli autogol non contano.

        current_ids: id delle partite della stagione in corso. Gol, rigori,
        presenze e astinenza sono SOLO di quest'anno; la stagione scorsa entra
        nella media gol/partita a metà peso. None = tutta la cache."""
        PREV_W = 0.5
        players: dict[int, dict] = {}

        def is_cur(mid):
            return current_ids is None or str(mid) in current_ids

        for mid, detail in cache.items():
            matchday = detail.get("matchday", 0)
            current = is_cur(mid)
            home_id = detail.get("home_id")
            away_id = detail.get("away_id")

            for goal in detail.get("goals", []):
                if goal.get("type") in ("OWN", "OWN_GOAL"):  # nei dati si chiama "OWN"
                    continue

                sid = goal.get("scorer_id")
                if sid is None:
                    continue

                if sid not in players:
                    players[sid] = {
                        "player": goal.get("scorer", "?"),
                        "player_id": sid,
                        "team_id": goal.get("team_id"),
                        "goals": 0,
                        "penalty_goals": 0,
                        "goals_prev": 0,
                        "penalty_goals_prev": 0,
                        "matches_with_goals": set(),
                        "last_goal_md": 0,
                    }

                if not current:
                    players[sid]["goals_prev"] += 1
                    if goal.get("type") == "PENALTY":
                        players[sid]["penalty_goals_prev"] += 1
                    continue
                players[sid]["goals"] += 1
                # Track penalty goals for penalty taker identification
                if goal.get("type") == "PENALTY":
                    players[sid]["penalty_goals"] = players[sid].get("penalty_goals", 0) + 1
                players[sid]["matches_with_goals"].add(mid)
                if matchday > players[sid]["last_goal_md"]:
                    players[sid]["last_goal_md"] = matchday

        team_now, seen_cur = latest_teams(cache, current_ids)

        # Count total matches per team
        team_matches: dict[int, int] = {}
        for mid, detail in cache.items():
            if not is_cur(mid):
                continue
            for tid in (detail.get("home_id"), detail.get("away_id")):
                if tid is not None:
                    team_matches[tid] = team_matches.get(tid, 0) + 1

        # Current matchday (della stagione in corso)
        matchdays = [d.get("matchday", 0) for mid, d in cache.items() if d.get("matchday") and is_cur(mid)]
        current_md = max(matchdays) if matchdays else 0

        # Presenze dalla cache (formazioni + cambi), divise per stagione
        apps_cur: dict = {}
        apps_prev: dict = {}
        min_cur: dict = {}
        min_prev: dict = {}
        starts: dict = {}  # quest'anno: [volte titolare, minuti da titolare]
        for mid, detail in cache.items():
            current = is_cur(mid)
            target, minutes = (apps_cur, min_cur) if current else (apps_prev, min_prev)
            subs = detail.get("substitutions", [])
            came_in = {x["player_in_id"]: x.get("minute") or 70 for x in subs if x.get("player_in_id")}
            went_out = {x["player_out_id"]: x.get("minute") or 90 for x in subs if x.get("player_out_id")}
            lineup = set(detail.get("lineup_ids") or [])
            for pid in lineup | set(came_in):
                target[pid] = target.get(pid, 0) + 1
                played = max(1, min(90, went_out.get(pid, 90)) - (0 if pid in lineup else min(89, came_in[pid])))
                minutes[pid] = minutes.get(pid, 0) + played
                if current and pid in lineup:
                    z = starts.setdefault(pid, [0, 0])
                    z[0] += 1
                    z[1] += played

        # Connect to DB to get real appearances + advanced stats (using NAME as bridge)
        # Also load current team_id from player_info to handle mid-season transfers
        import sqlite3
        conn = sqlite3.connect('data/betanalyzer.db', timeout=30)
        cursor = conn.cursor()
        sportmonks_stats = {}
        current_team_by_name = {}  # name_lower → current team_id (from Sportmonks)
        try:
            cursor.execute("""
                SELECT pi.name,
                       pi.team_id,
                       JSON_EXTRACT(psc.stats_json, '$.appearances'),
                       JSON_EXTRACT(psc.stats_json, '$.shots_total'),
                       JSON_EXTRACT(psc.stats_json, '$.shots_on_target'),
                       JSON_EXTRACT(psc.stats_json, '$.big_chances_created'),
                       JSON_EXTRACT(psc.stats_json, '$.key_passes'),
                       JSON_EXTRACT(psc.stats_json, '$.fouls_drawn'),
                       JSON_EXTRACT(psc.stats_json, '$.dribbles_success'),
                       JSON_EXTRACT(psc.stats_json, '$.assists'),
                       JSON_EXTRACT(psc.stats_json, '$.minutes_played'),
                       JSON_EXTRACT(psc.stats_json, '$.expected_goals'),
                       pi.league_id
                FROM player_stats_cache psc
                JOIN player_info pi ON psc.player_id = pi.player_id
                -- l'ultima riga letta vince: stagione in corso (id Sofascore sopra il milione), poi
                -- questo campionato (il Vitinha del Genoa non è quello del PSG), poi la più recente
                ORDER BY psc.season_id >= 1000000 ASC, pi.league_id IS ? ASC, psc.season_id ASC, psc.updated_at ASC
            """, (db_league,))
            for row in cursor.fetchall():
                name, current_tid, apps, shots, sot, bcc, kp, fd, drib, ast, mins, xg, row_league = row
                if not name:
                    continue
                # Un nome solo ("Vitinha") di un altro campionato è quasi sempre un'altra persona
                if db_league and row_league != db_league and len(name.split()) < 2:
                    continue
                name_low = name.lower()
                if apps:
                    sportmonks_stats[name_low] = {
                        "appearances": int(apps),
                        "shots_total": int(shots or 0),
                        "shots_on_target": int(sot or 0),
                        "big_chances_created": int(bcc or 0),
                        "key_passes": int(kp or 0),
                        "fouls_drawn": int(fd or 0),
                        "dribbles_success": int(drib or 0),
                        "assists": int(ast or 0),
                        "minutes_played": int(mins or 0),
                        "expected_goals": float(xg) if xg is not None else None,
                    }
                if current_tid:
                    current_team_by_name[name_low] = int(current_tid)

            # Load ALL players for team_id mapping (including those without stats — January transfers)
            cursor.execute("SELECT name, team_id FROM player_info WHERE name IS NOT NULL")
            for row in cursor.fetchall():
                name_low = row[0].lower()
                if name_low not in current_team_by_name and row[1]:
                    current_team_by_name[name_low] = int(row[1])
        except Exception as e:
            logger.warning("Sportmonks stats load error: %s", e)
        conn.close()

        # Build resolved name map (fd_name -> sm_name) with fuzzy matching
        resolved_names = {}
        for sid, data in players.items():
            fd_low = data["player"].lower()
            match = _fuzzy_name_match(fd_low, sportmonks_stats)
            if match:
                resolved_names[fd_low] = match

        # Chi è andato via (es. Leão al Galatasaray) non va mostrato con la squadra della
        # stagione scorsa: vale la rosa attuale di Sofascore; senza rose, chi quest'anno non
        # ha mai giocato né è stato convocato, dopo le prime giornate.
        season_started = sum(1 for mid in cache if is_cur(mid)) >= 30

        result = {}
        for sid, data in players.items():
            tid = data["team_id"]
            if not _still_in_team(data["player"], team_now.get(sid, tid), sid, squads, seen_cur, season_started):
                continue
            p_name_lower = data["player"].lower()

            # Use real apps from DB (bridged by name) if available
            sm_key = resolved_names.get(p_name_lower)
            sm = sportmonks_stats.get(sm_key) if sm_key else None

            # Transfer handling: keep goals_team_id (where goals were scored)
            # but also store current_team_id (where player is NOW) for squad filtering.
            # Goals stay with the original team; the player shows up for their current team.
            # NOTE: Skip reassignment when DB team_id is from a different ID system
            # (e.g. Sofascore IDs >= 900_000 vs Football-Data IDs < 100_000).
            # In that case, the player is on the same team — just tracked with a different ID.
            data["goals_team_id"] = tid   # team where goals were scored
            # Squadra attuale dall'ultima partita in cache: chi ha cambiato squadra in
            # estate ha i primi gol della cache con quella vecchia
            tid = data["team_id"] = team_now.get(sid, tid)
            if p_name_lower in current_team_by_name:
                real_tid = current_team_by_name[p_name_lower]
                if real_tid != tid and real_tid < 900_000 and sid not in seen_cur:
                    logger.info(f"Transfer detected: {data['player']} scored for {tid}, now at {real_tid}")
                    data["team_id"] = real_tid   # current team for squad listing
                    tid = real_tid
            elif sm_key and sm_key in current_team_by_name:
                real_tid = current_team_by_name[sm_key]
                if real_tid != tid and real_tid < 900_000 and sid not in seen_cur:
                    logger.info(f"Transfer detected: {data['player']} scored for {tid}, now at {real_tid}")
                    data["team_id"] = real_tid
                    tid = real_tid

            # Invalidate stats if fuzzy match resolved to a different player (surname collision)
            if sm_key and sm_key != p_name_lower:
                sm_team = current_team_by_name.get(sm_key)
                if sm_team and sm_team != tid:
                    logger.info(f"Stats mismatch: {data['player']} → SM '{sm_key}' (team {sm_team}) ≠ actual team {tid}, ignoring SM stats")
                    sm = None
                    sm_key = None

            total_team_matches = team_matches.get(data["goals_team_id"], 1)
            # Gol e presenze dallo stesso insieme di partite (la cache), divisi per
            # stagione. Le presenze del DB possono essere di un'altra stagione.
            a_cur = apps_cur.get(data["player_id"], 0)
            a_prev = apps_prev.get(data["player_id"], 0)
            if a_cur or a_prev:
                data["matches"] = a_cur
                data["matches_prev"] = a_prev
                data["matches_total"] = a_cur + a_prev
                data["matches_eff"] = a_cur + PREV_W * a_prev
                data["goals_per_match"] = ((data["goals"] + PREV_W * data["goals_prev"]) / data["matches_eff"]
                                           if data["matches_eff"] > 0 else 0)
            est_matches = None if (a_cur or a_prev) else (sm["appearances"] if sm else None)

            # Fallback: count real appearances from FD cache for players without SM stats
            if not (a_cur or a_prev) and not est_matches:
                fd_apps = 0
                for detail in cache.values():
                    if detail.get("home_id") != tid and detail.get("away_id") != tid:
                        continue
                    lineup_ids = detail.get("lineup_ids", [])
                    subs_list = detail.get("substitutions", [])
                    if data["player_id"] in lineup_ids:
                        fd_apps += 1
                    elif any(s.get("player_in_id") == data["player_id"] for s in subs_list):
                        fd_apps += 1
                est_matches = fd_apps if fd_apps > 0 else total_team_matches

            if not (a_cur or a_prev):
                data["matches"] = est_matches
                data["matches_prev"] = 0
                data["matches_total"] = est_matches
                data["matches_eff"] = est_matches
                data["goals_per_match"] = data["goals"] / est_matches if est_matches > 0 else 0
            data["drought"] = round(current_md - data["last_goal_md"]) if data["last_goal_md"] else round(current_md)
            del data["matches_with_goals"]

            pid = data["player_id"]
            data["min90"] = min_cur.get(pid, 0) / 90
            data["min90_prev"] = min_prev.get(pid, 0) / 90
            data["starts"], data["start_minutes"] = starts.get(pid, (0, 0))
            data["stats_min90"] = data["shots"] = data["xg"] = None
            if sm and sm.get("minutes_played", 0) > 0:
                data["stats_min90"] = sm["minutes_played"] / 90
                data["shots"] = sm["shots_total"]
                data["xg"] = sm["expected_goals"]

            # Attach advanced Sportmonks stats
            if sm and sm["appearances"] > 0:
                a = sm["appearances"]
                data["shots_per_game"] = round(sm["shots_total"] / a, 2)
                data["shots_on_target_pct"] = round(sm["shots_on_target"] / sm["shots_total"] * 100) if sm["shots_total"] > 0 else 0
                data["big_chances_created"] = sm["big_chances_created"]
                data["key_passes_per_game"] = round(sm["key_passes"] / a, 2)
                data["fouls_drawn_per_game"] = round(sm["fouls_drawn"] / a, 2)
                data["dribbles_per_game"] = round(sm["dribbles_success"] / a, 2)
                data["assists_total"] = sm["assists"]
                # Minutes normalization: avg minutes per appearance vs 90
                mins = sm.get("minutes_played", 0)
                if mins > 0 and a > 0:
                    avg_mins = mins / a
                    data["avg_minutes"] = round(avg_mins, 1)
                    # Ratio: 1.0 = plays full 90, 0.67 = avg 60 min
                    data["minutes_ratio"] = round(min(avg_mins / 90.0, 1.0), 3)
                else:
                    data["avg_minutes"] = None
                    data["minutes_ratio"] = None
            else:
                data["shots_per_game"] = None
                data["shots_on_target_pct"] = None
                data["big_chances_created"] = None
                data["key_passes_per_game"] = None
                data["fouls_drawn_per_game"] = None
                data["dribbles_per_game"] = None
                data["assists_total"] = None
                data["avg_minutes"] = None
                data["minutes_ratio"] = None

            result[sid] = data

        return result

    @staticmethod
    def _get_team_scorers(player_stats: dict, team_id: int) -> list[dict]:
        """Get all scorers for a team sorted by goals per match."""
        scorers = [p for p in player_stats.values() if p["team_id"] == team_id]
        scorers.sort(key=lambda x: x["goals_per_match"], reverse=True)
        return scorers

    @staticmethod
    def _position_order(position: str) -> int:
        """Return sort order by position (attackers first)."""
        pos_map = {
            "Centre-Forward": 1, "Second Striker": 2,
            "Left Winger": 3, "Right Winger": 3,
            "Offence": 2,
            "Attacking Midfield": 4,
            "Central Midfield": 5, "Left Midfield": 5, "Right Midfield": 5,
            "Midfield": 5,
            "Defensive Midfield": 6,
            "Left-Back": 7, "Right-Back": 7,
            "Centre-Back": 8, "Defence": 8,
            "Goalkeeper": 9,
        }
        return pos_map.get(position, 5)
