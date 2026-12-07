"""Sensors for the Enedis Entreprise integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import EnedisConfigEntry, EnedisCoordinator, EnedisData

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class EnedisSensorDescription(SensorEntityDescription):
    """Describes an Enedis sensor."""

    value_fn: Callable[[EnedisData], Any]
    attrs_fn: Callable[[EnedisData], dict[str, Any]] | None = None


def _max_power_attrs(data: EnedisData) -> dict[str, Any]:
    if not data.max_power:
        return {}
    attrs: dict[str, Any] = {"date": data.max_power.day.isoformat()}
    if data.max_power.at:
        attrs["heure"] = data.max_power.at.strftime("%H:%M")
    return attrs


SENSORS: tuple[EnedisSensorDescription, ...] = (
    EnedisSensorDescription(
        key="last_day_consumption",
        translation_key="last_day_consumption",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=1,
        value_fn=lambda d: d.last_day_kwh,
        attrs_fn=lambda d: (
            {"date": d.last_day.isoformat(), "7_derniers_jours": {
                k.isoformat(): round(v, 3) for k, v in sorted(d.daily_kwh.items())[-7:]
            }}
            if d.last_day
            else {}
        ),
    ),
    EnedisSensorDescription(
        key="last_day_max_power",
        translation_key="last_day_max_power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=0,
        value_fn=lambda d: d.max_power.watts if d.max_power else None,
        attrs_fn=_max_power_attrs,
    ),
    EnedisSensorDescription(
        key="last_data_date",
        translation_key="last_data_date",
        device_class=SensorDeviceClass.DATE,
        value_fn=lambda d: d.last_day,
    ),
    EnedisSensorDescription(
        key="imported_until",
        translation_key="imported_until",
        device_class=SensorDeviceClass.DATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.imported_until,
        attrs_fn=lambda d: {
            "source": {"cdc": "courbe de charge", "daily": "consommation quotidienne"}.get(
                d.last_source or "", d.last_source
            )
        },
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EnedisConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    async_add_entities(EnedisSensor(coordinator, description) for description in SENSORS)


class EnedisSensor(CoordinatorEntity[EnedisCoordinator], SensorEntity):
    """An Enedis sensor."""

    _attr_has_entity_name = True
    entity_description: EnedisSensorDescription

    def __init__(
        self, coordinator: EnedisCoordinator, description: EnedisSensorDescription
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.prm}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.prm)},
            name=f"Compteur Enedis {coordinator.prm}",
            manufacturer="Enedis",
            model="API Clients Entreprises (mesure_synchrone v3)",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_value(self) -> Any:
        """Return the sensor value."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra attributes."""
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)
