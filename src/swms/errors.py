"""User-facing error types for the swms bridge."""

from __future__ import annotations


class SwmsError(Exception):
    """Base class for failures that can be explained safely to the user."""


class ConfigError(SwmsError):
    """Invalid command-line configuration or environment value."""


class UnsafePathError(SwmsError):
    """A protocol/state file or directory failed a safety check."""


class SuperwhisperUnavailable(SwmsError):
    """The Superwhisper application is unavailable."""


class SuperwhisperError(SwmsError):
    """A Superwhisper protocol operation failed."""


class MiniSkydiveUnavailable(SwmsError):
    """The MiniSkydive local API could not be reached."""


class MiniSkydiveError(SwmsError):
    """A MiniSkydive protocol operation failed."""


class ConsentRequired(SwmsError):
    """Real desktop actions need explicit consent from the owner."""


class BridgeError(SwmsError):
    """The voice conversation loop could not continue."""
