"""Database access layer for WSI metadata (SDS-STR-001).

Provides query and transactional write functions against the wsi schema in
PostgreSQL. Uses psycopg v3 with connection pooling. All queries use
parameterized SQL.

When ``storage_db_url`` is not configured the module is inert — all public
functions return ``None`` or empty lists so callers can fall back to the
JSON/filesystem code path.
"""

import atexit
import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)

_pool = None
_pool_lock = threading.Lock()


def _get_pool():
    """Lazily create the connection pool from settings."""
    global _pool
    if _pool is not None:
        return _pool

    with _pool_lock:
        # Double-check after acquiring lock
        if _pool is not None:
            return _pool

        from .config import get_settings
        settings = get_settings()

        if not settings.storage_db_url:
            return None

        try:
            from psycopg_pool import ConnectionPool
        except ImportError:
            logger.warning(
                'psycopg_pool not installed — install with: '
                'pip install large-image-server[db]'
            )
            return None

        _pool = ConnectionPool(
            conninfo=settings.storage_db_url,
            min_size=1,
            max_size=4,
            open=True,
            kwargs={'autocommit': True},
        )
        atexit.register(_shutdown_pool)
        logger.info('WSI database pool opened: %s', settings.storage_db_url.split('@')[-1])
        return _pool


def _shutdown_pool():
    """Close the pool at interpreter shutdown."""
    global _pool
    if _pool is not None:
        try:
            _pool.close()
        except Exception:
            pass
        _pool = None


def is_configured() -> bool:
    """Return True if database storage is configured and available."""
    return _get_pool() is not None


# ---------------------------------------------------------------------------
# Query helpers
# ---------------------------------------------------------------------------

def _fetchone(sql: str, params: tuple = ()) -> dict[str, Any] | None:
    pool = _get_pool()
    if pool is None:
        return None
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
            if row is None:
                return None
            cols = [desc.name for desc in cur.description]
            return dict(zip(cols, row))


def _fetchall(sql: str, params: tuple | dict[str, Any] = ()) -> list[dict[str, Any]]:
    pool = _get_pool()
    if pool is None:
        return []
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            cols = [desc.name for desc in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]


# ---------------------------------------------------------------------------
# Public API — called by routes/cases.py and source_manager.py
# ---------------------------------------------------------------------------

def get_slide_by_id(slide_id: str) -> dict[str, Any] | None:
    """Look up a slide by its unique slide_id.

    Searches clinical (wsi) schema first, then educational (wsi_edu).
    Returns dict with keys: slide_id, relative_path, format, stain,
    level_label, case_id, collection ('clinical' or 'educational').
    """
    # Try clinical schema first
    result = _fetchone(
        """
        SELECT s.slide_id,
               s.relative_path,
               s.format,
               s.stain,
               s.level_label,
               s.magnification,
               s.width_px,
               s.height_px,
               s.mpp_x,
               s.mpp_y,
               c.case_id,
               'clinical' AS collection
          FROM wsi.slides s
          JOIN wsi.blocks b ON b.id = s.block_id
          JOIN wsi.parts  p ON p.id = b.part_id
          JOIN wsi.cases  c ON c.id = p.case_id
         WHERE s.slide_id = %s
        """,
        (slide_id,),
    )
    if result:
        return result

    # Fallback to educational schema
    return _fetchone(
        """
        SELECT s.slide_id,
               s.relative_path,
               s.format,
               s.stain,
               s.level_label,
               s.magnification,
               s.width_px,
               s.height_px,
               s.mpp_x,
               s.mpp_y,
               c.case_id,
               'educational' AS collection
          FROM wsi_edu.slides s
          JOIN wsi_edu.blocks b ON b.id = s.block_id
          JOIN wsi_edu.parts  p ON p.id = b.part_id
          JOIN wsi_edu.cases  c ON c.id = p.case_id
         WHERE s.slide_id = %s
        """,
        (slide_id,),
    )


def get_patient_by_mrn(mrn: str) -> dict | None:
    """Look up a patient by MRN. Returns dict with id, mrn, display_name, sex, dob."""
    return _fetchone(
        'SELECT id, mrn, display_name, sex, dob FROM core.patients WHERE mrn = %s',
        (mrn,),
    )


def get_patient_by_uuid(patient_uuid: str) -> dict | None:
    """Look up a patient by UUID. Returns dict with id, mrn, display_name, sex, dob."""
    return _fetchone(
        'SELECT id, mrn, display_name, sex, dob FROM core.patients WHERE id = %s::uuid',
        (patient_uuid,),
    )


class AmbiguousSlideNameError(FileNotFoundError):
    """The name fits more than one slide, so no slide is returned for it."""


def resolve_slide_path(image_id: str) -> dict[str, Any] | None:
    """Resolve an image identifier to a slide row.

    Handles multiple identifier formats used by different routes:
      - Exact slide_id: "S26-0001_A1_S1"
      - Path with filename: "S26-0001/S26-0001_A1_S1.svs"
      - Relative path: "2026/S26-0001/S26-0001_A1_S1.svs"

    Returns the same dict shape as get_slide_by_id, or None. A clinical slide is
    preferred to a teaching slide the name also fits. Raises AmbiguousSlideNameError
    when the name fits two slides of one collection: picking one could show another
    case's slide.
    """
    # 1. Try exact slide_id match
    result = get_slide_by_id(image_id)
    if result:
        return result

    # 2. Try matching by relative_path (clinical first, then edu)
    #    image_id "S26-0001/S26-0001_A1_S1.svs" matches
    #    relative_path "2026/S26-0001/S26-0001_A1_S1.svs"
    clinical = _slide_by_path(
        """
        SELECT s.slide_id,
               s.relative_path,
               s.format,
               s.stain,
               s.level_label,
               s.magnification,
               s.width_px,
               s.height_px,
               s.mpp_x,
               s.mpp_y,
               c.case_id,
               'clinical' AS collection,
               s.id AS slide_key
          FROM wsi.slides s
          JOIN wsi.blocks b ON b.id = s.block_id
          JOIN wsi.parts  p ON p.id = b.part_id
          JOIN wsi.cases  c ON c.id = p.case_id
         WHERE s.relative_path = %s OR right(s.relative_path, %s) = %s
         ORDER BY (s.relative_path = %s) DESC
         LIMIT 2
        """,
        image_id,
    )
    if clinical is not None:
        return clinical

    educational = _slide_by_path(
        """
        SELECT s.slide_id,
               s.relative_path,
               s.format,
               s.stain,
               s.level_label,
               s.magnification,
               s.width_px,
               s.height_px,
               s.mpp_x,
               s.mpp_y,
               c.case_id,
               'educational' AS collection,
               s.id AS slide_key
          FROM wsi_edu.slides s
          JOIN wsi_edu.blocks b ON b.id = s.block_id
          JOIN wsi_edu.parts  p ON p.id = b.part_id
          JOIN wsi_edu.cases  c ON c.id = p.case_id
         WHERE s.relative_path = %s OR right(s.relative_path, %s) = %s
         ORDER BY (s.relative_path = %s) DESC
         LIMIT 2
        """,
        image_id,
    )
    if educational is not None:
        return educational

    # 3. The viewer asks for "<case>/<file name>", which a stored path need not end
    #    with ("2026/01/S26-0001_A1_S1.svs"). Try the file name as a slide_id, and
    #    accept the slide only if its file and its case are the ones named.
    from pathlib import PurePosixPath
    requested = PurePosixPath(image_id)
    slide = get_slide_by_id(requested.name.split('.', 1)[0])
    if (
        slide
        and requested.name in (slide['slide_id'], PurePosixPath(slide['relative_path']).name)
        and requested.parent.name in ('', slide['case_id'])
    ):
        return slide
    return None


def _slide_by_path(sql: str, image_id: str) -> dict[str, Any] | None:
    """The one slide whose stored path is ``image_id``, or ends with ``/`` and ``image_id``.

    ``sql`` selects at most two rows, a path equal to ``image_id`` first, and the
    slide's row id as ``slide_key``, which is left out of the row returned. Its
    parameters are the name, the length of ``/name``, ``/name`` and the name.

    The name is compared as plain text and only as whole path segments:
    ``A1_S1.svs`` does not find ``2026/S26-0001/S26-0001_A1_S1.svs``, and ``_``
    or ``%`` in it are ordinary characters. A slide's own full path finds that
    slide even when another slide's path ends with it. Any other name that fits
    two slides raises AmbiguousSlideNameError.
    """
    if not image_id:
        return None
    tail = '/' + image_id
    rows = _fetchall(sql, (image_id, len(tail), tail, image_id))
    if not rows:
        return None
    exact = [row for row in rows if row['relative_path'] == image_id]
    candidates = exact or rows
    if len({row['slide_key'] for row in candidates}) > 1:
        logger.warning(
            'resolve_slide_path: %s fits more than one slide (%s, ...); returning none of them',
            image_id,
            ', '.join(f"{row['case_id']} {row['slide_id']}" for row in candidates),
        )
        raise AmbiguousSlideNameError(f'More than one slide fits the name: {image_id}')
    return {k: v for k, v in candidates[0].items() if k != 'slide_key'}


def list_cases(
    status: str | None = None,
    priority: str | None = None,
) -> list[dict[str, Any]]:
    """List cases with summary info and slide count.

    Returns list of dicts matching the JSON-derived format used by the
    /cases and /worklist endpoints.
    """
    conditions = ['1=1']
    params: list[Any] = []

    if status:
        conditions.append('c.status = %s')
        params.append(status)
    if priority:
        conditions.append('c.priority = %s')
        params.append(priority)

    where = ' AND '.join(conditions)

    rows = _fetchall(
        f"""
        SELECT c.case_id,
               c.specimen_type,
               c.clinical_history,
               c.accession_date,
               c.status,
               c.priority,
               pt.mrn AS patient_mrn,
               pt.display_name AS patient_name,
               pt.dob AS patient_dob,
               pt.sex AS patient_sex,
               count(s.id) AS slide_count
          FROM wsi.cases c
          LEFT JOIN core.patients pt ON pt.id = c.patient_id
          LEFT JOIN wsi.parts  p ON p.case_id = c.id
          LEFT JOIN wsi.blocks b ON b.part_id = p.id
          LEFT JOIN wsi.slides s ON s.block_id = b.id
         WHERE {where}
         GROUP BY c.id, pt.mrn, pt.display_name, pt.dob, pt.sex
         ORDER BY
            CASE c.priority
                WHEN 'stat' THEN 0
                WHEN 'rush' THEN 1
                ELSE 2
            END,
            c.accession_date
        """,
        tuple(params),
    )

    result = []
    for r in rows:
        # Extract diagnosis from first part's final_diagnosis
        diagnosis = _get_case_diagnosis(r['case_id'])
        result.append({
            'caseId': r['case_id'],
            'patientName': r.get('patient_name') or '',
            'patientId': r.get('patient_mrn') or '',
            'accessionDate': str(r['accession_date']) if r['accession_date'] else None,
            'diagnosis': diagnosis,
            'specimenType': r['specimen_type'],
            'status': r['status'],
            'priority': r['priority'],
            'slideCount': r['slide_count'],
        })
    return result


def _get_case_diagnosis(case_id: str) -> str | None:
    """Get the first part's final_diagnosis for a case."""
    row = _fetchone(
        """
        SELECT p.final_diagnosis
          FROM wsi.parts p
          JOIN wsi.cases c ON c.id = p.case_id
         WHERE c.case_id = %s
         ORDER BY p.part_label
         LIMIT 1
        """,
        (case_id,),
    )
    return row['final_diagnosis'] if row else None


def get_case(case_id: str) -> dict[str, Any] | None:
    """Get full case details with nested parts -> blocks -> slides.

    Searches clinical (wsi) schema first, then educational (wsi_edu).
    Returns a dict matching the JSON format expected by the API.
    """
    # Try clinical schema first
    case_row = _fetchone(
        """
        SELECT c.id AS uuid, c.case_id, c.collection, c.specimen_type,
               c.clinical_history, c.accession_date, c.status, c.priority,
               pt.mrn AS patient_mrn, pt.display_name AS patient_name,
               pt.dob AS patient_dob, pt.sex AS patient_sex
          FROM wsi.cases c
          LEFT JOIN core.patients pt ON pt.id = c.patient_id
         WHERE c.case_id = %s
        """,
        (case_id,),
    )
    if case_row is not None:
        return _build_case_response(case_row, schema='wsi')

    # Fallback to educational schema (no patient join)
    case_row = _fetchone(
        """
        SELECT c.id AS uuid, c.case_id, c.collection, c.specimen_type,
               c.clinical_history, c.accession_date, c.status,
               NULL AS priority,
               NULL AS patient_mrn, NULL AS patient_name,
               NULL AS patient_dob, NULL AS patient_sex
          FROM wsi_edu.cases c
         WHERE c.case_id = %s
        """,
        (case_id,),
    )
    if case_row is not None:
        return _build_case_response(case_row, schema='wsi_edu')

    return None


def _build_case_response(
    case_row: dict[str, Any],
    schema: str = 'wsi',
) -> dict[str, Any]:
    """Build case response dict from a case row and its slides."""
    slides = _fetchall(
        f"""
        SELECT s.slide_id, s.relative_path, s.format, s.stain,
               s.level_label, s.magnification, s.width_px, s.height_px,
               s.mpp_x, s.mpp_y,
               p.part_label, p.final_diagnosis,
               b.block_label
          FROM {schema}.slides s
          JOIN {schema}.blocks b ON b.id = s.block_id
          JOIN {schema}.parts  p ON p.id = b.part_id
         WHERE p.case_id = %s
         ORDER BY p.part_label, b.block_label, s.slide_id
        """,
        (case_row['uuid'],),
    )

    slide_list = []
    for s in slides:
        # Derive filename from relative_path (last segment)
        filename = s['relative_path'].rsplit('/', 1)[-1] if s['relative_path'] else ''
        slide_list.append({
            'slideId': s['slide_id'],
            'filename': filename,
            'stain': s['stain'],
            'levelLabel': s['level_label'],
            'partLabel': s['part_label'],
            'blockLabel': s['block_label'],
        })

    diagnosis = slides[0]['final_diagnosis'] if slides else None

    patient_dob = case_row.get('patient_dob')
    if patient_dob is not None:
        patient_dob = str(patient_dob)

    return {
        'caseId': case_row['case_id'],
        'patientName': case_row.get('patient_name') or '',
        'patientId': case_row.get('patient_mrn') or '',
        'patientDob': patient_dob or '',
        'patientSex': case_row.get('patient_sex') or '',
        'accessionDate': str(case_row['accession_date']) if case_row['accession_date'] else None,
        'clinicalHistory': case_row['clinical_history'],
        'specimenType': case_row['specimen_type'],
        'diagnosis': diagnosis,
        'status': case_row['status'],
        'priority': case_row.get('priority'),
        'slides': slide_list,
    }


def get_case_slides(case_id: str) -> list[dict[str, Any]] | None:
    """Get slides for a case. Returns None if case not found."""
    case = get_case(case_id)
    if case is None:
        return None
    return case.get('slides', [])


def get_slide_with_context(slide_id: str) -> dict[str, Any] | None:
    """Get slide details with case context.

    Searches clinical (wsi) first, then educational (wsi_edu).
    Returns dict matching the format of the /slides/{id} endpoint.
    """
    # Try clinical schema
    row = _fetchone(
        """
        SELECT s.slide_id, s.relative_path, s.format, s.stain,
               s.level_label, s.magnification, s.width_px, s.height_px,
               s.mpp_x, s.mpp_y,
               c.case_id, c.status, c.priority,
               pt.mrn AS patient_mrn, pt.display_name AS patient_name,
               pt.dob AS patient_dob, pt.sex AS patient_sex,
               p.part_label, p.final_diagnosis,
               b.block_label
          FROM wsi.slides s
          JOIN wsi.blocks b ON b.id = s.block_id
          JOIN wsi.parts  p ON p.id = b.part_id
          JOIN wsi.cases  c ON c.id = p.case_id
          LEFT JOIN core.patients pt ON pt.id = c.patient_id
         WHERE s.slide_id = %s
        """,
        (slide_id,),
    )

    # Fallback to educational schema
    if row is None:
        row = _fetchone(
            """
            SELECT s.slide_id, s.relative_path, s.format, s.stain,
                   s.level_label, s.magnification, s.width_px, s.height_px,
                   s.mpp_x, s.mpp_y,
                   c.case_id, c.status, NULL AS priority,
                   NULL AS patient_mrn, NULL AS patient_name,
                   NULL AS patient_dob, NULL AS patient_sex,
                   p.part_label, p.final_diagnosis,
                   b.block_label
              FROM wsi_edu.slides s
              JOIN wsi_edu.blocks b ON b.id = s.block_id
              JOIN wsi_edu.parts  p ON p.id = b.part_id
              JOIN wsi_edu.cases  c ON c.id = p.case_id
             WHERE s.slide_id = %s
            """,
            (slide_id,),
        )

    if row is None:
        return None

    filename = row['relative_path'].rsplit('/', 1)[-1] if row['relative_path'] else ''

    patient_dob = row.get('patient_dob')
    if patient_dob is not None:
        patient_dob = str(patient_dob)

    return {
        'slideId': row['slide_id'],
        'filename': filename,
        'stain': row['stain'],
        'levelLabel': row['level_label'],
        'partLabel': row['part_label'],
        'blockLabel': row['block_label'],
        'caseContext': {
            'caseId': row['case_id'],
            'patientName': row.get('patient_name') or '',
            'patientId': row.get('patient_mrn') or '',
            'patientDob': patient_dob or '',
            'diagnosis': row['final_diagnosis'],
            'status': row['status'],
            'priority': row.get('priority'),
        },
    }


def get_worklist_cases(
    status: str | None = None,
    priority: str | None = None,
) -> list[dict[str, Any]]:
    """Get cases formatted as worklist entries with slide summaries.

    Each case includes a 'slides' list with slideId, stain, and filename.
    """
    cases = list_cases(status=status, priority=priority)

    for case in cases:
        slides = _fetchall(
            """
            SELECT s.slide_id, s.stain, s.relative_path
              FROM wsi.slides s
              JOIN wsi.blocks b ON b.id = s.block_id
              JOIN wsi.parts  p ON p.id = b.part_id
              JOIN wsi.cases  c ON c.id = p.case_id
             WHERE c.case_id = %s
             ORDER BY s.slide_id
            """,
            (case['caseId'],),
        )
        case['slides'] = [
            {
                'slideId': s['slide_id'],
                'stain': s['stain'],
                'filename': s['relative_path'].rsplit('/', 1)[-1] if s['relative_path'] else '',
            }
            for s in slides
        ]

    return cases


def _like_pattern(text: str) -> str:
    """A LIKE pattern that finds ``text`` anywhere in a value.

    The characters LIKE gives a meaning to (``%``, ``_`` and the escape
    character ``\\``) are escaped, so that they are looked for as written.
    """
    escaped = text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    return f'%{escaped}%'


def search_cases(query: str, limit: int = 20) -> list[dict[str, Any]]:
    """Search clinical and teaching cases by case ID, patient name or diagnosis.

    A case is found when the query occurs, in any letter case, in its case
    ID, in the name of its patient, or in the final diagnosis of one of its
    parts. A teaching case has no patient, so only its case ID and its
    diagnoses are looked in.

    The clinical cases come first, then the teaching cases, each in the order
    of their case IDs, and ``limit`` cases at most in all.
    """
    query = query.strip()
    if not query:
        return []
    pattern = _like_pattern(query)
    rows = _fetchall(
        """
        SELECT c.case_id,
               c.specimen_type,
               c.clinical_history,
               c.accession_date,
               c.status,
               c.priority,
               pt.mrn AS patient_mrn,
               pt.display_name AS patient_name,
               pt.dob AS patient_dob,
               pt.sex AS patient_sex,
               count(s.id) AS slide_count
          FROM wsi.cases c
          LEFT JOIN core.patients pt ON pt.id = c.patient_id
          LEFT JOIN wsi.parts  p ON p.case_id = c.id
          LEFT JOIN wsi.blocks b ON b.part_id = p.id
          LEFT JOIN wsi.slides s ON s.block_id = b.id
         WHERE c.case_id ILIKE %(pattern)s ESCAPE '\\'
            OR pt.display_name ILIKE %(pattern)s ESCAPE '\\'
            OR concat_ws(' ', pt.given_name, pt.family_name) ILIKE %(pattern)s ESCAPE '\\'
            OR EXISTS (
                   SELECT 1
                     FROM wsi.parts dp
                    WHERE dp.case_id = c.id
                      AND dp.final_diagnosis ILIKE %(pattern)s ESCAPE '\\'
               )
         GROUP BY c.id, pt.mrn, pt.display_name, pt.dob, pt.sex
         ORDER BY c.case_id
         LIMIT %(limit)s
        """,
        {'pattern': pattern, 'limit': limit},
    )

    result = []
    for r in rows:
        diagnosis = _get_case_diagnosis(r['case_id'])
        result.append({
            'caseId': r['case_id'],
            'patientName': r.get('patient_name') or '',
            'patientId': r.get('patient_mrn') or '',
            'accessionDate': str(r['accession_date']) if r['accession_date'] else None,
            'diagnosis': diagnosis,
            'specimenType': r['specimen_type'],
            'status': r['status'],
            'priority': r['priority'],
            'slideCount': r['slide_count'],
        })
    if len(result) < limit:
        result.extend(_search_teaching_cases(pattern, limit - len(result)))
    return result


def _search_teaching_cases(pattern: str, limit: int) -> list[dict[str, Any]]:
    """Find the teaching cases whose case ID or diagnosis fits a LIKE pattern.

    The cases have the form search_cases gives a clinical case. A teaching
    case has no patient: its patient name and patient ID are empty.
    """
    rows = _fetchall(
        """
        SELECT c.case_id,
               c.specimen_type,
               c.accession_date,
               c.status,
               c.priority,
               (SELECT fp.final_diagnosis
                  FROM wsi_edu.parts fp
                 WHERE fp.case_id = c.id
                 ORDER BY fp.part_label
                 LIMIT 1) AS diagnosis,
               (SELECT count(*)
                  FROM wsi_edu.slides s
                  JOIN wsi_edu.blocks b ON b.id = s.block_id
                  JOIN wsi_edu.parts  p ON p.id = b.part_id
                 WHERE p.case_id = c.id) AS slide_count
          FROM wsi_edu.cases c
         WHERE c.case_id ILIKE %(pattern)s ESCAPE '\\'
            OR EXISTS (
                   SELECT 1
                     FROM wsi_edu.parts dp
                    WHERE dp.case_id = c.id
                      AND dp.final_diagnosis ILIKE %(pattern)s ESCAPE '\\'
               )
         ORDER BY c.case_id
         LIMIT %(limit)s
        """,
        {'pattern': pattern, 'limit': limit},
    )
    return [
        {
            'caseId': r['case_id'],
            'patientName': '',
            'patientId': '',
            'accessionDate': str(r['accession_date']) if r['accession_date'] else None,
            'diagnosis': r['diagnosis'],
            'specimenType': r['specimen_type'],
            'status': r['status'],
            'priority': r['priority'],
            'slideCount': r['slide_count'],
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# Write helpers — transactional ingestion (SDS-STR-001 §7)
# ---------------------------------------------------------------------------

def _execute_returning(conn, sql: str, params: tuple) -> dict[str, Any] | None:
    """Execute INSERT … RETURNING inside an existing connection/transaction."""
    with conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
        if row is None:
            return None
        cols = [desc.name for desc in cur.description]
        return dict(zip(cols, row))


def _fetchone_conn(conn, sql: str, params: tuple) -> dict[str, Any] | None:
    """Execute a SELECT inside an existing connection/transaction."""
    with conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
        if row is None:
            return None
        cols = [desc.name for desc in cur.description]
        return dict(zip(cols, row))


def find_or_create_case(conn, case_id: str, collection: str, **kwargs) -> dict[str, Any]:
    """Find existing case or create new one. Returns case row with 'id'.

    Runs within an existing connection/transaction.
    If the case already exists but has no patient_id and one is provided,
    the FK is backfilled.
    """
    row = _fetchone_conn(
        conn,
        'SELECT id, case_id, collection, patient_id FROM wsi.cases WHERE case_id = %s',
        (case_id,),
    )
    if row:
        if kwargs.get('patient_id') and not row.get('patient_id'):
            with conn.cursor() as cur:
                cur.execute(
                    'UPDATE wsi.cases SET patient_id = %s WHERE id = %s',
                    (kwargs['patient_id'], row['id']),
                )
        return row

    return _execute_returning(
        conn,
        """
        INSERT INTO wsi.cases (case_id, collection, specimen_type,
            clinical_history, accession_date, status, priority, patient_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id, case_id, collection
        """,
        (
            case_id,
            collection,
            kwargs.get('specimen_type'),
            kwargs.get('clinical_history'),
            kwargs.get('accession_date'),
            kwargs.get('status', 'pending_review'),
            kwargs.get('priority', 'routine'),
            kwargs.get('patient_id'),
        ),
    )


def find_or_create_part(conn, case_uuid, part_label: str, **kwargs) -> dict[str, Any]:
    """Find existing part or create new one. Returns part row with 'id'."""
    row = _fetchone_conn(
        conn,
        'SELECT id, part_label FROM wsi.parts WHERE case_id = %s AND part_label = %s',
        (case_uuid, part_label),
    )
    if row:
        return row

    return _execute_returning(
        conn,
        """
        INSERT INTO wsi.parts (case_id, part_label, part_designator,
            anatomic_site, final_diagnosis)
        VALUES (%s, %s, %s, %s, %s)
        RETURNING id, part_label
        """,
        (
            case_uuid,
            part_label,
            kwargs.get('part_designator'),
            kwargs.get('anatomic_site'),
            kwargs.get('final_diagnosis'),
        ),
    )


def find_or_create_block(conn, part_uuid, block_label: str) -> dict[str, Any]:
    """Find existing block or create new one. Returns block row with 'id'."""
    row = _fetchone_conn(
        conn,
        'SELECT id, block_label FROM wsi.blocks WHERE part_id = %s AND block_label = %s',
        (part_uuid, block_label),
    )
    if row:
        return row

    return _execute_returning(
        conn,
        """
        INSERT INTO wsi.blocks (part_id, block_label)
        VALUES (%s, %s)
        RETURNING id, block_label
        """,
        (part_uuid, block_label),
    )


def insert_slide(conn, block_uuid, slide_id: str, relative_path: str, **kwargs) -> dict[str, Any]:
    """Insert a new slide record. Raises IntegrityError on duplicate slide_id."""
    return _execute_returning(
        conn,
        """
        INSERT INTO wsi.slides (
            block_id, slide_id, relative_path, format, hmac,
            size_bytes, stain, level_label, magnification,
            width_px, height_px, mpp_x, mpp_y,
            scanner, scan_metadata
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        RETURNING id, slide_id, relative_path, format, hmac,
                  size_bytes, width_px, height_px, magnification, mpp_x, mpp_y
        """,
        (
            block_uuid,
            slide_id,
            relative_path,
            kwargs.get('format_ext'),
            kwargs.get('hmac_hex'),
            kwargs.get('size_bytes'),
            kwargs.get('stain'),
            kwargs.get('level_label'),
            kwargs.get('magnification'),
            kwargs.get('width_px'),
            kwargs.get('height_px'),
            kwargs.get('mpp_x'),
            kwargs.get('mpp_y'),
            kwargs.get('scanner'),
            kwargs.get('scan_metadata_json'),
        ),
    )


def ingest_slide_transactional(
    case_id: str,
    collection: str,
    part_label: str,
    block_label: str,
    slide_id: str,
    relative_path: str,
    hmac_hex: str,
    size_bytes: int,
    format_ext: str,
    stain: str | None = None,
    level_label: str | None = None,
    magnification: float | None = None,
    width_px: int | None = None,
    height_px: int | None = None,
    mpp_x: float | None = None,
    mpp_y: float | None = None,
    scanner: str | None = None,
    scan_metadata: dict | None = None,
    patient_id: str | None = None,
    specimen_type: str | None = None,
    accession_date: str | None = None,
    part_designator: str | None = None,
    anatomic_site: str | None = None,
    final_diagnosis: str | None = None,
) -> dict[str, Any]:
    """Atomic ingestion: find/create case -> part -> block, insert slide.

    All operations in a single transaction. Returns the inserted slide row.
    Raises IntegrityError on duplicate slide_id.
    """
    import json

    pool = _get_pool()
    if pool is None:
        raise RuntimeError('Database not configured')

    scan_metadata_json = json.dumps(scan_metadata) if scan_metadata else None

    with pool.connection() as conn:
        conn.autocommit = False
        try:
            case_row = find_or_create_case(
                conn, case_id, collection,
                specimen_type=specimen_type,
                accession_date=accession_date,
                patient_id=patient_id,
            )

            part_row = find_or_create_part(
                conn, case_row['id'], part_label,
                part_designator=part_designator,
                anatomic_site=anatomic_site,
                final_diagnosis=final_diagnosis,
            )

            block_row = find_or_create_block(conn, part_row['id'], block_label)

            slide_row = insert_slide(
                conn, block_row['id'], slide_id, relative_path,
                format_ext=format_ext,
                hmac_hex=hmac_hex,
                size_bytes=size_bytes,
                stain=stain,
                level_label=level_label,
                magnification=magnification,
                width_px=width_px,
                height_px=height_px,
                mpp_x=mpp_x,
                mpp_y=mpp_y,
                scanner=scanner,
                scan_metadata_json=scan_metadata_json,
            )

            conn.commit()
            return slide_row
        except Exception:
            conn.rollback()
            raise


def update_slide_verified(slide_id: str) -> bool:
    """Set verified_at = now() for a slide. Returns True if updated."""
    pool = _get_pool()
    if pool is None:
        return False
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                'UPDATE wsi.slides SET verified_at = now() WHERE slide_id = %s',
                (slide_id,),
            )
            return cur.rowcount > 0


def list_slides_missing_hmac() -> list[dict[str, Any]]:
    """Return slides where hmac IS NULL (need backfill).

    Fields: slide_id, relative_path.
    """
    return _fetchall(
        """
        SELECT s.slide_id, s.relative_path
          FROM wsi.slides s
         WHERE s.hmac IS NULL
         ORDER BY s.slide_id
        """,
    )


def list_slides_for_verification(stale_hours: int | None = None) -> list[dict[str, Any]]:
    """Return slides needing verification.

    Always includes slides with NULL verified_at. If stale_hours is given,
    also includes slides verified more than that many hours ago.

    Fields: slide_id, relative_path, hmac, verified_at.
    """
    if stale_hours is not None:
        return _fetchall(
            """
            SELECT s.slide_id, s.relative_path, s.hmac, s.verified_at
              FROM wsi.slides s
             WHERE s.hmac IS NOT NULL
               AND (s.verified_at IS NULL
                    OR s.verified_at < now() - make_interval(hours => %s))
             ORDER BY s.slide_id
            """,
            (stale_hours,),
        )
    return _fetchall(
        """
        SELECT s.slide_id, s.relative_path, s.hmac, s.verified_at
          FROM wsi.slides s
         WHERE s.hmac IS NOT NULL
           AND s.verified_at IS NULL
         ORDER BY s.slide_id
        """,
    )


def update_slide_hmac(slide_id: str, hmac_hex: str) -> bool:
    """Set hmac for a slide (backfill). Returns True if updated."""
    pool = _get_pool()
    if pool is None:
        return False
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                'UPDATE wsi.slides SET hmac = %s WHERE slide_id = %s',
                (hmac_hex, slide_id),
            )
            return cur.rowcount > 0


def list_slides_missing_metadata() -> list[dict[str, Any]]:
    """Return slides where width_px IS NULL (need metadata backfill).

    Fields: slide_id, relative_path.
    """
    return _fetchall(
        """
        SELECT s.slide_id, s.relative_path
          FROM wsi.slides s
         WHERE s.width_px IS NULL
         ORDER BY s.slide_id
        """,
    )


def update_slide_metadata(
    slide_id: str,
    width_px: int | None = None,
    height_px: int | None = None,
    magnification: float | None = None,
    mpp_x: float | None = None,
    mpp_y: float | None = None,
    scanner: str | None = None,
) -> bool:
    """Update image metadata columns for a slide. Returns True if updated."""
    pool = _get_pool()
    if pool is None:
        return False
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE wsi.slides
                   SET width_px = %s,
                       height_px = %s,
                       magnification = %s,
                       mpp_x = %s,
                       mpp_y = %s,
                       scanner = %s
                 WHERE slide_id = %s
                """,
                (width_px, height_px, magnification, mpp_x, mpp_y, scanner, slide_id),
            )
            return cur.rowcount > 0


def get_slide_hmac(slide_id: str) -> dict[str, Any] | None:
    """Get slide HMAC and path info for verification."""
    return _fetchone(
        """
        SELECT s.slide_id, s.relative_path, s.hmac, s.verified_at
          FROM wsi.slides s
         WHERE s.slide_id = %s
        """,
        (slide_id,),
    )


# ---------------------------------------------------------------------------
# Educational (wsi_edu) write helpers — transactional ingestion (SDS-EDU-001)
# ---------------------------------------------------------------------------

def next_edu_accession(conn, year: int) -> str:
    """Allocate the next EDU accession number for a given year.

    Queries MAX(case_id) from wsi_edu.cases for the given year prefix,
    increments the sequence, and returns e.g. 'EDU26-00001'.
    Uses FOR UPDATE to avoid race conditions.
    """
    prefix = f'EDU{year % 100:02d}-'
    row = _fetchone_conn(
        conn,
        """
        SELECT case_id FROM wsi_edu.cases
         WHERE case_id LIKE %s
         ORDER BY case_id DESC
         LIMIT 1
         FOR UPDATE
        """,
        (prefix + '%',),
    )
    if row:
        last_num = int(row['case_id'].split('-')[1])
        next_num = last_num + 1
    else:
        next_num = 1
    return f'{prefix}{next_num:05d}'


def find_or_create_edu_case(conn, case_id: str | None, year: int, **kwargs) -> dict[str, Any]:
    """Find existing EDU case or create new one. Returns case row with 'id'.

    If case_id is None, auto-assigns next EDU accession for the year.
    """
    if case_id:
        row = _fetchone_conn(
            conn,
            'SELECT id, case_id, collection, source_lineage '
            'FROM wsi_edu.cases WHERE case_id = %s',
            (case_id,),
        )
        if row:
            return row

    if not case_id:
        case_id = next_edu_accession(conn, year)

    import json
    source_lineage = kwargs.get('source_lineage')
    source_lineage_json = json.dumps(source_lineage) if source_lineage else '{}'

    return _execute_returning(
        conn,
        """
        INSERT INTO wsi_edu.cases (case_id, collection, specimen_type,
            clinical_history, accession_date, status, source_lineage, metadata)
        VALUES (%s, 'educational', %s, %s, %s, %s, %s::jsonb, %s::jsonb)
        RETURNING id, case_id, collection
        """,
        (
            case_id,
            kwargs.get('specimen_type'),
            kwargs.get('clinical_history'),
            kwargs.get('accession_date'),
            kwargs.get('status', 'active'),
            source_lineage_json,
            '{}',
        ),
    )


def find_or_create_edu_part(conn, case_uuid, part_label: str, **kwargs) -> dict[str, Any]:
    """Find existing EDU part or create new one. Returns part row with 'id'."""
    row = _fetchone_conn(
        conn,
        'SELECT id, part_label FROM wsi_edu.parts '
        'WHERE case_id = %s AND part_label = %s',
        (case_uuid, part_label),
    )
    if row:
        return row

    return _execute_returning(
        conn,
        """
        INSERT INTO wsi_edu.parts (case_id, part_label, part_designator,
            anatomic_site, final_diagnosis, provenance)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id, part_label
        """,
        (
            case_uuid,
            part_label,
            kwargs.get('part_designator'),
            kwargs.get('anatomic_site'),
            kwargs.get('final_diagnosis'),
            kwargs.get('provenance', 'IMPLIED'),
        ),
    )


def find_or_create_edu_block(conn, part_uuid, block_label: str, **kwargs) -> dict[str, Any]:
    """Find existing EDU block or create new one. Returns block row with 'id'."""
    row = _fetchone_conn(
        conn,
        'SELECT id, block_label FROM wsi_edu.blocks '
        'WHERE part_id = %s AND block_label = %s',
        (part_uuid, block_label),
    )
    if row:
        return row

    return _execute_returning(
        conn,
        """
        INSERT INTO wsi_edu.blocks (part_id, block_label, provenance)
        VALUES (%s, %s, %s)
        RETURNING id, block_label
        """,
        (
            part_uuid,
            block_label,
            kwargs.get('provenance', 'IMPLIED'),
        ),
    )


def insert_edu_slide(conn, block_uuid, slide_id: str, relative_path: str,
                     **kwargs) -> dict[str, Any]:
    """Insert a new EDU slide record. Raises IntegrityError on duplicate slide_id."""
    return _execute_returning(
        conn,
        """
        INSERT INTO wsi_edu.slides (
            block_id, slide_id, relative_path, format, hmac,
            size_bytes, stain, level_label, magnification,
            width_px, height_px, mpp_x, mpp_y,
            scanner, scan_metadata
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        RETURNING id, slide_id, relative_path, format, hmac,
                  size_bytes, width_px, height_px, magnification, mpp_x, mpp_y
        """,
        (
            block_uuid,
            slide_id,
            relative_path,
            kwargs.get('format_ext'),
            kwargs.get('hmac_hex'),
            kwargs.get('size_bytes'),
            kwargs.get('stain'),
            kwargs.get('level_label'),
            kwargs.get('magnification'),
            kwargs.get('width_px'),
            kwargs.get('height_px'),
            kwargs.get('mpp_x'),
            kwargs.get('mpp_y'),
            kwargs.get('scanner'),
            kwargs.get('scan_metadata_json'),
        ),
    )


def insert_edu_icd_code(conn, case_uuid, icd_code: str, code_system: str = 'ICD-10',
                        code_description: str | None = None) -> None:
    """Insert an ICD code for an EDU case. Ignores duplicates."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO wsi_edu.case_icd_codes
                (case_id, icd_code, code_system, code_description)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            (case_uuid, icd_code, code_system, code_description),
        )


def assign_edu_curator(conn, case_uuid, identity_id: str,
                       role: str = 'PRIMARY_CURATOR',
                       assigned_by: str | None = None) -> dict[str, Any] | None:
    """Assign a curator to an EDU case. Returns curator row or None on dup."""
    try:
        return _execute_returning(
            conn,
            """
            INSERT INTO wsi_edu.case_curators
                (case_id, identity_id, role, assigned_by)
            VALUES (%s, %s::uuid, %s, %s::uuid)
            RETURNING id, case_id, identity_id, role
            """,
            (case_uuid, identity_id, role, assigned_by),
        )
    except Exception:
        return None


def ingest_edu_slide_transactional(
    year: int,
    case_id: str | None,
    part_label: str,
    block_label: str,
    slide_id: str,
    relative_path: str,
    hmac_hex: str,
    size_bytes: int,
    format_ext: str,
    stain: str | None = None,
    level_label: str | None = None,
    magnification: float | None = None,
    width_px: int | None = None,
    height_px: int | None = None,
    mpp_x: float | None = None,
    mpp_y: float | None = None,
    scanner: str | None = None,
    scan_metadata: dict | None = None,
    specimen_type: str | None = None,
    accession_date: str | None = None,
    anatomic_site: str | None = None,
    primary_diagnosis: str | None = None,
    icd_code: str | None = None,
    source_lineage: dict | None = None,
    curator_identity_id: str | None = None,
    part_provenance: str = 'IMPLIED',
    block_provenance: str = 'IMPLIED',
) -> dict[str, Any]:
    """Atomic EDU ingestion: auto-accession -> case -> part -> block -> slide.

    All operations in a single transaction. Returns dict with slide row
    plus the resolved case_id. Raises IntegrityError on duplicate slide_id.
    """
    import json

    pool = _get_pool()
    if pool is None:
        raise RuntimeError('Database not configured')

    scan_metadata_json = json.dumps(scan_metadata) if scan_metadata else None

    with pool.connection() as conn:
        conn.autocommit = False
        try:
            case_row = find_or_create_edu_case(
                conn, case_id, year,
                specimen_type=specimen_type,
                accession_date=accession_date,
                source_lineage=source_lineage,
            )

            part_row = find_or_create_edu_part(
                conn, case_row['id'], part_label,
                anatomic_site=anatomic_site,
                final_diagnosis=primary_diagnosis,
                provenance=part_provenance,
            )

            block_row = find_or_create_edu_block(
                conn, part_row['id'], block_label,
                provenance=block_provenance,
            )

            slide_row = insert_edu_slide(
                conn, block_row['id'], slide_id, relative_path,
                format_ext=format_ext,
                hmac_hex=hmac_hex,
                size_bytes=size_bytes,
                stain=stain,
                level_label=level_label,
                magnification=magnification,
                width_px=width_px,
                height_px=height_px,
                mpp_x=mpp_x,
                mpp_y=mpp_y,
                scanner=scanner,
                scan_metadata_json=scan_metadata_json,
            )

            if icd_code:
                insert_edu_icd_code(conn, case_row['id'], icd_code)

            if curator_identity_id:
                assign_edu_curator(conn, case_row['id'], curator_identity_id)

            conn.commit()
            return {**slide_row, 'case_id': case_row['case_id']}
        except Exception:
            conn.rollback()
            raise


def get_edu_slide_by_id(slide_id: str) -> dict[str, Any] | None:
    """Look up an educational slide by slide_id."""
    return _fetchone(
        """
        SELECT s.slide_id,
               s.relative_path,
               s.format,
               s.stain,
               s.level_label,
               s.magnification,
               s.width_px,
               s.height_px,
               s.mpp_x,
               s.mpp_y,
               c.case_id,
               'educational' AS collection
          FROM wsi_edu.slides s
          JOIN wsi_edu.blocks b ON b.id = s.block_id
          JOIN wsi_edu.parts  p ON p.id = b.part_id
          JOIN wsi_edu.cases  c ON c.id = p.case_id
         WHERE s.slide_id = %s
        """,
        (slide_id,),
    )
