"""Tests for DB-writing admin endpoints: POST /admin/filerefs and POST /admin/geonames."""

from __future__ import annotations

import json
from typing import Any


class TestAdminWriteEndpoints:
    """Verify P67 link insertion in model.link with deterministic cleanup."""

    def test_post_admin_filerefs_inserts_p67_link(
        self,
        executed_admin_db: dict[str, Any],
        admin_client: Any,
        db_cursor: Any,
    ) -> None:
        # Pick a file from 208359 (Runder Berg) currently missing a bibliography link
        db_cursor.execute(
            """
            SELECT f.id
            FROM thanados.files f
            JOIN thanados.searchdata s ON f.parent_id = s.child_id
            LEFT JOIN (SELECT * FROM model.link WHERE property_code = 'P67') l
              ON f.id = l.range_id
            WHERE s.site_id = 208359 AND l.domain_id IS NULL
            ORDER BY f.id
            LIMIT 1;
            """
        )
        file_row = db_cursor.fetchone()
        assert file_row is not None, 'Expected at least one file without P67 link for site 208359'
        file_id = file_row.id

        # Pick an existing bibliography entity in thanados_test
        db_cursor.execute(
            """
            SELECT id
            FROM model.entity
            WHERE openatlas_class_name = 'bibliography'
            ORDER BY id
            LIMIT 1;
            """
        )
        bib_row = db_cursor.fetchone()
        assert bib_row is not None
        bib_id = bib_row.id

        test_page = 'pytest-fileref-p.42'
        refs_payload = [{'refId': bib_id, 'file_id': file_id, 'page': test_page}]

        created_ids: list[int] = []
        try:
            response = admin_client.post(
                '/admin/filerefs',
                data={'refs': json.dumps(refs_payload)},
            )
            assert response.status_code == 200
            assert response.get_json() == refs_payload

            db_cursor.execute(
                """
                SELECT id, domain_id, range_id, property_code, description
                FROM model.link
                WHERE domain_id = %(domain_id)s
                  AND range_id = %(range_id)s
                  AND property_code = 'P67'
                  AND description = %(page)s;
                """,
                {'domain_id': bib_id, 'range_id': file_id, 'page': test_page},
            )
            rows = db_cursor.fetchall()
            assert len(rows) == 1
            created_ids = [r.id for r in rows]
            assert rows[0].domain_id == bib_id
            assert rows[0].range_id == file_id
            assert rows[0].property_code == 'P67'
            assert rows[0].description == test_page
        finally:
            if created_ids:
                db_cursor.execute(
                    'DELETE FROM model.link WHERE id = ANY(%(ids)s);',
                    {'ids': created_ids},
                )

    def test_post_admin_geonames_inserts_p67_geonames_link(
        self,
        executed_admin_db: dict[str, Any],
        admin_client: Any,
        db_cursor: Any,
    ) -> None:
        # 174817 (Brezje, Novo mesto) has no GeoNames link
        site_id = 174817
        test_geo_id = '3194360'

        created_ids: list[int] = []
        try:
            response = admin_client.post(
                '/admin/geonames',
                data={'id': str(site_id), 'GeoId': test_geo_id},
            )
            assert response.status_code == 200
            assert response.get_data(as_text=True) == str(site_id)

            db_cursor.execute(
                """
                SELECT id, domain_id, range_id, property_code, description, type_id
                FROM model.link
                WHERE domain_id = 155980
                  AND range_id = %(range_id)s
                  AND property_code = 'P67'
                  AND description = %(geo_id)s
                  AND type_id = 117126;
                """,
                {'range_id': site_id, 'geo_id': test_geo_id},
            )
            rows = db_cursor.fetchall()
            assert len(rows) == 1
            created_ids = [r.id for r in rows]
            assert rows[0].domain_id == 155980
            assert rows[0].range_id == site_id
            assert rows[0].property_code == 'P67'
            assert rows[0].description == test_geo_id
            assert rows[0].type_id == 117126
        finally:
            if created_ids:
                db_cursor.execute(
                    'DELETE FROM model.link WHERE id = ANY(%(ids)s);',
                    {'ids': created_ids},
                )
