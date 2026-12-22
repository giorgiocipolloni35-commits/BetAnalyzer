import math
"""
Yellow card probability analyzer.

Uses cached match details from PenaltyAnalyzer to build player card stats.
Crosses player card rate with referee card tendency to find value bets.
"""

import logging
import os
import json
import unicodedata
import re

from scraper.penalties import PenaltyAnalyzer, LEAGUE_CODES, CACHE_DIR, latest_teams, still_in_team as _still_in_team
from logic.match_importance import detect_derby
from logic.referees import multiplier as long_referee_multiplier

logger = logging.getLogger(__name__)


from typing import Optional

def _fuzzy_name_match(fd_name: str, sm_names: dict) -> Optional[str]:
    """Match football-data.org name to Sportmonks name."""
    fd_low = fd_name.lower().strip()
    if fd_low in sm_names:
        return fd_low

    fd_parts = fd_low.replace(".", "").split()
    if len(fd_parts) < 2:
        candidates = [k for k in sm_names if fd_low in k or k in fd_low]
        return candidates[0] if len(candidates) == 1 else None

    fd_surname = fd_parts[-1]
    candidates = [k for k in sm_names if k.split()[-1] == fd_surname]

    if len(candidates) == 1:
        return candidates[0]

    if candidates:
        fd_initial = fd_parts[0][0] if fd_parts[0] else ""
        for c in candidates:
            c_parts = c.split()
            if c_parts and c_parts[0][0] == fd_initial:
                return c
    return None


def _normalize_name(name: str) -> str:
    """Normalize player name for fuzzy matching (same logic as fetch_tm_positions.py)."""
    nfkd = unicodedata.normalize("NFKD", name)
    ascii_name = "".join(c for c in nfkd if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", ascii_name.lower().strip())


def _load_tm_positions() -> dict:
    """Load detailed positions from Transfermarkt cache."""
    tm_file = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "tm_positions.json")
    if not os.path.exists(tm_file):
        return {}
    try:
        with open(tm_file) as f:
            return json.load(f)
    except Exception:
        return {}


# ── Correzione sui dati veri ──
# I moltiplicatori del modello si sommano e allargano troppo le percentuali: chi era
# dato al 40% veniva ammonito una volta su quattro, chi era dato al 7% una su otto.
# Chi gioca in una squadra favorita prende meno cartellini: oltre il 45% di probabilità
# di vittoria il rischio scende, e sopra il 75% è circa un terzo più basso.
# Valori calcolati rigiocando 2024/25 e 2025/26 di SA, PL, PD, BL1, FL1, DED, PPL
# (78.000 titolari, 26.000 subentrati; archivio Transfermarkt) e verificati provando
# su una stagione la correzione calcolata sull'altra.
# logit(vera) = a + b * logit(modello) + c * max(0, vittoria - 0,45)
# Peso dell'arbitro quando c'è lo storico lungo (logic/referees.py): potenza sul moltiplicatore
REF_POWER_LONG = 1.5
CALIBRATION_STARTER = (-0.882, 0.399, -1.191)
CALIBRATION_BENCH = (-1.708, 0.317, -1.209)   # chi parte in panchina, quando entra
FAVORITE_FROM = 0.45
# Segna le previsioni nel registro: 2 = corrette sui dati veri, 3 = anche con la squadra favorita
CARD_MODEL = 3


def calibrate(raw, starter=True, win_prob=None):
    """Probabilità vera di prendere un cartellino, dato il numero grezzo del modello
    e la probabilità che la sua squadra vinca (None = non si sa: effetto medio)."""
    a, b, c = CALIBRATION_STARTER if starter else CALIBRATION_BENCH
    raw = min(max(raw, 0.001), 0.999)
    favorite = 0.05 if win_prob is None else max(0.0, win_prob - FAVORITE_FROM)
    return 1.0 / (1.0 + math.exp(-(a + b * math.log(raw / (1.0 - raw)) + c * favorite)))


class CardAnalyzer:

    def __init__(self, api_key: str):
        self.pa = PenaltyAnalyzer(api_key)
        self._tm_positions = _load_tm_positions()

    def analyze_league(self, league_key: str, top: int = 14) -> dict:
        code = LEAGUE_CODES.get(league_key)
        if not code:
            raise ValueError(f"Unknown league: {league_key}")

        logger.info("Analyzing cards for %s (%s)", league_key, code)

        cache = self.pa._load_cache(code)
        if not cache:
            return {"matches": [], "error": "Nessuna cache disponibile. Lancia prima l'analisi Rigori per questa lega."}

        # Check if cache has player names in cards
        sample = next(iter(cache.values()), {})
        sample_cards = sample.get("cards", [])
        if sample_cards and "player" not in sample_cards[0]:
            return {"matches": [], "error": "Cache non aggiornata. Rilancia l'analisi Rigori per aggiornare i dati cartellini."}

        # Partite della stagione in corso: la cache tiene anche la stagione scorsa
        finished_data = self.pa._get(f"/competitions/{code}/matches",
                                      params={"status": "FINISHED"})
        current_ids = self.pa.current_season_ids(code, finished_data)
        # "Ultime giornate" e stanchezza seguono le date, non il numero di giornata
        from scraper.penalties import in_calendar_order
        cache = in_calendar_order(cache, code)

        # Build player stats
        from scraper.sofascore_missing import current_squads
        player_stats = self._build_player_stats(cache, current_ids, current_squads(league_key))

        # Media gialli per giocatore a partita nella lega: è il punto verso cui
        # si "tirano" le medie dei giocatori con poche partite
        _y = sum(p.get("yellows_per_match", 0) * p.get("matches_eff", 0) for p in player_stats.values())
        _n = sum(p.get("matches_eff", 0) for p in player_stats.values())
        league_player_ypm = (_y / _n) if _n > 50 else 0.18

        # Gialli totali della partita: medie delle squadre (logic/card_totals.py)
        from logic.card_totals import team_rates, base_expected, rivalry_kind, league_level_factor, \
            predict as predict_totals
        totals_teams, totals_lg = team_rates(cache, current_ids)

        # Build player positions map
        player_positions_map = self.pa._build_player_positions(cache)

        # Build referee stats
        referee_stats = self._build_referee_card_stats(cache)
        # Solo la stagione in corso: quelle prima vengono dallo storico lungo (logic/referees.py)
        referee_stats_cur = self._build_referee_card_stats(
            {k: v for k, v in cache.items() if current_ids is None or str(k) in current_ids})

        # Build player×referee cross-stats (#1)
        player_referee_cross = self._build_player_referee_cross(cache)

        # Get scheduled matches with referees + live fallback
        scheduled_data = self.pa._get(f"/competitions/{code}/matches",
                                       params={"status": "SCHEDULED,TIMED"})

        # Fetch live/finished for referee fallback
        today_live = self.pa._get(f"/competitions/{code}/matches",
                                   params={"status": "IN_PLAY,PAUSED,FINISHED"})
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

        if not scheduled_data or not scheduled_data.get("matches"):
            from scraper.penalties import under_way
            live_now = under_way(today_live)
            if live_now and live_now.get("matches"):
                scheduled_data = live_now
            else:
                return {"matches": [], "error": "Nessuna partita programmata"}

        # Build team rosters from standings
        standings = self.pa._get_standings(code)
        team_names = {s["team_id"]: s["name"] for s in standings}
        team_positions = {s["team_id"]: s["position"] for s in standings}
        num_teams = len(standings) or 1

        # Current matchday for diffida
        current_matchday = 0
        if finished_data:
            # Parte intera: un anticipo o un recupero appena giocato vale 16,4
            current_matchday = int(max((d.get("matchday") or 0 for k, d in cache.items()
                                        if current_ids is None or str(k) in current_ids), default=0))

        # Total matchdays in the season (for last-matchday detection, #8)
        total_matchdays = num_teams * 2 - 2 if num_teams > 1 else 38  # e.g. 38 for 20 teams
        totals_level = league_level_factor(cache, current_ids, total_matchdays)

        # Build diffida status
        diffida_data = self.pa._build_diffida_status(cache, code, current_matchday, current_ids)

        # League average cards per match
        total_cards = sum(1 for d in cache.values() for c in d.get("cards", []) if c.get("card") == "YELLOW")
        total_matches = len(cache)
        league_avg_cards_pm = total_cards / total_matches if total_matches > 0 else 4.0

        # ── League-wide behavioural averages (for normalisation) ──
        all_fouls = [p.get("fouls_per_game", 0) for p in player_stats.values()
                     if p.get("fouls_per_game") is not None and p.get("matches", 0) >= 5]
        league_avg_fpg = sum(all_fouls) / len(all_fouls) if all_fouls else 0.8

        all_tackles = [p.get("tackles_per_game", 0) for p in player_stats.values()
                       if p.get("tackles_per_game") is not None and p.get("matches", 0) >= 5]
        league_avg_tpg = sum(all_tackles) / len(all_tackles) if all_tackles else 1.2

        # ── Team-level "danger" stats: avg dribbles + fouls_drawn per game ──
        team_danger = {}   # team_id → avg dribbles_att + fouls_drawn per game by their players
        from collections import defaultdict
        _td_sum = defaultdict(lambda: {"drib": 0, "fd": 0, "n": 0})
        for pid, p in player_stats.items():
            tid = p.get("team_id")
            if tid and p.get("matches", 0) >= 5:
                _td_sum[tid]["drib"] += (p.get("dribbles_att_per_game") or 0)
                _td_sum[tid]["fd"] += (p.get("fouls_drawn_per_game") or 0)
                _td_sum[tid]["n"] += 1
        for tid, v in _td_sum.items():
            n = max(v["n"], 1)
            team_danger[tid] = round((v["drib"] + v["fd"]) / n, 2)

        all_danger = [v for v in team_danger.values() if v > 0]
        league_avg_danger = sum(all_danger) / len(all_danger) if all_danger else 1.0

        # ── Role boost map ──
        # Sportmonks position_ids: 24=GK, 25=DEF, 26=MID, 27=ATT, 28=unknown
        # Also support text-based role names from player_positions_map
        ROLE_BOOST = {
            # Sportmonks position_id based (from player_info.position_id)
            "24": 0.30,   # Goalkeeper
            "25": 1.20,   # Defender — high foul/card risk
            "26": 1.15,   # Midfielder — moderate-high
            "27": 0.90,   # Attacker — lower card risk
            "28": 1.05,   # Unknown/utility
            "221": 1.05,  # Unknown
            # Text-based role names (from FD positions map)
            "Centre-Back": 1.20, "DC": 1.20, "Defence": 1.20,
            "Defensive Midfield": 1.25, "CDM": 1.25,
            "Central Midfield": 1.15, "CEN": 1.15, "CC": 1.15, "Midfield": 1.15,
            "Left-Back": 1.10, "Right-Back": 1.10, "TS": 1.10, "TD": 1.10,
            "Attacking Midfield": 1.00, "Trequartista": 1.00,
            "Left Winger": 0.95, "Right Winger": 0.95,
            "Centre-Forward": 0.90, "Attacker": 0.90, "ATT": 0.90, "Offence": 0.90,
            "Goalkeeper": 0.30,
        }

        # Probabilità di vittoria: dalle quote salvate, altrimenti dal modello dei risultati
        win_probs = self._win_probs(league_key)

        # Process scheduled matches
        match_results = []
        seen_matches = set()

        for m in scheduled_data.get("matches", []):
            home = m.get("homeTeam", {})
            away = m.get("awayTeam", {})
            home_id = home.get("id")
            away_id = away.get("id")
            matchday = m.get("matchday")

            match_key = f"{home_id}_{away_id}"
            if match_key in seen_matches:
                continue
            seen_matches.add(match_key)

            ref_name = None
            for ref in m.get("referees", []):
                if ref.get("type") == "REFEREE":
                    ref_name = ref.get("name")
                    break
            if not ref_name:
                ref_name = live_referee_map.get((home_id, away_id))

            ref_data = referee_stats.get(ref_name) if ref_name else None
            ref_cards_pm = ref_data["cards_per_match"] if ref_data else league_avg_cards_pm
            ref_matches_count = ref_data["matches"] if ref_data else 0

            # Bayesian smoothing on referee (K=5)
            K = 5
            if ref_data and ref_data["matches"] > 0:
                effective_ref_cpm = (ref_cards_pm * ref_data["matches"] + league_avg_cards_pm * K) / (ref_data["matches"] + K)
            else:
                effective_ref_cpm = league_avg_cards_pm

            ref_multiplier = effective_ref_cpm / league_avg_cards_pm if league_avg_cards_pm > 0 else 1.0
            # Storico lungo dell'arbitro (dal 2012) + stagione in corso: si stima meglio e può pesare
            # di più sui giocatori. Prova 2025-26 (42.000 presenze): +0,04%, meglio in 7 campionati su 8.
            # Se l'arbitro non è nella tabella resta il calcolo di prima.
            ref_cur = referee_stats_cur.get(ref_name) if ref_name else None
            ref_long = long_referee_multiplier(code, ref_name, ref_cur["cards_per_match"] if ref_cur else 0,
                                          ref_cur["matches"] if ref_cur else 0, league_avg_cards_pm)
            if ref_long is not None:
                ref_multiplier = ref_long
                ref_player_mult = ref_long ** REF_POWER_LONG
            else:
                ref_player_mult = ref_multiplier

            # Underdog factor: team lower in standings defends more → more fouls
            home_pos = team_positions.get(home_id, num_teams // 2)
            away_pos = team_positions.get(away_id, num_teams // 2)
            pos_diff = abs(home_pos - away_pos)

            # Derby detection
            home_name = home.get("name", "")
            away_name = away.get("name", "")
            is_derby = detect_derby(home_name, away_name) is not None

            # Effetti della partita misurati su 25 anni di gialli (130.000 partite, football-data):
            # derby +14%, scontro tra squadre di vertice vicine +6%; lotta salvezza e posizioni
            # vicine nessun effetto; ultime giornate meno gialli (-9% nell'ultimo decimo, -4% prima).
            # Si applicano dopo la taratura, che altrimenti li schiaccerebbe.
            match_mult = 1.14 if is_derby else 1.06 if (pos_diff <= 3 and home_pos <= 6) else 1.0
            phase = (current_matchday + 1) / total_matchdays if total_matchdays else 0
            match_mult *= 0.91 if phase >= 0.9 else 0.96 if phase >= 0.8 else 1.0

            try:
                ph_w, pa_w = win_probs.get((home_id, away_id), (None, None))
                card_totals = predict_totals(base_expected(home_id, away_id, totals_teams, totals_lg),
                                             ref_mult=ref_multiplier, rivalry=rivalry_kind(home_name, away_name, is_derby),
                                             p_home=ph_w, p_away=pa_w, phase=phase, level=totals_level)
            except Exception as e:
                logger.warning("Gialli totali non calcolati per %s-%s: %s", home_name, away_name, e)
                card_totals = None

            # Opponent danger factor: how much the opponent provokes fouls
            opp_danger_for_home = team_danger.get(away_id, league_avg_danger)
            opp_danger_for_away = team_danger.get(home_id, league_avg_danger)

            # Get players for both teams
            home_players = self._get_team_players(player_stats, home_id)
            away_players = self._get_team_players(player_stats, away_id)

            # ── NEW: H2H card history for this matchup (#3) ──
            h2h_stats = self._build_h2h_card_stats(cache, home_id, away_id)

            # ── NEW: Team fatigue from fixture density (#9) ──
            home_fatigue = self._compute_team_fatigue(cache, home_id, current_matchday, current_ids)
            away_fatigue = self._compute_team_fatigue(cache, away_id, current_matchday, current_ids)

            picks = []
            for p in home_players + away_players:
                # Campione minimo su due stagioni: a inizio stagione un titolare
                # con 3 presenze quest'anno e 30 l'anno scorso va comunque valutato
                if p.get("matches_total", p["matches"]) < 5:
                    continue
                # Nessuna presenza quest'anno dopo le prime giornate: infortunato,
                # fuori rosa o ceduto. I numeri della stagione scorsa non bastano.
                if current_ids is not None and current_matchday >= 4 and p["matches"] == 0:
                    continue

                pid_team = p["team_id"]
                is_home_team = pid_team == home_id

                # ════════════════════════════════════════════════
                #  COMPOSITE CARD MODEL v4
                # ════════════════════════════════════════════════
                #
                # Architecture: historical base × behavioural multipliers
                # v4 adds: H2H, recent form, away boost, red aggression,
                #          match importance, fatigue, card-minute timing
                #
                # BASE: Historical yellows/match (anchors the probability)
                # Media del giocatore avvicinata alla media della lega quanto più il
                # campione è piccolo (K partite "virtuali" di media lega): 5 gialli
                # in 12 partite non vogliono dire 0,42 a partita per sempre
                K_SHRINK = 8
                n_eff = p.get("matches_eff") or 0
                raw_ypm = p.get("yellows_per_match", 0)
                hist_ypm = (raw_ypm * n_eff + league_player_ypm * K_SHRINK) / (n_eff + K_SHRINK)

                # For players with 0 yellows but behavioural data (B1 fix),
                # use a behaviour-derived base instead of 0
                fpg = p.get("fouls_per_game") or 0
                if n_eff == 0 and fpg > 0:
                    # Estimate: ~1 yellow per 6-8 fouls committed historically
                    hist_ypm = min(fpg / 7.0, 0.15)

                # MULTIPLIER 1: Fouls committed (aggressive players foul more → more yellows)
                fouls_ratio = fpg / max(league_avg_fpg, 0.3)
                fouls_mult = 1.0 + (fouls_ratio - 1.0) * 0.30

                # MULTIPLIER 2: Tackles per game (physical engagement)
                tpg = p.get("tackles_per_game") or 0
                tackles_ratio = tpg / max(league_avg_tpg, 0.5)
                tackles_mult = 1.0 + (tackles_ratio - 1.0) * 0.15

                # MULTIPLIER 3: Role adjustment
                # Try TM detailed position first (Centre-Back, Left-Back, etc.)
                player_role = ""
                player_name = p.get("player", "")
                cache_pos = player_positions_map.get(p.get("player_id"), "")
                # Un nome solo ("Vitinha") può essere di un altro: vale il ruolo della partita
                if player_name and self._tm_positions and not (cache_pos and len(player_name.split()) < 2):
                    tm_key = _normalize_name(player_name)
                    tm_info = self._tm_positions.get(tm_key)
                    if tm_info:
                        player_role = tm_info.get("position", "")

                # Fallback to FD generic position
                if not player_role:
                    player_role = player_positions_map.get(p.get("player_id"), "") if p.get("player_id") else ""

                role_mult = ROLE_BOOST.get(player_role, None)
                if role_mult is None:
                    sm_pos = p.get("sm_position_id")
                    role_mult = ROLE_BOOST.get(sm_pos, 1.0)
                    if sm_pos:
                        player_role = {"24": "Goalkeeper", "25": "Defender", "26": "Midfielder", "27": "Attacker"}.get(sm_pos, player_role)

                # MULTIPLIER 4: Opponent danger (provocative opponents → more fouls)
                opp_d = opp_danger_for_home if is_home_team else opp_danger_for_away
                opp_ratio = opp_d / max(league_avg_danger, 0.3)
                opp_mult = 1.0 + (opp_ratio - 1.0) * 0.10

                # MULTIPLIER 5: Underdog boost
                underdog_mult = 1.0
                pid_pos = team_positions.get(pid_team, num_teams // 2)
                opp_pos = away_pos if is_home_team else home_pos
                if pos_diff >= 5 and pid_pos > opp_pos:
                    underdog_mult = 1.0 + min(0.15, pos_diff * 0.01)

                # Combine: base × first 5 multipliers
                # La squadra sfavorita in classifica resta solo come informazione: rigiocando la
                # stagione non aiutava a prevedere (come forma recente, fine stagione, minuto del
                # giallo e precedenti con avversario e arbitro, tolti più sotto)
                adjusted_prob = hist_ypm * fouls_mult * tackles_mult * role_mult * opp_mult * ref_player_mult

                # La tensione della partita si applica dopo la taratura (match_mult): vedi sopra

                # MULTIPLIER 7: Minutes normalization
                mr = p.get("minutes_ratio")
                if mr is not None and mr > 0:
                    minutes_mult = max(0.70, mr)
                    adjusted_prob *= minutes_mult

                # ── NEW MULTIPLIER 8: Away boost (#2 — moved from HIGH to here) ──
                # Players away from home get ~15% more yellows statistically
                if not is_home_team:
                    adjusted_prob *= 1.12

                pid_id = p.get("player_id")
                h2h_info = h2h_stats.get(pid_id)  # solo per mostrarli: non cambiano la probabilità

                # ── NEW MULTIPLIER 11: Red card aggression (#7) ──
                if p.get("has_red"):
                    reds = p.get("reds_season", 0)
                    # Players with reds are more aggressive / reckless
                    red_mult = 1.0 + min(0.15, reds * 0.08)
                    adjusted_prob *= red_mult

                # ── NEW MULTIPLIER 14: Team fatigue (#9) ──
                team_fat = home_fatigue if is_home_team else away_fatigue
                adjusted_prob *= team_fat["fatigue_mult"]

                # FLOOR: players with high fouls/game get a minimum probability
                # even if their historical yellow rate is low (B1 enhancement)
                if fpg >= 1.0 and adjusted_prob < 0.10:
                    adjusted_prob = max(adjusted_prob, 0.08 + (fpg - 1.0) * 0.06)

                # Fin qui adjusted_prob è il numero ATTESO di gialli; la probabilità
                # di prenderne almeno uno è 1 - e^(-atteso) (Poisson). Prima veniva
                # usato direttamente come probabilità, con un tetto al 55% che
                # schiacciava in cima i giocatori più a rischio.
                expected_yellows = adjusted_prob
                adjusted_prob = 1.0 - math.exp(-expected_yellows)

                if adjusted_prob < 0.05:
                    continue

                raw_prob = adjusted_prob
                win_prob = win_probs.get((home_id, away_id), (None, None))[0 if is_home_team else 1]
                adjusted_prob = 1 - (1 - calibrate(raw_prob, win_prob=win_prob)) ** match_mult
                score = round(adjusted_prob * 100)
                team_name = team_names.get(p["team_id"], "?")

                # Check diffida status
                diffida_info = diffida_data.get(pid_id) if pid_id else None
                is_diffidato = diffida_info["diffidato"] if diffida_info else False
                player_yellows_season = diffida_info["yellows"] if diffida_info else p["yellows"]

                picks.append({
                    "player": p["player"],
                    "team": team_name,
                    "team_id": p["team_id"],
                    "is_home": is_home_team,
                    "matches": p["matches"],
                    "yellows": p["yellows"],
                    "yellows_per_match": round(p.get("yellows_per_match", 0), 2),
                    "yellows_prev": p.get("yellows_prev", 0),
                    "matches_prev": p.get("matches_prev", 0),
                    "probability": score,
                    "adjusted_prob": round(adjusted_prob, 4),
                    "probability_bench": round((1 - (1 - calibrate(raw_prob, starter=False, win_prob=win_prob)) ** match_mult) * 100),
                    "model": CARD_MODEL,
                    "diffidato": is_diffidato,
                    "yellows_season": player_yellows_season,
                    "is_underdog": underdog_mult > 1.0,
                    "position": player_role,
                    "avg_card_minute": p.get("avg_card_minute"),
                    "reds_season": p.get("reds_season", 0),
                    "recent_form_ratio": p.get("recent_form_ratio", 1.0),
                    "h2h_yellows": h2h_info["h2h_yellows"] if h2h_info else 0,
                    "h2h_matches": h2h_info["h2h_matches"] if h2h_info else 0,
                    "ref_yellows": player_referee_cross.get((ref_name, pid_id), {}).get("yellows", 0) if ref_name and pid_id else 0,
                    "ref_matches": player_referee_cross.get((ref_name, pid_id), {}).get("matches", 0) if ref_name and pid_id else 0,
                    # Advanced Sportmonks stats
                    "fouls_per_game": p.get("fouls_per_game"),
                    "tackles_per_game": p.get("tackles_per_game"),
                    "interceptions_per_game": p.get("interceptions_per_game"),
                    "fouls_drawn_per_game": p.get("fouls_drawn_per_game"),
                    "dribbles_att_per_game": p.get("dribbles_att_per_game"),
                    "aerials_per_game": p.get("aerials_per_game"),
                    "avg_minutes": p.get("avg_minutes"),
                })

            picks.sort(key=lambda x: x["adjusted_prob"], reverse=True)

            # Determine which team is the underdog
            underdog_team = None
            if pos_diff >= 5:
                underdog_team = home.get("name", "?") if home_pos > away_pos else away.get("name", "?")

            match_results.append({
                "home_team": home.get("name", "?"),
                "away_team": away.get("name", "?"),
                "home_id": home_id,
                "away_id": away_id,
                "utcDate": m.get("utcDate"),
                "home_position": home_pos,
                "away_position": away_pos,
                "matchday": matchday,
                "referee": ref_name,
                "referee_matches": ref_matches_count,
                "referee_cards_pm": round(ref_cards_pm, 1) if ref_data else None,
                "referee_multiplier": round(ref_multiplier, 2),
                "league_avg_cards_pm": round(league_avg_cards_pm, 1),
                "underdog_team": underdog_team,
                "card_totals": card_totals,
                "_S": sum(-math.log(1 - min(x["adjusted_prob"], 0.99)) for x in picks),
                "top_picks": picks[:top],
            })

        match_results.sort(key=lambda x: x.get("utcDate") or "")
        self._align_with_totals(match_results)
        return {"matches": match_results}

    # Peso dei gialli totali sui singoli giocatori: prova 2025-26 (42.000 presenze),
    # 0,25 migliora in tutti e 8 i campionati (+0,1%), 1 peggiora (-0,56%)
    TOTALS_ALPHA = 0.25

    @classmethod
    def _align_with_totals(cls, match_results):
        """Partita "calda" secondo i gialli totali: tutti i giocatori salgono un po', e viceversa.
        La quota dei gialli dei giocatori sull'atteso si misura sullo stesso campionato."""
        ok = [m for m in match_results if m.get("card_totals") and m.get("_S")]
        S_all = sum(m["_S"] for m in ok); T_all = sum(m["card_totals"]["expected"] for m in ok)
        for m in match_results:
            S = m.pop("_S", 0)
            if not ok or not S or not m.get("card_totals") or T_all <= 0:
                continue
            M = (m["card_totals"]["expected"] * (S_all / T_all) / S) ** cls.TOTALS_ALPHA
            for p in m["top_picks"]:
                p["adjusted_prob"] = round(1 - (1 - p["adjusted_prob"]) ** M, 4)
                p["probability"] = round(p["adjusted_prob"] * 100)
                if p.get("probability_bench") is not None:
                    p["probability_bench"] = round(100 * (1 - (1 - p["probability_bench"] / 100) ** M))
            m["top_picks"].sort(key=lambda x: x["adjusted_prob"], reverse=True)

    def _win_probs(self, league_key) -> dict:
        """{(casa, ospiti): (probabilità vittoria casa, probabilità vittoria ospiti)}"""
        try:
            from scraper.correct_score import CorrectScoreAnalyzer
            cs = object.__new__(CorrectScoreAnalyzer)
            cs.pa = self.pa  # stessi dati già caricati, nessuna richiesta in più
            return {(m["home_id"], m["away_id"]): (m["aggregates"]["home_win"] / 100, m["aggregates"]["away_win"] / 100)
                    for m in cs.analyze_league(league_key).get("matches", [])}
        except Exception as e:
            logger.warning("Cartellini, probabilità di vittoria non disponibili: %s", e)
            return {}

    # Peso della stagione scorsa nella media gialli/partita: conta, ma meno
    PREV_SEASON_WEIGHT = 0.5

    @staticmethod
    def _build_player_stats(cache: dict, current_ids: set = None, squads: dict = None) -> dict:
        """Build per-player yellow card stats from cache.

        B1 FIX: Also registers players from lineups/subs who have 0 yellows,
        so they can still appear in predictions via behavioural multipliers.

        current_ids: id delle partite della stagione in corso. "yellows",
        "matches", rossi, forma recente e diffide sono SOLO di questa stagione;
        la stagione scorsa entra solo nella media gialli/partita, a peso ridotto.
        None = tutta la cache trattata come stagione in corso.
        """
        players: dict[int, dict] = {}

        def is_cur(mid):
            return current_ids is None or str(mid) in current_ids

        # Forma recente: ultime 8 giornate DELLA STAGIONE IN CORSO (le giornate
        # della stagione scorsa hanno numeri più alti e falserebbero il conto)
        max_matchday = max(((cache[k].get("matchday") or 0) for k in cache if is_cur(k)), default=0)

        # ── Pass 1: Register ALL players from lineups + subs (B1 fix) ──
        # Build a player_id → name mapping from all match data
        player_names_from_cache = {}  # pid → name
        for mid, detail in cache.items():
            # From cards (has player names)
            for card in detail.get("cards", []):
                pid = card.get("player_id")
                if pid and card.get("player"):
                    player_names_from_cache[pid] = card["player"]
            # From players dict if available (value can be str or dict with "name")
            for pid_str, pval in detail.get("players", {}).items():
                try:
                    pid_int = int(pid_str)
                    if isinstance(pval, str):
                        player_names_from_cache[pid_int] = pval
                    elif isinstance(pval, dict) and pval.get("name"):
                        player_names_from_cache[pid_int] = pval["name"]
                except (ValueError, TypeError):
                    pass

        for mid, detail in cache.items():
            home_id = detail.get("home_id")
            away_id = detail.get("away_id")

            # Register from lineup_ids
            for pid in detail.get("lineup_ids", []):
                if pid is None:
                    continue
                if pid not in players:
                    # Determine team: check which side this player belongs to
                    # Use cards or player_positions to infer team
                    p_team = None
                    for card in detail.get("cards", []):
                        if card.get("player_id") == pid:
                            p_team = card.get("team_id")
                            break
                    if not p_team:
                        # Check substitutions
                        for s in detail.get("substitutions", []):
                            if s.get("player_out_id") == pid or s.get("player_in_id") == pid:
                                p_team = s.get("team_id")
                                break
                    players[pid] = {
                        "player": player_names_from_cache.get(pid, "?"),
                        "player_id": pid,
                        "team_id": p_team,
                        "yellows": 0,
                        "reds": 0,
                        "card_minutes": [],
                        "recent_yellows": 0,
                        "yellows_prev": 0,
                        "appearances_set": set(),
                    }
                players[pid]["appearances_set"].add(mid)

            # Register from substitutions (players subbed IN)
            for sub in detail.get("substitutions", []):
                pid = sub.get("player_in_id")
                if pid is None:
                    continue
                if pid not in players:
                    players[pid] = {
                        "player": player_names_from_cache.get(pid, "?"),
                        "player_id": pid,
                        "team_id": sub.get("team_id"),
                        "yellows": 0,
                        "reds": 0,
                        "card_minutes": [],
                        "recent_yellows": 0,
                        "yellows_prev": 0,
                        "appearances_set": set(),
                    }
                players[pid]["appearances_set"].add(mid)

        # Squadra attuale = quella dell'ultima partita (non la prima trovata in cache,
        # che per chi ha cambiato squadra in estate è quella della stagione scorsa)
        team_now, seen_cur = latest_teams(cache, current_ids)
        for pid, data in players.items():
            data["team_id"] = team_now.get(pid, data["team_id"])

        # ── Pass 2: Count yellows, reds, card minutes, recent form ──
        for mid, detail in cache.items():
            matchday = detail.get("matchday") or 0

            for card in detail.get("cards", []):
                pid = card.get("player_id")
                if pid is None:
                    continue

                # Register player if not yet known (edge case: card but not in lineup)
                if pid not in players:
                    players[pid] = {
                        "player": card.get("player", "?"),
                        "player_id": pid,
                        "team_id": card.get("team_id"),
                        "yellows": 0,
                        "reds": 0,
                        "card_minutes": [],
                        "recent_yellows": 0,
                        "yellows_prev": 0,
                        "appearances_set": set(),
                    }
                    players[pid]["appearances_set"].add(mid)

                # Update team_id if still None
                if players[pid]["team_id"] is None and card.get("team_id"):
                    players[pid]["team_id"] = card["team_id"]
                # Update name if still "?"
                if players[pid]["player"] == "?" and card.get("player"):
                    players[pid]["player"] = card["player"]

                current = is_cur(mid)
                if card.get("card") == "YELLOW":
                    minute = card.get("minute")
                    if minute is not None:
                        players[pid]["card_minutes"].append(minute)
                    if not current:
                        players[pid]["yellows_prev"] += 1
                        continue
                    players[pid]["yellows"] += 1
                    # Recent form: last 8 matchdays
                    if max_matchday > 0 and matchday >= max_matchday - 7:
                        players[pid]["recent_yellows"] += 1
                elif card.get("card") in ("RED", "YELLOW_RED", "SECOND_YELLOW") and current:
                    players[pid]["reds"] += 1

        # Count total matches per team to estimate player appearances
        team_matches: dict[int, int] = {}
        for detail in cache.values():
            for tid in (detail.get("home_id"), detail.get("away_id")):
                if tid is not None:
                    team_matches[tid] = team_matches.get(tid, 0) + 1

        # Connect to DB to get real appearances + advanced stats
        # Also load current team_id to handle mid-season transfers
        import sqlite3
        conn = sqlite3.connect('data/betanalyzer.db', timeout=30)
        cursor = conn.cursor()
        sportmonks_stats = {}
        current_team_by_name = {}  # name_lower → current team_id
        sm_position_ids = {}       # name_lower → position_id (24=GK,25=DEF,26=MID,27=ATT)
        try:
            # 1. Load advanced stats (only players with stats)
            cursor.execute("""
                SELECT pi.name,
                       pi.team_id,
                       pi.position_id,
                       JSON_EXTRACT(psc.stats_json, '$.appearances'),
                       JSON_EXTRACT(psc.stats_json, '$.fouls_committed'),
                       JSON_EXTRACT(psc.stats_json, '$.tackles'),
                       JSON_EXTRACT(psc.stats_json, '$.interceptions'),
                       JSON_EXTRACT(psc.stats_json, '$.fouls_drawn'),
                       JSON_EXTRACT(psc.stats_json, '$.dribbles_attempts'),
                       JSON_EXTRACT(psc.stats_json, '$.aerials_won'),
                       JSON_EXTRACT(psc.stats_json, '$.minutes_played')
                FROM player_stats_cache psc
                JOIN player_info pi ON psc.player_id = pi.player_id
                -- l'ultima riga letta vince: stagione più recente, poi aggiornamento più recente
                ORDER BY psc.season_id ASC, psc.updated_at ASC
            """)
            for row in cursor.fetchall():
                name, current_tid, pos_id, apps, fouls_c, tack, inter, fouls_d, drib_att, aerials, mins = row
                if not name:
                    continue
                name_low = name.lower()
                if apps:
                    sportmonks_stats[name_low] = {
                        "appearances": int(apps),
                        "fouls_committed": int(fouls_c or 0),
                        "tackles": int(tack or 0),
                        "interceptions": int(inter or 0),
                        "fouls_drawn": int(fouls_d or 0),
                        "dribbles_attempts": int(drib_att or 0),
                        "aerials_won": int(aerials or 0),
                        "minutes_played": int(mins or 0),
                    }
                if current_tid:
                    current_team_by_name[name_low] = int(current_tid)
                if pos_id:
                    sm_position_ids[name_low] = str(int(pos_id))

            # 2. Load ALL players for team_id + position mapping (including those without stats — January transfers)
            cursor.execute("SELECT name, team_id, position_id FROM player_info WHERE name IS NOT NULL")
            for row in cursor.fetchall():
                name_low = row[0].lower()
                if name_low not in current_team_by_name and row[1]:
                    current_team_by_name[name_low] = int(row[1])
                if name_low not in sm_position_ids and row[2]:
                    sm_position_ids[name_low] = str(int(row[2]))
        except Exception as e:
            logger.warning("Sportmonks stats load error: %s", e)
        conn.close()

        # Build resolved name map with fuzzy matching
        resolved_names = {}
        for pid, data in players.items():
            fd_low = data["player"].lower()
            match = _fuzzy_name_match(fd_low, sportmonks_stats)
            if match:
                resolved_names[fd_low] = match

        # Chi è andato via (es. Leão al Galatasaray) non va mostrato con la squadra della
        # stagione scorsa: vale la rosa attuale di Sofascore; senza rose, chi quest'anno non
        # ha mai giocato né è stato convocato, dopo le prime giornate.
        season_started = sum(1 for mid in cache if is_cur(mid)) >= 30

        result = {}
        for pid, data in players.items():
            tid = data.get("team_id")
            # Skip players without a team (can't assign to anyone)
            if tid is None:
                continue
            if not _still_in_team(data["player"], tid, pid, squads, seen_cur, season_started):
                continue
            p_name_lower = data["player"].lower()
            if p_name_lower == "?":
                continue  # Skip unnamed players

            # Use real apps if available, else fallback to team total
            sm_key = resolved_names.get(p_name_lower)
            sm = sportmonks_stats.get(sm_key) if sm_key else None

            # Fix mid-season transfers: use current team_id from Sportmonks DB
            if p_name_lower in current_team_by_name:
                team_lookup = p_name_lower
            else:
                team_lookup = _fuzzy_name_match(p_name_lower, current_team_by_name)
                if not team_lookup:
                    team_lookup = sm_key
            if team_lookup and team_lookup in current_team_by_name:
                real_tid = current_team_by_name[team_lookup]
                # Skip reassignment when DB team_id is from a different ID system
                # (e.g. Sofascore IDs >= 900_000 vs Football-Data IDs < 100_000)
                # e le squadre del DB possono essere della stagione scorsa: se il giocatore
                # compare nelle partite di quest'anno vale la squadra della cache.
                if real_tid != tid and real_tid < 900_000 and pid not in seen_cur:
                    logger.info(f"Transfer fix: {data['player']} team {tid} → {real_tid}")
                    data["team_id"] = real_tid
                    tid = real_tid

            # Invalidate stats if fuzzy match resolved to a different player (surname collision)
            if sm_key and team_lookup and sm_key != team_lookup:
                sm_team = current_team_by_name.get(sm_key)
                if sm_team and sm_team != tid:
                    logger.info(f"Stats mismatch: {data['player']} → SM '{sm_key}' (team {sm_team}) ≠ actual team {tid}, ignoring SM stats")
                    sm = None
                    sm_key = None

            total_team_matches = team_matches.get(tid, 1)
            # Presenze dalla cache (formazioni e cambi), divise per stagione: così
            # gialli e presenze vengono dallo stesso insieme di partite. Le presenze
            # del DB (Sofascore) possono essere di un'altra stagione.
            apps_set = data.get("appearances_set", set())
            apps_cur = sum(1 for mid in apps_set if is_cur(mid))
            apps_prev = len(apps_set) - apps_cur
            if apps_set:
                w = CardAnalyzer.PREV_SEASON_WEIGHT
                data["matches"] = apps_cur
                data["matches_prev"] = apps_prev
                data["matches_total"] = apps_cur + apps_prev
                denom = apps_cur + w * apps_prev
                data["matches_eff"] = denom
                data["yellows_per_match"] = ((data["yellows"] + w * data["yellows_prev"]) / denom) if denom > 0 else 0
            est_matches = None if apps_set else (sm["appearances"] if sm else None)

            # Fallback: count real appearances from appearances_set or FD cache
            if not est_matches:
                fd_apps = len(data.get("appearances_set", set()))
                if fd_apps == 0:
                    # Last resort: scan cache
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

            if not apps_set:
                data["matches"] = est_matches
                data["matches_prev"] = 0
                data["matches_total"] = est_matches
                data["matches_eff"] = est_matches
                data["yellows_per_match"] = data["yellows"] / est_matches if est_matches > 0 else 0
            est_matches = data["matches"]

            # ── NEW: Average card minute (#4) ──
            card_mins = data.get("card_minutes", [])
            data["avg_card_minute"] = round(sum(card_mins) / len(card_mins), 1) if card_mins else None

            # ── NEW: Recent form ratio (#6) ──
            # recent_yellows = yellows in last 8 matchdays
            # Compare to overall rate: if higher → hot streak
            recent_y = data.get("recent_yellows", 0)
            # Estimate recent appearances (last 8 matchdays ≈ 8 games max)
            recent_apps = min(est_matches, 8)
            if recent_apps >= 3 and est_matches > 0:
                recent_rate = recent_y / recent_apps
                overall_rate = data["yellows_per_match"]
                if overall_rate > 0:
                    data["recent_form_ratio"] = round(recent_rate / overall_rate, 2)
                else:
                    # Player has 0 overall yellows but got one recently
                    data["recent_form_ratio"] = 2.0 if recent_y > 0 else 1.0
            else:
                data["recent_form_ratio"] = 1.0

            # ── NEW: Red card aggression flag (#7) ──
            data["reds_season"] = data.get("reds", 0)
            data["has_red"] = data.get("reds", 0) > 0

            # Clean up temp fields
            data.pop("appearances_set", None)
            data.pop("card_minutes", None)
            data.pop("recent_yellows", None)
            data.pop("reds", None)

            # Attach advanced Sportmonks stats
            if sm and sm["appearances"] > 0:
                a = sm["appearances"]
                data["fouls_per_game"] = round(sm["fouls_committed"] / a, 2)
                data["tackles_per_game"] = round(sm["tackles"] / a, 2)
                data["interceptions_per_game"] = round(sm["interceptions"] / a, 2)
                data["fouls_drawn_per_game"] = round(sm["fouls_drawn"] / a, 2)
                data["dribbles_att_per_game"] = round(sm["dribbles_attempts"] / a, 2)
                data["aerials_per_game"] = round(sm["aerials_won"] / a, 2)
                mins = sm.get("minutes_played", 0)
                if mins > 0 and a > 0:
                    avg_mins = mins / a
                    data["avg_minutes"] = round(avg_mins, 1)
                    data["minutes_ratio"] = round(min(avg_mins / 90.0, 1.0), 3)
                else:
                    data["avg_minutes"] = None
                    data["minutes_ratio"] = None
            else:
                data["fouls_per_game"] = None
                data["tackles_per_game"] = None
                data["interceptions_per_game"] = None
                data["fouls_drawn_per_game"] = None
                data["dribbles_att_per_game"] = None
                data["aerials_per_game"] = None
                data["avg_minutes"] = None
                data["minutes_ratio"] = None

            # Attach Sportmonks position_id for role boost
            pos_key = p_name_lower if p_name_lower in sm_position_ids else (team_lookup if team_lookup and team_lookup in sm_position_ids else sm_key)
            data["sm_position_id"] = sm_position_ids.get(pos_key) if pos_key else None

            result[pid] = data

        return result

    @staticmethod
    def _build_h2h_card_stats(cache: dict, home_id: int, away_id: int) -> dict:
        """Build per-player card stats from head-to-head matches only (#3).

        Returns {player_id: {"h2h_yellows": N, "h2h_matches": N}} for players
        who appeared in previous encounters between these two teams.
        """
        h2h: dict[int, dict] = {}
        for mid, detail in cache.items():
            hid = detail.get("home_id")
            aid = detail.get("away_id")
            # Match must be between these two teams (either direction)
            if not ({hid, aid} == {home_id, away_id}):
                continue
            # Count appearances
            for pid in detail.get("lineup_ids", []):
                if pid not in h2h:
                    h2h[pid] = {"h2h_yellows": 0, "h2h_matches": 0}
                h2h[pid]["h2h_matches"] += 1
            for sub in detail.get("substitutions", []):
                pid = sub.get("player_in_id")
                if pid and pid not in h2h:
                    h2h[pid] = {"h2h_yellows": 0, "h2h_matches": 0}
                if pid:
                    h2h[pid]["h2h_matches"] += 1
            # Count yellows
            for card in detail.get("cards", []):
                if card.get("card") == "YELLOW":
                    pid = card.get("player_id")
                    if pid:
                        if pid not in h2h:
                            h2h[pid] = {"h2h_yellows": 0, "h2h_matches": 0}
                        h2h[pid]["h2h_yellows"] += 1
        return h2h

    @staticmethod
    def _compute_team_fatigue(cache: dict, team_id: int, current_matchday: int,
                              current_ids: set = None) -> dict:
        """Estimate team fatigue from cache fixture density (#9).

        Counts matches in the last 3 matchdays OF THE CURRENT SEASON (prima
        contava anche le giornate con lo stesso numero della stagione scorsa:
        6 partite invece di 3, ×1,12 a quasi tutte le squadre).
        3 partite in 3 giornate è il calendario normale → 1,0.
        Returns {"matches_recent": N, "fatigue_mult": float}.
        """
        if current_matchday <= 0:
            return {"matches_recent": 0, "fatigue_mult": 1.0}
        count = 0
        for mid, detail in cache.items():
            if current_ids is not None and str(mid) not in current_ids:
                continue
            md = detail.get("matchday") or 0
            if md < current_matchday - 2:  # last 3 matchdays
                continue
            if md > current_matchday:
                continue
            if detail.get("home_id") == team_id or detail.get("away_id") == team_id:
                count += 1
        # 3 matches in 3 matchdays is normal (1/md)
        # 4+ means cup fixtures squeezed in, or double fixtures
        if count >= 5:
            return {"matches_recent": count, "fatigue_mult": 1.12}
        elif count >= 4:
            return {"matches_recent": count, "fatigue_mult": 1.05}
        return {"matches_recent": count, "fatigue_mult": 1.0}

    @staticmethod
    def _build_player_referee_cross(cache: dict) -> dict:
        """Build player×referee yellow card cross-stats (#1 ALTO).

        Returns {(referee_name, player_id): {"yellows": N, "matches": N, "rate": float}}
        Only for pairs where the player appeared in a match directed by that referee.
        """
        # Count appearances per referee×player
        ref_player_apps: dict[tuple, int] = {}
        ref_player_yellows: dict[tuple, int] = {}

        for mid, detail in cache.items():
            ref = detail.get("referee")
            if not ref:
                continue
            # Track appearances from lineups
            for pid in detail.get("lineup_ids", []):
                if pid is None:
                    continue
                key = (ref, pid)
                ref_player_apps[key] = ref_player_apps.get(key, 0) + 1
            # Track appearances from subs in
            for sub in detail.get("substitutions", []):
                pid = sub.get("player_in_id")
                if pid is None:
                    continue
                key = (ref, pid)
                ref_player_apps[key] = ref_player_apps.get(key, 0) + 1
            # Count yellows
            for card in detail.get("cards", []):
                if card.get("card") == "YELLOW":
                    pid = card.get("player_id")
                    if pid is None:
                        continue
                    key = (ref, pid)
                    ref_player_yellows[key] = ref_player_yellows.get(key, 0) + 1

        result = {}
        for key, apps in ref_player_apps.items():
            if apps < 2:
                continue  # Need at least 2 meetings for signal
            yellows = ref_player_yellows.get(key, 0)
            result[key] = {
                "yellows": yellows,
                "matches": apps,
                "rate": round(yellows / apps, 3) if apps > 0 else 0,
            }
        return result

    @staticmethod
    def _build_referee_card_stats(cache: dict) -> dict:
        """Build per-referee yellow card stats."""
        refs: dict[str, dict] = {}
        for detail in cache.values():
            ref = detail.get("referee")
            if not ref:
                continue
            if ref not in refs:
                refs[ref] = {"matches": 0, "yellows": 0}
            refs[ref]["matches"] += 1
            for card in detail.get("cards", []):
                if card.get("card") == "YELLOW":
                    refs[ref]["yellows"] += 1

        for ref, data in refs.items():
            data["cards_per_match"] = data["yellows"] / data["matches"] if data["matches"] > 0 else 0

        return refs

    @staticmethod
    def _get_team_players(player_stats: dict, team_id: int) -> list[dict]:
        """Get all players for a team sorted by card rate."""
        players = [p for p in player_stats.values() if p["team_id"] == team_id]
        players.sort(key=lambda x: x["yellows_per_match"], reverse=True)
        return players
