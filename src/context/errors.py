"""Errors for requests that cannot be represented without losing meaning."""


class ProviderSerializationError(ValueError):
    """A safe, static incompatibility description produced by an adapter."""

