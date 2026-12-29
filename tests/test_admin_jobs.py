"""Live integration tests for admin media and external API jobs.

Covers:
- GET /admin/geoclean/ (live Getty AAT, Wikidata, broad-match inheritance, favicons)
- GET /admin/download_files/ (live OpenAtlas API_FILE_DISPLAY download)
- GET /admin/imageprocessing/ (real downloaded images + synthetic RGBA PNG + skip existing)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw


class TestAdminGeocleanLive:
    """Verify GET /admin/geoclean/ unmocked against live Getty AAT, Wikidata, and favicons."""

    @pytest.mark.network
    def test_geoclean_live_vocabularies_broad_match_and_favicons(
        self,
        executed_admin_db: dict[str, Any],
        admin_client: Any,
        db_cursor: Any,
        test_paths: dict[str, Path],
    ) -> None:
        # Real type IDs from thanados_test:
        # - 24 (Getty AAT 300025943)
        # - 26294 (Getty AAT 300010666, Pottery) -> child 208541 (Fragment, inherits broad match)
        # - 25176 (Wikidata Q12554, Medieval) -> child 161615 (High Middle Ages, inherits broad match)
        target_type_ids = [24, 26294, 208541, 25176, 161615]
        # Real refsys IDs: 155980 (GeoNames), 156149 (Wikidata) + synthetic unreachable host
        target_refsys_ids = [155980, 156149]
        invalid_refsys_id = 999999

        # Collect ancestor IDs so Data.get_ext_type_data() terminates cleanly at parent_id IS NULL
        db_cursor.execute(
            'SELECT path FROM thanados.types_all WHERE id = ANY(%(ids)s);',
            {'ids': target_type_ids},
        )
        keep_type_ids: set[int] = set(target_type_ids)
        for row in db_cursor.fetchall():
            if row.path:
                for token in row.path.split('>'):
                    token = token.strip()
                    if token.isdigit():
                        keep_type_ids.add(int(token))

        # Snapshot tables on thanados_test for full restoration in finally
        db_cursor.execute('DROP TABLE IF EXISTS thanados._bak_types_all;')
        db_cursor.execute('DROP TABLE IF EXISTS thanados._bak_ext_types;')
        db_cursor.execute('DROP TABLE IF EXISTS thanados._bak_refsys;')
        db_cursor.execute('CREATE TABLE thanados._bak_types_all AS SELECT * FROM thanados.types_all;')
        db_cursor.execute('CREATE TABLE thanados._bak_ext_types AS SELECT * FROM thanados.ext_types;')
        db_cursor.execute('CREATE TABLE thanados._bak_refsys AS SELECT * FROM thanados.refsys;')

        try:
            # Narrow tables to a focused real subset so live HTTP calls finish in a few seconds
            db_cursor.execute(
                'DELETE FROM thanados.types_all WHERE id <> ALL(%(ids)s);',
                {'ids': list(keep_type_ids)},
            )
            db_cursor.execute(
                """
                DELETE FROM thanados.ext_types
                WHERE NOT (
                    (type_id = 24 AND name = 'Getty AAT')
                    OR (type_id = 26294 AND name = 'Getty AAT')
                    OR (type_id = 25176 AND name = 'Wikidata')
                );
                """
            )
            db_cursor.execute('UPDATE thanados.ext_types SET prefterm = NULL;')

            db_cursor.execute(
                'DELETE FROM thanados.refsys WHERE entity_id <> ALL(%(ids)s);',
                {'ids': target_refsys_ids},
            )
            db_cursor.execute("UPDATE thanados.refsys SET icon_url = '';")
            db_cursor.execute(
                """
                INSERT INTO thanados.refsys (entity_id, name, website_url, icon_url)
                VALUES (%(id)s, 'Invalid Test Host', 'https://nonexistent.invalid', '');
                """,
                {'id': invalid_refsys_id},
            )

            # Execute route completely unmocked
            response = admin_client.get('/admin/geoclean/', follow_redirects=False)
            assert response.status_code == 302
            assert '/admin/' in response.headers.get('Location', '')

            # 1. Verify broad-match inheritance from Data.get_ext_type_data()
            db_cursor.execute(
                """
                SELECT type_id, name, identifier, skos, prefterm
                FROM thanados.ext_types
                ORDER BY type_id, name;
                """
            )
            ext_rows = {(r.type_id, r.name): r for r in db_cursor.fetchall()}

            assert (208541, 'Getty AAT') in ext_rows, 'Child type 208541 did not inherit Getty AAT'
            assert ext_rows[(208541, 'Getty AAT')].skos == 'broad match'
            assert ext_rows[(208541, 'Getty AAT')].identifier == '300010666'

            assert (161615, 'Wikidata') in ext_rows, 'Child type 161615 did not inherit Wikidata'
            assert ext_rows[(161615, 'Wikidata')].skos == 'broad match'
            assert ext_rows[(161615, 'Wikidata')].identifier == 'Q12554'

            # 2. Verify live prefterm lookups from Getty AAT and Wikidata
            assert ext_rows[(24, 'Getty AAT')].prefterm, 'Getty AAT prefterm for 300025943 is empty'
            assert ext_rows[(26294, 'Getty AAT')].prefterm, 'Getty AAT prefterm for 300010666 is empty'
            assert ext_rows[(208541, 'Getty AAT')].prefterm, 'Inherited Getty AAT prefterm is empty'
            assert ext_rows[(25176, 'Wikidata')].prefterm, 'Wikidata prefterm for Q12554 is empty'
            assert 'middle ages' in ext_rows[(25176, 'Wikidata')].prefterm.lower()
            assert ext_rows[(161615, 'Wikidata')].prefterm == ext_rows[(25176, 'Wikidata')].prefterm

            # 3. Verify live favicon downloads in tmp_path and DB icon_url updates
            db_cursor.execute(
                'SELECT entity_id, website_url, icon_url FROM thanados.refsys ORDER BY entity_id;'
            )
            ref_rows = {r.entity_id: r for r in db_cursor.fetchall()}

            # Invalid host is handled gracefully without aborting the job
            assert ref_rows[invalid_refsys_id].icon_url == ''

            # At least one real refsys favicon downloaded into isolated tmp_path/favicons
            favicons_dir = test_paths['favicons']
            downloaded_ref_ids = [
                rid for rid in target_refsys_ids if ref_rows[rid].icon_url
            ]
            assert len(downloaded_ref_ids) >= 1, (
                f'Expected at least one live favicon download, ref_rows={ref_rows}'
            )
            for rid in downloaded_ref_ids:
                icon_url = ref_rows[rid].icon_url
                assert icon_url.startswith(f'/static/images/favicons/{rid}.')
                local_file = favicons_dir / Path(icon_url).name
                assert local_file.is_file(), f'Favicon file missing in tmp_path: {local_file}'
                assert local_file.stat().st_size > 0
        finally:
            db_cursor.execute('TRUNCATE thanados.types_all;')
            db_cursor.execute('INSERT INTO thanados.types_all SELECT * FROM thanados._bak_types_all;')
            db_cursor.execute('TRUNCATE thanados.ext_types;')
            db_cursor.execute('INSERT INTO thanados.ext_types SELECT * FROM thanados._bak_ext_types;')
            db_cursor.execute('TRUNCATE thanados.refsys;')
            db_cursor.execute('INSERT INTO thanados.refsys SELECT * FROM thanados._bak_refsys;')
            db_cursor.execute('DROP TABLE IF EXISTS thanados._bak_types_all;')
            db_cursor.execute('DROP TABLE IF EXISTS thanados._bak_ext_types;')
            db_cursor.execute('DROP TABLE IF EXISTS thanados._bak_refsys;')


class TestAdminDownloadFilesAndImageProcessing:
    """Verify live API file downloads and Pillow image processing in isolated tmp_path."""

    @pytest.mark.network
    def test_download_files_live_and_imageprocessing(
        self,
        executed_admin_db: dict[str, Any],
        admin_client: Any,
        db_cursor: Any,
        test_paths: dict[str, Path],
    ) -> None:
        # Two real public PNG files from Wien Mariahilfergürtel (site 46889)
        live_file_ids = [184805, 184806]
        uploads_dir = test_paths['uploads']
        jpgs_dir = test_paths['jpgs']

        # Create a temporary license subtype under topparent='12935' linked exclusively
        # to live_file_ids so api_download() exercises the exact topparent='12935' filter
        # and downloads only these 2 real files from thanados.openatlas.eu/api/display/.
        temp_license_type_id = 99999991
        created_link_ids: list[int] = []

        try:
            db_cursor.execute(
                """
                INSERT INTO model.entity (id, name, openatlas_class_name)
                VALUES (%(id)s, 'Pytest Temp License', 'type')
                ON CONFLICT (id) DO NOTHING;
                """,
                {'id': temp_license_type_id},
            )
            db_cursor.execute(
                """
                INSERT INTO thanados.types_all (id, path, name, description, parent_id, name_path, topparent)
                VALUES (%(id)s, '12935 > ' || %(id)s::text, 'Pytest Temp License', '', 12935, 'License > Pytest Temp License', '12935');
                """,
                {'id': temp_license_type_id},
            )
            for fid in live_file_ids:
                db_cursor.execute(
                    """
                    INSERT INTO model.link (property_code, domain_id, range_id)
                    VALUES ('P2', %(domain_id)s, %(range_id)s)
                    RETURNING id;
                    """,
                    {'domain_id': fid, 'range_id': temp_license_type_id},
                )
                created_link_ids.append(db_cursor.fetchone().id)

            # 1. Live unmocked GET /admin/download_files/
            resp_dl = admin_client.get('/admin/download_files/', follow_redirects=False)
            assert resp_dl.status_code == 302
            assert '/admin/' in resp_dl.headers.get('Location', '')

            for fid in live_file_ids:
                downloaded = uploads_dir / f'{fid}.png'
                assert downloaded.is_file(), f'Expected live downloaded file missing: {downloaded}'
                assert downloaded.stat().st_size > 1000
                with Image.open(downloaded) as img:
                    assert img.format == 'PNG'
                    img.verify()

            # 2. Second download call cleanly skips already-downloaded files
            mtimes_before = {
                fid: (uploads_dir / f'{fid}.png').stat().st_mtime_ns
                for fid in live_file_ids
            }
            resp_dl2 = admin_client.get('/admin/download_files/', follow_redirects=False)
            assert resp_dl2.status_code == 302
            for fid in live_file_ids:
                assert (uploads_dir / f'{fid}.png').stat().st_mtime_ns == mtimes_before[fid]

            # 3. Prepare additional imageprocessing test cases in isolated tmp_path:
            #    - Synthetic RGB PNG with white border -> exercises crop + RGB JPEG conversion path
            #    - Pre-existing JPG sentinel -> verifies already-processed files are skipped
            db_cursor.execute(
                """
                SELECT id FROM model.entity
                WHERE openatlas_class_name = 'file'
                  AND id <> ALL(%(exclude)s)
                ORDER BY id
                LIMIT 2;
                """,
                {'exclude': live_file_ids},
            )
            extra_file_ids = [r.id for r in db_cursor.fetchall()]
            assert len(extra_file_ids) == 2
            synthetic_rgb_file_id, existing_jpg_file_id = extra_file_ids

            # Create RGB PNG with white margins and a colored square in the center
            rgb_path = uploads_dir / f'{synthetic_rgb_file_id}.png'
            rgb_img = Image.new('RGB', (240, 200), (255, 255, 255))
            draw = ImageDraw.Draw(rgb_img)
            draw.rectangle([70, 60, 170, 140], fill=(30, 90, 160))
            rgb_img.save(rgb_path, format='PNG')

            # Create an input PNG plus a pre-existing JPG sentinel to verify skip behavior
            existing_src_path = uploads_dir / f'{existing_jpg_file_id}.png'
            Image.new('RGB', (80, 80), (200, 50, 50)).save(existing_src_path, format='PNG')
            sentinel_jpg_path = jpgs_dir / f'{existing_jpg_file_id}.jpg'
            sentinel_bytes = b'PYTEST-SENTINEL-EXISTING-JPG'
            sentinel_jpg_path.write_bytes(sentinel_bytes)

            # 4. Run GET /admin/imageprocessing/ on real downloaded PNGs + synthetic RGB PNG
            resp_img = admin_client.get('/admin/imageprocessing/', follow_redirects=False)
            assert resp_img.status_code == 302
            assert '/admin/' in resp_img.headers.get('Location', '')

            # Synthetic RGB PNG must be converted and saved as a valid RGB JPEG
            synth_jpg = jpgs_dir / f'{synthetic_rgb_file_id}.jpg'
            assert synth_jpg.is_file(), f'Expected converted JPG missing: {synth_jpg}'
            assert synth_jpg.stat().st_size > 500
            with Image.open(synth_jpg) as synth_out:
                assert synth_out.format == 'JPEG'
                assert synth_out.mode == 'RGB'
                assert synth_out.size[0] > 0 and synth_out.size[1] > 0
                synth_out.verify()

            # Real downloaded PNGs produce output in jpgs_dir (either converted .jpg or
            # fallback-copied .png when RGBA diff.getbbox() returns None in Pillow)
            for fid in live_file_ids:
                out_jpg = jpgs_dir / f'{fid}.jpg'
                out_png = jpgs_dir / f'{fid}.png'
                output_file = out_jpg if out_jpg.is_file() else out_png
                assert output_file.is_file(), (
                    f'Expected processed output missing in {jpgs_dir} for file {fid}'
                )
                assert output_file.stat().st_size > 1000
                with Image.open(output_file) as img:
                    assert img.size[0] > 0 and img.size[1] > 0
                    img.verify()

            # Verify pre-existing JPG was skipped and NOT overwritten
            assert sentinel_jpg_path.read_bytes() == sentinel_bytes
        finally:
            if created_link_ids:
                db_cursor.execute(
                    'DELETE FROM model.link WHERE id = ANY(%(ids)s);',
                    {'ids': created_link_ids},
                )
            db_cursor.execute(
                'DELETE FROM thanados.types_all WHERE id = %(id)s;',
                {'id': temp_license_type_id},
            )
            db_cursor.execute(
                'DELETE FROM model.entity WHERE id = %(id)s;',
                {'id': temp_license_type_id},
            )
