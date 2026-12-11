"""Data coordinator: polls Enedis and imports hourly statistics."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import logging

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .api import (
    EnedisAuthError,
    EnedisClient,
    EnedisConnectionError,
    EnedisError,
    EnedisForbiddenError,
    EnedisNoDataError,
    EnedisUnknownPointError,
)
from .const import (
    CDC_CHUNK_DAYS,
    CDC_HISTORY_DAYS,
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_PRM,
    DAILY_CHUNK_DAYS,
    DAILY_HISTORY_DAYS,
    DOMAIN,
    ENEDIS_TZ,
    MAX_WAIT_DAYS,
    SENSOR_WINDOW_DAYS,
    UPDATE_INTERVAL,
)
from .processing import (
    CdcPoint,
    MaxPower,
    date_chunks,
    parse_daily_values,
    parse_load_curve,
    parse_max_power,
    plan_days,
)

_LOGGER = logging.getLogger(__name__)

type EnedisConfigEntry = ConfigEntry[EnedisCoordinator]


@dataclass
class EnedisData:
    """What the sensors display."""

    last_day: date | None = None
    last_day_kwh: float | None = None
    max_power: MaxPower | None = None
    imported_until: date | None = None
    last_source: str | None = None
    daily_kwh: dict[date, float] = field(default_factory=dict)


class EnedisCoordinator(DataUpdateCoordinator[EnedisData]):
    """Fetch Enedis data and keep the energy statistics up to date."""

    config_entry: EnedisConfigEntry

    def __init__(self, hass: HomeAssistant, entry: EnedisConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"Enedis {entry.data[CONF_PRM]}",
            update_interval=UPDATE_INTERVAL,
        )
        self.prm: str = entry.data[CONF_PRM]
        self.client = EnedisClient(
            async_get_clientsession(hass),
            entry.data[CONF_CLIENT_ID],
            entry.data[CONF_CLIENT_SECRET],
        )
        self.statistic_id = f"{DOMAIN}:consommation_{self.prm}"
        self._curve_forbidden_logged = False

    @property
    def metadata(self) -> StatisticMetaData:
        """Metadata of the imported consumption statistic."""
        return StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=f"Enedis {self.prm} consommation",
            source=DOMAIN,
            statistic_id=self.statistic_id,
            unit_class=EnergyConverter.UNIT_CLASS,
            unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        )

    async def _async_update_data(self) -> EnedisData:
        try:
            return await self._async_update()
        except EnedisAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except EnedisForbiddenError as err:
            raise UpdateFailed(
                f"Enedis refuse l'accès aux données du compteur {self.prm} : {err}"
            ) from err
        except EnedisConnectionError as err:
            raise UpdateFailed(f"Enedis injoignable : {err}") from err
        except EnedisUnknownPointError as err:
            raise UpdateFailed(
                f"Enedis ne trouve pas le compteur {self.prm} pour cette application "
                f"({err.detail}). Vérifiez que « Visualiser vos mesures » affiche des "
                "données pour ce compteur dans le compte Enedis entreprise."
            ) from err
        except EnedisError as err:
            raise UpdateFailed(f"Erreur Enedis : {err}") from err

    async def _async_last_statistic(self) -> tuple[datetime | None, float]:
        result = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics, self.hass, 1, self.statistic_id, True, {"sum"}
        )
        rows = result.get(self.statistic_id) if result else None
        if not rows:
            return None, 0.0
        start = dt_util.utc_from_timestamp(rows[0]["start"])
        return start, float(rows[0].get("sum") or 0.0)

    async def _async_fetch_daily(self, first: date, today: date) -> dict[date, float]:
        values: dict[date, float] = {}
        failures = 0
        chunks = date_chunks(first, today, DAILY_CHUNK_DAYS)
        for start, end in chunks:
            try:
                payload = await self.client.async_get(
                    "consommation_quotidienne", self.prm, start, end
                )
            except EnedisNoDataError:
                continue
            except (
                EnedisAuthError,
                EnedisForbiddenError,
                EnedisConnectionError,
                EnedisUnknownPointError,
            ):
                raise
            except EnedisError as err:
                # Old periods (before the meter or the contract) can be refused.
                failures += 1
                _LOGGER.debug("Daily data %s -> %s refused: %s", start, end, err)
                if failures == len(chunks):
                    raise
                continue
            values.update(parse_daily_values(payload))
        return values

    async def _async_fetch_curve(self, first: date, today: date) -> list[CdcPoint]:
        points: list[CdcPoint] = []
        # Newest week first: stop at the first week without any curve.
        for start, end in reversed(date_chunks(first, today, CDC_CHUNK_DAYS)):
            try:
                payload = await self.client.async_get(
                    "courbe_de_charge_consommation", self.prm, start, end
                )
            except EnedisForbiddenError as err:
                if not self._curve_forbidden_logged:
                    _LOGGER.warning("Courbe de charge non accessible : %s", err)
                    self._curve_forbidden_logged = True
                break
            except (EnedisAuthError, EnedisConnectionError):
                raise
            except EnedisError as err:
                _LOGGER.debug("No load curve %s -> %s: %s", start, end, err)
                break
            chunk = parse_load_curve(payload, ENEDIS_TZ, start)
            if not chunk:
                break
            points.extend(chunk)
        points.sort(key=lambda p: p.start)
        return points

    async def _async_fetch_max_power(self, first: date, today: date) -> dict[date, MaxPower]:
        for extra in ({"mesuresPas": "P1D", "grandeurPhysique": "PMA"}, {}):
            try:
                payload = await self.client.async_get(
                    "puissance_conso_max_quotidienne", self.prm, first, today, **extra
                )
            except (EnedisAuthError, EnedisConnectionError):
                raise
            except EnedisNoDataError:
                return {}
            except EnedisError as err:
                _LOGGER.debug("Max power request refused (%s): %s", extra, err)
                continue
            return parse_max_power(payload, ENEDIS_TZ)
        return {}

    async def _async_update(self) -> EnedisData:
        today = datetime.now(ENEDIS_TZ).date()
        yesterday = today - timedelta(days=1)

        last_start, last_sum = await self._async_last_statistic()
        if last_start is None:
            first_day = today - timedelta(days=DAILY_HISTORY_DAYS)
            imported_until = None
        else:
            imported_until = last_start.astimezone(ENEDIS_TZ).date()
            first_day = imported_until + timedelta(days=1)

        sensor_from = today - timedelta(days=SENSOR_WINDOW_DAYS)
        daily_wh = await self._async_fetch_daily(min(first_day, sensor_from), today)

        last_source = self.data.last_source if self.data else None
        if first_day <= yesterday:
            curve_from = max(first_day, today - timedelta(days=CDC_HISTORY_DAYS))
            curve = await self._async_fetch_curve(curve_from, today)
            plans = plan_days(
                first_day, yesterday, daily_wh, curve, ENEDIS_TZ, today, MAX_WAIT_DAYS
            )
            statistics: list[StatisticData] = []
            running_sum = last_sum
            for plan in plans:
                for hour, kwh in plan.hours.items():
                    if last_start is not None and hour <= last_start:
                        continue
                    running_sum += kwh
                    statistics.append(
                        StatisticData(start=hour, state=kwh, sum=running_sum)
                    )
            if statistics:
                async_add_external_statistics(self.hass, self.metadata, statistics)
                imported_until = plans[-1].day
                last_source = plans[-1].source
                _LOGGER.info(
                    "Enedis %s : %d heures importées (%s -> %s, %d jours via la courbe de charge)",
                    self.prm,
                    len(statistics),
                    plans[0].day,
                    plans[-1].day,
                    sum(1 for p in plans if p.source == "cdc"),
                )

        max_power = await self._async_fetch_max_power(sensor_from, today)

        data = EnedisData(
            imported_until=imported_until,
            last_source=last_source,
            daily_kwh={day: wh / 1000 for day, wh in daily_wh.items() if day >= sensor_from},
        )
        if data.daily_kwh:
            data.last_day = max(data.daily_kwh)
            data.last_day_kwh = round(data.daily_kwh[data.last_day], 3)
        if max_power:
            data.max_power = max_power[max(max_power)]
        return data
