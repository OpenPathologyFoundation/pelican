"""StrixQC focus maps in the database: import from the command line, and choice of the map to show.

The tables ``wsi.slide_focus_maps`` and ``wsi_edu.slide_focus_maps`` belong to
Starling (migration V14). A row holds one map exactly as StrixQC wrote it and
names, by SHA-256, the slide file it was measured on. Rows are only added.
"""

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import db

FORMAT = 'strixqc-focusmap'
VERSION = 1
SUFFIX = '.focusmap.json'

# collection -> schema. Schema names cannot be SQL parameters; only these two are ever used.
_SCHEMAS = {'clinical': 'wsi', 'educational': 'wsi_edu'}


class FocusMapError(Exception):
    """A map that cannot be imported, with the reason."""


class NoFocusMap(Exception):
    """No map can be shown for the slide, with the reason."""


class OtherFile(Exception):
    """The slide has maps, but none was measured on its present file."""


class StoreUnavailable(Exception):
    """The database cannot be asked."""


@lru_cache(maxsize=1024)
def _sha256(path: str, size: int, mtime_ns: int) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        while piece := f.read(1 << 20):
            digest.update(piece)
    return digest.hexdigest()


def file_sha256(path: Path) -> str:
    """SHA-256 of a file. Computed again only when its size or time of change differs."""
    stat = path.stat()
    return _sha256(str(path), stat.st_size, stat.st_mtime_ns)


def _rows(sql: str, params: tuple) -> list[dict[str, Any]]:
    """Query, with every database failure reported and none read as "no rows"."""
    if not db.is_configured():
        raise StoreUnavailable('no database connection is set up')
    import psycopg

    try:
        return db._fetchall(sql, params)
    except psycopg.Error as e:
        raise StoreUnavailable(type(e).__name__) from e


def check_available() -> None:
    """Raise StoreUnavailable unless the database answers."""
    _rows('SELECT 1', ())


def map_to_show(slide_id: str, slide_path: Path, methods: list[str]) -> bytes:
    """The stored map to show for a slide, exactly as StrixQC wrote it.

    Only maps measured on the slide's present file by one of the approved
    methods are considered. Of these the finest grid is shown, and of equally
    fine ones the newest.
    """
    for schema in _SCHEMAS.values():
        slide = _rows(f'SELECT id FROM {schema}.slides WHERE slide_id = %s', (slide_id,))
        if slide:
            break
    else:
        raise NoFocusMap(f'No focus map for slide {slide_id}')

    stored = _rows(
        f"""
        SELECT id, slide_sha256, slide_file_bytes, method_fingerprint
          FROM {schema}.slide_focus_maps
         WHERE slide_id = %s
         ORDER BY step_px, imported_at DESC, id
        """,
        (slide[0]['id'],),
    )
    if not stored:
        raise NoFocusMap(f'No focus map for slide {slide_id}')
    approved = [r for r in stored if r['method_fingerprint'] in methods]
    if not approved:
        raise NoFocusMap(
            f'The focus maps of slide {slide_id} were made with a StrixQC version '
            'that is not approved on this server'
        )
    # The size is compared first: it is free, and hashing a slide takes seconds.
    size = slide_path.stat().st_size
    for row in approved:
        if row['slide_file_bytes'] == size and row['slide_sha256'] == file_sha256(slide_path):
            found = _rows(
                f'SELECT map::text AS map FROM {schema}.slide_focus_maps WHERE id = %s', (row['id'],),
            )
            if found:
                return found[0]['map'].encode()
    raise OtherFile(f'The focus map of slide {slide_id} was measured on a different file')


def _parse(content: bytes) -> dict[str, Any]:
    """The values a map is stored under. Raises FocusMapError if one is missing."""
    try:
        doc = json.loads(content)
        if doc['format'] != FORMAT or doc['version'] != VERSION:
            raise FocusMapError('not a StrixQC focus map of version 1')
        values = {
            'slide_id': doc['slide']['id'],
            'slide_file_bytes': doc['slide']['file_bytes'],
            'slide_sha256': doc['slide'].get('sha256'),
            'strixqc_version': doc['method']['strixqc'],
            'method_fingerprint': doc['method']['fingerprint'],
            'step_px': doc['grid']['step_px'],
        }
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise FocusMapError('not a StrixQC focus map') from e
    if values['slide_sha256'] is None:
        raise FocusMapError('the map does not name its slide file by SHA-256; measure the slide again')
    return values


def import_map(path: Path, roots: dict[str, Path | None]) -> tuple[str, bool]:
    """Store one map file. Returns the slide ID, and False if the map was already there.

    The slide file is read in full: a map is stored only if it was measured on
    the file the slide has now.
    """
    content = path.read_bytes()
    m = _parse(content)
    slide_id = m['slide_id']
    found = [
        (collection, row)
        for collection, schema in _SCHEMAS.items()
        for row in _rows(
            f'SELECT id, relative_path FROM {schema}.slides WHERE slide_id = %s', (slide_id,),
        )
    ]
    if not found:
        raise FocusMapError(f'no slide {slide_id} in the database')
    if len(found) > 1:
        raise FocusMapError(f'slide {slide_id} is in both collections')
    collection, slide = found[0]
    root = roots.get(collection)
    if root is None:
        raise FocusMapError(f'the folder of the {collection} slides is not set')
    slide_path = root / slide['relative_path']
    if not slide_path.is_file():
        raise FocusMapError(f'slide file not found: {slide["relative_path"]}')
    if (
        slide_path.stat().st_size != m['slide_file_bytes']
        or file_sha256(slide_path) != m['slide_sha256']
    ):
        raise FocusMapError('the map was measured on a different file')

    added = _rows(
        f"""
        INSERT INTO {_SCHEMAS[collection]}.slide_focus_maps
               (slide_id, slide_sha256, slide_file_bytes, map_sha256, format_version,
                strixqc_version, method_fingerprint, step_px, map)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::json)
        ON CONFLICT (slide_id, map_sha256) DO NOTHING
        RETURNING id
        """,
        (
            slide['id'], m['slide_sha256'], m['slide_file_bytes'],
            hashlib.sha256(content).hexdigest(), VERSION,
            m['strixqc_version'], m['method_fingerprint'], m['step_px'], content.decode(),
        ),
    )
    return slide_id, bool(added)


def import_folder(folder: Path, roots: dict[str, Path | None]) -> int:
    """Store every map in a folder and print what happened. Returns the exit code."""
    files = sorted(folder.glob(f'*{SUFFIX}'))
    if not files:
        print(f'No {SUFFIX} files in {folder}')
        return 1
    added = present = refused = 0
    for path in files:
        try:
            slide_id, new = import_map(path, roots)
        except (FocusMapError, StoreUnavailable, OSError) as e:
            reason = f'database: {e}' if isinstance(e, StoreUnavailable) else e
            print(f'  ERR  {path.name}: {reason}')
            refused += 1
            continue
        added += new
        present += not new
        print(f'  {"OK  " if new else "SAME"} {slide_id}')
    print(f'\nImport complete: {added} added, {present} already there, {refused} refused')
    return 1 if refused else 0
