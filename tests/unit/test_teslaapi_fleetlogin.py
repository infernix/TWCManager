"""
Unit tests for the TeslaAPI FleetAPI Authorization Code login flow.

Two variants are auto-selected by whether a client secret is configured:
  - PKCE / public client (default, no secret): code_challenge, no audience,
    tokens exchanged at auth.tesla.com.
  - Confidential client (secret set): client_secret + audience, tokens
    exchanged at the regional fleet-auth endpoint.
"""

from urllib.parse import urlsplit, parse_qs
import time

import jwt

import pytest
from unittest.mock import Mock, patch

PKCE_TOKEN_URL = "https://auth.tesla.com/oauth2/v3/token"
CONF_TOKEN_URL = "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token"
REDIRECT = "https://twc.example.com/teslaAccount/callback"


def make_master(**config_overrides):
    """Mock master whose .config carries the FleetAPI login settings.

    Defaults to the PKCE flow (no client secret); pass teslaApiClientSecret to
    exercise the confidential flow.
    """
    cfg = {
        "teslaApiClientID": "my-client-id",
        "teslaApiRedirectUri": REDIRECT,
    }
    cfg.update(config_overrides)

    master = Mock()
    master.config = {"config": cfg, "vehicle": {"teslaAPI": {"enabled": True}}}
    # tokenSyncEnabled() must be falsey or setCarApiBearerToken refuses the token
    master.tokenSyncEnabled.return_value = False
    return master


def new_api(**config_overrides):
    from TWCManager.Vehicle.TeslaAPI import TeslaAPI

    api = TeslaAPI(make_master(**config_overrides))
    # Start each test without inherited class-level token state
    api.carApiBearerToken = ""
    api.carApiRefreshToken = ""
    api.carApiLastErrorTime = 0
    api.errorCount = 0
    return api


@pytest.fixture
def pkce_api():
    return new_api()  # no secret -> PKCE


@pytest.fixture
def conf_api():
    return new_api(teslaApiClientSecret="my-client-secret", teslaApiRegion="NA")


class TestMode:
    def test_pkce_is_default(self, pkce_api):
        assert pkce_api.usePKCE() is True
        info = pkce_api.teslaLoginInfo()
        assert info["configured"] is True and info["pkce"] is True

    def test_secret_selects_confidential(self, conf_api):
        assert conf_api.usePKCE() is False
        assert conf_api.teslaLoginInfo()["pkce"] is False

    def test_not_configured_without_client_id(self):
        api = new_api(teslaApiClientID="")
        assert api.getLoginURL("NA") == ""
        assert api.teslaLoginInfo()["configured"] is False
        assert api.fleetTokenExchange("auth-code", "state") == "not_configured"


class TestLoginURL:
    def test_pkce_url_has_challenge_no_audience(self, pkce_api):
        qs = parse_qs(urlsplit(pkce_api.getLoginURL("NA")).query)
        assert qs["response_type"] == ["code"]
        assert qs["client_id"] == ["my-client-id"]
        assert qs["redirect_uri"] == [REDIRECT]
        assert qs["code_challenge_method"] == ["S256"]
        assert qs["code_challenge"][0]
        assert "audience" not in qs
        # location scope is needed for home geofencing
        assert "vehicle_location" in qs["scope"][0]
        assert "vehicle_charging_cmds" in qs["scope"][0]
        assert pkce_api._TeslaAPI__loginState == qs["state"][0]

    def test_confidential_url_has_audience_no_challenge(self, conf_api):
        qs = parse_qs(urlsplit(conf_api.getLoginURL("EU")).query)
        assert qs["audience"] == ["https://fleet-api.prd.eu.vn.cloud.tesla.com"]
        assert "code_challenge" not in qs


class TestTokenExchange:
    def test_state_mismatch_rejected(self, pkce_api, requests_mock):
        adapter = requests_mock.post(PKCE_TOKEN_URL, json={})
        pkce_api.getLoginURL("NA")
        assert pkce_api.fleetTokenExchange("auth-code", "wrong") == "state_mismatch"
        assert adapter.call_count == 0
        assert pkce_api.getCarApiBearerToken() == ""

    def test_pkce_exchange_uses_verifier_no_secret(self, pkce_api, requests_mock):
        requests_mock.post(
            PKCE_TOKEN_URL,
            json={"access_token": "A", "refresh_token": "R", "expires_in": 28800},
        )
        state = parse_qs(urlsplit(pkce_api.getLoginURL("NA")).query)["state"][0]
        assert pkce_api.fleetTokenExchange("auth-code", state) == "success"
        assert pkce_api.getCarApiBearerToken() == "A"
        assert pkce_api.getCarApiRefreshToken() == "R"

        body = parse_qs(requests_mock.last_request.text)
        assert body["grant_type"] == ["authorization_code"]
        assert body["client_id"] == ["my-client-id"]
        assert body["code"] == ["auth-code"]
        assert body["redirect_uri"] == [REDIRECT]
        assert body["code_verifier"][0]
        assert "client_secret" not in body
        assert "audience" not in body
        # state + verifier consumed
        assert pkce_api._TeslaAPI__loginState is None
        assert pkce_api._TeslaAPI__loginVerifier is None

    def test_confidential_exchange_uses_secret_audience(self, conf_api, requests_mock):
        requests_mock.post(
            CONF_TOKEN_URL,
            json={"access_token": "A", "refresh_token": "R", "expires_in": 28800},
        )
        state = parse_qs(urlsplit(conf_api.getLoginURL("NA")).query)["state"][0]
        assert conf_api.fleetTokenExchange("auth-code", state) == "success"

        body = parse_qs(requests_mock.last_request.text)
        assert body["client_secret"] == ["my-client-secret"]
        assert body["audience"] == ["https://fleet-api.prd.na.vn.cloud.tesla.com"]
        assert "code_verifier" not in body

    def test_tesla_error_returned(self, pkce_api, requests_mock):
        requests_mock.post(PKCE_TOKEN_URL, json={"error": "invalid_grant"})
        state = parse_qs(urlsplit(pkce_api.getLoginURL("NA")).query)["state"][0]
        assert pkce_api.fleetTokenExchange("auth-code", state) == "invalid_grant"
        assert pkce_api.getCarApiBearerToken() == ""

    def test_paste_back_path(self, pkce_api, requests_mock):
        requests_mock.post(
            PKCE_TOKEN_URL,
            json={"access_token": "A", "refresh_token": "R", "expires_in": 28800},
        )
        state = parse_qs(urlsplit(pkce_api.getLoginURL("NA")).query)["state"][0]
        pasted = f"{REDIRECT}?code=pasted-code&state={state}"
        assert pkce_api.saveApiToken(pasted) == "success"
        assert parse_qs(requests_mock.last_request.text)["code"] == ["pasted-code"]


def owner_token(**claims):
    return jwt.encode(
        {
            "aud": ["https://owner-api.teslamotors.com"],
            "ou_code": "EU",
            "exp": int(time.time()) + 7200,
            **claims,
        },
        key="",
        algorithm="none",
    )


def test_owner_audience_takes_precedence_over_region():
    api = new_api(teslaApiClientID="")
    api.setCarApiBearerToken(owner_token())
    assert api.getCarApiBaseURL() == "https://owner-api.teslamotors.com/api/1/vehicles"
    api.setCarApiBearerToken(
        jwt.encode(
            {
                "aud": ["https://fleet-api.prd.eu.vn.cloud.tesla.com"],
                "ou_code": "EU",
            },
            key="",
            algorithm="none",
        )
    )
    assert (
        api.getCarApiBaseURL()
        == "https://fleet-api.prd.eu.vn.cloud.tesla.com/api/1/vehicles"
    )


def test_owner_refresh_needs_no_fleet_registration_and_persists_tokens(requests_mock):
    api = new_api(teslaApiClientID="")
    api.setCarApiBearerToken(owner_token(exp=int(time.time()) - 1))
    api.carApiRefreshToken = "test-refresh-old"
    replacement = owner_token()
    requests_mock.post(
        PKCE_TOKEN_URL,
        json={
            "access_token": replacement,
            "refresh_token": "test-refresh-new",
            "expires_in": 7200,
        },
    )
    assert api.apiRefresh() is True
    assert requests_mock.last_request.json()["client_id"] == "ownerapi"
    assert "client_secret" not in requests_mock.last_request.json()
    assert api.getCarApiBearerToken() == replacement
    assert api.getCarApiRefreshToken() == "test-refresh-new"
    assert api.getCarApiBaseURL() == "https://owner-api.teslamotors.com/api/1/vehicles"
    api.master.queue_background_task.assert_called_with({"cmd": "saveSettings"})


def test_owner_refresh_can_recover_missing_access_token(requests_mock):
    api = new_api(teslaApiClientID="")
    requests_mock.post(
        PKCE_TOKEN_URL,
        json={
            "access_token": owner_token(),
            "refresh_token": "test-refresh-new",
            "expires_in": 7200,
        },
    )
    assert api.setCarApiRefreshToken("test-refresh-old") is True
    assert requests_mock.last_request.json()["client_id"] == "ownerapi"
    assert api.getCarApiBaseURL() == "https://owner-api.teslamotors.com/api/1/vehicles"


@pytest.mark.parametrize(
    "configuration,endpoint",
    [
        ({}, PKCE_TOKEN_URL),
        ({"teslaApiClientSecret": "test-client-secret"}, CONF_TOKEN_URL),
    ],
)
def test_explicit_fleet_refresh_keeps_configured_client(
    configuration, endpoint, requests_mock
):
    api = new_api(**configuration)
    token = jwt.encode({"ou_code": "EU"}, key="", algorithm="none")
    api.setCarApiBearerToken(token)
    api.carApiRefreshToken = "test-fleet-refresh"
    requests_mock.post(
        endpoint,
        json={
            "access_token": token,
            "refresh_token": "test-fleet-refresh-new",
            "expires_in": 7200,
        },
    )
    assert api.apiRefresh() is True
    assert requests_mock.last_request.json()["client_id"] == "my-client-id"
    assert (
        api.getCarApiBaseURL()
        == "https://fleet-api.prd.eu.vn.cloud.tesla.com/api/1/vehicles"
    )


def test_owner_token_never_uses_non_owner_proxy(requests_mock):
    api = new_api(teslaApiClientID="", teslaProxy="https://fleet-proxy.example")
    api.setCarApiBearerToken(owner_token())
    assert api.car_api_available() is False
    assert requests_mock.called is False


def test_failed_refresh_clears_rejected_credentials_without_logging_them(
    requests_mock, caplog
):
    api = new_api(teslaApiClientID="")
    token = owner_token()
    api.setCarApiBearerToken(token)
    api.carApiRefreshToken = "test-refresh-rejected"
    requests_mock.post(PKCE_TOKEN_URL, status_code=401, text="test-refresh-rejected")
    assert api.apiRefresh() is False
    assert api.getCarApiBearerToken() == ""
    assert api.getCarApiRefreshToken() == ""
    assert token not in caplog.text
    assert "test-refresh-rejected" not in caplog.text


def test_vehicle_read_retries_expired_owner_token_with_refreshed_credentials(
    requests_mock,
):
    api = new_api(teslaApiClientID="")
    api.setCarApiBearerToken(owner_token())
    api.carApiRefreshToken = "test-refresh-old"
    replacement = owner_token(sub="renewed")
    requests_mock.post(
        PKCE_TOKEN_URL,
        json={
            "access_token": replacement,
            "refresh_token": "test-refresh-new",
            "expires_in": 7200,
        },
    )
    url = api.getCarApiBaseURL() + "/10"
    requests_mock.get(
        url,
        [
            {"status_code": 401, "text": "expired"},
            {"json": {"response": {"state": "online"}}},
        ],
    )
    with patch("TWCManager.Vehicle.TeslaAPI.Thread"):
        api.addVehicle({"vin": "VIN_A", "id": 10})
    result, response = api.getCarApiVehicles()[0].get_car_api(url, checkReady=False)
    assert result is True
    assert response["state"] == "online"
    assert (
        requests_mock.last_request.headers["Authorization"] == "Bearer " + replacement
    )


def test_background_refresh_is_single_flight_and_releases_worker_on_failure():
    api = new_api(teslaApiClientID="")
    api.carApiRefreshToken = "old"
    with patch("TWCManager.Vehicle.TeslaAPI.Thread") as thread:
        api.refreshTokenIfNeeded(background=True)
        api.refreshTokenIfNeeded(background=True)
        thread.assert_called_once()
        worker = thread.call_args.kwargs["target"]
    with patch.object(api, "refreshTokenIfNeeded", side_effect=RuntimeError("network")):
        with pytest.raises(RuntimeError):
            worker()
    assert api._refreshWorkerLock.acquire(blocking=False)
    api._refreshWorkerLock.release()


def test_background_refresh_skips_valid_and_synced_credentials():
    api = new_api(teslaApiClientID="")
    api.setCarApiBearerToken(owner_token())
    api.carApiRefreshToken = "old"
    api.carApiTokenExpireTime = time.time() + 7200
    with patch("TWCManager.Vehicle.TeslaAPI.Thread") as thread:
        api.refreshTokenIfNeeded(background=True)
        api.carApiTokenExpireTime = 0
        api.master.tokenSyncEnabled.return_value = True
        api.refreshTokenIfNeeded(background=True)
    thread.assert_not_called()


@pytest.mark.parametrize("operation", ["rate", "wake", "limit"])
def test_vehicle_command_refreshes_expired401_once(operation, requests_mock):
    api = new_api(teslaApiClientID="")
    api.setCarApiBearerToken(owner_token())
    api.carApiRefreshToken = "old"
    replacement = owner_token(sub="renewed")
    requests_mock.post(PKCE_TOKEN_URL, json={
        "access_token": replacement, "refresh_token": "new", "expires_in": 7200,
    })
    vehicle = Mock(VIN="VIN_A")
    api.master.chargingPriorityBlocksStart.return_value = False
    api.master.isVehicleStopPending.return_value = False
    suffix = {"rate": "/command/set_charging_amps", "wake": "/wake_up",
              "limit": "/command/set_charge_limit"}[operation]
    url = api.getCarApiBaseURL() + "/VIN_A" + suffix
    requests_mock.post(url, [
        {"status_code": 401, "text": "expired"},
        {"json": {"response": {"result": True, "state": "online"}}},
    ])
    if operation == "rate":
        assert api.setChargeRate(16, vehicle)["response"]["result"] is True
    elif operation == "wake":
        assert api.wakeVehicle(vehicle)["response"]["state"] == "online"
    else:
        from TWCManager.Vehicle.TeslaAPI import CarApiVehicle
        vehicle.carapi = api
        vehicle.verifyCert = True
        vehicle.ready.return_value = True
        api.getCarApiRetryRemaining = Mock(return_value=0)
        assert CarApiVehicle._write_charge_limit(vehicle, 80) is True
    assert requests_mock.last_request.headers["Authorization"] == "Bearer " + replacement


@pytest.mark.parametrize("body", ["expired", "<html>revoked</html>"])
def test_command401_is_bounded_and_never_parses_html_as_success(body, requests_mock):
    import requests

    api = new_api(teslaApiClientID="")
    api.setCarApiBearerToken(owner_token())
    api.carApiRefreshToken = "old"
    requests_mock.post(PKCE_TOKEN_URL, json={
        "access_token": owner_token(sub="new"), "refresh_token": "new", "expires_in": 7200,
    })
    url = api.getCarApiBaseURL() + "/VIN_A/command/charge_stop"
    requests_mock.post(url, status_code=401, text=body)
    with pytest.raises(requests.exceptions.HTTPError):
        api._vehicleCommandPost(url, {"Authorization": "Bearer " + api.getCarApiBearerToken()})
    commands = [r for r in requests_mock.request_history if r.url == url]
    assert len(commands) == (2 if body == "expired" else 1)
    assert api.getCarApiBearerToken() == ""


def test_concurrent_refresh_waiter_never_spends_rotated_refresh_token():
    from threading import Event, Thread

    api = new_api(teslaApiClientID="")
    api.carApiRefreshToken = "old"
    observed = Event()
    original = api.getCarApiRefreshToken

    def token_read():
        token = original()
        observed.set()
        return token

    api.getCarApiRefreshToken = token_read
    result = []
    with patch.object(api, "_apiRefreshLocked") as refresh:
        with api._refreshLock:
            thread = Thread(target=lambda: result.append(api.apiRefresh()))
            thread.start()
            assert observed.wait(2)
            api.carApiRefreshToken = "rotated"
            api.carApiBearerToken = "replacement"
        thread.join(2)
        assert not thread.is_alive()
        refresh.assert_not_called()
    assert result == [True]


def test_synced_credentials_never_refresh_even_for_direct_call():
    api = new_api(teslaApiClientID="")
    api.master.tokenSyncEnabled.return_value = True
    with patch.object(api, "_apiRefreshLocked") as refresh:
        assert api.apiRefresh() is False
    refresh.assert_not_called()


def test_rate_retry_rechecks_stop_hold_after_token_refresh(requests_mock):
    api = new_api(teslaApiClientID="")
    api.setCarApiBearerToken(owner_token())
    api.carApiRefreshToken = "old"
    vehicle = Mock(VIN="VIN_A")
    api.master.chargingPriorityBlocksStart.return_value = False
    api.master.isVehicleStopPending.side_effect = [False, True]
    requests_mock.post(PKCE_TOKEN_URL, json={
        "access_token": owner_token(sub="renewed"), "refresh_token": "new", "expires_in": 7200,
    })
    url = api.getCarApiBaseURL() + "/VIN_A/command/set_charging_amps"
    requests_mock.post(url, status_code=401, text="expired")
    assert api.setChargeRate(16, vehicle) is False
    assert len([r for r in requests_mock.request_history if r.url == url]) == 1


def test_startup_sync_survives_settings_and_hourly_sync_accepts_new_pair(requests_mock):
    api = new_api(teslaApiClientID="")
    first, second = owner_token(sub="first"), owner_token(sub="second")
    assert api.applySyncedTokens(first, "source-refresh-1")
    assert api.apiRefresh() is False  # source not registered yet
    api.restoreApiTokens(owner_token(sub="stale"), "stale-refresh", 0)
    assert api.getCarApiBearerToken() == first
    api.master.tokenSyncEnabled.return_value = True
    assert api.applySyncedTokens(second, "source-refresh-2")
    assert api.getCarApiBearerToken() == second
    assert api.getCarApiRefreshToken() == "source-refresh-2"
    assert api.getCarApiTokenExpireTime() == 99999 * 99999 * 99999
    assert api.setCarApiBearerToken("typed") is False
    assert api.setCarApiRefreshToken("typed") is False
    assert not requests_mock.called


def test_saved_synced_sentinel_becomes_real_token_expiry_when_sync_disabled():
    api = new_api(teslaApiClientID="")
    expiry = int(time.time()) + 1234
    api.restoreApiTokens(owner_token(exp=expiry), "refresh", 99999 * 99999 * 99999)
    assert api.getCarApiTokenExpireTime() == expiry
    assert api._ownerToken is True


def test_teslamate_hourly_writer_uses_atomic_sync_entrypoint():
    from TWCManager.Vehicle.TeslaMateVehicle import TeslaMateVehicle

    api = new_api(teslaApiClientID="")
    api.master.tokenSyncEnabled.return_value = True
    tm = TeslaMateVehicle.__new__(TeslaMateVehicle)
    tm.master = api.master
    tm.master.getModuleByName.return_value = api
    tm._TeslaMateVehicle__db_host = "db"
    tm._TeslaMateVehicle__db_name = "db"
    tm._TeslaMateVehicle__db_user = "user"
    tm._TeslaMateVehicle__db_pass = "test-password"
    tm.decrypt_data = lambda value: value
    connection = Mock()
    cursor = connection.cursor.return_value
    cursor.fetchone.side_effect = [(owner_token(sub="first"), "r1"),
                                  (owner_token(sub="second"), "r2")]
    with patch("TWCManager.Vehicle.TeslaMateVehicle.psycopg2.connect", return_value=connection):
        tm.doSyncTokens(True)
        first = api.getCarApiBearerToken()
        tm.doSyncTokens()
    assert api.getCarApiBearerToken() != first
    assert api.getCarApiRefreshToken() == "r2"
    assert cursor.close.call_count == 2
    assert connection.close.call_count == 2
