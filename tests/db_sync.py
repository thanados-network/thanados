"""Read-only schema & subset sync from local ``thanados`` into ``thanados_test``.

Safety guarantees:
- Refuses to write to any target database other than ``thanados_test``.
- Verifies ``SELECT current_database()`` on the live target connection before any DDL/DML.
- Opens the source connection with PostgreSQL ``default_transaction_read_only = on``.
"""

from __future__ import annotations

import io
import os
import subprocess
from typing import Any

import bcrypt
import psycopg2
from psycopg2 import sql

ALLOWED_TARGET_DB = 'thanados_test'

REQUIRED_EXTENSIONS = (
    'postgis',
    'postgis_sfcgal',
    'unaccent',
    'pg_trgm',
    'fuzzystrmatch',
)

# Deterministic synthetic test accounts (never copies production web."user" rows)
TEST_USERS: list[dict[str, str]] = [
    {
        'username': 'test_admin',
        'password': 'test_admin_password',
        'group': 'admin',
        'real_name': 'Test Admin',
        'email': 'test_admin@example.test',
    },
    {
        'username': 'test_editor',
        'password': 'test_editor_password',
        'group': 'editor',
        'real_name': 'Test Editor',
        'email': 'test_editor@example.test',
    },
    {
        'username': 'test_readonly',
        'password': 'test_readonly_password',
        'group': 'readonly',
        'real_name': 'Test Readonly',
        'email': 'test_readonly@example.test',
    },
]

# Hardcoded entity IDs referenced by thanados/views/admin.py
REQUIRED_STATIC_ENTITY_IDS = (26192, 117199, 117200, 155980, 117126)

SETUP_INSTRUCTIONS = """
Die Testdatenbank 'thanados_test' (oder benötigte PostgreSQL-Extensions) fehlt.
Bitte einmalig als PostgreSQL-Superuser anlegen:

    sudo -u postgres psql -c "CREATE DATABASE thanados_test OWNER openatlas;"
    sudo -u postgres psql -d thanados_test -c "
        CREATE EXTENSION IF NOT EXISTS postgis;
        CREATE EXTENSION IF NOT EXISTS postgis_sfcgal;
        CREATE EXTENSION IF NOT EXISTS unaccent;
        CREATE EXTENSION IF NOT EXISTS pg_trgm;
        CREATE EXTENSION IF NOT EXISTS fuzzystrmatch;
    "
""".strip()


def assert_safe_target_config(
    source_config: dict[str, Any],
    target_config: dict[str, Any],
) -> None:
    """Abort immediately if target_config could point at a non-test database."""
    target_db = str(target_config.get('DATABASE_NAME') or '').strip()
    source_db = str(source_config.get('DATABASE_NAME') or '').strip()

    if not target_db:
        raise RuntimeError('Safety guard: target DATABASE_NAME is empty.')
    if target_db == 'thanados':
        raise RuntimeError(
            "Safety guard: refusing to write to production database 'thanados'."
        )
    if target_db != ALLOWED_TARGET_DB:
        raise RuntimeError(
            f"Safety guard: target DATABASE_NAME must be '{ALLOWED_TARGET_DB}', "
            f"got '{target_db}'."
        )
    if 'test' not in target_db.lower():
        raise RuntimeError(
            f"Safety guard: target DATABASE_NAME '{target_db}' must contain 'test'."
        )
    if target_db == source_db:
        raise RuntimeError(
            f"Safety guard: source and target DATABASE_NAME are identical ('{target_db}')."
        )


def assert_safe_target_connection(
    conn: psycopg2.extensions.connection,
    expected_db: str = ALLOWED_TARGET_DB,
) -> None:
    """Verify via PostgreSQL current_database() that we are connected to thanados_test."""
    with conn.cursor() as cur:
        cur.execute('SELECT current_database();')
        current_db = cur.fetchone()[0]
    if (
        current_db != expected_db
        or current_db == 'thanados'
        or 'test' not in current_db.lower()
    ):
        raise RuntimeError(
            f"Safety guard: live target connection is '{current_db}', "
            f"expected '{expected_db}'."
        )


def open_readonly_source_connection(
    source_config: dict[str, Any],
) -> psycopg2.extensions.connection:
    """Open a strictly read-only connection to the source OpenAtlas database."""
    conn = psycopg2.connect(
        database=source_config['DATABASE_NAME'],
        user=source_config['DATABASE_USER'],
        password=source_config['DATABASE_PASS'],
        host=source_config.get('DATABASE_HOST', 'localhost'),
        port=source_config.get('DATABASE_PORT', 5432),
        options='-c default_transaction_read_only=on',
    )
    conn.set_session(readonly=True, autocommit=True)
    return conn


def check_target_db_prerequisites(target_config: dict[str, Any]) -> None:
    """Verify that thanados_test is reachable and has all required extensions."""
    target_db = str(target_config.get('DATABASE_NAME') or '')
    if target_db != ALLOWED_TARGET_DB:
        raise RuntimeError(
            f"Safety guard: target DATABASE_NAME must be '{ALLOWED_TARGET_DB}', "
            f"got '{target_db}'."
        )

    try:
        conn = psycopg2.connect(
            database=target_config['DATABASE_NAME'],
            user=target_config['DATABASE_USER'],
            password=target_config['DATABASE_PASS'],
            host=target_config.get('DATABASE_HOST', 'localhost'),
            port=target_config.get('DATABASE_PORT', 5432),
        )
    except psycopg2.OperationalError as exc:
        raise RuntimeError(
            f"Cannot connect to '{ALLOWED_TARGET_DB}': {exc}\n\n{SETUP_INSTRUCTIONS}"
        ) from exc

    try:
        assert_safe_target_connection(conn)
        with conn.cursor() as cur:
            cur.execute('SELECT extname FROM pg_extension;')
            installed = {row[0] for row in cur.fetchall()}
        missing = [ext for ext in REQUIRED_EXTENSIONS if ext not in installed]
        if missing:
            raise RuntimeError(
                f"Missing PostgreSQL extensions in '{ALLOWED_TARGET_DB}': "
                f"{', '.join(missing)}\n\n{SETUP_INSTRUCTIONS}"
            )
    finally:
        conn.close()


def _pg_env(db_config: dict[str, Any]) -> dict[str, str]:
    env = os.environ.copy()
    env['PGPASSWORD'] = str(db_config['DATABASE_PASS'])
    return env


def _sync_schemas(
    source_config: dict[str, Any],
    target_config: dict[str, Any],
    dst_conn: psycopg2.extensions.connection,
) -> None:
    """Drop model/web/thanados on target and copy empty model/web schema via pg_dump."""
    assert_safe_target_connection(dst_conn)
    with dst_conn.cursor() as dst_cur:
        dst_cur.execute('DROP SCHEMA IF EXISTS model, web, thanados CASCADE;')
    dst_conn.commit()

    dump_cmd = [
        'pg_dump',
        '--schema-only',
        '--no-owner',
        '--no-privileges',
        '-n', 'model',
        '-n', 'web',
        '-h', str(source_config.get('DATABASE_HOST', 'localhost')),
        '-p', str(source_config.get('DATABASE_PORT', 5432)),
        '-U', str(source_config['DATABASE_USER']),
        str(source_config['DATABASE_NAME']),
    ]
    dump_proc = subprocess.run(
        dump_cmd,
        env=_pg_env(source_config),
        capture_output=True,
        check=False,
    )
    if dump_proc.returncode != 0:
        raise RuntimeError(
            f'pg_dump failed ({dump_proc.returncode}): '
            f'{dump_proc.stderr.decode("utf-8", errors="replace")}'
        )

    psql_cmd = [
        'psql',
        '-v', 'ON_ERROR_STOP=1',
        '-q',
        '-h', str(target_config.get('DATABASE_HOST', 'localhost')),
        '-p', str(target_config.get('DATABASE_PORT', 5432)),
        '-U', str(target_config['DATABASE_USER']),
        '-d', str(target_config['DATABASE_NAME']),
    ]
    load_proc = subprocess.run(
        psql_cmd,
        input=dump_proc.stdout,
        env=_pg_env(target_config),
        capture_output=True,
        check=False,
    )
    if load_proc.returncode != 0:
        raise RuntimeError(
            f'psql schema restore failed ({load_proc.returncode}): '
            f'{load_proc.stderr.decode("utf-8", errors="replace")}'
        )


def _copy_table(
    src_cur: psycopg2.extensions.cursor,
    dst_cur: psycopg2.extensions.cursor,
    schema: str,
    table: str,
    select_query: str | None = None,
    params: Any = None,
) -> int:
    """Stream rows from source to target using PostgreSQL COPY."""
    table_ident = sql.SQL('{}.{}').format(
        sql.Identifier(schema),
        sql.Identifier(table),
    )
    buf = io.StringIO()
    if select_query is None:
        copy_out = sql.SQL('COPY {} TO STDOUT').format(table_ident)
        src_cur.copy_expert(copy_out, buf)
    else:
        rendered = src_cur.mogrify(select_query, params).decode('utf-8')
        src_cur.copy_expert(f'COPY ({rendered}) TO STDOUT', buf)

    data = buf.getvalue()
    if not data:
        return 0
    buf.seek(0)
    copy_in = sql.SQL('COPY {} FROM STDIN').format(table_ident)
    dst_cur.copy_expert(copy_in, buf)
    return data.count('\n')


def _copy_openatlas_class_without_standard_type(
    src_cur: psycopg2.extensions.cursor,
    dst_cur: psycopg2.extensions.cursor,
) -> list[tuple[str, int]]:
    """Copy model.openatlas_class with standard_type_id=NULL first to satisfy FK order."""
    src_cur.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = 'model' AND table_name = 'openatlas_class'
        ORDER BY ordinal_position;
        """
    )
    columns = [row[0] for row in src_cur.fetchall()]
    select_cols = [
        'NULL::integer AS standard_type_id' if col == 'standard_type_id' else f'"{col}"'
        for col in columns
    ]
    select_sql = f'SELECT {", ".join(select_cols)} FROM model.openatlas_class'
    _copy_table(src_cur, dst_cur, 'model', 'openatlas_class', select_sql)

    src_cur.execute(
        """
        SELECT name, standard_type_id
        FROM model.openatlas_class
        WHERE standard_type_id IS NOT NULL;
        """
    )
    return list(src_cur.fetchall())


def _collect_subset_entity_ids(
    src_cur: psycopg2.extensions.cursor,
    site_ids: list[int],
) -> list[int]:
    """Select base types + recursive P46 subtrees + 1-hop neighbors + admin units."""
    src_cur.execute(
        """
        WITH RECURSIVE
        subtree AS (
            SELECT id FROM model.entity WHERE id = ANY(%(site_ids)s)
            UNION
            SELECT l.range_id
            FROM subtree s
            JOIN model.link l
              ON l.domain_id = s.id AND l.property_code = 'P46'
        ),
        hop1 AS (
            SELECT id FROM subtree
            UNION
            SELECT l.domain_id FROM model.link l JOIN subtree s ON l.range_id = s.id
            UNION
            SELECT l.range_id FROM model.link l JOIN subtree s ON l.domain_id = s.id
            UNION
            SELECT l.type_id
            FROM model.link l
            JOIN subtree s ON (l.domain_id = s.id OR l.range_id = s.id)
            WHERE l.type_id IS NOT NULL
        ),
        file_neighbors AS (
            SELECT l.domain_id AS id
            FROM model.link l
            JOIN hop1 h ON l.range_id = h.id
            JOIN model.entity e
              ON e.id = h.id AND e.openatlas_class_name = 'file'
            JOIN model.entity d
              ON d.id = l.domain_id
             AND d.openatlas_class_name IN (
                 'bibliography', 'source', 'external_reference',
                 'type', 'type_tools', 'reference_system'
             )
            UNION
            SELECT l.range_id AS id
            FROM model.link l
            JOIN hop1 h ON l.domain_id = h.id
            JOIN model.entity e
              ON e.id = h.id AND e.openatlas_class_name = 'file'
            JOIN model.entity r
              ON r.id = l.range_id
             AND r.openatlas_class_name IN (
                 'bibliography', 'source', 'external_reference',
                 'type', 'type_tools', 'reference_system'
             )
            UNION
            SELECT l.type_id AS id
            FROM model.link l
            JOIN hop1 h ON (l.domain_id = h.id OR l.range_id = h.id)
            JOIN model.entity e
              ON e.id = h.id AND e.openatlas_class_name = 'file'
            WHERE l.type_id IS NOT NULL
        ),
        admin_units AS (
            SELECT e.id
            FROM model.entity e
            JOIN hop1 h ON h.id = e.id
            WHERE e.openatlas_class_name = 'administrative_unit'
            UNION
            SELECT l.range_id
            FROM admin_units au
            JOIN model.link l
              ON l.domain_id = au.id AND l.property_code = 'P89'
        ),
        base_types AS (
            SELECT id FROM model.entity
            WHERE openatlas_class_name IN ('type', 'type_tools', 'reference_system')
            UNION
            SELECT standard_type_id
            FROM model.openatlas_class
            WHERE standard_type_id IS NOT NULL
            UNION
            SELECT id FROM web.hierarchy
            UNION
            SELECT entity_id FROM web.reference_system
            UNION
            SELECT id FROM model.entity WHERE id = ANY(%(static_ids)s)
        ),
        all_ids AS (
            SELECT id FROM base_types
            UNION SELECT id FROM hop1
            UNION SELECT id FROM file_neighbors
            UNION SELECT id FROM admin_units
        )
        SELECT DISTINCT id FROM all_ids WHERE id IS NOT NULL ORDER BY id;
        """,
        {
            'site_ids': list(site_ids),
            'static_ids': list(REQUIRED_STATIC_ENTITY_IDS),
        },
    )
    return [row[0] for row in src_cur.fetchall()]


def _seed_test_users(dst_cur: psycopg2.extensions.cursor) -> int:
    """Create deterministic synthetic test users in web."user"."""
    dst_cur.execute('SELECT name, id FROM web."group";')
    groups = dict(dst_cur.fetchall())

    created = 0
    for user in TEST_USERS:
        group_id = groups[user['group']]
        pw_hash = bcrypt.hashpw(
            user['password'].encode('utf-8'),
            bcrypt.gensalt(rounds=4),  # Fast for tests while valid bcrypt
        ).decode('utf-8')
        dst_cur.execute(
            """
            INSERT INTO web."user" (
                group_id, username, password, active, real_name, email, info
            )
            VALUES (%(group_id)s, %(username)s, %(password)s, TRUE,
                    %(real_name)s, %(email)s, 'Synthetic pytest account');
            """,
            {
                'group_id': group_id,
                'username': user['username'],
                'password': pw_hash,
                'real_name': user['real_name'],
                'email': user['email'],
            },
        )
        created += 1
    return created


def _sync_sequences(dst_cur: psycopg2.extensions.cursor) -> None:
    """Advance PostgreSQL sequences so subsequent INSERTs never collide on PKs."""
    sequence_targets = [
        ('model', 'entity', 'id', 'model.entity_id_seq'),
        ('model', 'link', 'id', 'model.link_id_seq'),
        ('model', 'gis', 'id', 'model.gis_id_seq'),
        ('model', 'cidoc_class', 'id', 'model.cidoc_class_id_seq'),
        ('model', 'cidoc_class_i18n', 'id', 'model.cidoc_class_i18n_id_seq'),
        ('model', 'cidoc_class_inheritance', 'id', 'model.cidoc_class_inheritance_id_seq'),
        ('model', 'property', 'id', 'model.property_id_seq'),
        ('model', 'property_i18n', 'id', 'model.property_i18n_id_seq'),
        ('model', 'property_inheritance', 'id', 'model.property_inheritance_id_seq'),
        ('model', 'openatlas_class', 'id', 'model.openatlas_class_id_seq'),
        ('web', 'group', 'id', 'web.group_id_seq'),
        ('web', 'user', 'id', 'web.user_id_seq'),
        ('web', 'hierarchy', 'id', 'web.hierarchy_id_seq'),
        ('web', 'hierarchy_openatlas_class', 'id', 'web.hierarchy_form_id_seq'),
        ('web', 'reference_system_openatlas_class', 'id', 'web.reference_system_form_id_seq'),
        ('web', 'type_none_selectable', 'id', 'web.type_none_selectable_id_seq'),
        ('web', 'settings', 'id', 'web.settings_id_seq'),
        ('web', 'i18n', 'id', 'web.i18n_id_seq'),
    ]
    for schema, table, col, seq_name in sequence_targets:
        dst_cur.execute('SELECT to_regclass(%s);', (seq_name,))
        if dst_cur.fetchone()[0] is None:
            continue
        dst_cur.execute(
            sql.SQL(
                'SELECT setval(%s, COALESCE((SELECT MAX({col}) FROM {schema}.{table}), 1), true);'
            ).format(
                col=sql.Identifier(col),
                schema=sql.Identifier(schema),
                table=sql.Identifier(table),
            ),
            (seq_name,),
        )


def load_source_db_config(project_root: str) -> dict[str, Any]:
    """Read source (production) DB settings from config/default.py + instance/production.py."""
    from flask import Config

    cfg = Config(root_path=project_root)
    cfg.from_pyfile(os.path.join(project_root, 'config', 'default.py'))
    prod_path = os.path.join(project_root, 'instance', 'production.py')
    if os.path.isfile(prod_path):
        cfg.from_pyfile(prod_path)
    return {
        'DATABASE_NAME': cfg['DATABASE_NAME'],
        'DATABASE_USER': cfg['DATABASE_USER'],
        'DATABASE_PASS': cfg['DATABASE_PASS'],
        'DATABASE_HOST': cfg.get('DATABASE_HOST', 'localhost'),
        'DATABASE_PORT': cfg.get('DATABASE_PORT', 5432),
    }


def sync_test_db(
    source_config: dict[str, Any],
    target_config: dict[str, Any],
    site_ids: list[int],
) -> dict[str, int]:
    """Synchronize model/web schemas and a curated site subset into thanados_test."""
    assert_safe_target_config(source_config, target_config)
    check_target_db_prerequisites(target_config)

    src_conn = open_readonly_source_connection(source_config)
    dst_conn = psycopg2.connect(
        database=target_config['DATABASE_NAME'],
        user=target_config['DATABASE_USER'],
        password=target_config['DATABASE_PASS'],
        host=target_config.get('DATABASE_HOST', 'localhost'),
        port=target_config.get('DATABASE_PORT', 5432),
    )

    stats: dict[str, int] = {}
    try:
        assert_safe_target_connection(dst_conn)
        _sync_schemas(source_config, target_config, dst_conn)

        with src_conn.cursor() as src_cur, dst_conn.cursor() as dst_cur:
            # 1. Full metadata tables in FK order
            for schema, table in (
                ('model', 'cidoc_class'),
                ('model', 'cidoc_class_i18n'),
                ('model', 'cidoc_class_inheritance'),
                ('model', 'property'),
                ('model', 'property_i18n'),
                ('model', 'property_inheritance'),
                ('web', 'group'),
                ('model', 'rights_holder'),
            ):
                stats[f'{schema}.{table}'] = _copy_table(src_cur, dst_cur, schema, table)

            standard_types = _copy_openatlas_class_without_standard_type(src_cur, dst_cur)
            stats['model.openatlas_class'] = len(standard_types)

            # 2. Compute FK-consistent subset of entity IDs
            entity_ids = _collect_subset_entity_ids(src_cur, site_ids)
            stats['subset_entity_ids'] = len(entity_ids)

            # 3. Copy filtered entity, GIS, link, and rights_holder_file rows
            stats['model.entity'] = _copy_table(
                src_cur,
                dst_cur,
                'model',
                'entity',
                'SELECT * FROM model.entity WHERE id = ANY(%(ids)s)',
                {'ids': entity_ids},
            )

            # Restore model.openatlas_class.standard_type_id now that model.entity exists
            for class_name, std_type_id in standard_types:
                dst_cur.execute(
                    """
                    UPDATE model.openatlas_class
                    SET standard_type_id = %(std_type_id)s
                    WHERE name = %(name)s;
                    """,
                    {'std_type_id': std_type_id, 'name': class_name},
                )

            stats['model.gis'] = _copy_table(
                src_cur,
                dst_cur,
                'model',
                'gis',
                'SELECT * FROM model.gis WHERE entity_id = ANY(%(ids)s)',
                {'ids': entity_ids},
            )

            stats['model.link'] = _copy_table(
                src_cur,
                dst_cur,
                'model',
                'link',
                """
                SELECT * FROM model.link
                WHERE domain_id = ANY(%(ids)s)
                  AND range_id = ANY(%(ids)s)
                  AND (type_id IS NULL OR type_id = ANY(%(ids)s))
                """,
                {'ids': entity_ids},
            )

            stats['model.rights_holder_file'] = _copy_table(
                src_cur,
                dst_cur,
                'model',
                'rights_holder_file',
                'SELECT * FROM model.rights_holder_file WHERE entity_id = ANY(%(ids)s)',
                {'ids': entity_ids},
            )

            # 4. Copy small web configuration/hierarchy/reference tables
            for schema, table in (
                ('web', 'hierarchy'),
                ('web', 'hierarchy_openatlas_class'),
                ('web', 'reference_system'),
                ('web', 'reference_system_openatlas_class'),
                ('web', 'type_none_selectable'),
                ('web', 'settings'),
                ('web', 'i18n'),
            ):
                stats[f'{schema}.{table}'] = _copy_table(src_cur, dst_cur, schema, table)

            # 5. Seed synthetic test users & sync sequences
            stats['web.user'] = _seed_test_users(dst_cur)
            _sync_sequences(dst_cur)

            # 6. Create minimal empty thanados.sites stub so app.before_request()
            #    works cleanly before the first /admin/execute/ run (which drops & recreates thanados).
            dst_cur.execute('CREATE SCHEMA IF NOT EXISTS thanados;')
            dst_cur.execute(
                'CREATE TABLE IF NOT EXISTS thanados.sites (child_id integer);'
            )

        dst_conn.commit()
    except Exception:
        dst_conn.rollback()
        raise
    finally:
        src_conn.close()
        dst_conn.close()

    return stats
