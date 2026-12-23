"""Every route the server declares is reached by the URL it documents.

Starlette tries routes in the order they are registered and the first full
match wins. An {image_id:path} parameter also matches slashes, so a general
route such as /metadata/{image_id:path} matches /metadata/<id>/internal as
well. Registered first, it takes the request, looks for an image named
"<id>/internal" and answers 404, and the specific route is never reached. That
is how /metadata/{id}/internal and /associated/{id}/{name} answered 404 for
every image.

This test builds a URL from each route's own path, using invented image ids,
and checks which route Starlette would choose for it. It needs no slide and no
tile source, so it covers every route in the app, including ones added later.
"""

import re

from starlette.routing import Match, Route

# Invented ids: one without slashes, and one stored the way slides are on disk
# (year/case/slide), which is where a route that matches slashes misroutes.
FLAT_ID = 'slide.svs'
NESTED_ID = '2026/SYN-00001/SYN-00001_A1.svs'

# The one intended exception, as (route, id) -> the route that takes the URL.
# For an id with slashes, /associated/<id> is first matched by
# /associated/{image_id:path}/{name}, as image '2026/SYN-00001' with name
# 'SYN-00001_A1.svs'. That handler finds the part before the last slash is not
# an image and answers with the list; test_real_slide.py proves it does. If the
# list route ever takes these URLs itself, the test below reports this entry
# as stale.
FORWARDED = {
    ('/associated/{image_id:path}', NESTED_ID): '/associated/{image_id:path}/{name}',
}

_PARAM = re.compile(r'\{(\w+)(?::(\w+))?\}')
_SAMPLE = {'int': '1', 'float': '1.5', 'uuid': '00000000-0000-0000-0000-000000000000'}


def sample_url(path, image_id):
    """Fill a route's path parameters: the image id for :path, a plain value otherwise."""
    def fill(match):
        convertor = match.group(2)
        return image_id if convertor == 'path' else _SAMPLE.get(convertor, 'x')

    return _PARAM.sub(fill, path)


def first_match(app, url, method):
    scope = {'type': 'http', 'path': url, 'method': method}
    return next((r for r in app.routes if r.matches(scope)[0] == Match.FULL), None)


def test_every_route_is_reached_by_its_own_url(app):
    problems = []
    for route in app.routes:
        if not isinstance(route, Route):
            continue
        for image_id in (FLAT_ID, NESTED_ID):
            url = sample_url(route.path, image_id)
            for method in sorted((route.methods or set()) - {'HEAD'}):
                winner = first_match(app, url, method)
                reached = winner.path if winner else 'no route'
                expected = FORWARDED.get((route.path, image_id), route.path)
                if reached != expected:
                    problems.append(f'{method} {url} reaches {reached}, expected {expected}')
    assert not problems, 'Routes their own URL does not reach:\n' + '\n'.join(problems)
