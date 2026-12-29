"""Authentication, role-based access control, and DB safety-guard tests."""

from __future__ import annotations

from typing import Any

import psycopg2
import pytest

from tests.conftest import TEST_USER_CREDENTIALS
from tests.db_sync import (
    ALLOWED_TARGET_DB,
    assert_safe_target_config,
    open_readonly_source_connection,
)


class TestSafetyGuards:
    """Verify the multi-layer protection against writing to production DB."""

    @pytest.mark.parametrize(
        'bad_target_db',
        ['thanados', 'openatlas', '', 'prod_db', 'thanados_prod'],
    )
    def test_sync_guard_rejects_unsafe_target_db(
        self,
        source_db_config: dict[str, Any],
        bad_target_db: str,
    ) -> None:
        with pytest.raises(RuntimeError, match='Safety guard'):
            assert_safe_target_config(
                source_db_config,
                {'DATABASE_NAME': bad_target_db},
            )

    def test_sync_guard_rejects_identical_source_and_target(self) -> None:
        with pytest.raises(RuntimeError, match='Safety guard'):
            assert_safe_target_config(
                {'DATABASE_NAME': ALLOWED_TARGET_DB},
                {'DATABASE_NAME': ALLOWED_TARGET_DB},
            )

    def test_readonly_source_connection_blocks_writes(
        self,
        source_db_config: dict[str, Any],
    ) -> None:
        conn = open_readonly_source_connection(source_db_config)
        try:
            with conn.cursor() as cur:
                with pytest.raises(psycopg2.errors.ReadOnlySqlTransaction):
                    cur.execute('CREATE TEMP TABLE should_fail_readonly (id int);')
        finally:
            conn.close()

    def test_app_is_connected_to_thanados_test(self, db_cursor: Any) -> None:
        db_cursor.execute('SELECT current_database() AS db_name;')
        assert db_cursor.fetchone().db_name == ALLOWED_TARGET_DB


class TestAdminAnonymousRedirects:
    """All 7 admin routes must redirect unauthenticated users to /login."""

    @pytest.mark.parametrize(
        ('method', 'path'),
        [
            ('GET', '/admin/'),
            ('POST', '/admin/'),
            ('GET', '/admin/execute/'),
            ('POST', '/admin/filerefs'),
            ('POST', '/admin/geonames'),
            ('GET', '/admin/geoclean/'),
            ('GET', '/admin/imageprocessing/'),
            ('GET', '/admin/download_files/'),
        ],
    )
    def test_anonymous_access_redirects_to_login(
        self,
        executed_admin_db: dict[str, Any],
        anon_client: Any,
        method: str,
        path: str,
    ) -> None:
        response = anon_client.open(path, method=method, follow_redirects=False)
        assert response.status_code == 302
        assert '/login' in response.headers.get('Location', '')


class TestAdminRoleAccessControl:
    """Non-admin roles (editor, readonly) must receive HTTP 403 on admin routes."""

    @pytest.mark.parametrize(
        'path',
        [
            '/admin/',
            '/admin/execute/',
            '/admin/geoclean/',
            '/admin/imageprocessing/',
            '/admin/download_files/',
        ],
    )
    def test_editor_gets_403(
        self,
        executed_admin_db: dict[str, Any],
        editor_client: Any,
        path: str,
    ) -> None:
        response = editor_client.get(path, follow_redirects=False)
        assert response.status_code == 403

    @pytest.mark.parametrize(
        'path',
        [
            '/admin/',
            '/admin/execute/',
            '/admin/geoclean/',
            '/admin/imageprocessing/',
            '/admin/download_files/',
        ],
    )
    def test_readonly_gets_403(
        self,
        executed_admin_db: dict[str, Any],
        readonly_client: Any,
        path: str,
    ) -> None:
        response = readonly_client.get(path, follow_redirects=False)
        assert response.status_code == 403


class TestLoginLogoutFlow:
    """Verify full login/logout lifecycle against synthetic users in web.user."""

    def test_login_page_renders(
        self,
        executed_admin_db: dict[str, Any],
        anon_client: Any,
    ) -> None:
        response = anon_client.get('/login')
        assert response.status_code == 200

    def test_invalid_credentials_rejected(
        self,
        executed_admin_db: dict[str, Any],
        anon_client: Any,
    ) -> None:
        creds = TEST_USER_CREDENTIALS['admin']
        # Wrong password
        resp_wrong_pw = anon_client.post(
            '/login',
            data={'username': creds['username'], 'password': 'definitely-wrong-password'},
            follow_redirects=False,
        )
        assert resp_wrong_pw.status_code == 200

        # Unknown username
        resp_unknown = anon_client.post(
            '/login',
            data={'username': 'nonexistent_user', 'password': 'irrelevant'},
            follow_redirects=False,
        )
        assert resp_unknown.status_code == 200

        # Still unauthenticated -> /admin/ redirects to /login
        resp_admin = anon_client.get('/admin/', follow_redirects=False)
        assert resp_admin.status_code == 302
        assert '/login' in resp_admin.headers.get('Location', '')

    def test_admin_login_and_logout_lifecycle(
        self,
        executed_admin_db: dict[str, Any],
        anon_client: Any,
    ) -> None:
        creds = TEST_USER_CREDENTIALS['admin']

        # Login succeeds
        resp_login = anon_client.post(
            '/login',
            data={'username': creds['username'], 'password': creds['password']},
            follow_redirects=False,
        )
        assert resp_login.status_code == 302
        assert resp_login.headers.get('Location', '').endswith('/')

        # Admin dashboard accessible
        resp_admin = anon_client.get('/admin/')
        assert resp_admin.status_code == 200

        # Logout redirects to / and revokes session
        resp_logout = anon_client.get('/logout', follow_redirects=False)
        assert resp_logout.status_code == 302
        assert resp_logout.headers.get('Location', '').endswith('/')

        resp_after_logout = anon_client.get('/admin/', follow_redirects=False)
        assert resp_after_logout.status_code == 302
        assert '/login' in resp_after_logout.headers.get('Location', '')
