import os
import json
import time
import logging
from datetime import datetime, timezone
from dotenv import load_dotenv
from scraper.sportmonks import SportmonksClient
from logic.roster import RosterManager
from db.database import save_player_info, save_team_formations

# Configurazione Logging avanzata per monitoraggio real-time
LOG_FILE = 'nightly_sync.log'
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[
        logging.FileHandler(LOG_FILE, mode='a'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

load_dotenv()

def run_nightly_sync():
    api_key_fd = os.getenv('FOOTBALL_DATA_API_KEY')
    api_key_sm = os.getenv('SPORTMONKS_API_KEY')
    
    if not api_key_fd or not api_key_sm:
        logger.error("API Keys mancanti nel file .env!")
        return

    rm = RosterManager(api_key_fd)
    sm = SportmonksClient(api_key_sm)
    
    # Mappatura Campionati (FD ID -> SM Season ID)
    LEAGUES_TO_SYNC = [
        {"id_fd": 2019, "name": "Serie A", "sm_season": 25533},
        {"id_fd": 2021, "name": "Premier League", "sm_season": 25583},
        {"id_fd": 2014, "name": "La Liga", "sm_season": 25659},
        {"id_fd": 2002, "name": "Bundesliga", "sm_season": 25646},
        {"id_fd": 2015, "name": "Ligue 1", "sm_season": 25651},
    ]
    
    logger.info("--- AVVIO SINCRONIZZAZIONE NOTTURNA EUROPEA ---")
    
    import requests
    headers = {"X-Auth-Token": api_key_fd}
    
    missing_players = []
    import sqlite3
    from datetime import timedelta

    for idx_l, league in enumerate(LEAGUES_TO_SYNC):
        l_id_fd = league["id_fd"]
        l_name = league["name"]
        l_season_sm = league["sm_season"]

        logger.info(f"\n{'='*60}")
        logger.info(f" LEGA {idx_l+1}/{len(LEAGUES_TO_SYNC)}: {l_name}")
        logger.info(f"{'='*60}")

        try:
            # 1. Recuperiamo tutte le squadre della lega
            url = f"https://api.football-data.org/v4/competitions/{l_id_fd}/teams"
            r = requests.get(url, headers=headers, timeout=30)
            if r.status_code != 200:
                logger.error(f"football-data HTTP {r.status_code} per {l_name}: {r.text[:300]}")
            res = r.json()
            teams = res.get('teams', [])

            logger.info(f"Trovate {len(teams)} squadre in {l_name}.")

            for idx_t, team in enumerate(teams):
                t_id = team['id']
                t_name_raw = team['name']
                logger.info(f"\n[{idx_t+1}/{len(teams)}] >>> SQUADRA: {t_name_raw}")

                # 2. Scarichiamo/Aggiorniamo la rosa locale (data/penalties/team_{id}.json)
                # Le statistiche dei giocatori arrivano da Sofascore (STEP 4 dello scheduler):
                # la vecchia ricerca giocatore per giocatore su Sportmonks è stata tolta,
                # perché SportmonksClient non interroga più Sportmonks e non trovava nessuno.
                rm.get_team_roster(t_id)
                file_path = f'data/penalties/team_{t_id}.json'
                if os.path.exists(file_path):
                    with open(file_path, 'r') as f:
                        squad = json.load(f).get('squad', [])
                    logger.info(f"   |-- Rosa aggiornata: {len(squad)} giocatori")
                else:
                    logger.warning(f"   |-- Rosa non scaricata per {t_name_raw}")

                logger.info(f"   |-- FINE SQUADRA: {t_name_raw}")
                # Pausa tra squadre
                time.sleep(6.5)  # football-data free: max 10 richieste al minuto

        except Exception as e:
            logger.error(f"Errore durante il sync della lega {l_name}: {e}")
            
    # Salvataggio report mancanti
    with open('missing_players.json', 'w') as f:
        json.dump(missing_players, f, indent=4)

    # ── Settle prediction logs (backtest data) ──
    logger.info("\n--- SETTLEMENT PREDICTION LOG (BACKTESTING) ---")
    try:
        import sqlite3 as _sq
        from db.database import settle_prediction_log, DB_PATH
        conn = _sq.connect(str(DB_PATH))
        conn.row_factory = _sq.Row
        unsettled = conn.execute("""
            SELECT match_key, home_team, away_team, league, match_date
            FROM prediction_log WHERE settled_at IS NULL
        """).fetchall()
        conn.close()

        if unsettled:
            logger.info(f"  {len(unsettled)} previsioni da settlare")
            for pred in unsettled:
                try:
                    # Cerca risultato nella cache FD
                    h = pred["home_team"]
                    a = pred["away_team"]
                    # Try to find finished match in FD cache
                    import glob
                    settled = False
                    for cache_file in glob.glob("data/penalties/matches_*.json"):
                        with open(cache_file, "r") as cf:
                            cache_data = json.load(cf)
                        for mid, detail in cache_data.items():
                            score = detail.get("score", {})
                            ft = score.get("fullTime", {})
                            if ft.get("home") is None:
                                continue
                            # Match by team name (fuzzy)
                            dh = detail.get("home", "").lower()
                            da = detail.get("away", "").lower()
                            if (h.lower() in dh or dh in h.lower()) and \
                               (a.lower() in da or da in a.lower()):
                                hg = ft["home"]
                                ag = ft["away"]
                                # Extract scorers and cards
                                scorers = list({g.get("scorer", "") for g in detail.get("goals", []) if g.get("scorer")})
                                cards = list({c.get("player", "") for c in detail.get("cards", []) if c.get("card") == "YELLOW" and c.get("player")})
                                settle_prediction_log(pred["match_key"], hg, ag, scorers, cards)
                                logger.info(f"  ✅ Settled: {h} vs {a} → {hg}-{ag}")
                                settled = True
                                break
                        if settled:
                            break
                    if not settled:
                        logger.debug(f"  ⏳ Not yet: {h} vs {a}")
                except Exception as e:
                    logger.warning(f"  Settlement error for {pred['match_key']}: {e}")
        else:
            logger.info("  Nessuna previsione da settlare")
    except Exception as e:
        logger.warning(f"Prediction settlement error: {e}")

    logger.info(f"\n{'#'*60}")
    logger.info(f" --- SINCRONIZZAZIONE TOTALE COMPLETATA! 🌙🌍✅ ---")
    logger.info(f" Report giocatori mancanti salvato in: missing_players.json ({len(missing_players)} nomi)")
    logger.info(f"{'#'*60}")

if __name__ == "__main__":
    run_nightly_sync()
