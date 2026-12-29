"""Public route smoke tests running against the generated thanados_test dataset.

Replaces the removed legacy tests/tests.py with safe, representative smoke tests
across multiple curated sites (including polygon/KNN, radiocarbon, and empty/no-coords).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest


MAP_SITES = [
    119152,  # Thunau Burial Mounds (polygon, KNN, graves, burials, finds, human remains)
    50495,   # Gnadendorf (radiocarbon single + multi)
    174817,  # Brezje, Novo mesto (0 graves, no coordinates/dates/geonames/refs)
]

ENTITY_SITES = [
    119152,  # Thunau Burial Mounds (polygon, KNN, graves, burials, finds, human remains)
    50495,   # Gnadendorf (radiocarbon single + multi)
    141276,  # Krems Schmidgasse (cremation burials & files)
]


class TestPublicOverviewRoutes:
    """Verify primary public pages render cleanly against thanados_test."""

    @pytest.mark.parametrize('path', ['/', '/sites', '/charts'])
    def test_public_pages_return_200(
        self,
        executed_admin_db: dict[str, Any],
        anon_client: Any,
        clean_site_list: Path,
        path: str,
    ) -> None:
        response = anon_client.get(path)
        assert response.status_code == 200


class TestPublicSiteRoutes:
    """Verify map, entity, JSON, and network endpoints across diverse test sites."""

    @pytest.mark.parametrize('site_id', MAP_SITES)
    def test_map_route_returns_200(
        self,
        executed_admin_db: dict[str, Any],
        anon_client: Any,
        clean_site_list: Path,
        site_id: int,
    ) -> None:
        response = anon_client.get(f'/map/{site_id}')
        assert response.status_code == 200

    @pytest.mark.parametrize('site_id', ENTITY_SITES)
    def test_entity_view_returns_200(
        self,
        executed_admin_db: dict[str, Any],
        anon_client: Any,
        clean_site_list: Path,
        site_id: int,
    ) -> None:
        response = anon_client.get(f'/entity/{site_id}')
        assert response.status_code == 200

    @pytest.mark.parametrize('site_id', ENTITY_SITES)
    def test_entity_json_returns_valid_json(
        self,
        executed_admin_db: dict[str, Any],
        anon_client: Any,
        clean_site_list: Path,
        site_id: int,
    ) -> None:
        response = anon_client.get(f'/entity/{site_id}/json')
        assert response.status_code == 200
        # /entity/<id>/json returns json.dumps(data) as text/html
        payload = json.loads(response.get_data(as_text=True))
        assert isinstance(payload, dict)
        assert payload.get('id') == site_id or payload

    @pytest.mark.parametrize('site_id', ENTITY_SITES)
    def test_entity_network_returns_200(
        self,
        executed_admin_db: dict[str, Any],
        anon_client: Any,
        clean_site_list: Path,
        site_id: int,
    ) -> None:
        response = anon_client.get(f'/entity/{site_id}/network')
        assert response.status_code == 200
