"""
Music provider for Musika Berria, the Basque music platform of Berria (musikaberria.eus).

This is the skeleton: the instance loads and is visible in Music Assistant, with nothing to browse
yet. The catalogue, the playback and the library of an account arrive in the slices that follow.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from music_assistant.models.music_provider import MusicProvider

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.enums import ProviderFeature
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType

SUPPORTED_FEATURES: set[ProviderFeature] = set()


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize provider(instance) with given configuration."""
    return MusikaBerriaProvider(mass, manifest, config, SUPPORTED_FEATURES)


class MusikaBerriaProvider(MusicProvider):
    """Provider for the Musika Berria platform."""

    @property
    def is_streaming_provider(self) -> bool:
        """Return True: the catalogue of the platform is larger than the user's library."""
        return True
