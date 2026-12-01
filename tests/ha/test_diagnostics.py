"""Home Assistant's diagnostics carry the service's file (docs/spec/diagnostics.md
in the service's repository)."""

from pytest_homeassistant_custom_component.components.diagnostics import get_diagnostics_for_config_entry

from custom_components.mira.const import MIN_SERVICE, VERSION

from .conftest import AGENT_URL

STATUS = {"pending_messages": 0, "quiet_mode": False, "problems": [], "version": "0.45.0"}
FILE = {"mira": {"version": "0.45.0"}, "cleaned": ["person names"]}


async def test_DG08_home_assistants_diagnostics_carry_the_services_file(hass, hass_client, aioclient_mock, entry):
    """DG-08: the integration's version, its settings named without their values,
    and the service's file as it came."""
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=STATUS)
    aioclient_mock.get(f"{AGENT_URL}/v1/diagnostics", json=FILE)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    got = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert got["integration"]["version"] == VERSION
    assert got["integration"]["min_service"] == MIN_SERVICE
    assert "secret" not in str(got) and AGENT_URL not in str(got)
    assert "token" in got["integration"]["data"]
    assert got["service"] == FILE
    assert got["music_assistant"] is None


async def test_DG09_an_older_service_is_named_in_the_diagnostics(hass, hass_client, aioclient_mock, entry):
    """DG-09: a service that answers 404 for the file is named as older."""
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json=STATUS)
    aioclient_mock.get(f"{AGENT_URL}/v1/diagnostics", status=404)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    got = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert got["service"] == {"error": "the service is older than 0.45.0 and has no diagnostics"}
