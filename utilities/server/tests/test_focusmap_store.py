"""Tests for focus maps in the database (SRS SYS-FMP-001, SYS-FMP-002, SYS-FMP-008 to SYS-FMP-010)."""

import hashlib
import json

import pytest

from large_image_server import db, focusmap_store

SLIDE = b'x' * 1234
SHA = hashlib.sha256(SLIDE).hexdigest()
OTHER = 'ab' * 32
METHOD = '4b908ac77949'


def make_map(sha=SHA, size=len(SLIDE), method=METHOD, step=1024, slide_id='S1'):
    slide = {'id': slide_id, 'file_bytes': size, 'sha256': sha}
    if sha is None:
        del slide['sha256']
    return json.dumps({
        'format': 'strixqc-focusmap', 'version': 1, 'slide': slide,
        'method': {'strixqc': '0.1.0', 'fingerprint': method}, 'grid': {'step_px': step},
    }) + ' \n'


class FakeDatabase:
    """Answers the store's few queries from lists, in the order the real query asks for."""

    def __init__(self):
        self.slides = {'wsi': {'S1': 'S1.svs'}, 'wsi_edu': {}}
        self.maps = []
        self.down = False

    def add(self, text, schema='wsi'):
        m = focusmap_store._parse(text.encode())
        self.maps.append({**m, 'schema': schema, 'id': len(self.maps), 'map': text})

    def __call__(self, sql, params=()):
        import psycopg

        if self.down:
            raise psycopg.OperationalError('down')
        schema = 'wsi_edu' if 'wsi_edu.' in sql else 'wsi'
        if sql == 'SELECT 1':
            return [{'?column?': 1}]
        if 'INSERT INTO' in sql:
            slide_key, text = params[0], params[-1]
            assert params[3] == hashlib.sha256(text.encode()).hexdigest()
            if any(m['map'] == text and m['slide_id'] == slide_key for m in self.maps):
                return []
            self.add(text, schema)
            return [{'id': 1}]
        if 'map::text' in sql:
            return [m for m in self.maps if m['id'] == params[0]]
        if '.slides' in sql:
            path = self.slides[schema].get(params[0])
            return [{'id': params[0], 'relative_path': path}] if path else []
        rows = [m for m in self.maps if m['slide_id'] == params[0] and m['schema'] == schema]
        return sorted(rows, key=lambda m: (m['step_px'], -m['id']))


@pytest.fixture()
def database(monkeypatch):
    pytest.importorskip('psycopg')
    fake = FakeDatabase()
    monkeypatch.setattr(db, 'is_configured', lambda: True)
    monkeypatch.setattr(db, '_fetchall', fake)
    return fake


@pytest.fixture()
def slides(tmp_path):
    folder = tmp_path / 'slides'
    folder.mkdir()
    (folder / 'S1.svs').write_bytes(SLIDE)
    return folder


@pytest.fixture()
def client(slides, tmp_path):
    from fastapi.testclient import TestClient
    from large_image_server import create_app

    # A folder with a map as well: it must never be read when the database is the source.
    maps = tmp_path / 'maps'
    maps.mkdir()
    (maps / 'S1.focusmap.json').write_text(make_map())
    return TestClient(create_app(
        image_dir=slides, focusmap_dir=maps, focusmap_db=True, focusmap_methods=[METHOD],
    ))


class TestRoute:
    URL = '/slides/S1/focusmap'

    def test_map_is_passed_on_unchanged(self, client, database):
        database.add(make_map())
        response = client.get(self.URL)
        assert response.status_code == 200
        assert response.content == make_map().encode()
        assert response.headers['cache-control'] == 'private, no-cache'

    def test_no_map_is_not_answered_from_the_folder(self, client, database):
        response = client.get(self.URL)
        assert (response.status_code, response.json()['detail']) == (404, 'No focus map for slide S1')

    def test_finest_grid_then_newest(self, client, database):
        database.add(make_map(step=2048))
        database.add(make_map(step=512))
        newest = make_map(step=512).strip()
        database.add(newest)
        database.add(make_map(step=1024))
        assert client.get(self.URL).text == newest

    def test_finer_map_of_another_file_or_method_is_passed_over(self, client, database):
        database.add(make_map(step=256, sha=OTHER))
        database.add(make_map(step=256, size=99))
        database.add(make_map(step=256, method='old'))
        database.add(make_map(step=1024))
        assert client.get(self.URL).json()['grid']['step_px'] == 1024

    def test_same_size_but_other_content_is_refused(self, client, database):
        database.add(make_map(sha=OTHER))
        assert client.get(self.URL).status_code == 409

    def test_slide_file_replaced_by_one_of_the_same_size(self, client, database, slides):
        import os

        database.add(make_map())
        assert client.get(self.URL).status_code == 200
        (slides / 'S1.svs').write_bytes(b'y' * len(SLIDE))
        os.utime(slides / 'S1.svs', ns=(1, 1))
        assert client.get(self.URL).status_code == 409

    def test_method_that_is_not_approved(self, client, database):
        database.add(make_map(method='old'))
        response = client.get(self.URL)
        assert response.status_code == 404
        assert 'not approved' in response.json()['detail']

    def test_database_error_is_not_reported_as_no_map(self, client, database):
        database.down = True
        assert client.get(self.URL).status_code == 503

    def test_missing_database_support_is_not_reported_as_no_map(self, client, monkeypatch):
        monkeypatch.setattr(db, 'is_configured', lambda: False)
        assert client.get(self.URL).status_code == 503


class TestImport:
    @pytest.fixture()
    def run(self, database, slides, tmp_path):
        folder = tmp_path / 'in'
        folder.mkdir()

        def run(text, roots=None):
            (folder / 'S1.focusmap.json').write_bytes(text.encode())
            return focusmap_store.import_folder(folder, roots or {'clinical': slides})
        return run

    def test_stored_once_and_unchanged(self, run, database, capsys):
        assert run(make_map()) == 0
        assert run(make_map()) == 0
        assert [m['map'] for m in database.maps] == [make_map()]
        assert '0 added, 1 already there, 0 refused' in capsys.readouterr().out

    def test_teaching_slide(self, run, database, slides):
        database.slides = {'wsi': {}, 'wsi_edu': {'S1': 'S1.svs'}}
        assert run(make_map(), {'clinical': None, 'educational': slides}) == 0
        assert database.maps[0]['schema'] == 'wsi_edu'

    @pytest.mark.parametrize(('text', 'reason'), [
        ('not json', 'not a StrixQC focus map'),
        ('[]', 'not a StrixQC focus map'),
        (make_map().replace('"version": 1', '"version": 2'), 'version 1'),
        (make_map(sha=None), 'measure the slide again'),
        (make_map(sha=OTHER), 'different file'),
        (make_map(size=99), 'different file'),
        (make_map(slide_id='S9'), 'no slide S9'),
    ])
    def test_refused(self, run, database, capsys, text, reason):
        assert run(text) == 1
        assert database.maps == []
        assert reason in capsys.readouterr().out

    def test_slide_in_both_collections(self, run, database, capsys):
        database.slides['wsi_edu'] = {'S1': 'S1.svs'}
        assert run(make_map()) == 1
        assert 'both collections' in capsys.readouterr().out

    def test_database_error(self, run, database, capsys):
        database.down = True
        assert run(make_map()) == 1
        assert 'database: OperationalError' in capsys.readouterr().out

    def test_empty_folder(self, tmp_path):
        assert focusmap_store.import_folder(tmp_path, {}) == 1


class TestCommandLine:
    @pytest.mark.parametrize(('options', 'message'), [
        ([], 'requires --db-url'),
        (['--db-url', 'postgresql://h/d'], 'requires --focusmap-method'),
        (['--db-url', 'postgresql://h/d', '--focusmap-method', 'a', '--focusmap-dir', '.'], 'not both'),
    ])
    def test_incomplete_settings_stop_the_start(self, monkeypatch, capsys, options, message):
        from large_image_server import __main__ as cli

        monkeypatch.setattr('sys.argv', ['large_image_server', '--focusmap-db', *options])
        assert cli.main() == 1
        assert message in capsys.readouterr().err
