"""Pytest configuration and shared fixtures for the THANADOS test suite.

Every test session:
1. Syncs the OpenAtlas ``model``/``web`` schemas and curated 10-site subset
   from the local ``thanados`` database (strictly read-only) into
   ``thanados_test``.
2. Isolates all writable filesystem paths (``site_list.txt``, ``uploads``,
   ``jpgs``, ``favicons``, ``rc_dates``) into temporary ``tmp_path_factory``
   directories so the repository working tree is never touched.
3. Executes ``GET /admin/execute/`` once per session completely unmocked
   (including real ``IOSACAL`` radiocarbon calibration).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Iterator

import matplotlib

# Ensure headless Matplotlib rendering for real IOSACAL plot generation
matplotlib.use('Agg')

import psycopg2
import psycopg2.extras
import pytest

from config import testing as testing_config
from tests.db_sync import (
    ALLOWED_TARGET_DB,
    TEST_USERS,
    assert_safe_target_config,
    assert_safe_target_connection,
    load_source_db_config,
    sync_test_db,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent

TEST_USER_CREDENTIALS: dict[str, dict[str, str]] = {
    user['group']: {
        'username': user['username'],
        'password': user['password'],
    }
    for user in TEST_USERS
}


def _build_target_db_config() -> dict[str, Any]:
    return {
        'DATABASE_NAME': testing_config.DATABASE_NAME,
        'DATABASE_USER': testing_config.DATABASE_USER,
        'DATABASE_PASS': testing_config.DATABASE_PASS,
        'DATABASE_HOST': testing_config.DATABASE_HOST,
        'DATABASE_PORT': testing_config.DATABASE_PORT,
    }


def _login_client(flask_app: Any, username: str, password: str) -> Any:
    client = flask_app.test_client()
    response = client.post(
        '/login',
        data={'username': username, 'password': password},
        follow_redirects=False,
    )
    assert response.status_code == 302, (
        f'Login failed for {username}: status={response.status_code}'
    )
    assert response.headers.get('Location', '').endswith('/'), (
        f'Unexpected login redirect for {username}: {response.headers.get("Location")}'
    )
    return client


@pytest.fixture(scope='session')
def source_db_config() -> dict[str, Any]:
    """Read-only connection config for the local source database (thanados)."""
    return load_source_db_config(PROJECT_ROOT)


@pytest.fixture(scope='session')
def target_db_config(source_db_config: dict[str, Any]) -> dict[str, Any]:
    """Validated target connection config for thanados_test."""
    target_cfg = _build_target_db_config()
    assert_safe_target_config(source_db_config, target_cfg)
    return target_cfg


@pytest.fixture(scope='session')
def synced_test_db(
    source_db_config: dict[str, Any],
    target_db_config: dict[str, Any],
) -> dict[str, Any]:
    """Automatically sync thanados_test from thanados at session start."""
    t0 = time.perf_counter()
    stats = sync_test_db(
        source_config=source_db_config,
        target_config=target_db_config,
        site_ids=list(testing_config.TEST_SITE_IDS),
    )
    elapsed = time.perf_counter() - t0
    return {
        'stats': stats,
        'elapsed': elapsed,
        'site_ids': list(testing_config.TEST_SITE_IDS),
    }


@pytest.fixture(scope='session')
def test_paths(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Create isolated temporary directories for all writable app paths."""
    base = tmp_path_factory.mktemp('thanados_test_fs')
    instance_dir = base / 'instance'
    uploads_dir = base / 'uploads'
    jpgs_dir = base / 'jpgs'
    favicons_dir = base / 'favicons'
    rc_dates_dir = base / 'rc_dates'

    for directory in (instance_dir, uploads_dir, jpgs_dir, favicons_dir, rc_dates_dir):
        directory.mkdir(parents=True, exist_ok=True)

    site_list_file = instance_dir / 'site_list.txt'
    site_list_file.write_text(
        json.dumps(list(testing_config.TEST_SITE_IDS)),
        encoding='utf-8',
    )

    return {
        'base': base,
        'site_list': site_list_file,
        'uploads': uploads_dir,
        'jpgs': jpgs_dir,
        'favicons': favicons_dir,
        'rc_dates': rc_dates_dir,
    }


@pytest.fixture(scope='session')
def test_app(
    synced_test_db: dict[str, Any],
    test_paths: dict[str, Path],
    source_db_config: dict[str, Any],
) -> Any:
    """Configure the Flask app against thanados_test and isolated temp paths."""
    from thanados import app, connect

    app.config.from_object('config.testing')
    app.config['SITE_LIST_PATH'] = str(test_paths['site_list'])
    app.config['UPLOAD_FOLDER_PATH'] = str(test_paths['uploads'])
    app.config['UPLOAD_JPG_FOLDER_PATH'] = str(test_paths['jpgs'])
    app.config['FAVICON_FOLDER_PATH'] = str(test_paths['favicons'])
    app.config['RC_DATES_FOLDER_PATH'] = str(test_paths['rc_dates'])

    # Double safety guard: verify app.config AND live PostgreSQL current_database()
    assert_safe_target_config(source_db_config, app.config)
    conn = connect()
    try:
        assert_safe_target_connection(conn, expected_db=ALLOWED_TARGET_DB)
    finally:
        conn.close()

    return app


@pytest.fixture(scope='session')
def executed_admin_db(
    test_app: Any,
    test_paths: dict[str, Path],
) -> dict[str, Any]:
    """Run GET /admin/execute/ once per session, completely unmocked (with IOSACAL)."""
    creds = TEST_USER_CREDENTIALS['admin']
    client = _login_client(test_app, creds['username'], creds['password'])

    t0 = time.perf_counter()
    response = client.get('/admin/execute/', follow_redirects=False)
    elapsed = time.perf_counter() - t0

    assert response.status_code == 302, (
        f'/admin/execute/ failed with status {response.status_code}'
    )
    assert '/admin/' in response.headers.get('Location', ''), (
        f'Unexpected redirect after /admin/execute/: {response.headers.get("Location")}'
    )

    return {
        'status_code': response.status_code,
        'location': response.headers.get('Location', ''),
        'elapsed': elapsed,
        'paths': test_paths,
        'site_ids': list(testing_config.TEST_SITE_IDS),
    }


@pytest.fixture()
def db_conn(
    test_app: Any,
    target_db_config: dict[str, Any],
) -> Iterator[psycopg2.extensions.connection]:
    """Direct autocommit connection to thanados_test with safety guard."""
    conn = psycopg2.connect(
        database=target_db_config['DATABASE_NAME'],
        user=target_db_config['DATABASE_USER'],
        password=target_db_config['DATABASE_PASS'],
        host=target_db_config['DATABASE_HOST'],
        port=target_db_config['DATABASE_PORT'],
    )
    conn.autocommit = True
    try:
        assert_safe_target_connection(conn, expected_db=ALLOWED_TARGET_DB)
        yield conn
    finally:
        conn.close()


@pytest.fixture()
def db_cursor(
    db_conn: psycopg2.extensions.connection,
) -> Iterator[psycopg2.extras.NamedTupleCursor]:
    """NamedTupleCursor on thanados_test."""
    with db_conn.cursor(cursor_factory=psycopg2.extras.NamedTupleCursor) as cur:
        yield cur


@pytest.fixture()
def anon_client(test_app: Any) -> Any:
    """Unauthenticated Flask test client."""
    return test_app.test_client()


@pytest.fixture()
def admin_client(test_app: Any) -> Any:
    """Flask test client logged in as test_admin (group='admin')."""
    creds = TEST_USER_CREDENTIALS['admin']
    return _login_client(test_app, creds['username'], creds['password'])


@pytest.fixture()
def editor_client(test_app: Any) -> Any:
    """Flask test client logged in as test_editor (group='editor')."""
    creds = TEST_USER_CREDENTIALS['editor']
    return _login_client(test_app, creds['username'], creds['password'])


@pytest.fixture()
def readonly_client(test_app: Any) -> Any:
    """Flask test client logged in as test_readonly (group='readonly')."""
    creds = TEST_USER_CREDENTIALS['readonly']
    return _login_client(test_app, creds['username'], creds['password'])


@pytest.fixture()
def clean_site_list(test_paths: dict[str, Path]) -> Iterator[Path]:
    """Ensure temporary site_list.txt does not leak state across tests."""
    site_list_file = test_paths['site_list']
    previous = site_list_file.read_text(encoding='utf-8') if site_list_file.exists() else None
    try:
        yield site_list_file
    finally:
        if previous is None:
            if site_list_file.exists():
                os.remove(site_list_file)
        else:
            site_list_file.write_text(previous, encoding='utf-8')
