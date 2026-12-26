"""The focus map of a slide (SRS SYS-FMP-001, SYS-FMP-002).

StrixQC measures the focus of a slide window by window and writes the result as
one JSON file. This route hands that file to the viewer, from a folder or from
the database, whichever the server is set to. It measures nothing itself and
passes the map on unchanged.
"""

import json
import logging
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

from .. import focusmap_store
from ..config import get_settings
from ..source_manager import SourceManager, get_source_manager

logger = logging.getLogger(__name__)

router = APIRouter()

SUFFIX = '.focusmap.json'

# A slide ID that is safe as the start of a file name: no separators, and it
# does not begin with a dot.
_SAFE_ID = re.compile(r'\w[\w.\- ]*')


def _measured_file_bytes(content: bytes) -> int | None:
    """Size of the slide file a map was measured on, or None if this is not a map."""
    try:
        doc = json.loads(content)
        if doc['format'] != 'strixqc-focusmap':
            return None
        size = doc['slide']['file_bytes']
    except (ValueError, KeyError, TypeError):
        return None
    return size if isinstance(size, int) else None


def _read_map(folder: Path, slide_id: str) -> bytes | None:
    """The stored map for a slide ID, or None when there is none."""
    if not _SAFE_ID.fullmatch(slide_id):
        return None
    try:
        return (folder / f'{slide_id}{SUFFIX}').read_bytes()
    except FileNotFoundError:
        return None


# Not async: it reads files, so FastAPI runs it in a worker thread.
@router.get(
    '/slides/{slide_id}/focusmap',
    summary='Get slide focus map',
    description='The StrixQC focus map measured on this slide file, as StrixQC wrote it.',
    responses={
        200: {'content': {'application/json': {}}},
        404: {'description': 'Slide not found, or no focus map for it'},
        409: {'description': 'The stored map was measured on a different file'},
        500: {'description': 'The stored map cannot be read'},
        503: {'description': 'The database cannot be asked'},
    },
)
def get_slide_focusmap(
    slide_id: str,
    source_manager: SourceManager = Depends(get_source_manager),
) -> Response:
    """Get the focus map of a slide.

    The map names the size in bytes of the file it was measured on. A map whose
    size differs from the slide's file is refused: after a rescan the old map
    would mark places on the new image that it never measured.

    Args:
        slide_id: The slide identifier (e.g., "S26-0001_A1_S1").

    Returns:
        The map file, unchanged.
    """
    settings = get_settings()
    if settings.focusmap_db:
        return _map_response(_map_from_database(slide_id, source_manager, settings.focusmap_methods))

    folder = settings.focusmap_dir
    if folder is None:
        raise HTTPException(status_code=404, detail='This server has no focus map folder set')

    try:
        slide_path = source_manager.get_source_path(slide_id)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=f'Slide not found: {slide_id}') from e

    content = _read_map(folder, slide_id)
    if content is None:
        raise HTTPException(status_code=404, detail=f'No focus map for slide {slide_id}')

    measured = _measured_file_bytes(content)
    if measured is None:
        raise HTTPException(
            status_code=500, detail=f'The focus map of slide {slide_id} cannot be read',
        )
    if measured != slide_path.stat().st_size:
        raise HTTPException(
            status_code=409,
            detail=f'The focus map of slide {slide_id} was measured on a different file',
        )

    return _map_response(content)


def _map_from_database(
    slide_id: str, source_manager: SourceManager, methods: list[str],
) -> bytes:
    """The map from the database. Never looks in a folder when the database has none."""
    try:
        focusmap_store.check_available()
        return focusmap_store.map_to_show(
            slide_id, source_manager.get_source_path(slide_id), methods,
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=f'Slide not found: {slide_id}') from e
    except focusmap_store.NoFocusMap as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except focusmap_store.OtherFile as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except focusmap_store.StoreUnavailable as e:
        logger.error('Focus map of %s: database not available: %s', slide_id, e)
        raise HTTPException(
            status_code=503, detail='The focus maps cannot be read from the database at the moment',
        ) from e


def _map_response(content: bytes) -> Response:
    # no-cache: a map made again under the same name must be seen.
    return Response(
        content=content,
        media_type='application/json',
        headers={'Cache-Control': 'private, no-cache'},
    )
