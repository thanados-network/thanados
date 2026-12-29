"""Tests for GET/POST /admin/ dashboard rendering, quality checks, and site_list.txt."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class TestAdminDashboard:
    """Verify GET /admin/ rendering and quality-assurance lists."""

    def test_dashboard_renders_all_test_sites_and_quality_lists(
        self,
        executed_admin_db: dict[str, Any],
        admin_client: Any,
        clean_site_list: Path,
    ) -> None:
        response = admin_client.get('/admin/')
        assert response.status_code == 200
        body = response.get_data(as_text=True)

        # Representative sites from the 10-site subset appear in the dashboard
        # (Jinja's tojson escapes non-ASCII characters such as 'ü' as '\u00fc')
        for site_id, site_name in (
            (119152, 'Thunau Burial Mounds'),
            (46889, 'Wien Mariahilfergürtel'),
            (50495, 'Gnadendorf'),
            (174817, 'Brezje, Novo mesto'),
            (47385, 'Ordning'),
            (279795, 'Weiden am See'),
            (125164, 'Stotzing'),
            (141276, 'Krems Schmidgasse'),
            (280622, 'St. Ulrich'),
            (208359, 'Runder Berg'),
        ):
            escaped_name = json.dumps(site_name)[1:-1]
            assert str(site_id) in body, f'Site ID {site_id} missing from /admin/ HTML'
            assert site_name in body or escaped_name in body, (
                f'Site {site_name!r} missing from /admin/ HTML'
            )

        # 174817 (Brezje, Novo mesto) appears in missing coordinates & missing geonames
        assert '174817' in body
        assert 'No Coordinates:' in body
        # 208359 (Runder Berg) appears in missing main ref & missing file references table
        assert 'id="file_198237"' in body
        assert 'No File Reference:' in body
        # Bibliography entries are rendered in the ReferenceSelect dropdown
        assert 'Daim/Lauermann 2006' in body


class TestAdminSiteListPost:
    """Verify POST /admin/ writes exclusively to the isolated temporary site_list.txt."""

    def test_post_site_list_saves_subset_and_reflects_in_dashboard(
        self,
        executed_admin_db: dict[str, Any],
        admin_client: Any,
        clean_site_list: Path,
    ) -> None:
        selected = [119152, 46889]
        payload = json.dumps(selected)

        response = admin_client.post(
            '/admin/',
            data={'site_list': payload, 'save': 'Save site list'},
            follow_redirects=False,
        )
        assert response.status_code == 302
        assert '/admin/' in response.headers.get('Location', '')

        # Written strictly into tmp_path site_list.txt
        assert clean_site_list.is_file()
        assert json.loads(clean_site_list.read_text(encoding='utf-8')) == selected

        # Follow-up GET reflects the persisted selection in the textarea
        follow_up = admin_client.get('/admin/')
        assert follow_up.status_code == 200
        html = follow_up.get_data(as_text=True)
        assert payload in html

    def test_post_empty_site_list_falls_back_to_all_sites(
        self,
        executed_admin_db: dict[str, Any],
        admin_client: Any,
        clean_site_list: Path,
    ) -> None:
        response = admin_client.post(
            '/admin/',
            data={'site_list': '[]', 'save': 'Save site list'},
            follow_redirects=False,
        )
        assert response.status_code == 302
        assert clean_site_list.read_text(encoding='utf-8') == '[]'

        # Empty list falls back cleanly to all sites in thanados.sites without error
        follow_up = admin_client.get('/admin/')
        assert follow_up.status_code == 200
        html = follow_up.get_data(as_text=True)
        assert 'Thunau Burial Mounds' in html
        assert 'Gnadendorf' in html
