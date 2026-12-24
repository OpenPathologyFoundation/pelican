"""Route tests against a real slide file, opened by the real large_image.

conftest.py replaces large_image with a MagicMock for every test in this
directory. A mocked tile source accepts any arguments, so no other test here
can notice a handler calling the library wrongly: /region without maxWidth
passed output=None, which the real library rejects, and every request of that
kind returned 500 while the suite stayed green. These tests write a small slide
file, run the app in a child interpreter (real_slide_app.py) where large_image
is the real library, and send requests with Starlette's TestClient: real
handlers, real tile source, real decoding, no network.

The slide is invented: flat-colored squares, not tissue. It is laid out like an
Aperio SVS, so openslide opens it and finds the thumbnail, label and macro
images a scanner writes. It is larger than MAX_OUTPUT_DIM on both sides, so a
full-resolution request for all of it is over the limit.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import NoReturn
from urllib.parse import quote

import pytest

from large_image_server.limits import MAX_OUTPUT_DIM

SERVER_DIR = Path(__file__).resolve().parents[1]
CHILD = Path(__file__).with_name('real_slide_app.py')

# Stored the way slides are on disk (year/case/slide), so the id contains
# slashes, as the ids of real slides do.
SLIDE_ID = '2026/SYN-00001/SYN-00001_A1.svs'
# The viewer builds URLs with encodeURIComponent, which turns the slashes into %2F.
ENCODED_ID = quote(SLIDE_ID, safe='')
WIDTH, HEIGHT, TILE = 8192, 6144, 256
THUMBNAIL_SIZE = [1024, 768]
LABEL_SIZE = [400, 400]
MACRO_SIZE = [1200, 400]
# A second slide, written the way some Aperio files are (TCGA slides among
# them): no label or macro, and every pyramid level but the first marked as a
# reduced image, which is also how a label is marked.
MARKED_LEVELS_ID = '2026/SYN-00002/SYN-00002_A1.svs'


def square_color(col, row):
    """Color of the 256-pixel square at (col, row) of the invented slide."""
    return (32 * (col % 8), 32 * (row % 8), 160)


def write_synthetic_svs(path, tifffile, np, levels_marked_reduced=False):
    """Write the invented slide: three pyramid levels, a thumbnail, a label and a macro.

    With levels_marked_reduced, write no label or macro, and mark the two
    smaller pyramid levels as reduced images.
    """
    cols, rows = WIDTH // TILE, HEIGHT // TILE
    colors = np.array([[square_color(c, r) for c in range(cols)] for r in range(rows)],
                      dtype=np.uint8)

    def downsampled(factor):
        block = TILE // factor
        return colors.repeat(block, axis=0).repeat(block, axis=1)

    def base_tiles():
        for r in range(rows):
            for c in range(cols):
                yield np.full((TILE, TILE, 3), square_color(c, r), dtype=np.uint8)

    # openslide reads a TIFF as Aperio when the first description starts with
    # "Aperio", takes the second directory as the thumbnail, and names the
    # other untiled directories by the first word of their second line.
    # The label and macro also carry the NewSubfileType a real Aperio file
    # gives them (1 and 9): OpenSlide 4.0.1, which CI installs through
    # openslide-bin, changed how it finds them ("Support label and macro images
    # on newer slides") and found neither without it; 4.0.0 finds both either way.
    head = 'Aperio Image Library v12.0.15'
    props = '|AppMag = 40|MPP = 0.25'
    common = {'photometric': 'rgb', 'compression': 'zlib', 'metadata': None}
    with tifffile.TiffWriter(path) as tif:
        tif.write(base_tiles(), shape=(HEIGHT, WIDTH, 3), dtype=np.uint8, tile=(TILE, TILE),
                  description=f'{head}\n{WIDTH}x{HEIGHT} ({TILE}x{TILE}) synthetic{props}',
                  **common)
        tif.write(downsampled(8), description=f'{head}\n{WIDTH}x{HEIGHT} -> 1024x768{props}',
                  **common)
        for factor in (4, 16):
            tif.write(downsampled(factor), tile=(TILE, TILE),
                      subfiletype=1 if levels_marked_reduced else 0,
                      description=f'{head}\n{WIDTH}x{HEIGHT} -> '
                      f'{WIDTH // factor}x{HEIGHT // factor}{props}', **common)
        if levels_marked_reduced:
            return
        label = np.full((LABEL_SIZE[1], LABEL_SIZE[0], 3), 255, dtype=np.uint8)
        label[100:300, 100:300] = 0
        tif.write(label, subfiletype=1, description=f'{head}\nlabel 400x400', **common)
        tif.write(np.full((MACRO_SIZE[1], MACRO_SIZE[0], 3), 200, dtype=np.uint8),
                  subfiletype=9, description=f'{head}\nmacro 1200x400', **common)


REGION = f'/region/{SLIDE_ID}?units=base_pixels'
REQUESTS = {
    # A region with no output size, the request an analysis client makes.
    'region_full_resolution': f'{REGION}&left=1024&top=1024&width=1024&height=1024&encoding=PNG',
    'region_scaled': f'{REGION}&left=0&top=0&width=2048&height=2048&maxWidth=1024&encoding=PNG',
    'region_max_width_zero': f'{REGION}&left=0&top=0&width=256&height=256&maxWidth=0',
    # Routes that a more general route registered ahead of them used to hide.
    'metadata': f'/metadata/{SLIDE_ID}',
    'metadata_internal': f'/metadata/{SLIDE_ID}/internal',
    'associated_list': f'/associated/{SLIDE_ID}',
    'associated_list_encoded': f'/associated/{ENCODED_ID}',
    'associated_thumbnail': f'/associated/{SLIDE_ID}/thumbnail',
    'associated_thumbnail_encoded': f'/associated/{ENCODED_ID}/thumbnail',
    'associated_label': f'/associated/{SLIDE_ID}/label',
    'associated_macro': f'/associated/{SLIDE_ID}/macro',
    'associated_unknown_name': f'/associated/{SLIDE_ID}/overview',
    'associated_missing_image': '/associated/2026/SYN-00001/NOT-THERE.svs',
    # The slide whose pyramid levels are marked as reduced images.
    'marked_levels_metadata': f'/metadata/{MARKED_LEVELS_ID}',
    'marked_levels_list': f'/associated/{MARKED_LEVELS_ID}',
    'marked_levels_label': f'/associated/{MARKED_LEVELS_ID}/label',
    'marked_levels_thumbnail': f'/associated/{MARKED_LEVELS_ID}/thumbnail',
    'marked_levels_tile': f'/tiles/{MARKED_LEVELS_ID}/0/0/0.png',
    # The output size limit, walked across its boundary.
    'region_at_limit': f'{REGION}&left=0&top=0&width={MAX_OUTPUT_DIM}&height=16&encoding=PNG',
    'region_over_limit': f'{REGION}&left=0&top=0&width={MAX_OUTPUT_DIM + 1}&height=16',
    'region_whole_slide': f'/region/{SLIDE_ID}?units=fraction&left=0&top=0&width=1&height=1',
    'region_whole_slide_scaled': (
        f'/region/{SLIDE_ID}?units=fraction&left=0&top=0&width=1&height=1&maxWidth=1024'
    ),
    'region_upscaled_over_limit': f'{REGION}&left=0&top=0&width=256&height=256&maxWidth=5000',
    'thumbnail_over_limit': f'/thumbnail/{SLIDE_ID}?width=5000&height=5000',
    'region_too_tall': f'{REGION}&left=0&top=0&width=16&height={MAX_OUTPUT_DIM + 1}',
    'thumbnail_too_tall': f'/thumbnail/{SLIDE_ID}?width=256&height={MAX_OUTPUT_DIM + 1}',
    # Requests that used to answer 500, or 200 with an empty image.
    'bad_zero_width': f'{REGION}&left=0&top=0&width=0&height=16',
    'bad_negative': f'{REGION}&left=0&top=0&width=-5&height=16&maxWidth=64',
    'bad_reversed': f'{REGION}&left=90&top=0&right=10&height=16',
    'bad_outside': f'{REGION}&left=99999&top=0&width=16&height=16',
    'bad_units': f'/region/{SLIDE_ID}?left=0&top=0&width=16&height=16&units=bogus',
    'bad_projection': f'/region/{SLIDE_ID}?left=0&top=0&width=16&height=16&units=projection',
    'bad_encoding': f'{REGION}&left=0&top=0&width=16&height=16&encoding=BOGUS',
    'bad_encoding_tiled': f'{REGION}&left=0&top=0&width=16&height=16&encoding=TILED',
    'bad_thumbnail_encoding': f'/thumbnail/{SLIDE_ID}?encoding=PDF',
    'bad_pixel_units': f'/pixel/{SLIDE_ID}?x=1&y=1&units=bogus',
    'nan_region': f'{REGION}&left=nan&top=0&width=16&height=16',
    'nan_pixel': f'/pixel/{SLIDE_ID}?x=nan&y=1',
    'pixel_half': f'/pixel/{SLIDE_ID}?x=1023.5&y=1024.5',
    'pixel_near_edge': f'/pixel/{SLIDE_ID}?x=0.99999&y=0.99999&units=fraction',
    'pixel_mm': f'/pixel/{SLIDE_ID}?x=0.3&y=0.3&units=mm',
    'pixel_outside': f'/pixel/{SLIDE_ID}?x={WIDTH}&y=0',
    'histogram': f'/histogram/{SLIDE_ID}?bins=8',
    # A 1 x 1 region in fraction units was the whole slide; /pixel now reads one base pixel.
    'pixel_fraction_units': f'/pixel/{SLIDE_ID}?x=0.5&y=0.5&units=fraction',
    # Tiles in each format, asked for after PNG regions (above) and a TIFF
    # region have already opened the slide. Requests are sent in this order.
    'region_tiff': f'{REGION}&left=1024&top=1024&width=256&height=256&encoding=TIFF',
    'tile_jpeg': f'/tiles/{SLIDE_ID}/0/0/0.jpeg',
    'tile_png': f'/tiles/{SLIDE_ID}/0/0/0.png',
    'tile_tiff': f'/tiles/{SLIDE_ID}/0/0/0.tiff',
    'tile_jpeg_again': f'/tiles/{SLIDE_ID}/0/0/0.jpeg',
    'tile_query_jpeg': f'/tiles/{SLIDE_ID}/tile?z=0&x=0&y=0&encoding=JPEG',
    'deepzoom_jpeg': f'/deepzoom/{SLIDE_ID}_files/13/0_0.jpeg',
    'deepzoom_png': f'/deepzoom/{SLIDE_ID}_files/13/0_0.png',
    'deepzoom_jpeg_encoded': f'/deepzoom/{ENCODED_ID}_files/13/0_0.jpeg',
    'region_png_after_tiles': (
        f'{REGION}&left=1024&top=1024&width=256&height=256&encoding=PNG'
    ),
    'region_jpeg_after_tiles': (
        f'{REGION}&left=1024&top=1024&width=256&height=256&encoding=JPEG'
    ),
    'thumbnail_png_after_tiles': f'/thumbnail/{SLIDE_ID}?width=256&height=256&encoding=PNG',
}


def _unavailable(reason: str) -> NoReturn:
    # A check that silently runs nothing reads as green. CI installs what these
    # tests need (.github/workflows/ci.yml), so there a missing piece fails the
    # run; on a developer machine without a tile source it is a skip that says why.
    if os.environ.get('CI'):
        pytest.fail(reason)
    pytest.skip(reason)


@pytest.fixture(scope='module')
def result(tmp_path_factory):
    """Write the invented slide, run the app on it in a child interpreter, return its answers."""
    try:
        import numpy as np
        import tifffile
    except ImportError as e:
        _unavailable(f'writing the synthetic slide needs numpy and tifffile: {e}')

    work = tmp_path_factory.mktemp('real_slide')
    image_dir = work / 'images'
    slide = image_dir / SLIDE_ID
    slide.parent.mkdir(parents=True)
    write_synthetic_svs(slide, tifffile, np)
    marked = image_dir / MARKED_LEVELS_ID
    marked.parent.mkdir(parents=True)
    write_synthetic_svs(marked, tifffile, np, levels_marked_reduced=True)

    spec = work / 'spec.json'
    spec.write_text(json.dumps({
        'image_dir': str(image_dir), 'image_id': SLIDE_ID, 'requests': REQUESTS,
    }))
    out = work / 'result.json'
    # Run the code under test, not another installed copy, and keep the
    # developer's LARGE_IMAGE_SERVER_* settings (JWT, database) out of it.
    env = {k: v for k, v in os.environ.items() if not k.startswith('LARGE_IMAGE_SERVER_')}
    env['PYTHONPATH'] = os.pathsep.join(filter(None, [str(SERVER_DIR), env.get('PYTHONPATH')]))
    proc = subprocess.run(
        [sys.executable, str(CHILD), str(spec), str(out)],
        cwd=work, env=env, capture_output=True, text=True, timeout=300, check=False,
    )
    if proc.returncode != 0 or not out.exists():
        pytest.fail(f'{CHILD.name} exited {proc.returncode}:\n{proc.stderr[-4000:]}')
    answers = json.loads(out.read_text())
    if 'open_error' in answers:
        _unavailable(
            'no installed large_image tile source can open the synthetic slide '
            f'({answers["open_error"]}); install sources/openslide as ci.yml does',
        )
    return answers


@pytest.fixture(scope='module')
def responses(result):
    return result['responses']


def test_child_runs_the_code_under_test(result):
    assert Path(result['server_module']).resolve().is_relative_to(SERVER_DIR), result


class TestRegionWithoutOutputSize:
    """/region used to answer 500 whenever neither maxWidth nor maxHeight was given."""

    def test_returns_the_region_at_full_resolution(self, responses):
        r = responses['region_full_resolution']
        assert r['status'] == 200, r
        assert r['image_size'] == [1024, 1024]
        # Pixels from base level at (1024, 1024): the square at column 4, row 4.
        assert tuple(r['pixel_0_0']) == square_color(4, 4)

    def test_scaled_region_still_served(self, responses):
        r = responses['region_scaled']
        assert r['status'] == 200, r
        assert r['image_size'] == [1024, 1024]

    def test_output_size_must_be_positive(self, responses):
        assert responses['region_max_width_zero']['status'] == 422


class TestRoutesNoLongerHidden:
    """/metadata/{id}/internal and /associated/{id}/{name} used to answer 404 for every image."""

    def test_metadata_still_served(self, responses):
        r = responses['metadata']
        assert r['status'] == 200, r
        assert (r['json']['sizeX'], r['json']['sizeY']) == (WIDTH, HEIGHT)

    def test_internal_metadata_served(self, responses):
        r = responses['metadata_internal']
        assert r['status'] == 200, r
        assert r['json'], r
        # It comes from this file: the pixel size written into its description.
        assert '0.25' in json.dumps(r['json'])

    @pytest.mark.parametrize('name', ['associated_list', 'associated_list_encoded'])
    def test_list_served_for_an_id_with_slashes(self, responses, name):
        r = responses[name]
        assert r['status'] == 200, r
        assert set(r['json']) == {'thumbnail', 'label', 'macro'}

    @pytest.mark.parametrize(('name', 'size'), [
        ('associated_thumbnail', THUMBNAIL_SIZE),
        ('associated_thumbnail_encoded', THUMBNAIL_SIZE),
        ('associated_label', LABEL_SIZE),
        ('associated_macro', MACRO_SIZE),
    ])
    def test_associated_image_served(self, responses, name, size):
        r = responses[name]
        assert r['status'] == 200, r
        assert r['content_type'].startswith('image/')
        assert r['image_size'] == size

    def test_unknown_associated_name_is_404_listing_what_exists(self, responses):
        r = responses['associated_unknown_name']
        assert r['status'] == 404, r
        assert 'overview' in r['json']['detail']
        assert 'thumbnail' in r['json']['detail']

    def test_missing_image_is_404(self, responses):
        r = responses['associated_missing_image']
        assert r['status'] == 404, r
        assert 'NOT-THERE.svs' in r['json']['detail']


class TestPyramidLevelIsNotALabel:
    """A pyramid level marked as a reduced image used to be listed as the slide's label.

    The reader took any Aperio directory marked that way for a label, though a
    label is stored in strips and a level in tiles. Such a slide then had a
    "label" that was a copy of the slide a quarter of its size, or, when the
    level was JPEG 2000, one that could not be decoded: /associated/{id}/label
    answered 500.
    """

    def test_slide_is_served(self, responses):
        r = responses['marked_levels_metadata']
        assert r['status'] == 200, r
        assert (r['json']['sizeX'], r['json']['sizeY'], r['json']['levels']) == (WIDTH, HEIGHT, 6)
        assert responses['marked_levels_tile']['status'] == 200

    def test_no_label_is_listed(self, responses):
        r = responses['marked_levels_list']
        assert r['status'] == 200, r
        assert r['json'] == ['thumbnail']

    def test_label_request_is_404(self, responses):
        r = responses['marked_levels_label']
        assert r['status'] == 404, r
        assert 'label' in r['json']['detail']

    def test_thumbnail_still_served(self, responses):
        r = responses['marked_levels_thumbnail']
        assert r['status'] == 200, r
        assert r['image_size'] == THUMBNAIL_SIZE


class TestOutputLimit:
    """A region or thumbnail computed from the slide is at most MAX_OUTPUT_DIM on either side.

    The limit bounds the image returned, not the area of the slide read to compute it.
    Images embedded in the file are returned at the size they were stored.
    """

    def test_region_at_the_limit_is_served(self, responses):
        r = responses['region_at_limit']
        assert r['status'] == 200, r
        assert r['image_size'] == [MAX_OUTPUT_DIM, 16]

    def test_region_one_pixel_over_the_limit_is_refused(self, responses):
        r = responses['region_over_limit']
        assert r['status'] == 400, r
        assert f'{MAX_OUTPUT_DIM + 1} x 16' in r['json']['detail']

    def test_whole_slide_at_full_resolution_is_refused(self, responses):
        r = responses['region_whole_slide']
        assert r['status'] == 400, r
        detail = r['json']['detail']
        assert f'{WIDTH} x {HEIGHT}' in detail
        assert str(MAX_OUTPUT_DIM) in detail

    def test_whole_slide_scaled_down_is_served(self, responses):
        # The limit is on the image returned, not on the area of slide asked for.
        r = responses['region_whole_slide_scaled']
        assert r['status'] == 200, r
        assert r['image_size'] == [1024, 768]

    def test_upscaling_past_the_limit_is_refused(self, responses):
        r = responses['region_upscaled_over_limit']
        assert r['status'] == 400, r

    def test_thumbnail_over_the_limit_is_refused(self, responses):
        assert responses['thumbnail_over_limit']['status'] == 422

    def test_too_tall_is_refused_as_too_wide_is(self, responses):
        assert responses['region_too_tall']['status'] == 400
        assert responses['thumbnail_too_tall']['status'] == 422

    def test_pixel_in_fraction_units_reads_one_pixel(self, responses):
        r = responses['pixel_fraction_units']
        assert r['status'] == 200, r
        assert r['json']['shape'][:2] == [1, 1], r['json']['shape']

    @pytest.mark.parametrize(('name', 'square'), [
        ('pixel_half', (1023 // TILE, 1024 // TILE)),
        ('pixel_near_edge', (WIDTH // TILE - 1, HEIGHT // TILE - 1)),
        ('pixel_mm', (1200 // TILE, 1200 // TILE)),
    ])
    def test_pixel_is_the_one_containing_the_point(self, responses, name, square):
        r = responses[name]
        assert r['status'] == 200, r
        assert r['json']['shape'][:2] == [1, 1]
        assert tuple(r['json']['value'][:3]) == square_color(*square)

    def test_pixel_outside_the_slide_is_404(self, responses):
        assert responses['pixel_outside']['status'] == 404


class TestFormatIsPerRequest:
    """The first request to a slide used to fix the format of all its later tiles.

    The cache of open slides was keyed by the file alone, and a slide is opened
    in one tile format. After a PNG or TIFF request had opened a slide, the
    viewer's .jpeg tiles came back as PNG or TIFF bytes labelled image/jpeg,
    which a browser does not display. By the time these tiles are asked for,
    PNG and TIFF regions have opened the slide.
    """

    @pytest.mark.parametrize(('name', 'image_format', 'content_type'), [
        ('tile_jpeg', 'JPEG', 'image/jpeg'),
        ('tile_png', 'PNG', 'image/png'),
        ('tile_tiff', 'TIFF', 'image/tiff'),
        ('tile_jpeg_again', 'JPEG', 'image/jpeg'),
        ('tile_query_jpeg', 'JPEG', 'image/jpeg'),
        ('deepzoom_jpeg', 'JPEG', 'image/jpeg'),
        ('deepzoom_png', 'PNG', 'image/png'),
        ('deepzoom_jpeg_encoded', 'JPEG', 'image/jpeg'),
    ])
    def test_tile_is_in_the_format_asked_for(self, responses, name, image_format, content_type):
        r = responses[name]
        assert r['status'] == 200, r
        assert r['content_type'] == content_type
        assert r['image_format'] == image_format, r

    @pytest.mark.parametrize(('name', 'image_format'), [
        ('region_tiff', 'TIFF'),
        ('region_png_after_tiles', 'PNG'),
        ('region_jpeg_after_tiles', 'JPEG'),
        ('thumbnail_png_after_tiles', 'PNG'),
    ])
    def test_region_is_in_the_format_asked_for(self, responses, name, image_format):
        r = responses[name]
        assert r['status'] == 200, r
        assert r['image_format'] == image_format, r

    @pytest.mark.parametrize('name', ['region_tiff', 'region_png_after_tiles'])
    def test_lossless_region_has_the_slide_pixels(self, responses, name):
        # Pixels from base level at (1024, 1024): the square at column 4, row 4.
        assert tuple(responses[name]['pixel_0_0']) == square_color(4, 4)


@pytest.mark.parametrize('name', [n for n in REQUESTS if n.startswith('bad_')])
def test_request_the_server_cannot_answer_is_400(responses, name):
    assert responses[name]['status'] == 400, responses[name]


@pytest.mark.parametrize('name', ['nan_region', 'nan_pixel'])
def test_coordinate_that_is_not_a_number_is_422(responses, name):
    assert responses[name]['status'] == 422, responses[name]


def test_histogram_counts_every_pixel_it_sampled(responses):
    r = responses['histogram']
    assert r['status'] == 200, r
    channel = r['json']['histogram'][0]
    assert len(channel['hist']) == 8
    assert sum(channel['hist']) == channel['samples']
