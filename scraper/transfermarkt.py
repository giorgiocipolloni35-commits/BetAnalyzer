import requests
import re
import json
import os
import logging
import time
from datetime import datetime

logger = logging.getLogger(__name__)

class TransfermarktScraper:
    def __init__(self):
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
        }
        self.cache_file = os.path.join("data", "transfermarkt_cache.json")
        self.cache = self._load_cache()
        self._cache_mtime = self._get_cache_mtime()

    def _get_cache_mtime(self):
        try:
            return os.path.getmtime(self.cache_file)
        except OSError:
            return 0

    def _refresh_cache_if_stale(self):
        """Reload cache from disk if another process has updated it"""
        current_mtime = self._get_cache_mtime()
        if current_mtime > self._cache_mtime:
            disk_cache = self._load_cache()
            # Merge: disk wins for keys we don't have, keep our in-memory additions
            for k, v in disk_cache.items():
                if k not in self.cache:
                    self.cache[k] = v
            self._cache_mtime = current_mtime

    def _load_cache(self):
        if os.path.exists(self.cache_file):
            try:
                with open(self.cache_file, "r") as f:
                    return json.load(f)
            except:
                return {}
        return {}

    def _save_cache(self):
        os.makedirs("data", exist_ok=True)
        try:
            with open(self.cache_file, "w") as f:
                json.dump(self.cache, f, indent=2)
            self._cache_mtime = self._get_cache_mtime()
        except Exception as e:
            logger.error(f"Errore salvataggio cache TM: {e}")

    @staticmethod
    def _clean_team_name(name):
        """Remove common prefixes/suffixes for better TM search"""
        for prefix in ["AS ", "AC ", "FC ", "SS ", "SSD ", "US ", "SSC ", "UC ", "Hellas "]:
            name = name.replace(prefix, "")
        for suffix in [" FC", " AC", " Calcio"]:
            if name.endswith(suffix):
                name = name[:-len(suffix)]
        return name.strip()

    def get_player_info(self, player_name, team_name=None):
        # Reload cache if another process updated the file
        self._refresh_cache_if_stale()
        # Check cache first
        cache_key = f"{player_name}_{team_name}" if team_name else player_name
        if cache_key in self.cache:
            cached = self.cache[cache_key]
            # Skip negative cache older than 7 days
            if cached is None or cached.get("_not_found"):
                age = (datetime.now() - datetime.strptime(cached.get("last_update", "2000-01-01"), "%Y-%m-%d")).days if cached else 999
                if age < 7:
                    return None
                # Expired negative cache, retry
            else:
                return cached

        # Clean team name for better search
        clean_team = self._clean_team_name(team_name) if team_name else None

        # Try with clean team name first, then player name only as fallback
        for query in [f"{player_name} {clean_team}" if clean_team else player_name, player_name]:
            logger.info(f"Ricerca Transfermarkt per: {query}")
            search_url = f"https://www.transfermarkt.it/schnellsuche/ergebnis/schnellsuche?query={query.replace(' ', '+')}"

            try:
                resp = requests.get(search_url, headers=self.headers, timeout=10)
                if resp.status_code != 200:
                    continue

                match_link = re.search(r'href="([^"]+/profil/spieler/\d+)" title="[^"]*"', resp.text)
                if not match_link:
                    match_link = re.search(r'href="([^"]+/profil/spieler/\d+)"', resp.text)

                if not match_link:
                    # Try next query variant
                    if query != player_name:
                        time.sleep(0.5)
                        continue
                    # All attempts failed — cache negative result
                    logger.warning(f"Giocatore non trovato su TM: {player_name}")
                    self.cache[cache_key] = {"_not_found": True, "detailed_role": "N/D", "last_update": datetime.now().strftime("%Y-%m-%d")}
                    self._save_cache()
                    return None

                profile_url = "https://www.transfermarkt.it" + match_link.group(1)
                time.sleep(1)

                resp_p = requests.get(profile_url, headers=self.headers, timeout=10)
                if resp_p.status_code != 200:
                    continue

                html = resp_p.text

                # 1. Valore di Mercato
                value_match = re.search(r'market-value-wrapper">([\d,]+)\s*<span[^>]*>([^<]+)</span>', html)
                market_value = "N/D"
                if value_match:
                    market_value = f"{value_match.group(1).strip()} {value_match.group(2).strip()}"
                else:
                    value_match = re.search(r'right-column">.*?">([\d,]+\s*(?:mln|mila)\s*€)', html, re.DOTALL)
                    if value_match:
                        market_value = value_match.group(1).strip()

                # 2. Ruolo Dettagliato
                role_match = re.search(r'Posizione:.*?<span[^>]*>\s*([^<]+)</span>', html, re.DOTALL | re.IGNORECASE)
                if not role_match:
                    role_match = re.search(r'Ruolo:.*?<span[^>]*>\s*([^<]+)</span>', html, re.DOTALL | re.IGNORECASE)

                detailed_role = "N/D"
                if role_match:
                    detailed_role = role_match.group(1).strip()

                # 3. Piede
                foot_match = re.search(r'Piede:.*?<span[^>]*>\s*([^<]+)</span>', html, re.DOTALL | re.IGNORECASE)
                foot = "N/D"
                if foot_match:
                    foot = foot_match.group(1).strip()

                result = {
                    "market_value": market_value,
                    "detailed_role": detailed_role,
                    "foot": foot,
                    "last_update": datetime.now().strftime("%Y-%m-%d")
                }

                self.cache[cache_key] = result
                self._save_cache()
                return result

            except Exception as e:
                logger.error(f"Errore scraping TM per {player_name}: {e}")

        # All attempts failed — cache negative
        self.cache[cache_key] = {"_not_found": True, "detailed_role": "N/D", "last_update": datetime.now().strftime("%Y-%m-%d")}
        self._save_cache()
        return None
