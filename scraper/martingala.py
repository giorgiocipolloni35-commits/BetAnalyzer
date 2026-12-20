"""
Martingala Pareggi — pareggi di ogni squadra e probabilità di pareggio delle prossime partite.

Per ogni squadra: pareggi (totali, casa, trasferta), forma, classifica, partite senza pareggio
(solo informazione) e la TENDENZA, cioè i pareggi attesi da qui in avanti calcolati sulle stagioni
passate (logic/draws_history.py).

Cosa dicono 25 anni di partite (tools/studio_cartellini/fd_pareggi*.py):
- l'"astinenza" non rende il pareggio più probabile: con 15+ partite senza X sommate tra le due
  squadre i pareggi sono il 21,8% contro una media del 25,1% (chi non pareggia vince o perde netto);
- i pareggi dell'andata dicono pochissimo sul ritorno (5% dello scarto, contro metà per le ultime 5 stagioni);
- per una partita contano le quote dei bookmaker (di gran lunga) e, senza quote, la tendenza delle
  due squadre e quanto sono vicine in classifica.
"""

import json
import os
import logging
from collections import defaultdict

from scraper.standings import load_standings
from logic.draws_history import team_row, league_avg as league_hist_avg

# Campionati con lo storico dei pareggi (logic/pareggi_storico.json)
HISTORY_CODES = {"SA", "PL", "PD", "BL1", "FL1", "DED", "PPL", "ELC"}
# Probabilità di pareggio senza quote: media del campionato + tendenze delle due squadre (già pesate,
# stagione in corso compresa) - squadre lontane in classifica. Pesi imparati 1999-2014, provati
# 2015-2026 (28.958 partite): +0,46% contro la sola media; le quote dei bookmaker fanno +1,56% e
# quando ci sono si usano quelle.
W_TREND, W_GAP = 1.0, 0.02

logger = logging.getLogger(__name__)

LEAGUE_CODES = {
    "italy_serie_a": "SA",
    "england_premier_league": "PL",
    "spain_la_liga": "PD",
    "germany_bundesliga": "BL1",
    "france_ligue_1": "FL1",
    "netherlands_eredivisie": "DED",
    "champions_league": "CL",
    "england_championship": "ELC",
    "portugal_primeira_liga": "PPL",
    "brazil_serie_a": "BSA",
}

LEAGUE_NAMES = {
    "SA": "Serie A", "PL": "Premier League", "PD": "La Liga",
    "BL1": "Bundesliga", "FL1": "Ligue 1", "DED": "Eredivisie",
    "CL": "Champions League", "ELC": "Championship",
    "PPL": "Primeira Liga", "BSA": "Brasileirao",
}


def _load_cache(league_code: str) -> dict:
    path = f"data/penalties/{league_code}_matches.json"
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        return json.load(f)


def _zone(position: int, total_teams: int) -> str:
    """Classify position into zone: TOP / MID / LOW."""
    # Top ~30%, Bottom ~30%, Middle rest
    top_cutoff = max(3, round(total_teams * 0.3))
    low_cutoff = total_teams - max(3, round(total_teams * 0.3))
    if position <= top_cutoff:
        return "TOP"
    elif position > low_cutoff:
        return "LOW"
    return "MID"


def _zone_label(zone: str) -> str:
    return {"TOP": "Alta", "MID": "Media", "LOW": "Bassa"}.get(zone, zone)


def analyze_martingala(league_key: str) -> dict:
    """Build martingala draw analysis for a league (or all leagues)."""
    if league_key == "all":
        return _analyze_all_leagues()

    code = LEAGUE_CODES.get(league_key)
    if not code:
        return {"success": False, "error": f"Campionato sconosciuto: {league_key}"}

    from scraper.penalties import current_season_only
    # Solo stagione in corso: due stagioni ordinate per giornata si sovrapponevano
    cache = current_season_only(_load_cache(code), code)
    if not cache:
        return {"success": False, "error": "Cache non disponibile. Lancia il precache."}

    league_name = LEAGUE_NAMES.get(code, league_key)
    standings = load_standings(code)
    if not standings:
        # Senza posizioni tutte finirebbero in zona "Bassa" e il punteggio sarebbe sbagliato
        return {"success": False, "error": "Classifica non disponibile al momento, riprova tra un minuto."}
    team_names = {tid: info["name"] for tid, info in standings.items()}
    team_positions = {tid: info["position"] for tid, info in standings.items()}
    total_teams_in_league = len(standings) or 20

    # ── Build per-team match history ──
    teams = defaultdict(list)

    for mid, d in cache.items():
        matchday = d.get("matchday") or 0
        if matchday == 0:
            continue

        score = d.get("score") or {}
        winner = score.get("winner", "")
        ft = score.get("fullTime") or {}
        ft_home = ft.get("home") or 0
        ft_away = ft.get("away") or 0

        home_id = d.get("home_id")
        away_id = d.get("away_id")

        if home_id:
            teams[home_id].append({
                "matchday": matchday,
                "label": d.get("matchday_label") or matchday,
                "is_home": True,
                "opponent_id": away_id,
                "result": "D" if winner == "DRAW" else ("W" if winner == "HOME_TEAM" else "L"),
                "ft_home": ft_home,
                "ft_away": ft_away,
                "score_str": f"{ft_home}-{ft_away}",
            })

        if away_id:
            teams[away_id].append({
                "matchday": matchday,
                "label": d.get("matchday_label") or matchday,
                "is_home": False,
                "opponent_id": home_id,
                "result": "D" if winner == "DRAW" else ("W" if winner == "AWAY_TEAM" else "L"),
                "ft_home": ft_home,
                "ft_away": ft_away,
                "score_str": f"{ft_home}-{ft_away}",
            })

    if not teams:
        return {"success": False, "error": "Nessun dato disponibile."}

    # ── Compute draw% by matchup type ──
    matchup_stats = defaultdict(lambda: {"total": 0, "draws": 0})

    for mid, d in cache.items():
        score = d.get("score") or {}
        winner = score.get("winner", "")
        hid = d.get("home_id")
        aid = d.get("away_id")
        if hid not in team_positions or aid not in team_positions:
            continue

        hz = _zone(team_positions[hid], total_teams_in_league)
        az = _zone(team_positions[aid], total_teams_in_league)
        # Normalize key (sorted so TOP vs LOW = LOW vs TOP)
        key = " vs ".join(sorted([hz, az]))
        matchup_stats[key]["total"] += 1
        if winner == "DRAW":
            matchup_stats[key]["draws"] += 1

    matchup_draw_pct = {}
    for key, ms in matchup_stats.items():
        if ms["total"] >= 5:
            matchup_draw_pct[key] = round(ms["draws"] / ms["total"] * 100, 1)

    # ── Analyze each team ──
    result = []
    for team_id, matches in teams.items():
        matches.sort(key=lambda x: x["matchday"])
        team_name = team_names.get(team_id, f"Team {team_id}")
        position = team_positions.get(team_id, 99)
        zone = _zone(position, total_teams_in_league)

        total = len(matches)
        if total < 5:
            continue

        draws_total = sum(1 for m in matches if m["result"] == "D")
        draws_home = sum(1 for m in matches if m["result"] == "D" and m["is_home"])
        draws_away = sum(1 for m in matches if m["result"] == "D" and not m["is_home"])
        home_matches = sum(1 for m in matches if m["is_home"])
        away_matches = sum(1 for m in matches if not m["is_home"])

        draw_pct = round(draws_total / total * 100, 1)
        draw_pct_home = round(draws_home / max(home_matches, 1) * 100, 1)
        draw_pct_away = round(draws_away / max(away_matches, 1) * 100, 1)

        # ── Droughts ──
        droughts = []
        current_drought = 0
        draw_matchdays = []
        draw_games = []  # quale partita della squadra (1ª, 2ª, ...) è finita in pareggio

        for game, m in enumerate(matches, 1):
            if m["result"] == "D":
                if current_drought > 0:
                    droughts.append(current_drought)
                current_drought = 0
                draw_matchdays.append(m["label"])
                draw_games.append(game)
            else:
                current_drought += 1

        max_drought = max(droughts + [current_drought]) if droughts or current_drought > 0 else 0

        # Partite in media fra un pareggio e l'altro
        if draws_total >= 2:
            intervals = [draw_games[i] - draw_games[i - 1]
                         for i in range(1, len(draw_games))]
            avg_between = round(sum(intervals) / len(intervals), 1) if intervals else round(total / max(draws_total, 1), 1)
        elif draws_total == 1:
            avg_between = float(total)
        else:
            avg_between = float(total)

        # ── Draw% per opponent zone ──
        draw_by_opp_zone = {"TOP": {"total": 0, "draws": 0},
                            "MID": {"total": 0, "draws": 0},
                            "LOW": {"total": 0, "draws": 0}}
        for m in matches:
            opp_pos = team_positions.get(m["opponent_id"], 99)
            opp_zone = _zone(opp_pos, total_teams_in_league)
            draw_by_opp_zone[opp_zone]["total"] += 1
            if m["result"] == "D":
                draw_by_opp_zone[opp_zone]["draws"] += 1

        draw_pct_vs = {}
        for z, zs in draw_by_opp_zone.items():
            if zs["total"] >= 3:
                draw_pct_vs[z] = round(zs["draws"] / zs["total"] * 100, 1)

        # ── Tendenza: stagioni passate in questo campionato, più un 5% della stagione in corso ──
        hist = team_row(code, team_name, draws_total, total) if code in HISTORY_CODES else None
        trend = hist["trend_pct"] if hist else None
        league_hist = hist["league_pct"] if hist else None
        if trend is None or not hist.get("five_seasons"):
            status, status_label = "nodata", "SENZA STORICO"
        elif trend >= league_hist + 1.0:
            status, status_label = "high", "PAREGGIONA"
        elif trend <= league_hist - 1.0:
            status, status_label = "low", "POCHI PAREGGI"
        else:
            status, status_label = "normal", "NELLA MEDIA"

        # ── Recent form (last 10) ──
        recent = matches[-10:]
        form = []
        for m in recent:
            opp_pos = team_positions.get(m["opponent_id"], 99)
            form.append({
                "matchday": m["label"],
                "result": m["result"],
                "is_home": m["is_home"],
                "score": m["score_str"],
                "opponent_id": m["opponent_id"],
                "opponent": team_names.get(m["opponent_id"], "?"),
                "opponent_pos": opp_pos,
                "opponent_zone": _zone(opp_pos, total_teams_in_league),
            })

        points = sum(3 if m["result"] == "W" else 1 if m["result"] == "D" else 0 for m in matches)

        # Draw scores distribution
        draw_scores = defaultdict(int)
        for m in matches:
            if m["result"] == "D":
                draw_scores[m["score_str"]] += 1

        entry = {
            "league_code": code,
            "league_now_pct": None,
            "team_id": team_id,
            "team": team_name,
            "position": position,
            "zone": zone,
            "zone_label": _zone_label(zone),
            "matches": total,
            "draws": draws_total,
            "draw_pct": draw_pct,
            "draw_pct_home": draw_pct_home,
            "draw_pct_away": draw_pct_away,
            "home_matches": home_matches,
            "away_matches": away_matches,
            "draws_home": draws_home,
            "draws_away": draws_away,
            "drought": current_drought,
            "avg_between": avg_between,
            "max_drought": max_drought,
            "status": status,
            "status_label": status_label,
            "trend_pct": trend,
            "league_hist_pct": league_hist,
            "trend_dev": round((trend - league_hist) / 100, 4) if trend is not None else 0.0,
            "five_pct": hist["five_pct"] if hist else None,
            "last_pct": hist["last_pct"] if hist else None,
            "all_pct": hist["all_pct"] if hist else None,
            "ppg": round(points / total, 3),
            "form": form,
            "draw_scores": dict(sorted(draw_scores.items(),
                                       key=lambda x: x[1], reverse=True)),
            "draw_matchdays": draw_matchdays,
            "last_draw_md": draw_matchdays[-1] if draw_matchdays else 0,
            "last_matchday": matches[-1]["label"] if matches else 0,
            "draw_pct_vs": draw_pct_vs,  # {TOP: 15.0, MID: 35.0, LOW: 42.0}
        }
        result.append(entry)

    # Dalla tendenza più alta; senza storico in fondo, per pareggi di quest'anno
    result.sort(key=lambda x: (x["trend_pct"] is None, -(x["trend_pct"] or 0), -x["draw_pct"]))

    # League averages
    total_matches = sum(t["matches"] for t in result)
    total_draws_all = sum(t["draws"] for t in result)
    league_draw_pct = round(total_draws_all / max(total_matches, 1) * 100, 1)
    avg_drought = round(sum(t["drought"] for t in result) / max(len(result), 1), 1)

    # ── Prossime partite, dalla più probabile per il pareggio ──
    hot_matchups = _find_hot_matchups(result, league_hist_avg(code))

    return {
        "success": True,
        "league": league_name,
        "league_code": code,
        "teams_count": len(result),
        "league_draw_pct": league_draw_pct,
        "avg_drought": avg_drought,
        "matchup_draw_pct": matchup_draw_pct,  # {"LOW vs LOW": 44.8, ...}
        "hot_matchups": hot_matchups,
        "data": result,
    }


def _analyze_all_leagues() -> dict:
    """Merge martingala data across all leagues, return top opportunities."""
    all_data = []
    all_matchups = defaultdict(lambda: {"total": 0, "draws": 0})
    leagues_loaded = []
    missing = []

    for league_key, code in LEAGUE_CODES.items():
        if code == "CL":
            continue  # Skip CL — no stable standings for zone logic
        r = analyze_martingala(league_key)
        if not r.get("success"):
            missing.append(LEAGUE_NAMES.get(code, code))
            continue
        league_name = r["league"]
        leagues_loaded.append(league_name)

        # Tag each team with its league
        for t in r["data"]:
            t["league_name"] = league_name
            t["league_flag"] = {
                "SA": "🇮🇹", "PL": "🏴󠁧󠁢󠁥󠁮󠁧󠁿", "PD": "🇪🇸", "BL1": "🇩🇪",
                "FL1": "🇫🇷", "DED": "🇳🇱", "ELC": "🏴󠁧󠁢󠁥󠁮󠁧󠁿", "PPL": "🇵🇹", "BSA": "🇧🇷",
            }.get(code, "")
            all_data.append(t)

        # Merge matchup stats
        for key, pct in r.get("matchup_draw_pct", {}).items():
            # We can't merge percentages directly, but for the global view
            # we just show per-league matchup data isn't meaningful — skip
            pass

    if not all_data:
        return {"success": False, "error": "Dati non disponibili al momento, riprova tra un minuto."}

    all_data.sort(key=lambda x: (x["trend_pct"] is None, -(x["trend_pct"] or 0), -x["draw_pct"]))

    total_matches = sum(t["matches"] for t in all_data)
    total_draws = sum(t["draws"] for t in all_data)
    league_draw_pct = round(total_draws / max(total_matches, 1) * 100, 1)
    avg_drought = round(sum(t["drought"] for t in all_data) / max(len(all_data), 1), 1)

    return {
        "success": True,
        "league": "Tutti i campionati",
        "league_code": "ALL",
        "teams_count": len(all_data),
        "league_draw_pct": league_draw_pct,
        "avg_drought": avg_drought,
        "matchup_draw_pct": {},
        "hot_matchups": _find_hot_matchups(all_data, None),
        "leagues_loaded": leagues_loaded,
        "missing": missing,
        "data": all_data,
    }


def _load_upcoming_matches() -> list:
    """Load upcoming matches (next 14 days) from fixture cache + Football-Data."""
    from datetime import datetime, timedelta

    matches = []
    now = datetime.now()
    cutoff = now + timedelta(days=14)

    # 1. Fixture cache (sportmonks_matches.json — ora contiene fixture FD)
    try:
        path = "cache/sportmonks_matches.json"
        if os.path.exists(path):
            with open(path) as f:
                cached = json.load(f)
            for m in cached:
                ct = m.get("commence_time", "")
                if ct:
                    try:
                        dt = datetime.fromisoformat(ct.replace("Z", "+00:00")).replace(tzinfo=None)
                        if now <= dt <= cutoff:
                            matches.append(m)
                    except (ValueError, TypeError):
                        pass
    except Exception:
        pass

    # 2. Football-Data per leghe extra (BSA, etc.)
    try:
        api_key = os.environ.get("FOOTBALL_DATA_API_KEY")
        if not api_key:
            return matches

        # Tutte le leghe ora usano FD — fetch solo se cache vuota o per BSA
        fd_codes = ["BSA"]
        import requests
        for code in fd_codes:
            date_from = now.strftime("%Y-%m-%d")
            date_to = cutoff.strftime("%Y-%m-%d")
            resp = requests.get(
                f"https://api.football-data.org/v4/competitions/{code}/matches",
                headers={"X-Auth-Token": api_key},
                params={"status": "SCHEDULED,TIMED", "dateFrom": date_from, "dateTo": date_to},
                timeout=10,
            )
            if resp.status_code != 200:
                continue
            for m in resp.json().get("matches", []):
                matches.append({
                    "home_team": m.get("homeTeam", {}).get("name", ""),
                    "away_team": m.get("awayTeam", {}).get("name", ""),
                    "commence_time": m.get("utcDate", ""),
                })
    except Exception as e:
        logger.warning("FD upcoming matches fallback error: %s", e)

    return matches


def _fuzzy_match_name(sm_name: str, fd_name: str) -> bool:
    """Check if a Sportmonks short name matches an FD full name.

    Examples: 'Arsenal' matches 'Arsenal FC',
              'Juventus' matches 'Juventus FC',
              'Brighton & Hove Albion' matches 'Brighton & Hove Albion FC',
              'Napoli' matches 'SSC Napoli'.
    """
    sm = sm_name.lower().strip()
    fd = fd_name.lower().strip()
    if sm == fd:
        return True
    # SM name contained in FD name or vice versa
    if sm in fd or fd in sm:
        return True
    # Try matching significant words (skip FC, SC, SS, AC, etc.)
    skip = {"fc", "sc", "ss", "ssc", "ac", "acf", "us", "as", "afc",
            "cf", "cd", "rc", "rcd", "sd", "ud", "ca", "se", "sv",
            "1909", "1913", "1907", "1899", "1893", "1904", "calcio",
            "club", "de", "da", "do", "1846"}
    sm_words = {w for w in sm.split() if w not in skip and len(w) > 2}
    fd_words = {w for w in fd.split() if w not in skip and len(w) > 2}
    if sm_words and fd_words:
        overlap = sm_words & fd_words
        if overlap and len(overlap) >= min(len(sm_words), len(fd_words)):
            return True
    return False


def _draw_prob_from_odds(odds_list):
    """Probabilità del pareggio dalle quote 1X2 (media dei bookmaker, tolto il margine)."""
    ps = []
    for o in odds_list or []:
        h, d, a = o.get("home"), o.get("draw"), o.get("away")
        if h and d and a and min(h, d, a) > 1:
            s = 1 / h + 1 / d + 1 / a
            ps.append(((1 / d) / s, d))
    if not ps:
        return None, None
    return sum(p for p, _ in ps) / len(ps), max(d for _, d in ps)


def _find_hot_matchups(teams_data: list, league_avg_hint=None) -> list:
    """Prossime partite (14 giorni) dalla più probabile alla meno probabile per il pareggio."""
    upcoming = _load_upcoming_matches()
    if not upcoming:
        return []
    out, seen = [], set()
    for match in sorted(upcoming, key=lambda m: m.get("commence_time", "")):
        home_name, away_name = match.get("home_team", ""), match.get("away_team", "")
        home = next((t for t in teams_data if _fuzzy_match_name(home_name, t["team"])), None)
        away = next((t for t in teams_data if _fuzzy_match_name(away_name, t["team"])), None)
        if not home or not away or home is away or home.get("league_code") != away.get("league_code"):
            continue
        pair = (home["team"], away["team"])
        if pair in seen:
            continue
        seen.add(pair)
        code = home.get("league_code")
        L = league_hist_avg(code) if code in HISTORY_CODES else None
        if L is None:
            L = league_avg_hint or 0.25
        p_odds, best_draw = _draw_prob_from_odds(match.get("odds"))
        p_model = L + W_TREND * (home["trend_dev"] + away["trend_dev"]) - W_GAP * abs(home["ppg"] - away["ppg"])
        p_model = min(max(p_model, 0.10), 0.45)
        p = p_odds if p_odds else p_model
        out.append({
            "home": home["team"], "away": away["team"],
            "home_flag": home.get("league_flag", ""), "league": home.get("league_name", ""),
            "date": match.get("commence_time", ""),
            "p_draw": round(100 * p, 1), "fair_odds": round(1 / p, 2),
            "source": "quote" if p_odds else "stima",
            "p_model": round(100 * p_model, 1),
            "best_draw_odds": best_draw,
            "league_pct": round(100 * L, 1),
            "home_trend": home["trend_pct"], "away_trend": away["trend_pct"],
            "home_draw_pct": home["draw_pct"], "away_draw_pct": away["draw_pct"],
            "home_pos": home["position"], "away_pos": away["position"],
        })
    out.sort(key=lambda x: -x["p_draw"])
    return out[:12]
