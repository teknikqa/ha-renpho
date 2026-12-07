"""Sensors for the latest Renpho measurement."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfMass, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .api import timestamp
from .const import DOMAIN
from .coordinator import RenphoConfigEntry, RenphoCoordinator

PARALLEL_UPDATES = 0

MEASURED_AT = "measured_at"


def _mass(
    key: str,
    translation_key: str | None = None,
    *,
    enabled: bool = True,
    precision: int = 1,
) -> SensorEntityDescription:
    # Renpho stores kilograms; the weight device class lets each user pick lb or st.
    return SensorEntityDescription(
        key=key,
        translation_key=translation_key,
        device_class=SensorDeviceClass.WEIGHT,
        native_unit_of_measurement=UnitOfMass.KILOGRAMS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=precision,
        entity_registry_enabled_default=enabled,
    )


def _metric(
    key: str,
    translation_key: str,
    unit: str | None = None,
    *,
    enabled: bool = True,
    precision: int = 1,
) -> SensorEntityDescription:
    return SensorEntityDescription(
        key=key,
        translation_key=translation_key,
        native_unit_of_measurement=unit,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=precision,
        entity_registry_enabled_default=enabled,
    )


# Segmental fields are named <prefix>BodyFatMass and <prefix>MuscleMass. Only
# scales with hand electrodes report them, so they start disabled.
_SEGMENTS = {
    "la": "left_arm",
    "ra": "right_arm",
    "ll": "left_leg",
    "rl": "right_leg",
    "t": "trunk",
}
_SEGMENT_SENSORS = tuple(
    _mass(f"{prefix}{field}", f"{name}_{kind}", enabled=False, precision=2)
    for field, kind in (("BodyFatMass", "fat_mass"), ("MuscleMass", "muscle_mass"))
    for prefix, name in _SEGMENTS.items()
)

# key is the field name in the API record.
SENSORS = (
    _mass("weight"),
    _metric("bmi", "bmi"),
    _metric("bodyfat", "body_fat", PERCENTAGE),
    _metric("water", "body_water", PERCENTAGE),
    _metric("muscle", "skeletal_muscle", PERCENTAGE),
    _metric("protein", "protein", PERCENTAGE),
    _metric("subfat", "subcutaneous_fat", PERCENTAGE),
    _metric("visfat", "visceral_fat"),
    _metric("bmr", "bmr", "kcal/d", precision=0),
    _metric("bodyage", "body_age", UnitOfTime.YEARS, precision=0),
    # Confirmed on a live record: fatFreeWeight = sinew + bone, all in kg.
    _mass("sinew", "muscle_mass"),
    _mass("bone", "bone_mass"),
    _mass("fatFreeWeight", "fat_free_weight"),
    _mass("smmMass", "skeletal_muscle_mass"),
    _metric("bodyScore", "body_score", precision=0),
    _metric("whr", "waist_hip_ratio", precision=2),
    *_SEGMENT_SENSORS,
    # Only some scales measure these.
    _metric("heartRate", "heart_rate", "bpm", enabled=False),
    _metric("cardiacIndex", "cardiac_index", enabled=False),
    SensorEntityDescription(
        key=MEASURED_AT,
        translation_key="last_measurement",
        device_class=SensorDeviceClass.TIMESTAMP,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RenphoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a device of sensors for the owner and each family member."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    @callback
    def add_new_people() -> None:
        new = [user_id for user_id in coordinator.data or {} if user_id not in known]
        known.update(new)
        async_add_entities(
            RenphoSensor(coordinator, user_id, desc)
            for user_id in new
            for desc in SENSORS
        )

    add_new_people()
    # A family member added in the app shows up at the next poll.
    entry.async_on_unload(coordinator.async_add_listener(add_new_people))


class RenphoSensor(CoordinatorEntity[RenphoCoordinator], SensorEntity):
    """One field of one person's newest measurement."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: RenphoCoordinator,
        user_id: str,
        description: SensorEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._user_id = user_id
        entry = coordinator.config_entry
        # The owner's user id is the entry's unique id, so their ids are unchanged.
        self._attr_unique_id = f"{user_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, user_id)},
            name=coordinator.family.get(user_id, entry.title),
            manufacturer="Renpho",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_value(self) -> float | datetime | None:
        record = (self.coordinator.data or {}).get(self._user_id)
        if not record:
            return None
        if self.entity_description.key == MEASURED_AT:
            ts = timestamp(record)
            return dt_util.utc_from_timestamp(ts) if ts else None
        try:
            # Renpho reports 0 for anything the scale did not measure.
            return float(record.get(self.entity_description.key)) or None
        except (TypeError, ValueError):
            return None
