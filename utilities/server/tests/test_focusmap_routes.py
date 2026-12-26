"""Tests for the focus map route (SRS SYS-FMP-001, SYS-FMP-002)."""

import json

import pytest

SLIDE_BYTES = b'x' * 1234
SLIDE_SIZE = len(SLIDE_BYTES)


@pytest.fixture()
def maps(tmp_path):
    folder = tmp_path / 'maps'
    folder.mkdir()
    return folder


@pytest.fixture()
def make_client(tmp_path, maps):
    from fastapi.testclient import TestClient
    from large_image_server import create_app

    images = tmp_path / 'images'
    images.mkdir()
    (images / 'S1.svs').write_bytes(SLIDE_BYTES)

    def make(**settings):
        settings = {'focusmap_dir': maps, **settings}
        return TestClient(create_app(image_dir=images, **settings))

    return make


def write_map(folder, slide_id='S1', file_bytes=SLIDE_SIZE, **changes):
    doc = {'format': 'strixqc-focusmap', 'version': 1,
           'slide': {'id': slide_id, 'file_bytes': file_bytes}, **changes}
    path = folder / f'{slide_id}.focusmap.json'
    path.write_text(json.dumps(doc))
    return path


def test_map_is_passed_on_unchanged(make_client, maps):
    path = write_map(maps)
    response = make_client().get('/slides/S1/focusmap')
    assert response.status_code == 200
    assert response.headers['content-type'] == 'application/json'
    assert response.headers['cache-control'] == 'private, no-cache'
    assert response.content == path.read_bytes()


def test_slide_without_a_map(make_client):
    response = make_client().get('/slides/S1/focusmap')
    assert response.status_code == 404
    assert response.json()['detail'] == 'No focus map for slide S1'


def test_unknown_slide_is_not_answered_from_the_folder(make_client, maps):
    write_map(maps, 'S2')
    response = make_client().get('/slides/S2/focusmap')
    assert response.status_code == 404
    assert response.json()['detail'] == 'Slide not found: S2'


def test_server_without_a_folder(make_client):
    response = make_client(focusmap_dir=None).get('/slides/S1/focusmap')
    assert response.status_code == 404
    assert 'no focus map folder' in response.json()['detail']


def test_map_of_another_file_is_refused(make_client, maps):
    write_map(maps, file_bytes=SLIDE_SIZE + 1)
    response = make_client().get('/slides/S1/focusmap')
    assert response.status_code == 409


@pytest.mark.parametrize('content', [
    'not json', '[]', '{}', '{"format": "other", "slide": {"file_bytes": 1234}}',
    '{"format": "strixqc-focusmap", "slide": {}}',
])
def test_file_that_is_not_a_map(make_client, maps, content):
    (maps / 'S1.focusmap.json').write_text(content)
    assert make_client().get('/slides/S1/focusmap').status_code == 500


@pytest.mark.parametrize('slide_id', ['../S1', '..', '.S1', 'a/b', 'a\\b', '', 'S1\n'])
def test_ids_that_are_not_file_names_are_not_looked_up(maps, slide_id):
    from large_image_server.routes.focusmap import _read_map

    (maps.parent / 'S1.focusmap.json').write_text('outside')
    assert _read_map(maps, slide_id) is None


def test_needs_a_token_when_sign_in_is_on(make_client, maps):
    jwt = pytest.importorskip('jwt')
    write_map(maps)
    secret = 'k' * 32
    client = make_client(jwt_enabled=True, jwt_secret=secret)
    assert client.get('/slides/S1/focusmap').status_code == 401
    token = jwt.encode({'sub': 'reader'}, secret, algorithm='HS256')
    response = client.get('/slides/S1/focusmap', headers={'Authorization': f'Bearer {token}'})
    assert response.status_code == 200
