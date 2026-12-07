"""Config flow, setup, sensors and reauth, end to end against the fake cloud."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.renpho_cloud.api import LOGIN, RenphoConnectionError, RenphoError
from custom_components.renpho_cloud.const import DOMAIN

from .conftest import EMAIL, PASSWORD, USER_ID

CREDENTIALS = {CONF_EMAIL: EMAIL, CONF_PASSWORD: PASSWORD}
RECORD = {
    "timeStamp": 1_700_000_000,
    "weight": "81.5",
    "bodyfat": 19.2,
    "bmr": 1750,
    "sinew": 52.4,
    "bone": 3.2,
    "smmMass": 30.5,
    "bodyScore": 82.0,
    "whr": 0.88,
    "laBodyFatMass": 1.1,
    "tMuscleMass": 24.6,
    "heartRate": 0,
}


async def _add_entry(hass, password=PASSWORD) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=USER_ID,
        title=EMAIL,
        data={CONF_EMAIL: EMAIL, CONF_PASSWORD: password},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (RenphoError("login: code=-114 msg=Decryption failed"), "login_rejected"),
        (RenphoConnectionError("timeout"), "cannot_connect"),
    ],
)
async def test_user_flow_tells_a_refusal_from_a_network_failure(
    hass, cloud, caplog, error, key
):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(
        "custom_components.renpho_cloud.config_flow.RenphoClient.login",
        side_effect=error,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], CREDENTIALS
        )
    assert result["errors"] == {"base": key}
    assert ("-114" in caplog.text) == (key == "login_rejected")


async def test_user_flow_creates_entry_and_sensors(hass, cloud):
    cloud.records = [RECORD]

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EMAIL: EMAIL, CONF_PASSWORD: "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], CREDENTIALS
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USER_ID
    await hass.async_block_till_done()

    states = {
        s.entity_id.removeprefix("sensor.me_example_com_"): s.state
        for s in hass.states.async_all("sensor")
    }
    assert states == {
        "weight": "81.5",
        "bmi": "unknown",
        "body_fat": "19.2",
        "body_water": "unknown",
        "skeletal_muscle": "unknown",
        "protein": "unknown",
        "subcutaneous_fat": "unknown",
        "visceral_fat": "unknown",
        "basal_metabolic_rate": "1750.0",
        "body_age": "unknown",
        "muscle_mass": "52.4",
        "bone_mass": "3.2",
        "fat_free_weight": "unknown",
        "skeletal_muscle_mass": "30.5",
        "body_score": "82.0",
        "waist_to_hip_ratio": "0.88",
        "last_measurement": "2023-11-14T22:13:20+00:00",
    }


async def test_segment_sensors_exist_but_start_disabled(hass, cloud, entity_registry):
    cloud.records = [RECORD]
    await _add_entry(hass)

    disabled = {
        e.unique_id.removeprefix(f"{USER_ID}_")
        for e in entity_registry.entities.values()
        if e.disabled_by
    }
    assert disabled == {
        *(f"{p}BodyFatMass" for p in ("la", "ra", "ll", "rl", "t")),
        *(f"{p}MuscleMass" for p in ("la", "ra", "ll", "rl", "t")),
        "heartRate",
        "cardiacIndex",
    }
    assert hass.states.get("sensor.me_example_com_trunk_muscle_mass") is None


async def test_same_account_cannot_be_added_twice(hass, cloud):
    await _add_entry(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}, data=CREDENTIALS
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_changed_password_triggers_reauth_and_recovers(hass, cloud):
    entry = await _add_entry(hass, password="stale")
    assert entry.state is ConfigEntryState.SETUP_ERROR
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == "reauth"

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], CREDENTIALS
    )
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.data[CONF_PASSWORD] == PASSWORD
    assert entry.state is ConfigEntryState.LOADED


async def test_unload(hass, cloud):
    entry = await _add_entry(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_token_is_saved_and_reused_after_a_restart(hass, cloud):
    cloud.records = [RECORD]
    entry = await _add_entry(hass)
    assert entry.data["token"] == "token-1"
    assert entry.data["user_id"] == USER_ID
    assert cloud.calls(LOGIN) == 1

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert cloud.calls(LOGIN) == 1  # the saved token was used, not a new login


async def test_poll_interval_option(hass, cloud):
    cloud.records = [RECORD]
    entry = await _add_entry(hass)
    assert entry.runtime_data.update_interval == timedelta(minutes=30)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"poll_minutes": 10}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.runtime_data.update_interval == timedelta(minutes=10)


async def test_diagnostics_hide_the_account(hass, cloud):
    from custom_components.renpho_cloud.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    cloud.records = [{**RECORD, "userId": USER_ID}]
    entry = await _add_entry(hass)

    result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["latest_records"][0]["weight"] == RECORD["weight"]
    text = str(result)
    assert EMAIL not in text and PASSWORD not in text and USER_ID not in text


async def test_family_members_get_their_own_device(hass, cloud):
    cloud.records = [RECORD]
    cloud.family = [{"id": 77, "accountName": "Sam"}]
    cloud.member_records = {"77": [{"timeStamp": 1_700_000_100, "weight": 30.5}]}
    entry = await _add_entry(hass)

    assert hass.states.get("sensor.me_example_com_weight").state == "81.5"
    assert hass.states.get("sensor.sam_weight").state == "30.5"

    # A member added later in the app appears at the next poll.
    cloud.family.append({"id": 78, "accountName": "Alex"})
    cloud.member_records["78"] = [{"timeStamp": 1_700_000_200, "weight": 20}]
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.alex_weight").state == "20.0"


async def test_failed_family_lookup_keeps_member_sensors(hass, cloud):
    cloud.records = [RECORD]
    cloud.family = [{"id": 77, "accountName": "Sam"}]
    cloud.member_records = {"77": [{"timeStamp": 1_700_000_100, "weight": 30.5}]}
    entry = await _add_entry(hass)

    cloud.family_fails = True
    cloud.member_records["77"].append({"timeStamp": 1_700_000_900, "weight": 31})
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert entry.runtime_data.last_update_success
    assert hass.states.get("sensor.sam_weight").state == "31.0"
