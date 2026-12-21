import os
import json
import logging
import sqlite3
import time
import requests
from datetime import datetime, timedelta, timezone
import pytz
from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()

# Configurazione logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    datefmt='%H:%M:%S'
)
logger = logging.getLogger(__name__)

LEAGUE_DISPLAY_NAMES = {
    "italy_serie_a": "Serie A",
    "england_premier_league": "Premier League",
    "spain_la_liga": "La Liga",
    "germany_bundesliga": "Bundesliga",
    "france_ligue_1": "Ligue 1",
    "denmark_superliga": "Superliga",
    "scotland_premiership": "Premiership",
    "netherlands_eredivisie": "Eredivisie",
    "champions_league": "Champions League",
    "england_championship": "Championship",
    "portugal_primeira_liga": "Primeira Liga",
    "brazil_serie_a": "Brasileirao",
}

# Indirizzo del sito per i pulsanti dell'email
SITE_URL = os.getenv("SITE_URL", "http://ze17ld2j4oy8jnlgqsb34428.91.134.141.134.sslip.io")


class BetAnalyzerWorker:
    """Worker autonomo per monitoraggio formazioni e invio alert.

    Logica:
    1. Legge le impostazioni dal DB (worker_enabled, active_leagues, alert_email)
    2. Recupera i match delle prossime 24h per i campionati attivi (via Odds API)
    3. Per ogni match nella finestra 70→0 minuti prima del kickoff:
       - Controlla se le formazioni ufficiali sono disponibili su Sportmonks
       - Se le trova e l'alert non è già stato inviato → genera analisi AI + invia email
       - Se non le trova → riprova al prossimo ciclo (ogni 5 min)
    4. Fuori dalla finestra (>45 min o partita iniziata) → skip
    """

    # Finestra di monitoraggio formazioni (minuti prima del kickoff)
    LINEUP_WINDOW_START = 45   # inizia a cercare formazioni 45 min prima (formazioni più affidabili)
    LINEUP_WINDOW_END = 0      # smette quando la partita inizia
    CHECK_INTERVAL = 300       # secondi tra un ciclo e l'altro (5 min)

    def __init__(self):
        from scraper.penalties import PenaltyAnalyzer
        from scraper.sportmonks import SportmonksClient
        from logic.notifications import EmailService

        self.pa = PenaltyAnalyzer(os.getenv("FOOTBALL_DATA_API_KEY"))
        self.sm = SportmonksClient()  # Usa FD internamente
        self.mail = EmailService()
        self.db_path = "data/betanalyzer.db"

    # ------------------------------------------------------------------ #
    #  Impostazioni dal DB (lette OGNI ciclo, non cachate)
    # ------------------------------------------------------------------ #

    def _get_worker_setting(self, key, default=""):
        try:
            conn = sqlite3.connect(self.db_path, timeout=30)
            cursor = conn.cursor()
            cursor.execute("SELECT value FROM worker_settings WHERE key = ?", (key,))
            row = cursor.fetchone()
            conn.close()
            return row[0] if row else default
        except:
            return default

    def _is_enabled(self):
        return self._get_worker_setting("worker_enabled", "off") == "on"

    def _get_alert_email(self):
        return self._get_worker_setting("alert_email", "giorgio.cipolloni@gmail.com")

    def _get_active_leagues(self):
        raw = self._get_worker_setting("active_leagues", "[]")
        try:
            leagues = json.loads(raw)
            return leagues if isinstance(leagues, list) else []
        except:
            return []

    # ------------------------------------------------------------------ #
    #  Smart Odds Rate Limiting (risparmio quota 500/mese)
    # ------------------------------------------------------------------ #

    _ODDS_FETCH_CACHE_KEY = "last_odds_fetch"

    def _should_fetch_odds(self) -> bool:
        """Decide if we should fetch fresh odds or reuse cache.

        Strategy:
        - If matches today: every 2 hours
        - If matches tomorrow: every 4 hours
        - Otherwise: every 6 hours
        This uses ~8-12 requests/day instead of 288.
        """
        last_fetch_str = self._get_worker_setting(self._ODDS_FETCH_CACHE_KEY, "")
        if not last_fetch_str:
            return True  # First time, always fetch

        try:
            last_fetch = datetime.fromisoformat(last_fetch_str)
        except (ValueError, TypeError):
            return True

        now = datetime.now(timezone.utc)
        hours_since = (now - last_fetch).total_seconds() / 3600

        # Check if there are matches today
        today_str = now.strftime("%Y-%m-%d")
        tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")

        # Read cached odds to check match dates
        cached = self._load_cached_odds()
        has_today = any(getattr(m, 'commence_time', '')[:10] == today_str for m in (cached or []))
        has_tomorrow = any(getattr(m, 'commence_time', '')[:10] == tomorrow for m in (cached or []))

        if has_today:
            interval = 2  # Match day: ogni 2 ore
        elif has_tomorrow:
            interval = 4  # Day before: ogni 4 ore
        else:
            interval = 6  # No imminent matches: ogni 6 ore

        if hours_since >= interval:
            logger.info(f"📊 Odds fetch: {hours_since:.1f}h dall'ultimo (intervallo: {interval}h) → FETCH")
            return True
        else:
            logger.debug(f"📊 Odds fetch: {hours_since:.1f}h dall'ultimo (intervallo: {interval}h) → SKIP")
            return False

    def _save_odds_fetch_time(self):
        """Record when we last fetched odds."""
        now = datetime.now(timezone.utc).isoformat()
        try:
            conn = sqlite3.connect(self.db_path, timeout=30)
            conn.execute(
                "INSERT OR REPLACE INTO worker_settings (key, value) VALUES (?, ?)",
                (self._ODDS_FETCH_CACHE_KEY, now)
            )
            conn.commit()
            conn.close()
        except Exception as e:
            logger.warning(f"Error saving odds fetch time: {e}")

    def _load_cached_odds(self):
        """Load odds from cache files (already saved by OddsAPIClient)."""
        try:
            from scraper.odds_api import OddsAPIClient, LEAGUES, CACHE_DIR
            active = self._get_active_leagues()
            all_matches = []
            for key in active:
                if key not in LEAGUES:
                    continue
                sport_key, league_name = LEAGUES[key]
                cache_file = CACHE_DIR / f"{sport_key}.json"
                if cache_file.exists():
                    import json as _json
                    with open(cache_file) as f:
                        payload = _json.load(f)
                    # OddsAPIClient cache format: {"ts": ..., "data": [...]}
                    dummy = OddsAPIClient("dummy")
                    matches = dummy._parse_response(payload.get("data", []), league_name)
                    all_matches.extend(matches)
            return all_matches if all_matches else None
        except Exception as e:
            logger.debug(f"Cached odds load error: {e}")
            return None

    # ------------------------------------------------------------------ #
    #  Recupero match imminenti (prossime 24h, solo campionati attivi)
    # ------------------------------------------------------------------ #

    def get_upcoming_matches(self):
        """Recupera match nelle prossime 24h per i campionati attivi.
        Prova prima Sportmonks, poi Odds API come fallback."""
        active_leagues = self._get_active_leagues()
        if not active_leagues:
            logger.info("⏸️  Nessun campionato attivo configurato")
            return []

        raw_matches = []

        # 1. Fixture da Football-Data.org (via SportmonksClient drop-in)
        fd_key = os.getenv("FOOTBALL_DATA_API_KEY")
        if fd_key:
            try:
                from scraper.sportmonks import SportmonksClient
                sm_client = SportmonksClient()
                raw_matches = sm_client.get_all_matches(league_keys=active_leagues)
                if raw_matches:
                    logger.info(f"✅ FD Fixtures: {len(raw_matches)} match recuperati")
            except Exception as e:
                logger.warning(f"⚠️ FD Fixtures fallito: {e}")

        # 2. Fallback/arricchimento con Odds API (rotazione chiavi)
        #    SMART RATE LIMIT: per risparmiare quota (500/mese), fetch solo ogni N ore
        #    - Giorno match: ogni 2 ore (12 fetch/giorno)
        #    - Giorno prima: ogni 4 ore (6 fetch/giorno)
        #    - Oltre: ogni 6 ore (4 fetch/giorno)
        odds_keys = [v for k, v in sorted(os.environ.items())
                     if k.startswith("ODDS_API_KEY") and v]
        if odds_keys:
            from scraper.odds_api import OddsAPIClient
            odds_matches = None

            # Check if we should fetch odds this cycle
            should_fetch_odds = self._should_fetch_odds()

            if not should_fetch_odds:
                # Use cached odds from last fetch
                odds_matches = self._load_cached_odds()
                if odds_matches:
                    logger.debug(f"📦 Odds API: usando cache ({len(odds_matches)} match)")
            else:
                for idx, okey in enumerate(odds_keys):
                    try:
                        odds_client = OddsAPIClient(okey)
                        odds_matches = odds_client.get_all_matches(active_leagues)
                        quota = odds_client.get_quota_usage()
                        if odds_matches:
                            logger.info(f"✅ Odds API (key #{idx+1}): {len(odds_matches)} match "
                                        f"(remaining: {quota['remaining']})")
                            self._save_odds_fetch_time()
                            break
                        else:
                            logger.warning(f"⚠️ Odds API key #{idx+1}: nessun match "
                                           f"(remaining: {quota['remaining']})")
                    except Exception as e:
                        logger.warning(f"⚠️ Odds API key #{idx+1} fallita: {e}")

            if odds_matches:
                if raw_matches:
                    from scraper.hybrid import merge_odds_into_matches
                    merge_odds_into_matches(raw_matches, odds_matches)
                    logger.info(f"✅ Odds API: {len(odds_matches)} match merged")
                else:
                    raw_matches = odds_matches
                    logger.info(f"✅ Odds API (primaria): {len(odds_matches)} match")

        # 2b. Save odds snapshots for Line Movement tracking
        if raw_matches:
            try:
                from db.database import save_odds_snapshots_batch
                snapshots = []
                for m in raw_matches:
                    if not m.odds:
                        continue
                    match_key = f"{m.home_team}_vs_{m.away_team}_{m.commence_time[:10] if m.commence_time else 'unknown'}"
                    for bk in m.odds:
                        if bk.home and bk.draw and bk.away:
                            snapshots.append({
                                "match_key": match_key,
                                "home_team": m.home_team,
                                "away_team": m.away_team,
                                "league": m.league,
                                "match_date": m.commence_time[:10] if m.commence_time else "",
                                "bookmaker": bk.bookmaker,
                                "home_odds": bk.home,
                                "draw_odds": bk.draw,
                                "away_odds": bk.away,
                                "over25": bk.over25,
                                "under25": bk.under25,
                                "gg": bk.gg,
                                "ng": bk.ng,
                            })
                if snapshots:
                    save_odds_snapshots_batch(snapshots)
            except Exception as e:
                logger.warning(f"Odds snapshot save error: {e}")

        # 3. Fallback API-Football per match senza odds
        #    CACHE: scarica quote UNA VOLTA per data, non ad ogni ciclo (5 min)
        apifb_key = os.getenv("API_FOOTBALL_KEY", "")
        matches_no_odds = [m for m in raw_matches if not m.odds] if raw_matches else []
        if apifb_key and matches_no_odds:
            try:
                from scraper.api_football import merge_apifootball_odds
                today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

                # Solo date di OGGI (evita sprecare chiamate su date future fuori piano free)
                dates_seen = set()
                for m in matches_no_odds:
                    if m.commence_time:
                        try:
                            ct = m.commence_time.replace("Z", "+00:00")
                            md = datetime.fromisoformat(ct).strftime("%Y-%m-%d")
                            if md == today_str:  # Solo oggi!
                                dates_seen.add(md)
                        except Exception:
                            pass
                if not dates_seen:
                    dates_seen.add(today_str)

                # Cache: non richiamare se già scaricate in questo ciclo di vita
                if not hasattr(self, '_apifb_odds_cache'):
                    self._apifb_odds_cache = {}  # {date_str: timestamp}

                for d in sorted(dates_seen):
                    # Skip se già scaricate meno di 30 minuti fa
                    last_fetch = self._apifb_odds_cache.get(d, 0)
                    now_ts = datetime.now(timezone.utc).timestamp()
                    if now_ts - last_fetch < 1800:  # 30 min cache
                        logger.info(f"📦 API-Football odds per {d} in cache (skip)")
                        continue

                    enriched = merge_apifootball_odds(raw_matches, d, apifb_key)
                    self._apifb_odds_cache[d] = now_ts
                    if enriched:
                        logger.info(f"🏈 API-Football fallback: {enriched} match arricchiti con quote")
            except Exception as e:
                logger.warning(f"⚠️ API-Football fallback error: {e}")

        # 4. Football-Data.org fallback per campionati non coperti da OddsAPI
        fd_key = os.getenv("FOOTBALL_DATA_API_KEY", "")
        if fd_key:
            from scraper.sportmonks import SportmonksClient as _SM
            from scraper.odds_api import LEAGUES as _OL
            sm_map = _SM().league_map
            covered_leagues = set(sm_map.keys()) | set(_OL.keys())
            uncovered = [lk for lk in active_leagues if lk not in covered_leagues]

            if uncovered:
                from scraper.football_data import FootballDataClient, LEAGUE_CODES as FD_CODES
                from models.match import Match
                fd_client = FootballDataClient(fd_key)

                for lk in uncovered:
                    fd_code = FD_CODES.get(lk)
                    if not fd_code:
                        continue
                    try:
                        fd_now = datetime.now(timezone.utc)
                        date_from = fd_now.strftime("%Y-%m-%d")
                        date_to = (fd_now + timedelta(days=3)).strftime("%Y-%m-%d")
                        data = fd_client._get(
                            f"/competitions/{fd_code}/matches",
                            params={"dateFrom": date_from, "dateTo": date_to}
                        )
                        if data:
                            league_name = LEAGUE_DISPLAY_NAMES.get(lk, lk)
                            for fm in data.get("matches", []):
                                if fm.get("status") not in ("TIMED", "SCHEDULED"):
                                    continue
                                raw_matches.append(Match(
                                    id=str(fm.get("id", "")),
                                    home_team=fm["homeTeam"]["name"],
                                    away_team=fm["awayTeam"]["name"],
                                    league=league_name,
                                    commence_time=fm["utcDate"],
                                    matchday=fm.get("matchday"),
                                ))
                            fd_count = len([fm for fm in data.get("matches", [])
                                           if fm.get("status") in ("TIMED", "SCHEDULED")])
                            if fd_count:
                                logger.info(f"✅ Football-Data fallback: {fd_count} match {lk}")
                    except Exception as e:
                        logger.warning(f"⚠️ Football-Data fallback {lk}: {e}")

        if not raw_matches:
            logger.warning("❌ Nessuna sorgente ha restituito match")
            return []

        now = datetime.now(timezone.utc)
        upcoming = []

        for m in raw_matches:
            try:
                ct = m.commence_time.replace("Z", "+00:00")
                m_date = datetime.fromisoformat(ct)
                if m_date.tzinfo is None:
                    m_date = m_date.replace(tzinfo=timezone.utc)
                # Solo partite nelle prossime 24h (e non già iniziate da più di 2h)
                if (now - timedelta(hours=2)) < m_date < (now + timedelta(hours=24)):
                    lk = self._get_league_key(m.league)
                    match_odds = m.odds

                    # Sofascore odds fallback for leagues without Odds API
                    if not match_odds and lk in self.SOFASCORE_TOURNAMENTS:
                        match_odds = self._get_sofascore_odds(m.home_team, m.away_team, lk)

                    upcoming.append({
                        "match_id": m.id,
                        "home": m.home_team,
                        "away": m.away_team,
                        "league": m.league,
                        "match_date": m.commence_time,
                        "commence_time": m.commence_time,
                        "league_key": lk,
                        "kickoff_utc": m_date,
                        "odds": match_odds,
                    })
            except Exception:
                continue

        logger.info(f"📋 {len(upcoming)} match nelle prossime 24h per {active_leagues}")
        return upcoming

    def _get_league_key(self, league_name):
        mapping = {
            "Serie A": "italy_serie_a", "Premier League": "england_premier_league",
            "La Liga": "spain_la_liga", "Bundesliga": "germany_bundesliga",
            "Ligue 1": "france_ligue_1", "Eredivisie": "netherlands_eredivisie",
            "Champions League": "champions_league", "Championship": "england_championship",
            "Primeira Liga": "portugal_primeira_liga", "Superliga": "denmark_superliga",
            "Premiership": "scotland_premiership", "Brasileirao": "brazil_serie_a",
            "Campeonato Brasileiro Série A": "brazil_serie_a",
        }
        return mapping.get(league_name, "italy_serie_a")

    # ------------------------------------------------------------------ #
    #  Sofascore fallback per formazioni (campionati non coperti da SM)
    # ------------------------------------------------------------------ #

    # Sofascore unique tournament IDs
    SOFASCORE_TOURNAMENTS = {
        "brazil_serie_a": (325, 87678),  # (tournament_id, season_id 2025/26)
    }

    _SOFASCORE_HEADERS = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    }

    def _find_sofascore_event(self, home: str, away: str, league_key: str) -> int | None:
        """Find a Sofascore event ID by matching team names."""
        tourney = self.SOFASCORE_TOURNAMENTS.get(league_key)
        if not tourney:
            return None
        tournament_id, season_id = tourney
        for page_type in ("next/0", "last/0"):
            url = (f"https://www.sofascore.com/api/v1/unique-tournament/"
                   f"{tournament_id}/season/{season_id}/events/{page_type}")
            try:
                r = requests.get(url, headers=self._SOFASCORE_HEADERS, timeout=10)
                if r.status_code != 200:
                    continue
                for ev in r.json().get("events", []):
                    h_name = ev.get("homeTeam", {}).get("name", "")
                    a_name = ev.get("awayTeam", {}).get("name", "")
                    if (self._sofascore_name_match(home, h_name) and
                            self._sofascore_name_match(away, a_name)):
                        return ev.get("id")
            except Exception:
                continue
        return None

    def _get_sofascore_lineups(self, home: str, away: str, league_key: str, kickoff_utc=None) -> dict | None:
        """Formazioni UFFICIALI da Sofascore (via proxy) per tutti i campionati.

        Restituisce None finché Sofascore ha solo le formazioni probabili.
        """
        from scraper.penalties import LEAGUE_CODES
        from scraper.sofascore_details import find_upcoming_event, confirmed_lineups
        code = LEAGUE_CODES.get(league_key)
        if not code:
            return None
        try:
            kickoff_ts = kickoff_utc.timestamp() if hasattr(kickoff_utc, "timestamp") else None
            event_id = find_upcoming_event(code, home, away, kickoff_ts)
            if not event_id:
                logger.debug(f"Sofascore: match {home} vs {away} non trovato")
                return None
            data = confirmed_lineups(event_id)
            if not data:
                return None

            pos_map = {"G": "Goalkeeper", "D": "Defender", "M": "Midfielder", "F": "Forward"}

            def _parse_players(team_data, is_starter=True):
                players = []
                for p in team_data.get("players", []):
                    if bool(p.get("substitute")) != (not is_starter):
                        continue
                    pl = p.get("player", {})
                    players.append({
                        "name": pl.get("name", ""),
                        "id": pl.get("id"),
                        "number": pl.get("shirtNumber"),
                        "position": pos_map.get(pl.get("position", ""), pl.get("position", "")),
                    })
                return players

            home_data, away_data = data.get("home", {}), data.get("away", {})
            result = {
                "home": _parse_players(home_data, True),
                "away": _parse_players(away_data, True),
                "home_bench": _parse_players(home_data, False),
                "away_bench": _parse_players(away_data, False),
                "formation": {"home": home_data.get("formation"), "away": away_data.get("formation")},
            }
            logger.info(f"✅ Sofascore lineups ufficiali: {len(result['home'])}+{len(result['away'])} titolari, "
                        f"formation {result['formation']['home']} vs {result['formation']['away']}")
            return result
        except Exception as e:
            logger.warning(f"Sofascore lineup error: {e}")
            return None

    def _get_sofascore_odds(self, home: str, away: str, league_key: str) -> list:
        """Fetch odds from Sofascore for leagues without Odds API coverage.

        Returns list of BookmakerOdds compatible with the worker pipeline.
        Tries providers 1 (bet365), 5 (Sisal), 52, 73.
        """
        from models.match import BookmakerOdds
        event_id = self._find_sofascore_event(home, away, league_key)
        if not event_id:
            return []

        # Sofascore provider IDs → bookmaker names
        PROVIDERS = {1: "bet365", 5: "Sisal", 52: "Betfair", 73: "Pinnacle"}
        all_odds = []

        for pid, bk_name in PROVIDERS.items():
            try:
                r = requests.get(
                    f"https://www.sofascore.com/api/v1/event/{event_id}/odds/{pid}/all",
                    headers=self._SOFASCORE_HEADERS, timeout=8,
                )
                if r.status_code != 200:
                    continue
                markets = r.json().get("markets", [])
                if not markets:
                    continue

                home_odd = draw_odd = away_odd = None
                over25 = under25 = gg = ng = None

                for m in markets:
                    group = m.get("marketGroup", "")
                    period = m.get("marketPeriod", "")
                    choices = m.get("choices", [])

                    if group == "1X2" and "Full" in period:
                        for c in choices:
                            dec = self._frac_to_dec(c.get("fractionalValue", ""))
                            if c["name"] == "1":
                                home_odd = dec
                            elif c["name"] == "X":
                                draw_odd = dec
                            elif c["name"] == "2":
                                away_odd = dec

                    elif group == "Match goals" and "Full" in period:
                        # Find the 2.5 line (Over ~1.8-2.2, Under ~1.6-1.9)
                        if len(choices) == 2:
                            o = self._frac_to_dec(choices[0].get("fractionalValue", ""))
                            u = self._frac_to_dec(choices[1].get("fractionalValue", ""))
                            # The 2.5 line has odds roughly 1.7-2.2 range
                            if 1.5 < o < 2.5 and 1.5 < u < 2.5:
                                over25 = o
                                under25 = u

                    elif "Both teams" in group and "Full" in period:
                        for c in choices:
                            dec = self._frac_to_dec(c.get("fractionalValue", ""))
                            if c["name"] == "Yes":
                                gg = dec
                            elif c["name"] == "No":
                                ng = dec

                if home_odd and draw_odd and away_odd:
                    all_odds.append(BookmakerOdds(
                        bookmaker=bk_name,
                        home=home_odd,
                        draw=draw_odd,
                        away=away_odd,
                        over25=over25,
                        under25=under25,
                        gg=gg,
                        ng=ng,
                    ))

            except Exception as e:
                logger.debug(f"Sofascore odds provider {pid}: {e}")

        if all_odds:
            logger.info(f"📊 Sofascore odds: {len(all_odds)} bookmaker ({', '.join(o.bookmaker for o in all_odds)})")
        return all_odds

    @staticmethod
    def _frac_to_dec(frac: str) -> float | None:
        """Convert fractional odds (e.g. '91/100') to decimal (e.g. 1.91)."""
        if not frac:
            return None
        parts = frac.split("/")
        try:
            if len(parts) == 2:
                return round(int(parts[0]) / int(parts[1]) + 1, 2)
            return round(float(parts[0]) + 1, 2)
        except (ValueError, ZeroDivisionError):
            return None

    # Known aliases for tricky team names
    _TEAM_ALIASES = {
        "athletico": ["paranaense", "ca paranaense", "club athletico"],
        "paranaense": ["athletico"],
        "bragantino": ["red bull bragantino", "rb bragantino"],
        "atletico mineiro": ["clube atletico mineiro", "galo"],
        "vasco": ["vasco da gama", "cr vasco"],
        "flamengo": ["cr flamengo"],
        "remo": ["clube do remo"],
    }

    @staticmethod
    def _sofascore_name_match(our_name: str, ss_name: str) -> bool:
        """Fuzzy match team names between FD and Sofascore."""
        a = our_name.lower().replace("fc ", "").replace(" fc", "").replace("sc ", "").strip()
        b = ss_name.lower().replace("fc ", "").replace(" fc", "").replace("sc ", "").strip()
        # Direct containment
        if a in b or b in a:
            return True
        # Check aliases
        for key, aliases in BetAnalyzerWorker._TEAM_ALIASES.items():
            names = [key] + aliases
            a_match = any(n in a for n in names)
            b_match = any(n in b for n in names)
            if a_match and b_match:
                return True
        # Word overlap (at least 1 significant word matches)
        words_a = set(w for w in a.split() if len(w) > 3)
        words_b = set(w for w in b.split() if len(w) > 3)
        return len(words_a & words_b) >= 1

    def _is_in_lineup_window(self, kickoff_utc):
        """Controlla se siamo nella finestra 70→0 minuti prima del kickoff."""
        now = datetime.now(timezone.utc)
        minutes_to_kickoff = (kickoff_utc - now).total_seconds() / 60
        return self.LINEUP_WINDOW_END <= minutes_to_kickoff <= self.LINEUP_WINDOW_START

    def _save_lineup_cache(self, m_dict, lineups):
        """Salva le formazioni ufficiali in un file cache per cartellini/marcatori."""
        cache_path = os.path.join(os.path.dirname(self.db_path), "lineups_cache.json")
        try:
            # Leggi cache esistente
            cache = {}
            if os.path.exists(cache_path):
                with open(cache_path, "r") as f:
                    cache = json.load(f)

            # Chiave: "HomeTeam vs AwayTeam" normalizzata
            key = f"{m_dict['home']} vs {m_dict['away']}"

            # Nomi titolari e panchinari
            starters_home = [p["name"] for p in lineups.get("home", [])]
            starters_away = [p["name"] for p in lineups.get("away", [])]
            bench_home = [p["name"] for p in lineups.get("home_bench", [])]
            bench_away = [p["name"] for p in lineups.get("away_bench", [])]

            cache[key] = {
                "home_team": m_dict["home"],
                "away_team": m_dict["away"],
                "league_key": m_dict.get("league_key", ""),
                "starters_home": starters_home,
                "starters_away": starters_away,
                "bench_home": bench_home,
                "bench_away": bench_away,
                "formation_home": lineups.get("formation", {}).get("home"),
                "formation_away": lineups.get("formation", {}).get("away"),
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "kickoff": m_dict.get("kickoff_utc", "").isoformat() if hasattr(m_dict.get("kickoff_utc", ""), "isoformat") else str(m_dict.get("kickoff_utc", ""))
            }

            # Pulisci entries più vecchie di 24h
            cutoff = datetime.now(timezone.utc).isoformat()
            for k in list(cache.keys()):
                ts = cache[k].get("timestamp", "")
                if ts and ts < (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat():
                    del cache[k]

            with open(cache_path, "w") as f:
                json.dump(cache, f, indent=2, ensure_ascii=False)

            logger.info(f"💾 Lineup salvate in cache: {key} (T:{len(starters_home)}+{len(starters_away)}, P:{len(bench_home)}+{len(bench_away)})")
        except Exception as e:
            logger.error(f"Errore salvataggio lineup cache: {e}")

    def is_alert_sent(self, alert_id):
        conn = sqlite3.connect(self.db_path, timeout=30)
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM alerts_log WHERE match_id = ? AND status = ?", (alert_id, "SENT"))
        exists = cursor.fetchone()
        conn.close()
        return exists is not None

    def log_alert_sent(self, alert_id, home, away, league, date, rec, ai_prompt_json=None):
        conn = sqlite3.connect(self.db_path, timeout=30)
        cursor = conn.cursor()
        # Save in Italian timezone (CET/CEST) for display
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo("Europe/Rome")).strftime("%Y-%m-%dT%H:%M:%S")
        # Migrate: add ai_prompt_json column if missing
        try:
            cursor.execute("ALTER TABLE alerts_log ADD COLUMN ai_prompt_json TEXT")
        except sqlite3.OperationalError:
            pass  # column already exists
        cursor.execute("""
            INSERT INTO alerts_log (match_id, home_team, away_team, league, match_date, recommendation, sent_at, status, ai_prompt_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (alert_id, home, away, league, date, rec, now, "SENT", ai_prompt_json))
        conn.commit()
        conn.close()

    def _load_sportmonks_stats(self, team_name):
        """Load all player stats+ratings from Sportmonks DB for a team."""
        try:
            conn = sqlite3.connect(self.db_path, timeout=30)
            conn.row_factory = sqlite3.Row
            # Prova match diretto, poi parole chiave progressivamente
            rows = []
            # 1. Match diretto
            rows = conn.execute("""
                SELECT pi.name, psc.stats_json, psc.rating, pi.position_id
                FROM player_info pi
                JOIN player_stats_cache psc ON pi.player_id = psc.player_id AND pi.team_id = psc.team_id
                WHERE pi.team_name LIKE ?
                AND psc.season_id = (SELECT MAX(season_id) FROM player_stats_cache WHERE player_id = psc.player_id AND team_id = psc.team_id)
            """, (f"%{team_name}%",)).fetchall()
            # 2. Se nessun risultato, prova con ogni parola del nome (min 4 chars)
            if not rows:
                for word in team_name.split():
                    if len(word) >= 4 and word.lower() not in ["club", "real", "city", "united"]:
                        rows = conn.execute("""
                            SELECT pi.name, psc.stats_json, psc.rating, pi.position_id
                            FROM player_info pi
                            JOIN player_stats_cache psc ON pi.player_id = psc.player_id AND pi.team_id = psc.team_id
                            WHERE pi.team_name LIKE ?
                            AND psc.season_id = (SELECT MAX(season_id) FROM player_stats_cache WHERE player_id = psc.player_id AND team_id = psc.team_id)
                        """, (f"%{word}%",)).fetchall()
                        if rows:
                            break
            conn.close()
            result = {}
            for r in rows:
                result[r["name"].lower()] = {
                    "stats": json.loads(r["stats_json"]),
                    "rating": r["rating"] or 0,
                    "position_id": r["position_id"]
                }
            return result
        except Exception as e:
            logger.warning(f"Errore caricamento stats Sportmonks per {team_name}: {e}")
            return {}

    def _rating_of(self, team_name):
        """Funzione nome → voto medio di Sofascore (1-10), per i giocatori di una squadra."""
        from logic.match_report import find_player
        people = [{"name": n, "rating": d["rating"]} for n, d in self._load_sportmonks_stats(team_name).items()]

        def rating(name):
            p = find_player(name, people)
            return round(p["rating"] / 10, 1) if p and p["rating"] else None
        return rating

    def _collect_report(self, m_dict):
        """Tutti i dati della partita per l'email. Se una fonte non risponde manca solo la sua parte."""
        from logic import match_report as mr
        from scraper.penalties import LEAGUE_CODES
        from scraper.sportmonks import fd_team_id
        home, away, league_key = m_dict["home"], m_dict["away"], m_dict["league_key"]
        fd_key = os.getenv("FOOTBALL_DATA_API_KEY")
        code = LEAGUE_CODES.get(league_key)

        def part(label, fn, default=None):
            try:
                result = fn()
                return default if result is None else result
            except Exception as e:
                logger.warning(f"Email {home}-{away}, {label} non disponibile: {e}")
                return default

        official = self._get_sofascore_lineups(home, away, league_key, m_dict.get("kickoff_utc")) or {}
        starters = {s: official.get(s) or [] for s in ("home", "away")}
        bench = {s: official.get(f"{s}_bench") or [] for s in ("home", "away")}
        is_official = bool(starters["home"] and starters["away"])
        if not is_official:
            starters = bench = {"home": [], "away": []}

        standings = part("classifica", lambda: self.pa._get_standings(code), []) if code else []
        teams = {s["team_id"]: {"name": s["name"]} for s in standings if s.get("team_id")}
        ids = {"home": fd_team_id(home, teams), "away": fd_team_id(away, teams)}
        ids = {s: int(i) if i else None for s, i in ids.items()}
        if not (ids["home"] and ids["away"]):
            logger.warning(f"Squadre non riconosciute: {home}={ids['home']}, {away}={ids['away']}")

        def this_match(matches):
            """La partita fra queste due squadre nell'elenco di un analizzatore."""
            for m in matches or []:
                if "home_id" in m:
                    if (m["home_id"], m["away_id"]) == (ids["home"], ids["away"]):
                        return m
                elif (fd_team_id(m.get("home_team", ""), teams) == str(ids["home"])
                      and fd_team_id(m.get("away_team", ""), teams) == str(ids["away"])):
                    return m
            return {}

        known = bool(ids["home"] and ids["away"])

        def analyzer(label, make):
            return part(label, lambda: this_match(make().get("matches")), {}) if known else {}

        from scraper.cards import CardAnalyzer
        from scraper.scorers import ScorerAnalyzer
        from scraper.correct_score import CorrectScoreAnalyzer
        cards = analyzer("cartellini", lambda: CardAnalyzer(fd_key).analyze_league(league_key, top=60))
        scorers = analyzer("marcatori", lambda: ScorerAnalyzer(fd_key).analyze_league(league_key, top=60))
        score_model = analyzer("risultato", lambda: CorrectScoreAnalyzer(fd_key).analyze_league(league_key))
        if score_model and m_dict.get("odds"):
            score_model = part("stime dalle quote", lambda: CorrectScoreAnalyzer(fd_key).with_odds(score_model, m_dict["odds"]), score_model)
        def penalty():
            # Probabilità che ognuna delle due abbia almeno un rigore, come nella pagina Rigori
            rows = {t.get("team_id"): t for t in self.pa.analyze_league(league_key, skip_fetch=True)}
            out = {}
            for side in ("home", "away"):
                t = rows.get(ids[side]) or rows.get(str(ids[side]))
                if t and t.get("probability_score") is not None:
                    takers = t.get("penalty_takers") or []
                    out[side] = {"prob": t["probability_score"], "team": t.get("team"),
                                 "taker": takers[0]["player"] if takers else None}
            return out or None
        penalty_pred = part("rigori", penalty) if known else None
        if cards:
            from scraper.card_odds import add_card_odds
            part("quote cartellini", lambda: add_card_odds([cards], league_key, os.getenv("ODDS_API_KEY", "")))
        if scorers:
            from scraper.card_odds import add_scorer_odds
            part("quote marcatori", lambda: add_scorer_odds([scorers], league_key, os.getenv("ODDS_API_KEY", "")))

        # Rose, numeri di squadra
        from logic.roster import RosterManager
        rm = RosterManager(fd_key)
        squad, stats, betting = {}, {}, {}
        for side in ("home", "away"):
            tid = ids[side]
            squad[side], stats[side], _ = part("rosa", lambda: rm.get_roster_with_stats(tid, code, league_key),
                                               ([], {}, {})) if tid else ([], {}, {})
            betting[side] = part("numeri di squadra", lambda: rm.get_team_betting_stats(tid, code), {}) if tid else {}

        def absent(side):
            return mr.absent_rows(squad[side], starters[side] + bench[side])

        def picks(source, side):
            mine = [p for p in source.get("top_picks", []) if p.get("team_id") == ids[side]]
            return mr.side_picks(mine, starters[side], absent(side))

        card_picks = {s: picks(cards, s) for s in ("home", "away")}
        opp_fouled = {}
        if is_official and code:
            # Con le formazioni ufficiali: avversari che subiscono tanti falli, ali contro terzini
            def matchup():
                from logic.card_matchup import adjust, fouled_rates
                from scraper.sofascore_details import SS_TOURNAMENTS
                tournament = SS_TOURNAMENTS.get(code)
                rates = fouled_rates(tournament) if tournament else {}
                return adjust(card_picks, starters, official.get("formation") or {}, mr.find_player, rates) if rates else {}
            adjusted = part("avversari in campo", matchup, {})
            if adjusted:
                card_picks = {s: adjusted[s] for s in ("home", "away")}
                opp_fouled = {s: adjusted.get(f"{s}_opp_fouled") for s in ("home", "away")}
        goal_picks = {s: picks(scorers, s) for s in ("home", "away")}

        def lineup(side):
            people = starters[side] or sorted(
                (p for p in squad[side] if p.get("status") not in ("Gone", "Injured", "Suspended")),
                key=lambda p: -p.get("appearances", 0))[:11]
            return mr.lineup_rows(people, squad[side], card_picks[side], goal_picks[side],
                                  self._rating_of(home if side == "home" else away))

        def pairs():
            from logic.card_pairs import build_pairs
            from scraper.penalties import in_calendar_order
            current = self.pa.current_season_ids(code)
            if not current:
                return []
            return mr.match_pairs(build_pairs(in_calendar_order(self.pa._load_cache(code), code), current), {
                ids[s]: {"name": n, "starters": starters[s], "bench": bench[s]}
                for s, n in (("home", home), ("away", away))})

        def half_rows():
            # Dalle stesse stime della tabella della partita (quote comprese)
            from logic.market_probs import halves
            a = halves(score_model["aggregates"])
            top = sorted(a["htft"].items(), key=lambda x: -x[1])[:3]
            rows = [(f"Primo tempo / finale {label}", f"{pct:.0f}%") for label, pct in top]
            rows += [("Gol di entrambe nel primo tempo", f"{a['gg_ht']:.0f}%"),
                     ("Gol di entrambe nel secondo tempo", f"{a['gg_st']:.0f}%")]
            return rows

        from logic.card_combos import best_combos
        from zoneinfo import ZoneInfo
        kickoff = datetime.fromisoformat(m_dict["match_date"].replace("Z", "+00:00"))
        report = {
            "home": home, "away": away, "league": m_dict["league"], "official": is_official,
            "date": kickoff.astimezone(ZoneInfo("Europe/Rome")).strftime("%d/%m %H:%M"),
            "formations": official.get("formation") or {},
            "referee": {"name": cards.get("referee"), "matches": cards.get("referee_matches"),
                        "cards_pm": cards.get("referee_cards_pm"), "league_avg": cards.get("league_avg_cards_pm")},
            "cards": card_picks, "scorers": goal_picks, "opp_fouled": opp_fouled,
            "card_totals": cards.get("card_totals"),
            "combos": part("multiple", lambda: best_combos(card_picks["home"], card_picks["away"]), {}),
            "pairs": part("coppie", pairs, []) if known else [],
            "markets": part("mercati", lambda: mr.market_rows(score_model.get("aggregates") or {}, m_dict.get("odds")), []),
            "scores": [s["score"] for s in (score_model.get("top_scores") or [])[:3]],
            "halves": part("primo tempo", half_rows, []),
            "lineups": {s: part("formazione", lambda: lineup(s), []) for s in ("home", "away")},
            "absent": {s: part("assenti", lambda: absent(s), []) for s in ("home", "away")},
            "penalty": penalty_pred,
        }
        report["notes"] = self._report_notes(m_dict, ids, stats, betting, part)
        return report, score_model

    def _report_notes(self, m_dict, ids, stats, betting, part):
        """Righe brevi: numeri di squadra, precedenti, riposo, meteo, quote che si muovono."""
        from logic.match_report import count
        home, away = m_dict["home"], m_dict["away"]
        notes = []
        for side, name, where in (("home", home, "in casa"), ("away", away, "in trasferta")):
            s, b = stats[side] or {}, betting[side] or {}
            if not s.get("matches_played"):
                continue
            text = (f"{name}: {count(s['wins'], 'vittoria', 'vittorie')}, {count(s['draws'], 'pareggio', 'pareggi')}, "
                    f"{count(s['losses'], 'sconfitta', 'sconfitte')}; "
                    f"{s['goals_for']} gol fatti e {s['goals_against']} subiti")
            split = b.get(side)
            if split and split.get("matches"):
                text += (f". In {split['matches']} gare {where}: Over 2,5 {split['over25_pct']:.0f}%, "
                         f"GG {split['btts_pct']:.0f}%")
            notes.append(text)

        def h2h():
            games = self.sm.get_head_to_head(str(ids["home"]), str(ids["away"]), limit=4)
            return "Precedenti in archivio: " + ", ".join(f"{g['home']} {g['score']} {g['away']}" for g in games) if games else ""

        def rest():
            from scraper.fatigue import analyze_fatigue
            f = analyze_fatigue(home_team_id=ids["home"], away_team_id=ids["away"], match_date=m_dict["match_date"],
                                api_key=os.getenv("FOOTBALL_DATA_API_KEY"), home_name=home, away_name=away)
            days = [(n, (f.get(s) or {}).get("rest_days")) for s, n in (("home", home), ("away", away))]
            return "Giorni di riposo: " + ", ".join(f"{n} {d}" for n, d in days) if all(d is not None for _, d in days) else ""

        def weather():
            from logic.weather import get_venue_coords, get_weather_forecast, analyze_weather_impact
            venue = get_venue_coords(self.sm, str(ids["home"]))
            raw = get_weather_forecast(venue["lat"], venue["lon"], m_dict.get("kickoff_utc")) if venue else None
            w = analyze_weather_impact(raw, venue) if raw else {}
            return " · ".join(w["alerts"]) if w.get("severity") not in (None, "none", "low") else ""

        def odds_move():
            from db.database import get_line_movement
            lm = get_line_movement(f"{home}_vs_{away}_{m_dict['match_date'][:10]}") or {}
            if lm.get("snapshots", 0) < 2:
                return ""
            moved = [f"{label} da {lm['opening'][k]:.2f} a {lm['current'][k]:.2f}" for label, k in
                     (("1", "home"), ("X", "draw"), ("2", "away")) if abs(lm["movement"].get(k) or 0) >= 0.10]
            return ("Quote che si sono mosse: " + ", ".join(moved)).replace(".", ",") if moved else ""

        if ids["home"] and ids["away"]:
            notes += [part("precedenti", h2h, ""), part("riposo", rest, ""), part("meteo", weather, "")]
        notes.append(part("movimento quote", odds_move, ""))
        return [n for n in notes if n]

    def _ai_comment(self, report):
        """Poche righe di commento; stringa vuota se l'AI non risponde."""
        from logic import match_report as mr
        prompt = mr.comment_prompt(report)
        model = os.getenv("AI_MODEL", "anthropic/claude-3.5-sonnet")
        try:
            client = OpenAI(api_key=os.getenv("OPENROUTER_API_KEY"), base_url="https://openrouter.ai/api/v1", timeout=60)
            resp = client.chat.completions.create(model=model, max_tokens=500, messages=[
                {"role": "system", "content": "Sei un giornalista sportivo prudente: scrivi solo ciò che i dati dicono."},
                {"role": "user", "content": prompt}])
            return mr.clean_comment(resp.choices[0].message.content, mr.to_text(report)), prompt, model
        except Exception as e:
            logger.error(f"❌ Commento AI non disponibile: {e}")
            return "", prompt, model

    def trigger_ai_analysis(self, m_dict):
        """Raccoglie i dati, scrive l'email e la invia. Un solo invio per stato delle formazioni."""
        from logic import match_report as mr
        home, away = m_dict["home"], m_dict["away"]
        recipients = [e.strip() for e in self.alert_email.split(",") if e.strip()]
        if not recipients:
            logger.error("❌ Nessun destinatario email configurato")
            return

        report, score_model = self._collect_report(m_dict)
        status = "OFF" if report["official"] else "PROB"
        alert_id = f"{m_dict['match_id']}_{status}"
        # Prima dell'AI: senza formazioni questo giro si ripete ogni 5 minuti
        if self.is_alert_sent(alert_id):
            logger.info(f"⏭️ Alert già inviato per {home}-{away} ({status})")
            return

        report["comment"], prompt, model = self._ai_comment(report)
        text = mr.to_text(report)
        html = mr.to_html(report, SITE_URL)

        try:
            from db.database import save_prediction_log
            # Solo i titolari ufficiali entrano nel conto: chi non gioca viene rimborsato
            for p in report["cards"]["home"] + report["cards"]["away"]:
                p["starter"] = bool(report["official"])
            everyone = lambda key: sorted(report[key]["home"] + report[key]["away"], key=lambda p: -p["probability"])
            save_prediction_log(match_key=f"{home}_vs_{away}_{m_dict['match_date'][:10]}", home_team=home, away_team=away,
                                league=m_dict["league"], match_date=m_dict["match_date"], cs_data=score_model or None,
                                scorer_picks=everyone("scorers"), card_picks=everyone("cards"),
                                penalty=report.get("penalty"), card_totals=report.get("card_totals"))
        except Exception as e:
            logger.warning(f"Prediction log error: {e}")

        logger.info(f"📧 Invio email a {len(recipients)} destinatari")
        sent = [self.mail.send(r, mr.subject(report), html) for r in recipients]
        if all(sent):
            log = json.dumps({"model": model, "prompt": prompt, "lineups_status": status}, ensure_ascii=False)
            self.log_alert_sent(alert_id, home, away, m_dict["league"], m_dict["match_date"], text, ai_prompt_json=log)
            logger.info(f"✅ Alert inviato con successo per {home}-{away}")
            # Avviso breve sul telefono, solo con le formazioni ufficiali
            from logic import telegram
            if report["official"] and telegram.enabled():
                msg = mr.telegram_text(report, SITE_URL)
                if msg and telegram.send(msg):
                    logger.info("📱 Avviso Telegram inviato")
        else:
            logger.warning(f"⚠️ Alert non inviato a tutti per {home}-{away}")

    SETTLE_EVERY = 20 * 60  # secondi

    def _settle_recent(self):
        """Ogni 20 minuti: risultato, ammoniti, marcatori e rigori delle partite delle email."""
        if time.time() - getattr(self, "_last_settle", 0) < self.SETTLE_EVERY:
            return
        self._last_settle = time.time()
        try:
            from logic.backtest import settle_pending
            n = settle_pending(self.pa, fetch_details=True)
            if n:
                logger.info(f"📊 Controlli: {n} partite chiuse")
        except Exception as e:
            logger.warning(f"Controlli: chiusura non riuscita: {e}")

    def run(self):
        logger.info("🚀 Worker Avviato — Monitoraggio formazioni ufficiali")
        logger.info(f"   Finestra: {self.LINEUP_WINDOW_START}→{self.LINEUP_WINDOW_END} min prima del kickoff")
        logger.info(f"   Intervallo check: ogni {self.CHECK_INTERVAL}s")

        try:
            from logic.backtest import repair_card_odds
            logger.info(f"Quote cartellini a 1,01 corrette nello storico: {repair_card_odds()}")
        except Exception as e:
            logger.warning(f"Correzione quote cartellini non riuscita: {e}")

        last_missing = last_squads = 0.0
        while True:
            # Rose attuali da Sofascore: chi è andato via non compare più con la vecchia squadra
            try:
                from scraper.sofascore_missing import refresh_squads, SQUADS_REFRESH_EVERY
                if time.time() - last_squads > SQUADS_REFRESH_EVERY:
                    last_squads = time.time()
                    refresh_squads()
            except Exception as e:
                logger.warning(f"Rose Sofascore non aggiornate: {e}")

            # Assenti delle prossime partite da Sofascore, per tutte le pagine del sito
            # (anche con il worker disabilitato: servono a Cartellini, Marcatori, Rigori...)
            try:
                from scraper.sofascore_missing import refresh as refresh_missing, REFRESH_EVERY
                if time.time() - last_missing > REFRESH_EVERY:
                    last_missing = time.time()
                    refresh_missing()
            except Exception as e:
                logger.warning(f"Assenti Sofascore non aggiornati: {e}")

            try:
                # 1. Controlla se il worker è abilitato
                if not self._is_enabled():
                    logger.info("⏸️  Worker DISABILITATO — skip ciclo")
                    time.sleep(self.CHECK_INTERVAL)
                    continue

                # Controlli: chiude le partite finite da almeno 2 ore senza aspettare la notte
                self._settle_recent()

                # 2. Rileggi email destinatario (può cambiare dalla UI)
                alert_email = self._get_alert_email()

                # 3. Recupera match prossime 24h
                matches = self.get_upcoming_matches()

                if not matches:
                    logger.info("💤 Nessun match imminente — attendo...")
                    time.sleep(self.CHECK_INTERVAL)
                    continue

                rome_tz = pytz.timezone('Europe/Rome')
                now = datetime.now(timezone.utc)

                for m in matches:
                    kickoff = m["kickoff_utc"]
                    minutes_to = (kickoff - now).total_seconds() / 60
                    kickoff_rome = kickoff.astimezone(rome_tz).strftime("%H:%M")
                    label = f"{m['home']} vs {m['away']} ({kickoff_rome})"

                    # 4. Controlla se siamo nella finestra di monitoraggio
                    if not self._is_in_lineup_window(kickoff):
                        if minutes_to > self.LINEUP_WINDOW_START:
                            logger.info(f"⏳ {label} — {minutes_to:.0f} min al kickoff, fuori finestra")
                        elif minutes_to < self.LINEUP_WINDOW_END:
                            logger.info(f"🏁 {label} — partita già iniziata, skip")
                        continue

                    # 5. Controlla se alert già inviato (con formazioni UFFICIALI)
                    alert_id_off = f"{m['match_id']}_OFF"
                    if self.is_alert_sent(alert_id_off):
                        logger.info(f"✅ {label} — alert UFFICIALE già inviato, skip")
                        continue

                    # 6. Siamo in finestra! Cerca formazioni ufficiali
                    logger.info(f"🔍 {label} — {minutes_to:.0f} min al kickoff, cerco formazioni...")

                    # Prova a recuperare le formazioni ufficiali da Sportmonks
                    official_lineups = None
                    try:
                        sm_matches = self.sm.get_all_matches(league_keys=[m["league_key"]])
                        target_sm = next(
                            (sm for sm in sm_matches
                             if (m["home"].lower() in sm.home_team.lower() or sm.home_team.lower() in m["home"].lower())
                             and (m["away"].lower() in sm.away_team.lower() or sm.away_team.lower() in m["away"].lower())),
                            None
                        )
                        if target_sm:
                            lineups_data = self.sm.get_official_lineups(target_sm.id)
                            if lineups_data.get("home") and lineups_data.get("away"):
                                official_lineups = lineups_data
                                logger.info(f"📋 {label} — FORMAZIONI UFFICIALI TROVATE! Home={len(lineups_data['home'])}, Away={len(lineups_data['away'])}")
                    except Exception as e:
                        logger.warning(f"⚠️  Errore recupero formazioni per {label}: {e}")

                    if not official_lineups:
                        # Sofascore per tutti i campionati (Sportmonks non è più attivo e
                        # get_official_lineups restituisce sempre vuoto)
                        official_lineups = self._get_sofascore_lineups(m["home"], m["away"], m["league_key"], kickoff)
                        if official_lineups:
                            logger.info(f"📋 {label} — FORMAZIONI SOFASCORE! Home={len(official_lineups.get('home',[]))}, Away={len(official_lineups.get('away',[]))}")
                        elif minutes_to <= 20:
                            logger.info(f"📋 {label} — nessuna formazione ufficiale, invio alert senza")
                        else:
                            logger.info(f"⏳ {label} — formazioni ufficiali non ancora disponibili, riprovo tra {self.CHECK_INTERVAL}s")
                            continue

                    # 6b. Salva lineup in cache per cartellini/marcatori
                    if official_lineups:
                        self._save_lineup_cache(m, official_lineups)

                    # 7. Formazioni trovate (o fallback senza)! Lancia analisi AI + invio email
                    logger.info(f"🚀 {label} — Avvio analisi completa + invio email a {alert_email}")
                    self.alert_email = alert_email  # aggiorna per trigger_ai_analysis
                    self.trigger_ai_analysis(m)

            except Exception as e:
                logger.error(f"❌ Errore nel ciclo worker: {e}")
                import traceback
                traceback.print_exc()

            time.sleep(self.CHECK_INTERVAL)

if __name__ == "__main__":
    from db.database import init_db
    init_db()  # il worker può partire prima del sito: le colonne nuove devono già esserci
    BetAnalyzerWorker().run()
