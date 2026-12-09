"""Tests of the provider, loaded by a real server."""

from __future__ import annotations

from music_assistant_models.enums import ProviderTier

from music_assistant.mass import MusicAssistant
from music_assistant.models.music_provider import MusicProvider
from tests import DOMAIN


async def test_provider_loads(mass: MusicAssistant) -> None:
    """The server loads the provider from this repository as a community provider."""
    assert mass.get_provider_manifest(DOMAIN).tier == ProviderTier.COMMUNITY


async def test_the_provider_is_set_up_with_its_domain(mass: MusicAssistant) -> None:
    """An instance of the provider is added to the server and answers to its own domain."""
    step = await mass.config.setup_provider(DOMAIN)
    assert step.result is not None
    provider = mass.get_provider(step.result["instance_id"])
    assert isinstance(provider, MusicProvider)
    assert provider.domain == DOMAIN
    assert provider.is_streaming_provider is True
