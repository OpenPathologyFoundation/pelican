"""Tests for access to the administrative routes: /cache and /admin/ingest.

These routes change the server or its data. With JWT enabled they need a
token whose roles claim names an administrator role. A token that lets a
reader view slides is not enough, and a request without a token is refused
before its body is read.
"""

import time
from unittest.mock import MagicMock, patch

import jwt
import pytest
from fastapi.testclient import TestClient
from large_image_server.auth import token_grants_admin

SECRET = 'a-test-secret-that-is-long-enough-for-hs256'

# Every administrative route: (method, path).
ADMIN_ROUTES = [
    ('GET', '/cache'),
    ('DELETE', '/cache'),
    ('POST', '/admin/ingest/clinical'),
    ('POST', '/admin/ingest/educational'),
    ('GET', '/admin/ingest/verify/SLIDE-1'),
    ('POST', '/admin/ingest/backfill-hmac'),
    ('POST', '/admin/ingest/verify-all'),
    ('POST', '/admin/ingest/backfill-metadata'),
]


def make_token(roles=None, secret=SECRET, expires_in=300, **claims):
    """Sign a token the way an identity provider would."""
    payload = {'sub': 'user-1', 'exp': int(time.time()) + expires_in, **claims}
    if roles is not None:
        payload['roles'] = roles
    return jwt.encode(payload, secret, algorithm='HS256')


def bearer(token):
    return {'Authorization': f'Bearer {token}'}


def is_administrative(path):
    return path == '/cache' or path.startswith('/admin')


def administrative_operations(app):
    """Every (method, path) of the administrative routes the application serves."""
    return {
        (method.upper(), path.replace('{slide_id}', 'SLIDE-1'))
        for path, operations in app.openapi()['paths'].items()
        if is_administrative(path)
        for method in operations
    }


def build_app(tmp_path, mock_source, **settings):
    """Create an app with a stand-in source manager, as the client fixture does."""
    from large_image_server import create_app
    from large_image_server.source_manager import SourceManager, get_source_manager

    (tmp_path / 'test-slide.svs').write_bytes(b'\x00' * 64)
    app = create_app(image_dir=str(tmp_path), **settings)
    manager = MagicMock(spec=SourceManager)
    manager.get_source.return_value = mock_source
    manager.get_source_path.return_value = tmp_path / 'test-slide.svs'
    manager.clear_cache.return_value = 1
    manager.cache_info.return_value = {
        'cached_sources': 1,
        'max_sources': 10,
        'sources': [str(tmp_path / 'test-slide.svs')],
    }
    app.dependency_overrides[get_source_manager] = lambda: manager
    app.state.test_manager = manager
    return app


@pytest.fixture
def secured(tmp_path, mock_source):
    """A server with JWT enabled."""
    app = build_app(tmp_path, mock_source, jwt_enabled=True, jwt_secret=SECRET)
    # get_source_manager is called directly by the cache routes, not injected.
    with patch('large_image_server.get_source_manager', return_value=app.state.test_manager):
        yield TestClient(app)


@pytest.fixture
def open_server(tmp_path, mock_source):
    """A server with JWT disabled (the default)."""
    app = build_app(tmp_path, mock_source)
    with patch('large_image_server.get_source_manager', return_value=app.state.test_manager):
        yield TestClient(app)


class TestTokenGrantsAdmin:
    """The rule that decides whether a decoded token is an administrator's."""

    @pytest.mark.parametrize('payload', [
        {'roles': ['ADMIN']},
        {'roles': ['PATHOLOGIST', 'ADMIN']},
        {'roles': 'ADMIN'},
        {'roles': 'PATHOLOGIST ADMIN'},
        {'roles': 'PATHOLOGIST,ADMIN'},
    ])
    def test_granted(self, payload):
        assert token_grants_admin(payload, 'roles', ['ADMIN']) is True

    @pytest.mark.parametrize('payload', [
        None,
        {},
        {'roles': []},
        {'roles': ['PATHOLOGIST']},
        {'roles': ['admin']},
        {'roles': ['ADMINISTRATOR']},
        {'roles': 'NOT_ADMIN'},
        {'roles': None},
        {'roles': {'ADMIN': True}},
        {'roles': 1},
        {'permissions': ['ADMIN']},
    ])
    def test_not_granted(self, payload):
        assert token_grants_admin(payload, 'roles', ['ADMIN']) is False

    def test_no_roles_configured_grants_nobody(self):
        assert token_grants_admin({'roles': ['ADMIN']}, 'roles', []) is False


class TestJwtEnabled:
    """With JWT enabled the administrative routes need an administrator token."""

    @pytest.mark.parametrize(('method', 'path'), ADMIN_ROUTES)
    def test_no_token_is_refused(self, secured, method, path):
        response = secured.request(method, path)
        assert response.status_code == 401
        assert response.headers['www-authenticate'] == 'Bearer'

    @pytest.mark.parametrize(('method', 'path'), ADMIN_ROUTES)
    def test_reader_token_is_refused(self, secured, method, path):
        token = make_token(roles=['PATHOLOGIST'])
        response = secured.request(method, path, headers=bearer(token))
        assert response.status_code == 403

    @pytest.mark.parametrize(('method', 'path'), ADMIN_ROUTES)
    def test_token_without_roles_is_refused(self, secured, method, path):
        response = secured.request(method, path, headers=bearer(make_token()))
        assert response.status_code == 403

    @pytest.mark.parametrize(('method', 'path'), ADMIN_ROUTES)
    def test_admin_token_is_let_through(self, secured, method, path):
        """The check passes; what the route then answers is its own business."""
        token = make_token(roles=['ADMIN'])
        with patch('large_image_server.routes.ingest.db'):
            response = secured.request(method, path, headers=bearer(token))
        assert response.status_code not in (401, 403)

    def test_admin_token_reads_and_clears_the_cache(self, secured):
        headers = bearer(make_token(roles=['PATHOLOGIST', 'ADMIN']))
        assert secured.get('/cache', headers=headers).json()['cached_sources'] == 1
        assert secured.delete('/cache', headers=headers).json() == {'cleared': 1}
        secured.app.state.test_manager.clear_cache.assert_called_once()

    def test_refused_request_does_not_clear_the_cache(self, secured):
        assert secured.delete('/cache').status_code == 401
        reader = bearer(make_token(roles=['PATHOLOGIST']))
        assert secured.delete('/cache', headers=reader).status_code == 403
        secured.app.state.test_manager.clear_cache.assert_not_called()

    def test_refused_request_does_not_list_file_paths(self, secured):
        reader = bearer(make_token(roles=['PATHOLOGIST']))
        for response in (secured.get('/cache'), secured.get('/cache', headers=reader)):
            assert 'sources' not in response.json()
            assert 'test-slide' not in response.text

    def test_expired_admin_token_is_refused(self, secured):
        token = make_token(roles=['ADMIN'], expires_in=-60)
        assert secured.get('/cache', headers=bearer(token)).status_code == 401

    def test_admin_token_signed_with_another_secret_is_refused(self, secured):
        token = make_token(roles=['ADMIN'], secret='another-secret-that-is-long-enough-too')
        assert secured.get('/cache', headers=bearer(token)).status_code == 401

    def test_unsigned_admin_token_is_refused(self, secured):
        payload = {'sub': 'user-1', 'roles': ['ADMIN'], 'exp': int(time.time()) + 300}
        token = jwt.encode(payload, None, algorithm='none')
        assert secured.get('/cache', headers=bearer(token)).status_code == 401

    def test_token_in_the_query_string_is_not_read(self, secured):
        token = make_token(roles=['ADMIN'])
        assert secured.get(f'/cache?token={token}').status_code == 401
        assert secured.get(f'/cache?access_token={token}').status_code == 401


class TestUploadIsRefusedBeforeItIsRead:
    """A slide file is large. A caller who will be refused must not get to send one."""

    FILES = {'file': ('S26-0001_A1_S1.svs', b'\x00' * 4096, 'application/octet-stream')}
    FORM = {'case_id': 'S26-0001', 'part_label': 'A', 'block_label': '1'}

    @pytest.mark.parametrize('path', ['/admin/ingest/clinical', '/admin/ingest/educational'])
    @pytest.mark.parametrize('roles', [None, ['PATHOLOGIST']])
    def test_body_is_not_parsed(self, secured, path, roles):
        headers = {} if roles is None else bearer(make_token(roles=roles))
        with patch('starlette.requests.Request.form') as form, \
                patch('starlette.requests.Request.body') as body, \
                patch('starlette.requests.Request.stream') as stream:
            response = secured.post(path, files=self.FILES, data=self.FORM, headers=headers)
        assert response.status_code == (401 if roles is None else 403)
        form.assert_not_called()
        body.assert_not_called()
        stream.assert_not_called()

    def test_invalid_body_is_refused_as_unauthorized_not_as_invalid(self, secured):
        """A form with nothing the route needs: 401, not the 422 of a parsed body."""
        response = secured.post('/admin/ingest/clinical', data={'unrelated': 'x'})
        assert response.status_code == 401

    def test_admin_upload_reaches_the_route(self, secured):
        """With an administrator token the same form is parsed and validated."""
        headers = bearer(make_token(roles=['ADMIN']))
        response = secured.post('/admin/ingest/clinical', data={'unrelated': 'x'}, headers=headers)
        assert response.status_code == 422


class TestIngestWithJwtEnabled:
    """A whole upload through the check: the route itself is unchanged."""

    FILE = ('S26-0001_A1_S1.svs', b'\x07' * 2048)
    FORM = {'case_id': 'S26-0001', 'part_label': 'A', 'block_label': '1', 'stain': 'H&E'}

    @pytest.fixture
    def ingest(self, tmp_path):
        from large_image_server import create_app

        root = tmp_path / 'clinical'
        root.mkdir()
        app = create_app(
            image_dir=str(root),
            storage_db_url='postgresql://fake:fake@localhost:5432/fake',
            storage_clinical_root=root,
            hmac_key='test-secret-key',
            jwt_enabled=True,
            jwt_secret=SECRET,
        )
        with patch('large_image_server.routes.ingest._extract_metadata') as metadata, \
                patch('large_image_server.routes.ingest.db') as database:
            database.is_configured.return_value = True
            database.get_slide_by_id.return_value = None
            metadata.return_value = {
                'width_px': 50000, 'height_px': 40000, 'magnification': 40.0,
                'mpp_x': 0.25, 'mpp_y': 0.25,
            }
            database.ingest_slide_transactional.return_value = {
                'id': 'uuid-001', 'slide_id': 'S26-0001_A1_S1',
                'relative_path': '2026/S26-0001/S26-0001_A1_S1.svs', 'format': 'svs',
                'hmac': 'a' * 64, 'size_bytes': 2048, 'width_px': 50000, 'height_px': 40000,
                'magnification': 40.0, 'mpp_x': 0.25, 'mpp_y': 0.25,
            }
            yield TestClient(app), root, database

    def test_administrator_ingests_a_slide(self, ingest):
        client, root, database = ingest
        response = client.post(
            '/admin/ingest/clinical', files={'file': self.FILE}, data=self.FORM,
            headers=bearer(make_token(roles=['ADMIN'])),
        )
        assert response.status_code == 201
        assert response.json()['slideId'] == 'S26-0001_A1_S1'
        written = root / '2026' / 'S26-0001' / 'S26-0001_A1_S1.svs'
        assert written.read_bytes() == self.FILE[1]
        database.ingest_slide_transactional.assert_called_once()

    @pytest.mark.parametrize('roles', [None, ['PATHOLOGIST'], ['RESIDENT', 'FELLOW']])
    def test_anyone_else_writes_nothing(self, ingest, roles):
        client, root, database = ingest
        headers = {} if roles is None else bearer(make_token(roles=roles))
        response = client.post(
            '/admin/ingest/clinical', files={'file': self.FILE}, data=self.FORM, headers=headers,
        )
        assert response.status_code == (401 if roles is None else 403)
        assert list(root.rglob('*')) == []
        database.ingest_slide_transactional.assert_not_called()
        database.get_slide_by_id.assert_not_called()


class TestViewerRoutesAreNotAffected:
    """The administrator rule is for the administrative routes only."""

    def test_reader_token_still_reads_slides(self, secured):
        headers = bearer(make_token(roles=['PATHOLOGIST']))
        assert secured.get('/metadata/test-slide.svs', headers=headers).status_code == 200
        assert secured.get('/tiles/test-slide.svs/0/0/0.png', headers=headers).status_code == 200
        assert secured.get('/deepzoom/test-slide.svs.dzi', headers=headers).status_code == 200

    def test_token_without_roles_still_reads_slides(self, secured):
        headers = bearer(make_token())
        assert secured.get('/metadata/test-slide.svs', headers=headers).status_code == 200

    def test_slides_still_need_a_token(self, secured):
        assert secured.get('/metadata/test-slide.svs').status_code == 401

    def test_health_stays_open(self, secured):
        """Load balancers and container health checks call it without a token."""
        response = secured.get('/health')
        assert response.status_code == 200
        assert response.json()['status'] == 'healthy'


class TestJwtDisabled:
    """With JWT disabled nothing asks for a token, as before."""

    @pytest.mark.parametrize(('method', 'path'), ADMIN_ROUTES)
    def test_routes_are_open(self, open_server, method, path):
        with patch('large_image_server.routes.ingest.db'):
            response = open_server.request(method, path)
        assert response.status_code not in (401, 403)

    def test_cache_routes_answer(self, open_server):
        assert open_server.get('/cache').json()['cached_sources'] == 1
        assert open_server.delete('/cache').json() == {'cleared': 1}

    def test_start_up_warns_that_the_routes_are_open(self, tmp_path, mock_source, caplog):
        with caplog.at_level('WARNING', logger='large_image_server'):
            build_app(tmp_path, mock_source)
        assert 'LARGE_IMAGE_SERVER_ADMIN_ROUTES_ENABLED=false' in caplog.text

    def test_no_such_warning_when_the_routes_are_off(self, tmp_path, mock_source, caplog):
        with caplog.at_level('WARNING', logger='large_image_server'):
            build_app(tmp_path, mock_source, admin_routes_enabled=False)
        assert 'ADMIN_ROUTES_ENABLED' not in caplog.text


class TestAdminRoutesSwitchedOff:
    """A server that only serves the viewer can leave the routes out."""

    @pytest.mark.parametrize('jwt_settings', [
        {},
        {'jwt_enabled': True, 'jwt_secret': SECRET},
    ])
    @pytest.mark.parametrize(('method', 'path'), ADMIN_ROUTES)
    def test_routes_are_not_there(self, tmp_path, mock_source, jwt_settings, method, path):
        app = build_app(tmp_path, mock_source, admin_routes_enabled=False, **jwt_settings)
        client = TestClient(app)
        headers = bearer(make_token(roles=['ADMIN']))
        assert client.request(method, path, headers=headers).status_code in (404, 405)
        assert administrative_operations(app) == set()

    def test_the_viewer_routes_are_still_there(self, tmp_path, mock_source):
        client = TestClient(build_app(tmp_path, mock_source, admin_routes_enabled=False))
        assert client.get('/health').status_code == 200
        assert client.get('/metadata/test-slide.svs').status_code == 200
        assert client.get('/tiles/test-slide.svs/0/0/0.png').status_code == 200


class TestConfiguredRoles:
    """Which claim is read and which roles count are settings."""

    def test_more_than_one_role(self, tmp_path, mock_source):
        app = build_app(
            tmp_path, mock_source, jwt_enabled=True, jwt_secret=SECRET,
            jwt_admin_roles=['ADMIN', 'TECHNICIAN'],
        )
        client = TestClient(app)
        with patch('large_image_server.routes.ingest.db'):
            technician = bearer(make_token(roles=['TECHNICIAN']))
            assert client.post('/admin/ingest/backfill-hmac', headers=technician).status_code != 403
            resident = bearer(make_token(roles=['RESIDENT']))
            assert client.post('/admin/ingest/backfill-hmac', headers=resident).status_code == 403

    def test_another_claim(self, tmp_path, mock_source):
        app = build_app(
            tmp_path, mock_source, jwt_enabled=True, jwt_secret=SECRET,
            jwt_admin_claim='permissions', jwt_admin_roles=['ADMIN_SYSTEM'],
        )
        client = TestClient(app)
        with patch('large_image_server.get_source_manager', return_value=app.state.test_manager):
            allowed = bearer(make_token(permissions=['CASE_VIEW', 'ADMIN_SYSTEM']))
            assert client.get('/cache', headers=allowed).status_code == 200
            # The roles claim is no longer the one that is read.
            by_role = bearer(make_token(roles=['ADMIN'], permissions=['CASE_VIEW']))
            assert client.get('/cache', headers=by_role).status_code == 403

    def test_settings_from_the_environment(self, monkeypatch):
        from large_image_server.config import ServerSettings

        monkeypatch.setenv('LARGE_IMAGE_SERVER_JWT_ADMIN_ROLES', '["ADMIN", "TECHNICIAN"]')
        monkeypatch.setenv('LARGE_IMAGE_SERVER_JWT_ADMIN_CLAIM', 'groups')
        monkeypatch.setenv('LARGE_IMAGE_SERVER_ADMIN_ROUTES_ENABLED', 'false')
        settings = ServerSettings()
        assert settings.jwt_admin_roles == ['ADMIN', 'TECHNICIAN']
        assert settings.jwt_admin_claim == 'groups'
        assert settings.admin_routes_enabled is False

    def test_defaults(self):
        from large_image_server.config import ServerSettings

        settings = ServerSettings()
        assert settings.jwt_admin_roles == ['ADMIN']
        assert settings.jwt_admin_claim == 'roles'
        assert settings.admin_routes_enabled is True


class TestEveryAdministrativeRouteIsChecked:
    """A route added later under /admin or /cache must not be left open.

    The routes are read from the application's own description, so a new one
    is found here without being added to a list.
    """

    def test_the_list_in_this_file_is_complete(self, tmp_path, mock_source):
        app = build_app(tmp_path, mock_source)
        assert administrative_operations(app) == set(ADMIN_ROUTES)

    def test_each_one_refuses_a_caller_without_an_administrator_token(
        self, tmp_path, mock_source,
    ):
        app = build_app(tmp_path, mock_source, jwt_enabled=True, jwt_secret=SECRET)
        client = TestClient(app)
        reader = bearer(make_token(roles=['PATHOLOGIST']))
        operations = administrative_operations(app)
        assert operations
        for method, path in sorted(operations):
            assert client.request(method, path).status_code == 401, (method, path)
            assert client.request(method, path, headers=reader).status_code == 403, (method, path)

    def test_each_one_documents_how_it_refuses(self, tmp_path, mock_source):
        app = build_app(tmp_path, mock_source)
        for path, operations in app.openapi()['paths'].items():
            if not is_administrative(path):
                continue
            for operation in operations.values():
                assert {'401', '403'} <= set(operation['responses'])
