"""Shared pytest fixtures isolating settings cache and test environments."""

from __future__ import annotations

import pytest

from gosmart_graphite_agent.core.config import get_settings


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
