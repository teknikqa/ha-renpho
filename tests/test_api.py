"""The API client against the fake cloud."""

from __future__ import annotations

import aiohttp
import pytest
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse as Response,
)

from custom_components.renpho_cloud.api import (
    BASE_URL,
    DEVICES,
    LOGIN,
    MEASUREMENTS,
    RenphoAuthError,
    RenphoClient,
    RenphoConnectionError,
    RenphoError,
    decrypt_bytes,
    encrypt,
    timestamp,
)

from .conftest import EMAIL, PASSWORD, USER_ID


@pytest.fixture
def client(hass, cloud) -> RenphoClient:
    return RenphoClient(async_get_clientsession(hass), EMAIL, PASSWORD)


def test_crypto_matches_the_app():
    # Vectors produced by the reference pycryptodome implementation.
    assert encrypt({}) == "b0LiByPBHmL5J19HjuIYDQ=="
    assert encrypt(b"") == "ZtDk/16Qik2UaElz2ZzmEg=="
    assert decrypt_bytes(encrypt({"a": "é"})) == b'{"a":"\\u00e9"}'


def test_timestamp_accepts_seconds_milliseconds_and_junk():
    assert timestamp({"timeStamp": 1_700_000_000}) == 1_700_000_000
    assert timestamp({"time_stamp": "1700000000000"}) == 1_700_000_000
    assert timestamp({"timeStamp": "soon"}) == 0
    assert timestamp({}) == 0


@pytest.mark.parametrize("oldest_first", [True, False])
async def test_latest_measurement_pages_through_every_record(
    client, cloud, oldest_first
):
    # 120 records = 3 pages; the newest sits on the last page when listed oldest first.
    stamps = range(1000, 1120) if oldest_first else range(1119, 999, -1)
    cloud.records = [{"timeStamp": t, "weight": 70} for t in stamps]

    assert (await client.latest_measurements())[USER_ID] == {
        "timeStamp": 1119,
        "weight": 70,
    }
    assert client.user_id == USER_ID
    assert cloud.calls(MEASUREMENTS[0]) == 3
    assert cloud.calls(MEASUREMENTS[1]) == 0


async def test_stops_paging_when_the_server_repeats_a_page(client, cloud):
    cloud.ignores_page_num = True
    cloud.records = [{"timeStamp": t, "weight": 70} for t in range(120)]

    assert (await client.latest_measurements())[USER_ID] == {
        "timeStamp": 49,
        "weight": 70,
    }
    assert cloud.calls(MEASUREMENTS[0]) == 2  # not _MAX_PAGES


async def test_family_members_are_read_with_their_own_user_id(client, cloud):
    cloud.family = [{"id": 77, "accountName": "Sam"}, {"accountName": "no id"}]
    cloud.records = [{"timeStamp": 5, "weight": 80}]
    cloud.member_records = {"77": [{"timeStamp": 9, "weight": 30}]}

    family = await client.family()
    assert family == {"77": "Sam"}
    assert await client.latest_measurements(family) == {
        USER_ID: {"timeStamp": 5, "weight": 80},
        "77": {"timeStamp": 9, "weight": 30},
    }
    assert cloud.calls(DEVICES) == 1  # tables are looked up once per poll


async def test_weight_only_scale_falls_back_to_legacy_endpoint(client, cloud):
    cloud.legacy_only = True
    cloud.records = [{"timeStamp": 5, "weight": 60}]
    assert (await client.latest_measurements())[USER_ID] == {
        "timeStamp": 5,
        "weight": 60,
    }


async def test_no_measurements_yet(client, cloud):
    assert await client.latest_measurements() == {USER_ID: None}


async def test_expired_token_logs_in_again(client, cloud):
    cloud.records = [{"timeStamp": 5, "weight": 60}]
    await client.latest_measurements()
    cloud.token = "token-2"  # server invalidates the old session

    assert (await client.latest_measurements())[USER_ID] == {
        "timeStamp": 5,
        "weight": 60,
    }
    assert cloud.calls(LOGIN) == 2


async def test_token_is_reused_between_polls(client, cloud):
    await client.latest_measurements()
    await client.latest_measurements()
    assert cloud.calls(LOGIN) == 1


async def test_wrong_password(client, cloud):
    cloud.password = "changed"
    with pytest.raises(RenphoAuthError):
        await client.latest_measurements()


async def test_undecryptable_login_is_not_a_bad_password(hass, aioclient_mock):
    # The server names the problem under "message", not "msg".
    aioclient_mock.post(
        BASE_URL + LOGIN,
        json={"code": -114, "message": "Decryption failed", "data": None},
    )
    client = RenphoClient(async_get_clientsession(hass), EMAIL, PASSWORD)
    with pytest.raises(RenphoError, match="Decryption failed") as exc:
        await client.login()
    assert not isinstance(exc.value, RenphoAuthError)


async def test_network_failure_is_not_an_auth_error(hass, aioclient_mock):
    aioclient_mock.post(BASE_URL + LOGIN, exc=aiohttp.ClientConnectionError())
    client = RenphoClient(async_get_clientsession(hass), EMAIL, PASSWORD)
    with pytest.raises(RenphoConnectionError):
        await client.login()


async def test_server_error_on_devices_falls_back_to_empty_object(hass, aioclient_mock):
    """A server that rejects the empty-bytes body still works via {}."""
    aioclient_mock.post(
        BASE_URL + LOGIN,
        json={"code": 0, "data": encrypt({"login": {"id": 1, "token": "t"}})},
    )
    seen = []

    async def devices(method, url, data):
        seen.append(decrypt_bytes(data["encryptData"]))
        if seen[-1] == b"":
            return Response(method, url, status=500)
        return Response(method, url, json={"code": 0, "data": encrypt({"scale": []})})

    aioclient_mock.post(BASE_URL + DEVICES, side_effect=devices)
    client = RenphoClient(async_get_clientsession(hass), EMAIL, PASSWORD)

    assert await client.latest_measurements() == {"1": None}
    assert seen == [b"", b"{}"]


async def test_saved_token_skips_login_and_a_dead_one_falls_back(hass, cloud):
    session = async_get_clientsession(hass)
    good = RenphoClient(session, EMAIL, PASSWORD, "token-1", USER_ID)
    await good.latest_measurements()
    assert cloud.calls(LOGIN) == 0

    stale = RenphoClient(session, EMAIL, PASSWORD, "dead", USER_ID)
    await stale.latest_measurements()
    assert cloud.calls(LOGIN) == 1
