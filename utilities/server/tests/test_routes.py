"""Tests for core FastAPI routes (metadata, tiles, deepzoom, regions).

All routes use FastAPI Depends(get_source_manager). The ``app`` and ``client``
fixtures in conftest.py override that dependency with a mock SourceManager, so
no real large_image or image files are needed.
"""

from unittest.mock import patch

import pytest


class TestHealthCheck:
    """Test health check endpoint."""

    def test_health_check(self, client):
        response = client.get('/health')
        assert response.status_code == 200
        data = response.json()
        assert data['status'] == 'healthy'


class TestCORS:
    """Test CORS configuration."""

    def test_cors_preflight(self, client):
        response = client.options(
            '/health',
            headers={
                # In the default cors_origins allowlist: current Starlette answers
                # 400 to a preflight from any other origin.
                'Origin': 'http://localhost:5173',
                'Access-Control-Request-Method': 'GET',
            },
        )
        assert response.status_code in [200, 204]


class TestMetadataRoutes:
    """Test metadata endpoints."""

    def test_get_metadata(self, client):
        response = client.get('/metadata/test-slide.svs')
        assert response.status_code == 200
        data = response.json()
        assert data['sizeX'] == 50000
        assert data['sizeY'] == 40000
        assert data['levels'] == 10

    def test_get_metadata_not_found(self, app, client):
        """Non-existent slide returns 404."""
        from large_image_server.source_manager import get_source_manager

        mock_sm = app.dependency_overrides[get_source_manager]()
        mock_sm.get_source.side_effect = FileNotFoundError('not found')

        response = client.get('/metadata/missing.svs')
        assert response.status_code == 404

        # Restore
        mock_sm.get_source.side_effect = None


class TestFilesThatAreNotImages:
    """The extension check raises NotAnImageError; these URLs answer 404, never 500."""

    def test_internal_metadata(self, app, client):
        from large_image_server.source_manager import NotAnImageError, get_source_manager

        mock_sm = app.dependency_overrides[get_source_manager]()
        mock_sm.get_source.side_effect = NotAnImageError("File extension not allowed: ['.txt']")
        try:
            response = client.get('/metadata/dir/notes.txt/internal')
        finally:
            mock_sm.get_source.side_effect = None
        assert response.status_code == 404

    def test_label(self, app, client):
        from large_image_server.source_manager import NotAnImageError, get_source_manager

        refused = NotAnImageError("File extension not allowed: ['.txt']")
        missing = FileNotFoundError('Image not found')

        def get_source(image_id):
            raise refused if image_id == 'dir/notes.txt' else missing

        mock_sm = app.dependency_overrides[get_source_manager]()
        mock_sm.get_source.side_effect = get_source
        try:
            response = client.get('/associated/dir/notes.txt/label')
        finally:
            mock_sm.get_source.side_effect = None
        assert response.status_code == 404
        assert mock_sm.get_source.call_args.args == ('dir/notes.txt/label',)


class TestAssociatedImageThatCannotBeRead:
    """A file can list an image that cannot be decoded. That used to answer 500."""

    def test_decoder_error_is_404_with_a_reason(self, client, mock_source):
        mock_source.getAssociatedImage.side_effect = OSError('cannot identify image file')
        response = client.get('/associated/test-slide.svs/label')
        assert response.status_code == 404
        assert 'could not be read' in response.json()['detail']
        assert 'label' in response.json()['detail']

    def test_no_image_from_the_library_is_404(self, client, mock_source):
        # The library returns None when its reader gave up on the image.
        mock_source.getAssociatedImage.side_effect = None
        mock_source.getAssociatedImage.return_value = None
        response = client.get('/associated/test-slide.svs/label')
        assert response.status_code == 404
        assert 'could not be read' in response.json()['detail']

    def test_readable_image_is_still_served(self, client):
        response = client.get('/associated/test-slide.svs/label')
        assert response.status_code == 200
        assert response.headers['content-type'] == 'image/jpeg'


class TestCacheHeaders:
    """Images may be of patients, so no shared cache may store them."""

    @pytest.mark.parametrize('url', [
        '/tiles/test-slide.svs/0/0/0.jpeg',
        '/deepzoom/test-slide.svs.dzi',
        '/thumbnail/test-slide.svs',
        '/region/test-slide.svs?left=0&top=0&width=256&height=256',
        '/associated/test-slide.svs/label',
    ])
    def test_images_are_private(self, client, url):
        response = client.get(url)
        assert response.status_code == 200, response.text
        assert response.headers['cache-control'].startswith('private')

    @pytest.mark.parametrize('embedded', [True, False])
    @pytest.mark.parametrize('kind', ['label', 'macro', 'thumbnail'])
    def test_slide_images_are_private(self, client, mock_source, kind, embedded):
        from large_image_server import db
        if not embedded:
            mock_source.getAssociatedImagesList.return_value = []
        row = {'slide_id': 'X', 'relative_path': 'x.svs', 'collection': 'clinical'}
        with patch.object(db, 'get_slide_by_id', return_value=row):
            response = client.get(f'/slides/X/{kind}')
        if kind == 'macro' and not embedded:
            assert response.status_code == 404
            return
        assert response.status_code == 200, response.text
        assert response.headers['cache-control'].startswith('private')

    def test_list_for_an_image_in_a_folder_named_like_an_image(self, client):
        """'/associated/2026/S26-0010/x.svs' when 'S26-0010' is a slide of its own."""
        response = client.get('/associated/2026/S26-0010/x.svs')
        assert response.status_code == 200, response.text
        assert response.json() == ['label', 'macro', 'thumbnail']


class TestDeepZoomRoutes:
    """Test DeepZoom / DZI endpoints."""

    def test_get_dzi_descriptor(self, client):
        response = client.get('/deepzoom/test-slide.svs.dzi')
        assert response.status_code == 200
        assert 'xml' in response.headers['content-type'].lower()
        assert b'<?xml' in response.content
        assert b'Image' in response.content

    def test_get_dzi_tile(self, client):
        response = client.get('/deepzoom/test-slide.svs_files/10/0_0.jpeg')
        assert response.status_code == 200


class TestTileRoutes:
    """Test XYZ tile endpoints."""

    def test_get_tile_png(self, client):
        response = client.get('/tiles/test-slide.svs/0/0/0.png')
        assert response.status_code == 200

    def test_get_tile_jpeg(self, client):
        response = client.get('/tiles/test-slide.svs/0/0/0.jpeg')
        assert response.status_code == 200


class TestRegionRoutes:
    """Test region and thumbnail endpoints."""

    def test_get_region(self, client):
        response = client.get(
            '/region/test-slide.svs?left=0&top=0&right=1000&bottom=1000',
        )
        assert response.status_code == 200

    def test_get_thumbnail(self, client):
        response = client.get('/thumbnail/test-slide.svs?width=256&height=256')
        assert response.status_code == 200

    def test_region_over_limit_is_refused_before_decoding(self, client, mock_source):
        mock_source.tileIterator.return_value.info = {'output': {'width': 50000, 'height': 40000}}
        response = client.get('/region/test-slide.svs?left=0&top=0&width=50000&height=40000')
        assert response.status_code == 400
        assert '50000 x 40000' in response.json()['detail']
        mock_source.getRegion.assert_not_called()

    def test_slide_thumbnail_size_is_bounded(self, client):
        response = client.get('/slides/S1/thumbnail?width=5000&height=5000')
        assert response.status_code == 422


class TestCacheEndpoints:
    """Test cache management endpoints."""

    def test_get_cache_info(self, client):
        response = client.get('/cache')
        assert response.status_code == 200
        data = response.json()
        assert 'cached_sources' in data

    def test_clear_cache(self, client):
        response = client.delete('/cache')
        assert response.status_code == 200


class TestImageListing:
    """Test image listing endpoint."""

    def test_list_images(self, client):
        response = client.get('/images')
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
