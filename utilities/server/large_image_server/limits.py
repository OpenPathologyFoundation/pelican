"""Limits on the size of the image one request may ask the server to return.

A whole slide at full resolution can be over 100,000 pixels on a side, tens of
gigabytes once decoded. A request for it would hold a worker and that much
memory, delaying tiles for everyone else. The region, thumbnail and pixel
endpoints check the size of what they would return against this limit before
reading any pixels.

Images embedded in the slide file (label, macro, thumbnail) are returned at the
size they were stored, which this limit does not check.

The limit does not bound the area read to compute the image. large_image reads
the region at one of the slide's stored resolutions and scales it down, so the
area read can be several times the output on each side.
"""


from typing import Any

from fastapi import HTTPException

from large_image.exceptions import TileSourceError

# Largest output image, in pixels on either side. The thumbnail endpoints use it
# as the bound on their width and height parameters.
MAX_OUTPUT_DIM = 4096


def output_size(source: Any, **kwargs: Any) -> tuple[int, int] | None:
    """Return the (width, height) that ``source.getRegion(**kwargs)`` would produce.

    Uses large_image's own region and scale arithmetic, so the answer matches
    what getRegion would decode, for any units and with or without an output
    size. No pixels are read: the tile iterator works out its info up front and
    generates tiles only when iterated. Returns None when the region is empty
    or lies outside the image.
    """
    try:
        info = source.tileIterator(**kwargs).info
    except TileSourceError:
        raise
    except Exception as e:
        # No pixels have been read, so what failed is the region asked for: for
        # example unknown units, or millimeters on a slide with no pixel size.
        raise HTTPException(status_code=400, detail=f'Cannot use this region: {e}') from e
    if not info:
        return None
    return int(info['output']['width']), int(info['output']['height'])


def over_limit_message(width: int, height: int) -> str | None:
    """Describe an output image that is over the limit, or return None if it is within it."""
    if width <= MAX_OUTPUT_DIM and height <= MAX_OUTPUT_DIM:
        return None
    return (
        f'The requested image would be {width} x {height} pixels; this server returns at '
        f'most {MAX_OUTPUT_DIM} pixels on each side. Request a smaller region, or pass '
        f'maxWidth and maxHeight to scale it down.'
    )


def check_region_size(source: Any, **kwargs: Any) -> None:
    """Raise HTTP 400 if ``source.getRegion(**kwargs)`` would be empty or exceed the limit."""
    size = output_size(source, **kwargs)
    if not size or min(size) < 1:
        raise HTTPException(
            status_code=400, detail='The region is empty or lies outside the image.',
        )
    message = over_limit_message(*size)
    if message:
        raise HTTPException(status_code=400, detail=message)
