"""A failure of an audio integration scheduled at boot must leave Gateway usable."""

import pytest
from homeassistant import setup

from custom_components.sberhome.const import DOMAIN


@pytest.mark.parametrize("optional_domain", ["zeroconf", "media_source"])
async def test_gateway_setup_with_optional_audio_integration_failing_at_boot(
    hass, sberhome_integration, monkeypatch, optional_domain
):
    assert await setup.async_setup_component(hass, "http", {})
    setup.async_set_domains_to_be_loaded(hass, {DOMAIN, optional_domain})
    original_setup = setup._async_setup_component

    async def setup_component(instance, domain, config):
        if domain == optional_domain:
            return False
        return await original_setup(instance, domain, config)

    # Replace only the component's failing setup; HA still schedules dependencies,
    # interprets the real manifest and performs the complete SberHome setup.
    monkeypatch.setattr(setup, "_async_setup_component", setup_component)
    gateway_ready = await setup.async_setup_component(hass, DOMAIN, {})
    assert not await setup.async_setup_component(hass, optional_domain, {})
    assert gateway_ready
    assert hass.services.has_service(DOMAIN, "refresh")
