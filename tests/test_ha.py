"""Home Assistant level tests (config flow, setup, statistics import)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from http import HTTPStatus
from zoneinfo import ZoneInfo

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from homeassistant import config_entries
from homeassistant.components.recorder.statistics import get_last_statistics
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.enedis_entreprise.const import DOMAIN, MESURES_URL, TOKEN_URL

TZ = ZoneInfo("Europe/Paris")
PRM = "50048131947723"
DAILY_DAYS = 30  # history available for daily data
CURVE_DAYS = 3  # history available for the load curve
DAY_WH = 24000.0  # 1000 W constant


def _range(url):
    q = url.query
    return date.fromisoformat(q["dateDebut"]), date.fromisoformat(q["dateFin"])


def _today():
    return datetime.now(TZ).date()


def _payload(points, unit):
    return {"idPrm": PRM, "etapeMetier": "BRUT", "modeCalcul": "MESURE",
            "grandeur": [{"grandeurMetier": "CONS", "grandeurPhysique": "EA",
                          "unite": unit, "points": points}]}


async def _daily(method, url, data):
    start, end = _range(url)
    today = _today()
    points = []
    day = start
    while day < end:
        if today - timedelta(days=DAILY_DAYS) <= day < today:
            points.append({"d": day.isoformat(), "v": str(int(DAY_WH))})
        day += timedelta(days=1)
    if not points:
        return AiohttpClientMockResponse(method, url, status=HTTPStatus.NOT_FOUND,
                                         json={"error": "no_data_found"})
    return AiohttpClientMockResponse(method, url, json=_payload(points, "Wh"))


async def _curve(method, url, data):
    start, end = _range(url)
    assert (end - start).days <= 7
    today = _today()
    points = []
    day = start
    while day < end:
        if today - timedelta(days=CURVE_DAYS) <= day < today:
            cursor = datetime.combine(day, datetime.min.time(), TZ).astimezone(timezone.utc)
            stop = datetime.combine(day + timedelta(days=1), datetime.min.time(), TZ).astimezone(timezone.utc)
            while cursor < stop:
                cursor += timedelta(minutes=30)
                points.append({"d": cursor.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S"),
                               "v": "1000", "p": "PT30M"})
        day += timedelta(days=1)
    if not points:
        return AiohttpClientMockResponse(method, url, status=HTTPStatus.NOT_FOUND,
                                         json={"error": "no_data_found"})
    return AiohttpClientMockResponse(method, url, json=_payload(points, "W"))


async def _pmax(method, url, data):
    start, end = _range(url)
    points = [{"d": f"{(end - timedelta(days=1)).isoformat()} 18:30:00", "v": "6500"}]
    return AiohttpClientMockResponse(method, url, json=_payload(points, "W"))


@pytest.fixture(autouse=True)
def auto_enable(recorder_mock, enable_custom_integrations):
    """Recorder first, then custom integrations."""
    yield


@pytest.fixture
def mock_enedis(aioclient_mock):
    aioclient_mock.post(TOKEN_URL, json={"access_token": "tok", "expires_in": 14400,
                                         "token_type": "Bearer"})
    aioclient_mock.get(f"{MESURES_URL}/consommation_quotidienne", side_effect=_daily)
    aioclient_mock.get(f"{MESURES_URL}/courbe_de_charge_consommation", side_effect=_curve)
    aioclient_mock.get(f"{MESURES_URL}/puissance_conso_max_quotidienne", side_effect=_pmax)
    return aioclient_mock


async def test_config_flow(hass: HomeAssistant, mock_enedis) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    bad = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"client_id": "id", "client_secret": "sec", "prm": "123"})
    assert bad["errors"] == {"prm": "invalid_prm"}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("custom_components.enedis_entreprise.async_setup_entry",
                   lambda *a: _true())
        done = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"client_id": " id ", "client_secret": "sec", "prm": "500 4813 1947 723"})
    assert done["type"] is FlowResultType.CREATE_ENTRY
    assert done["data"] == {"prm": PRM, "client_id": "id", "client_secret": "sec"}


async def _true():
    return True


async def test_config_flow_invalid_auth(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.post(TOKEN_URL, status=401, json={"error": "invalid_client"})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"client_id": "id", "client_secret": "bad", "prm": PRM})
    assert result["errors"] == {"base": "invalid_auth"}


async def test_setup_imports_statistics(hass: HomeAssistant, mock_enedis) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=PRM, title=f"Enedis {PRM}",
                            data={"prm": PRM, "client_id": "id", "client_secret": "sec"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)

    stat_id = f"{DOMAIN}:consommation_{PRM}"
    last = await hass.async_add_executor_job(
        get_last_statistics, hass, 1, stat_id, True, {"sum", "state"})
    assert last[stat_id], "no statistics imported"
    # 30 days of 24 kWh, whatever the mix of curve/daily rows.
    assert last[stat_id][0]["sum"] == pytest.approx(DAILY_DAYS * DAY_WH / 1000)
    # Last row is an hourly curve row (yesterday 23:00 local) of 1 kWh.
    last_start = datetime.fromtimestamp(last[stat_id][0]["start"], timezone.utc).astimezone(TZ)
    assert last_start.date() == _today() - timedelta(days=1)
    assert last_start.hour == 23
    assert last[stat_id][0]["state"] == pytest.approx(1.0)

    states = {s.entity_id: s for s in hass.states.async_all("sensor")}
    conso = next(s for e, s in states.items() if "consommation" in e or "consumption" in e)
    assert float(conso.state) == pytest.approx(24.0)
    pmax = next(s for e, s in states.items() if "puissance" in e or "power" in e)
    assert float(pmax.state) == 6500

    # A second refresh must not import anything again.
    calls_before = len(mock_enedis.mock_calls)
    coordinator = entry.runtime_data
    await coordinator.async_refresh()
    await async_wait_recording_done(hass)
    last2 = await hass.async_add_executor_job(
        get_last_statistics, hass, 1, stat_id, True, {"sum"})
    assert last2[stat_id][0]["sum"] == pytest.approx(DAILY_DAYS * DAY_WH / 1000)
    curve_calls = [c for c in mock_enedis.mock_calls[calls_before:]
                   if "courbe" in str(c[1])]
    assert curve_calls == []


async def _start_flow(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER})
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"client_id": "id", "client_secret": "sec", "prm": PRM})


async def test_config_flow_unknown_prm(hass: HomeAssistant, aioclient_mock) -> None:
    """Enedis's "point inexistant" gets its own error, with Enedis's answer."""
    aioclient_mock.post(TOKEN_URL, json={"access_token": "tok", "expires_in": 14400})
    aioclient_mock.get(
        f"{MESURES_URL}/consommation_quotidienne", status=400,
        json={"error": "ADAM-ERR0123",
              "error_description": "Demande non recevable : point inexistant."})
    result = await _start_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown_prm"}
    assert result["description_placeholders"]["enedis_message"] == (
        "400 : Demande non recevable : point inexistant.")


async def test_config_flow_api_error_shows_enedis_message(
    hass: HomeAssistant, aioclient_mock
) -> None:
    """Any other refusal shows Enedis's own message instead of a guess."""
    aioclient_mock.post(TOKEN_URL, json={"access_token": "tok", "expires_in": 14400})
    aioclient_mock.get(
        f"{MESURES_URL}/consommation_quotidienne", status=400,
        json={"error": "ADAM-ERR0069", "error_description": "Période {invalide}"})
    result = await _start_flow(hass)
    assert result["errors"] == {"base": "api_error"}
    assert result["description_placeholders"]["enedis_message"] == "400 : Période (invalide)"
