"""Child-process half of test_real_slide.py. Not a test module.

conftest.py replaces large_image with a MagicMock for the whole pytest session,
so the real library cannot be loaded in the test process. test_real_slide.py
runs this script in a fresh interpreter instead: it builds the app with the
real large_image, sends each request with Starlette's TestClient (no network),
and writes a summary of every response as JSON.

Usage: python real_slide_app.py SPEC.json RESULT.json

SPEC.json holds {"image_dir": ..., "image_id": ..., "requests": {name: url}}.
"""

import io
import json
import sys
from pathlib import Path


def summarize(response):
    """Status, content type, and either the decoded image's size or the body."""
    summary = {
        'status': response.status_code,
        'content_type': response.headers.get('content-type', ''),
    }
    if summary['content_type'].startswith('image/'):
        from PIL import Image

        with Image.open(io.BytesIO(response.content)) as image:
            # What the bytes are, whatever the content type says they are.
            summary['image_format'] = image.format
            summary['image_size'] = list(image.size)
            summary['pixel_0_0'] = list(image.convert('RGB').getpixel((0, 0)))
    else:
        try:
            summary['json'] = response.json()
        except ValueError:
            summary['text'] = response.text[:500]
    return summary


def main(spec_path, result_path):
    spec = json.loads(Path(spec_path).read_text())

    import large_image
    from starlette.testclient import TestClient

    import large_image_server
    from large_image_server import create_app

    result = {'server_module': large_image_server.__file__}
    try:
        source = large_image.open(str(Path(spec['image_dir']) / spec['image_id']))
        result['tile_source'] = type(source).__name__
    except Exception as e:  # reported to the parent, which decides skip or fail
        result['open_error'] = f'{type(e).__name__}: {e}'
    else:
        client = TestClient(create_app(image_dir=spec['image_dir']), raise_server_exceptions=False)
        result['responses'] = {
            name: summarize(client.get(url)) for name, url in spec['requests'].items()
        }
    Path(result_path).write_text(json.dumps(result))


if __name__ == '__main__':
    main(*sys.argv[1:3])
