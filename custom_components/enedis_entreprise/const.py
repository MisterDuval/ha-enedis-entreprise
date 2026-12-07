"""Constants for the Enedis Entreprise integration."""

from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

DOMAIN = "enedis_entreprise"

CONF_CLIENT_ID = "client_id"
CONF_CLIENT_SECRET = "client_secret"
CONF_PRM = "prm"

API_BASE_URL = "https://gw.ext.prod.api.enedis.fr"
TOKEN_URL = f"{API_BASE_URL}/oauth2/v3/token"
MESURES_URL = f"{API_BASE_URL}/mesures/v3"

# Enedis publishes data in French local time.
ENEDIS_TZ = ZoneInfo("Europe/Paris")

# How often Home Assistant polls the API. Data is published at J-1.
UPDATE_INTERVAL = timedelta(hours=3)

# History limits documented by Enedis (36 months + 15 days for daily data,
# 24 months + 15 days for the load curve). We stay a little below.
DAILY_HISTORY_DAYS = 1090
CDC_HISTORY_DAYS = 725
DAILY_CHUNK_DAYS = 365
CDC_CHUNK_DAYS = 7

# Days fetched on every refresh for the sensors.
SENSOR_WINDOW_DAYS = 10

# A missing day older than this is skipped instead of blocking the import.
MAX_WAIT_DAYS = 5

# Pause between API calls (limit: 5 calls/s and 1000 calls/h).
API_CALL_PAUSE = 0.3
