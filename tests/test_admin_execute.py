"""End-to-end validation of GET /admin/execute/ (unmocked, including real IOSACAL)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PIL import Image


class TestAdminExecuteTables:
    """Verify all generated tables and analytical use cases in schema thanados."""

    def test_execute_redirect_and_all_sites_present(
        self,
        executed_admin_db: dict[str, Any],
        db_cursor: Any,
    ) -> None:
        assert executed_admin_db['status_code'] == 302
        assert '/admin/' in executed_admin_db['location']

        expected_ids = set(executed_admin_db['site_ids'])

        db_cursor.execute('SELECT child_id FROM thanados.sites;')
        site_ids = {row.child_id for row in db_cursor.fetchall()}
        assert site_ids == expected_ids

        db_cursor.execute('SELECT id FROM thanados.tbl_sites;')
        tbl_site_ids = {row.id for row in db_cursor.fetchall()}
        assert tbl_site_ids == expected_ids

        db_cursor.execute('SELECT id FROM thanados.tbl_thanados_data;')
        data_ids = {row.id for row in db_cursor.fetchall()}
        assert data_ids == expected_ids

    def test_core_entity_hierarchy_populated(
        self,
        executed_admin_db: dict[str, Any],
        db_cursor: Any,
    ) -> None:
        expected_min_counts = {
            'graves': 60,
            'burials': 70,
            'finds': 100,
            'humanremains': 100,
            'entities': 300,
            'searchdata': 1000,
            'types_all': 1000,
            'types_main': 1000,
            'ext_types': 100,
            'refsys': 10,
            'files': 50,
            'reference': 50,
        }
        for table, min_rows in expected_min_counts.items():
            db_cursor.execute(f'SELECT count(*) AS cnt FROM thanados.{table};')
            count = db_cursor.fetchone().cnt
            assert count >= min_rows, f'thanados.{table} has only {count} rows (expected >= {min_rows})'

    def test_openatlas_9_7_geometries_and_knn(
        self,
        executed_admin_db: dict[str, Any],
        db_cursor: Any,
    ) -> None:
        # 119152 (Thunau Burial Mounds) has both site polygon and point + KNN graves
        db_cursor.execute(
            'SELECT polygon, point FROM thanados.tbl_sites WHERE id = 119152;'
        )
        thunau = db_cursor.fetchone()
        assert thunau is not None
        assert thunau.polygon is not None
        assert thunau.point is not None

        db_cursor.execute('SELECT count(*) AS cnt FROM thanados.knn;')
        assert db_cursor.fetchone().cnt > 0

        # 174817 (Brezje, Novo mesto) has no coordinates and no graves -> dummy grave child_id=0
        db_cursor.execute(
            'SELECT lat, lon, geom FROM thanados.sites WHERE child_id = 174817;'
        )
        brezje = db_cursor.fetchone()
        assert brezje is not None
        assert brezje.lat is None
        assert brezje.lon is None
        assert brezje.geom is None

        db_cursor.execute(
            'SELECT child_id FROM thanados.graves WHERE parent_id = 174817;'
        )
        brezje_graves = [row.child_id for row in db_cursor.fetchall()]
        assert brezje_graves == [0]

    def test_gravedeg_orientation_for_ordning(
        self,
        executed_admin_db: dict[str, Any],
        db_cursor: Any,
    ) -> None:
        db_cursor.execute('SELECT entity_id, value FROM thanados.gravedeg;')
        rows = db_cursor.fetchall()
        assert len(rows) >= 4
        assert all(float(row.value) > 0 for row in rows)

    def test_bodyheight_depth_and_chart_data(
        self,
        executed_admin_db: dict[str, Any],
        db_cursor: Any,
    ) -> None:
        # chart_bodyheight includes Weiden am See (279795)
        db_cursor.execute('SELECT bodyheight FROM thanados.chart_bodyheight;')
        row = db_cursor.fetchone()
        assert row is not None
        bodyheight = json.loads(row.bodyheight) if isinstance(row.bodyheight, str) else row.bodyheight
        bh_site_ids = {ds['site_id'] for ds in bodyheight['datasets']}
        assert 279795 in bh_site_ids

        # chart_data contains all 6 analytical chart JSON payloads
        db_cursor.execute(
            'SELECT depth, bodyheight, orientation, azimuth, sex, gender '
            'FROM thanados.chart_data;'
        )
        chart_row = db_cursor.fetchone()
        assert chart_row is not None
        for col in ('depth', 'bodyheight', 'orientation', 'azimuth', 'sex', 'gender'):
            payload = getattr(chart_row, col)
            assert isinstance(payload, dict), f'chart_data.{col} is not a dict'
            assert 'labels' in payload and 'datasets' in payload, (
                f'chart_data.{col} missing expected keys'
            )
        for col in ('depth', 'bodyheight', 'orientation', 'azimuth', 'gender'):
            datasets = getattr(chart_row, col)['datasets']
            assert isinstance(datasets, list) and len(datasets) > 0, (
                f'chart_data.{col} has no datasets'
            )

        # 125164 (Stotzing) has grave depth entries in chart_data.depth
        depth_site_ids = {ds['site_id'] for ds in chart_row.depth['datasets']}
        assert 125164 in depth_site_ids

    def test_cremation_age_rights_holder_and_missing_filerefs(
        self,
        executed_admin_db: dict[str, Any],
        db_cursor: Any,
    ) -> None:
        # 141276 (Krems Schmidgasse) provides Cremation burial data
        db_cursor.execute(
            "SELECT count(*) AS cnt FROM thanados.searchdata WHERE type ILIKE '%cremation%';"
        )
        assert db_cursor.fetchone().cnt >= 1

        # Age-at-death tables populated (e.g. Thunau)
        db_cursor.execute('SELECT count(*) AS cnt FROM thanados.ageatdeath;')
        assert db_cursor.fetchone().cnt >= 1
        db_cursor.execute('SELECT count(*) AS cnt FROM thanados.valueageatdeath;')
        assert db_cursor.fetchone().cnt >= 1

        # model.rights_holder_file mapped to creator/license_holder in thanados.files
        db_cursor.execute(
            'SELECT count(*) AS cnt FROM thanados.files '
            'WHERE creator IS NOT NULL OR license_holder IS NOT NULL;'
        )
        assert db_cursor.fetchone().cnt >= 1

        # 208359 (Runder Berg) has files without bibliography P67 links
        db_cursor.execute(
            """
            SELECT count(DISTINCT f.id) AS cnt
            FROM thanados.files f
            JOIN thanados.searchdata s ON f.parent_id = s.child_id
            LEFT JOIN (SELECT * FROM model.link WHERE property_code = 'P67') l
              ON f.id = l.range_id
            WHERE s.site_id = 208359 AND l.domain_id IS NULL;
            """
        )
        assert db_cursor.fetchone().cnt >= 1

    def test_radiocarbon_tables_and_real_iosacal_pngs(
        self,
        executed_admin_db: dict[str, Any],
        db_cursor: Any,
        test_paths: dict[str, Path],
    ) -> None:
        # 50495 (Gnadendorf) triggers both single and multi/stacked IOSACAL calibration
        db_cursor.execute('SELECT entity_id FROM thanados.radiocarbon ORDER BY entity_id;')
        rc_ids = [row.entity_id for row in db_cursor.fetchall()]
        assert len(rc_ids) >= 2

        db_cursor.execute(
            'SELECT entity_id, jsonb_array_length FROM thanados.rc_stacked_final ORDER BY entity_id;'
        )
        stacked_ids = [row.entity_id for row in db_cursor.fetchall()]
        assert 50495 in stacked_ids
        assert len(stacked_ids) >= 2

        rc_dir = test_paths['rc_dates']
        expected_pngs = (
            [rc_dir / f'rc_{ent_id}.png' for ent_id in rc_ids]
            + [rc_dir / f'rc_stacked_{ent_id}.png' for ent_id in stacked_ids]
        )
        for png_path in expected_pngs:
            assert png_path.is_file(), f'Expected IOSACAL plot missing: {png_path.name}'
            assert png_path.stat().st_size > 1000, f'IOSACAL plot suspiciously small: {png_path.name}'
            with Image.open(png_path) as img:
                assert img.format == 'PNG'
                width, height = img.size
                assert width > 100 and height > 100
                img.verify()
