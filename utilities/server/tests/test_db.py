"""Tests for the database access layer (large_image_server.db).

All tests mock the connection pool so no real PostgreSQL is needed.
"""

from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from large_image_server import db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_slide_row(
    slide_id='S26-0001_A1_S1',
    relative_path='2026/S26-0001/S26-0001_A1_S1.svs',
    fmt='svs',
    stain='H&E',
    case_id='S26-0001',
):
    """Build a dict matching the slide query column set."""
    return {
        'slide_id': slide_id,
        'relative_path': relative_path,
        'format': fmt,
        'stain': stain,
        'level_label': 'S1',
        'magnification': None,
        'width_px': None,
        'height_px': None,
        'mpp_x': None,
        'mpp_y': None,
        'case_id': case_id,
    }


def _make_case_row(
    case_id='S26-0001',
    collection='clinical',
    specimen_type='Breast, left, lumpectomy',
    status='pending_review',
    priority='routine',
    slide_count=2,
):
    return {
        'case_id': case_id,
        'specimen_type': specimen_type,
        'clinical_history': '58 y/o female',
        'accession_date': date(2026, 1, 15),
        'status': status,
        'priority': priority,
        'patient_mrn': 'XN-000024',
        'patient_name': 'Thisovau Oquuski',
        'patient_dob': date(1967, 8, 24),
        'patient_sex': 'F',
        'slide_count': slide_count,
    }


# ---------------------------------------------------------------------------
# is_configured()
# ---------------------------------------------------------------------------

class TestIsConfigured:

    def test_false_without_db_url(self):
        from large_image_server.config import configure_settings
        configure_settings(image_dir='/tmp')
        assert db.is_configured() is False

    @patch.object(db, '_get_pool')
    def test_true_with_pool(self, mock_pool):
        mock_pool.return_value = MagicMock()
        assert db.is_configured() is True


# ---------------------------------------------------------------------------
# get_slide_by_id()
# ---------------------------------------------------------------------------

class TestGetSlideById:

    @patch.object(db, '_fetchone')
    def test_found(self, mock_fetch):
        row = _make_slide_row()
        mock_fetch.return_value = row
        result = db.get_slide_by_id('S26-0001_A1_S1')
        assert result['slide_id'] == 'S26-0001_A1_S1'
        assert result['relative_path'] == '2026/S26-0001/S26-0001_A1_S1.svs'

    @patch.object(db, '_fetchone')
    def test_not_found(self, mock_fetch):
        mock_fetch.return_value = None
        assert db.get_slide_by_id('NONEXISTENT') is None

    def test_returns_none_without_pool(self):
        """When no DB is configured, returns None gracefully."""
        from large_image_server.config import configure_settings
        configure_settings(image_dir='/tmp')
        assert db.get_slide_by_id('S26-0001_A1_S1') is None


# ---------------------------------------------------------------------------
# resolve_slide_path()
# ---------------------------------------------------------------------------

class TestResolveSlidePathStrategy:
    """Test the multi-strategy lookup in resolve_slide_path()."""

    @patch.object(db, 'get_slide_by_id')
    def test_exact_slide_id(self, mock_get):
        """Strategy 1: exact slide_id match."""
        row = _make_slide_row()
        mock_get.return_value = row
        result = db.resolve_slide_path('S26-0001_A1_S1')
        assert result is row
        mock_get.assert_called_once_with('S26-0001_A1_S1')

    @patch.object(db, '_fetchone')
    @patch.object(db, 'get_slide_by_id')
    def test_filename_stem_extraction(self, mock_get, mock_fetch):
        """Strategy 3: extract filename stem from path-style ID."""
        row = _make_slide_row()
        # First call (exact) returns None; stem extraction triggers second call
        mock_get.side_effect = [None, row]
        mock_fetch.return_value = None

        result = db.resolve_slide_path('S26-0001/S26-0001_A1_S1.svs')
        assert result is row
        # Called twice: once with full path, once with stem
        assert mock_get.call_count == 2
        assert mock_get.call_args_list[1].args[0] == 'S26-0001_A1_S1'

    @patch.object(db, '_fetchone')
    @patch.object(db, 'get_slide_by_id')
    def test_ome_tiff_stem_extraction(self, mock_get, mock_fetch):
        """Strategy 3 handles compound extensions like .ome.tiff."""
        row = _make_slide_row(
            slide_id='S26-0004_A3_S1',
            relative_path='2026/S26-0004/S26-0004_A3_S1.ome.tiff',
        ) | {'case_id': 'S26-0004'}
        mock_get.side_effect = [None, row]
        mock_fetch.return_value = None

        result = db.resolve_slide_path('S26-0004/S26-0004_A3_S1.ome.tiff')
        assert result is row
        assert mock_get.call_args_list[1].args[0] == 'S26-0004_A3_S1'

    @patch.object(db, '_fetchall')
    @patch.object(db, 'get_slide_by_id')
    def test_relative_path_fallback(self, mock_get, mock_fetch):
        """Strategy 2: the stored relative_path ends with the whole name, compared as text."""
        mock_get.return_value = None
        mock_fetch.return_value = [{**_make_slide_row(), 'slide_key': 1}]

        name = 'S26-0001/S26-0001_A1_S1.svs'
        assert db.resolve_slide_path(name) == _make_slide_row()
        sql, params = mock_fetch.call_args.args
        assert 'LIKE' not in sql
        assert 'right(s.relative_path, %s) = %s' in sql
        assert 'LIMIT 2' in sql
        assert params == (name, len(name) + 1, '/' + name, name)

    @patch.object(db, '_fetchall')
    @patch.object(db, 'get_slide_by_id')
    def test_all_strategies_miss(self, mock_get, mock_fetch):
        """All strategies miss → returns None."""
        mock_get.return_value = None
        mock_fetch.return_value = []

        assert db.resolve_slide_path('totally/unknown.svs') is None


class _SlideTable:
    """Stands in for the database: ``_fetchall`` for paths, ``by_id`` for slide ids.

    Selects as the SQL does, in plain text: the path is the name or ends with
    ``/name``, an equal path comes first, and at most two rows are returned.
    """

    def __init__(self, clinical=(), educational=()):
        self.clinical = list(clinical)
        self.educational = list(educational)
        self.queried = []

    def __call__(self, sql, params):
        collection = 'educational' if 'wsi_edu' in sql else 'clinical'
        self.queried.append(collection)
        name, n, tail, again = params
        assert (n, tail, again) == (len(name) + 1, '/' + name, name)
        rows = [
            r for r in getattr(self, collection)
            if r['relative_path'] == name or r['relative_path'].endswith(tail)
        ]
        return sorted(rows, key=lambda r: r['relative_path'] != name)[:2]

    def by_id(self, slide_id):
        for r in [*self.clinical, *self.educational]:
            if r['slide_id'] == slide_id:
                return {k: v for k, v in r.items() if k != 'slide_key'}
        return None


def _row(case_id, slide_id, relative_path, slide_key=None):
    return {
        **_make_slide_row(slide_id=slide_id, relative_path=relative_path),
        'case_id': case_id,
        'slide_key': slide_key or slide_id,
    }


# Invented cases: two with a slide A1_S1 each, in both collections.
_CLINICAL = [
    _row('S26-0001', 'S26-0001_A1_S1', '2026/S26-0001/S26-0001_A1_S1.svs'),
    _row('S26-0005', 'S26-0005_A1_S1', '2026/S26-0005/S26-0005_A1_S1.svs'),
]
_EDUCATIONAL = [
    _row('EDU26-0001', 'EDU26-0001_A1_S1', 'EDU26-0001/EDU26-0001_A1_S1.svs'),
    _row('EDU26-0002', 'EDU26-0002_A1_S1', 'EDU26-0002/EDU26-0002_A1_S1.svs'),
]


class TestResolveSlidePathByRelativePath:
    """A path matches by whole segments, as plain text, and one slide only."""

    def _resolve(self, name, table):
        with (
            patch.object(db, 'get_slide_by_id', table.by_id),
            patch.object(db, '_fetchall', table),
        ):
            return db.resolve_slide_path(name)

    @pytest.mark.parametrize(('name', 'case_id'), [
        ('S26-0005/S26-0005_A1_S1.svs', 'S26-0005'),
        ('2026/S26-0001/S26-0001_A1_S1.svs', 'S26-0001'),
        ('EDU26-0002/EDU26-0002_A1_S1.svs', 'EDU26-0002'),
    ])
    def test_full_name_finds_its_own_case(self, name, case_id):
        result = self._resolve(name, _SlideTable(_CLINICAL, _EDUCATIONAL))
        assert result['case_id'] == case_id
        assert 'slide_key' not in result

    @pytest.mark.parametrize('name', [
        'A1_S1.svs',
        '_1_S1.svs',
        '%A1_S1.svs',
        'S26-000_/S26-000__A1_S1.svs',
        'EDU26-000_/EDU26-000__A1_S1.svs',
        's26-0005/s26-0005_a1_s1.svs',
    ])
    def test_partial_or_misspelled_name_finds_nothing(self, name):
        table = _SlideTable(_CLINICAL, _EDUCATIONAL)
        assert self._resolve(name, table) is None
        assert table.queried == ['clinical', 'educational']

    def test_name_fitting_two_clinical_slides_finds_neither(self, caplog):
        # One file name filed under two different slides.
        table = _SlideTable([
            _row('S26-0007', 'S26-0007_A1_S1', 'scanner1/S26-0007_A1_S1.svs'),
            _row('S26-0008', 'S26-0008_A1_S1', 'scanner2/S26-0007_A1_S1.svs'),
        ], _EDUCATIONAL)
        with caplog.at_level('WARNING', logger=db.logger.name):
            with pytest.raises(db.AmbiguousSlideNameError):
                self._resolve('S26-0007_A1_S1.svs', table)
        assert 'more than one slide' in caplog.text
        # Ambiguous among clinical slides: the teaching set is not asked instead.
        assert table.queried == ['clinical']

    def test_name_fitting_two_teaching_slides_finds_neither(self):
        table = _SlideTable(educational=[
            _row('EDU26-0003', 'EDU26-0003_A1_S1', 'set-a/EDU26-0003_A1_S1.svs'),
            _row('EDU26-0004', 'EDU26-0004_A1_S1', 'set-b/EDU26-0003_A1_S1.svs'),
        ])
        with pytest.raises(db.AmbiguousSlideNameError):
            self._resolve('EDU26-0003_A1_S1.svs', table)

    def test_full_path_finds_its_slide_though_its_file_name_is_another_slides_id(self):
        table = _SlideTable([
            _row('S26-0007', 'S26-0007_A1_S1', 'scanner1/S26-0007_A1_S1.svs'),
            _row('S26-0008', 'S26-0008_A1_S1', 'scanner2/S26-0007_A1_S1.svs'),
        ])
        assert self._resolve('scanner2/S26-0007_A1_S1.svs', table)['case_id'] == 'S26-0008'

    def test_full_path_finds_its_slide_though_another_path_ends_with_it(self):
        table = _SlideTable([
            _row('S26-0004', 'S26-0004_A1_S1', 'archive/S26-0003/scan.svs'),
            _row('S26-0003', 'S26-0003_A1_S1', 'S26-0003/scan.svs'),
        ])
        assert self._resolve('S26-0003/scan.svs', table)['case_id'] == 'S26-0003'

    @pytest.mark.parametrize('name', [
        'S26-0001/S26-0001_A1_S1.svs',
        'S26-0001/S26-0001_A1_S1',
    ])
    def test_case_and_file_name_find_a_slide_stored_in_another_layout(self, name):
        table = _SlideTable([_row('S26-0001', 'S26-0001_A1_S1', '2026/01/S26-0001_A1_S1.svs')])
        assert self._resolve(name, table)['case_id'] == 'S26-0001'

    @pytest.mark.parametrize('name', [
        'S26-9999/S26-0001_A1_S1.svs',      # the slide of another case
        'S26-0001/S26-0001_A1_S1.2.svs',    # another file name
    ])
    def test_slide_id_in_a_name_for_something_else_finds_nothing(self, name):
        assert self._resolve(name, _SlideTable(_CLINICAL, _EDUCATIONAL)) is None

    def test_empty_name_finds_nothing(self):
        table = _SlideTable(_CLINICAL, _EDUCATIONAL)
        assert self._resolve('', table) is None
        assert table.queried == []


# ---------------------------------------------------------------------------
# list_cases()
# ---------------------------------------------------------------------------

class TestListCases:

    @patch.object(db, '_get_case_diagnosis', return_value='Invasive ductal carcinoma')
    @patch.object(db, '_fetchall')
    def test_returns_formatted_cases(self, mock_fetch, mock_diag):
        mock_fetch.return_value = [_make_case_row()]

        cases = db.list_cases()
        assert len(cases) == 1
        c = cases[0]
        assert c['caseId'] == 'S26-0001'
        assert c['patientName'] == 'Thisovau Oquuski'
        assert c['patientId'] == 'XN-000024'
        assert c['slideCount'] == 2
        assert c['status'] == 'pending_review'

    @patch.object(db, '_get_case_diagnosis', return_value=None)
    @patch.object(db, '_fetchall')
    def test_status_filter(self, mock_fetch, mock_diag):
        mock_fetch.return_value = []
        db.list_cases(status='signed_out')
        sql = mock_fetch.call_args.args[0]
        assert 'c.status = %s' in sql

    @patch.object(db, '_get_case_diagnosis', return_value=None)
    @patch.object(db, '_fetchall')
    def test_priority_filter(self, mock_fetch, mock_diag):
        mock_fetch.return_value = []
        db.list_cases(priority='stat')
        sql = mock_fetch.call_args.args[0]
        assert 'c.priority = %s' in sql

    def test_returns_empty_without_pool(self):
        from large_image_server.config import configure_settings
        configure_settings(image_dir='/tmp')
        assert db.list_cases() == []


# ---------------------------------------------------------------------------
# search_cases()
# ---------------------------------------------------------------------------

def _make_teaching_row():
    """A row of the teaching-case search, as the database gives it."""
    return {
        'case_id': 'EDU26-00002',
        'specimen_type': 'Lung, lower lobe, resection',
        'accession_date': None,
        'status': 'active',
        'priority': None,
        'diagnosis': 'Papillary adenocarcinoma, NOS',
        'slide_count': 1,
    }


class TestSearchCases:

    @patch.object(db, '_get_case_diagnosis', return_value='Invasive ductal carcinoma')
    @patch.object(db, '_fetchall')
    def test_returns_formatted_cases(self, mock_fetch, mock_diag):
        mock_fetch.side_effect = [[_make_case_row()], []]

        cases = db.search_cases('oquuski')
        assert [c['caseId'] for c in cases] == ['S26-0001']
        assert cases[0]['patientName'] == 'Thisovau Oquuski'
        assert cases[0]['diagnosis'] == 'Invasive ductal carcinoma'

    @patch.object(db, '_get_case_diagnosis', return_value='Invasive ductal carcinoma')
    @patch.object(db, '_fetchall')
    def test_teaching_cases_follow_clinical_cases(self, mock_fetch, mock_diag):
        mock_fetch.side_effect = [[_make_case_row()], [_make_teaching_row()]]

        cases = db.search_cases('carcinoma')
        assert [c['caseId'] for c in cases] == ['S26-0001', 'EDU26-00002']
        teaching = cases[1]
        assert teaching['patientName'] == ''
        assert teaching['patientId'] == ''
        assert teaching['diagnosis'] == 'Papillary adenocarcinoma, NOS'
        assert teaching['slideCount'] == 1
        assert set(teaching) == set(cases[0])

    @patch.object(db, '_get_case_diagnosis', return_value=None)
    @patch.object(db, '_fetchall')
    def test_looks_in_teaching_case_id_and_diagnosis(self, mock_fetch, mock_diag):
        mock_fetch.return_value = []
        db.search_cases('EDU26', limit=5)

        sql, params = mock_fetch.call_args_list[1].args
        assert 'FROM wsi_edu.cases c' in sql
        assert 'c.case_id ILIKE %(pattern)s' in sql
        assert 'dp.final_diagnosis ILIKE %(pattern)s' in sql
        assert params == {'pattern': '%EDU26%', 'limit': 5}

    @patch.object(db, '_get_case_diagnosis', return_value=None)
    @patch.object(db, '_fetchall')
    def test_teaching_cases_fill_what_the_limit_leaves(self, mock_fetch, mock_diag):
        mock_fetch.side_effect = [[_make_case_row(), _make_case_row()], [_make_teaching_row()]]
        assert len(db.search_cases('carcinoma', limit=3)) == 3
        assert mock_fetch.call_args_list[1].args[1]['limit'] == 1

    @patch.object(db, '_get_case_diagnosis', return_value=None)
    @patch.object(db, '_fetchall')
    def test_teaching_cases_not_asked_for_when_the_limit_is_reached(self, mock_fetch, mock_diag):
        mock_fetch.side_effect = [[_make_case_row(), _make_case_row()]]
        assert len(db.search_cases('carcinoma', limit=2)) == 2
        assert mock_fetch.call_count == 1

    @patch.object(db, '_get_case_diagnosis', return_value=None)
    @patch.object(db, '_fetchall')
    def test_looks_in_case_id_patient_name_and_diagnosis(self, mock_fetch, mock_diag):
        mock_fetch.return_value = []
        db.search_cases('carcinoma', limit=5)

        sql, params = mock_fetch.call_args_list[0].args
        assert 'FROM wsi.cases c' in sql
        assert 'c.case_id ILIKE %(pattern)s' in sql
        assert 'pt.display_name ILIKE %(pattern)s' in sql
        assert 'pt.given_name, pt.family_name' in sql
        assert 'dp.final_diagnosis ILIKE %(pattern)s' in sql
        assert params == {'pattern': '%carcinoma%', 'limit': 5}

    @pytest.mark.parametrize(('query', 'pattern'), [
        ('  S26-0001  ', '%S26-0001%'),
        ('100%', '%100\\%%'),
        ('A_1', '%A\\_1%'),
        ('back\\slash', '%back\\\\slash%'),
    ])
    @patch.object(db, '_get_case_diagnosis', return_value=None)
    @patch.object(db, '_fetchall')
    def test_query_is_looked_for_as_written(self, mock_fetch, mock_diag, query, pattern):
        mock_fetch.return_value = []
        db.search_cases(query)
        assert [call.args[1]['pattern'] for call in mock_fetch.call_args_list] == [pattern, pattern]

    @pytest.mark.parametrize('query', ['', '   '])
    @patch.object(db, '_fetchall')
    def test_blank_query_finds_nothing(self, mock_fetch, query):
        assert db.search_cases(query) == []
        mock_fetch.assert_not_called()


# ---------------------------------------------------------------------------
# get_case()
# ---------------------------------------------------------------------------

class TestGetCase:

    @patch.object(db, '_fetchall')
    @patch.object(db, '_fetchone')
    def test_returns_full_case(self, mock_one, mock_all):
        mock_one.return_value = {
            'uuid': 'abc-123',
            'case_id': 'S26-0001',
            'collection': 'clinical',
            'specimen_type': 'Breast',
            'clinical_history': 'History',
            'accession_date': date(2026, 1, 15),
            'status': 'pending_review',
            'priority': 'routine',
            'patient_mrn': 'XN-000024',
            'patient_name': 'Thisovau Oquuski',
            'patient_dob': date(1967, 8, 24),
            'patient_sex': 'F',
        }
        mock_all.return_value = [
            {
                'slide_id': 'S26-0001_A1_S1',
                'relative_path': '2026/S26-0001/S26-0001_A1_S1.svs',
                'format': 'svs',
                'stain': 'H&E',
                'level_label': 'S1',
                'magnification': None,
                'width_px': None,
                'height_px': None,
                'mpp_x': None,
                'mpp_y': None,
                'part_label': 'A',
                'final_diagnosis': 'IDC grade 2',
                'block_label': '1',
            },
        ]

        case = db.get_case('S26-0001')
        assert case is not None
        assert case['caseId'] == 'S26-0001'
        assert case['patientName'] == 'Thisovau Oquuski'
        assert case['patientId'] == 'XN-000024'
        assert case['patientDob'] == '1967-08-24'
        assert case['patientSex'] == 'F'
        assert len(case['slides']) == 1
        assert case['slides'][0]['slideId'] == 'S26-0001_A1_S1'
        assert case['slides'][0]['filename'] == 'S26-0001_A1_S1.svs'
        assert case['diagnosis'] == 'IDC grade 2'

    @patch.object(db, '_fetchone')
    def test_not_found(self, mock_one):
        mock_one.return_value = None
        assert db.get_case('NONEXISTENT') is None


# ---------------------------------------------------------------------------
# get_slide_with_context()
# ---------------------------------------------------------------------------

class TestGetSlideWithContext:

    @patch.object(db, '_fetchone')
    def test_returns_slide_with_case(self, mock_one):
        mock_one.return_value = {
            'slide_id': 'S26-0001_A1_S1',
            'relative_path': '2026/S26-0001/S26-0001_A1_S1.svs',
            'format': 'svs',
            'stain': 'H&E',
            'level_label': 'S1',
            'magnification': None,
            'width_px': None,
            'height_px': None,
            'mpp_x': None,
            'mpp_y': None,
            'case_id': 'S26-0001',
            'status': 'pending_review',
            'priority': 'routine',
            'patient_mrn': 'XN-000024',
            'patient_name': 'Thisovau Oquuski',
            'patient_dob': date(1967, 8, 24),
            'patient_sex': 'F',
            'part_label': 'A',
            'final_diagnosis': 'IDC',
            'block_label': '1',
        }

        result = db.get_slide_with_context('S26-0001_A1_S1')
        assert result['slideId'] == 'S26-0001_A1_S1'
        assert result['caseContext']['caseId'] == 'S26-0001'
        assert result['caseContext']['patientName'] == 'Thisovau Oquuski'
        assert result['caseContext']['patientId'] == 'XN-000024'
        assert result['caseContext']['patientDob'] == '1967-08-24'
        assert result['filename'] == 'S26-0001_A1_S1.svs'

    @patch.object(db, '_fetchone')
    def test_not_found(self, mock_one):
        mock_one.return_value = None
        assert db.get_slide_with_context('MISSING') is None


# ---------------------------------------------------------------------------
# get_worklist_cases()
# ---------------------------------------------------------------------------

class TestGetWorklistCases:

    @patch.object(db, '_fetchall')
    @patch.object(db, 'list_cases')
    def test_includes_slides(self, mock_list, mock_fetch):
        mock_list.return_value = [{
            'caseId': 'S26-0001',
            'patientName': 'DOE',
            'patientId': 'PT-001',
            'accessionDate': '2026-01-15',
            'diagnosis': 'IDC',
            'specimenType': 'Breast',
            'status': 'pending_review',
            'priority': 'routine',
            'slideCount': 1,
        }]
        mock_fetch.return_value = [{
            'slide_id': 'S26-0001_A1_S1',
            'stain': 'H&E',
            'relative_path': '2026/S26-0001/S26-0001_A1_S1.svs',
        }]

        worklist = db.get_worklist_cases()
        assert len(worklist) == 1
        assert worklist[0]['slides'][0]['slideId'] == 'S26-0001_A1_S1'
        assert worklist[0]['slides'][0]['filename'] == 'S26-0001_A1_S1.svs'


# ---------------------------------------------------------------------------
# list_slides_missing_hmac()
# ---------------------------------------------------------------------------

class TestListSlidesMissingHmac:

    @patch.object(db, '_fetchall')
    def test_returns_null_hmac_slides(self, mock_fetch):
        mock_fetch.return_value = [
            {'slide_id': 'S26-0001_A1_S1', 'relative_path': '2026/S26-0001/S26-0001_A1_S1.svs'},
            {'slide_id': 'S26-0001_A2_S1', 'relative_path': '2026/S26-0001/S26-0001_A2_S1.svs'},
        ]

        result = db.list_slides_missing_hmac()
        assert len(result) == 2
        assert result[0]['slide_id'] == 'S26-0001_A1_S1'
        sql = mock_fetch.call_args.args[0]
        assert 'hmac IS NULL' in sql

    def test_returns_empty_without_pool(self):
        from large_image_server.config import configure_settings
        configure_settings(image_dir='/tmp')
        assert db.list_slides_missing_hmac() == []


# ---------------------------------------------------------------------------
# list_slides_for_verification()
# ---------------------------------------------------------------------------

class TestListSlidesForVerification:

    @patch.object(db, '_fetchall')
    def test_returns_unverified_slides(self, mock_fetch):
        mock_fetch.return_value = [
            {
                'slide_id': 'S26-0001_A1_S1',
                'relative_path': '2026/S26-0001/S26-0001_A1_S1.svs',
                'hmac': 'a' * 64,
                'verified_at': None,
            },
        ]

        result = db.list_slides_for_verification()
        assert len(result) == 1
        sql = mock_fetch.call_args.args[0]
        assert 'verified_at IS NULL' in sql

    @patch.object(db, '_fetchall')
    def test_stale_hours_filter(self, mock_fetch):
        mock_fetch.return_value = []

        db.list_slides_for_verification(stale_hours=24)
        sql = mock_fetch.call_args.args[0]
        assert 'make_interval' in sql
        assert mock_fetch.call_args.args[1] == (24,)

    def test_returns_empty_without_pool(self):
        from large_image_server.config import configure_settings
        configure_settings(image_dir='/tmp')
        assert db.list_slides_for_verification() == []


# ---------------------------------------------------------------------------
# update_slide_hmac()
# ---------------------------------------------------------------------------

class TestUpdateSlideHmac:

    @patch.object(db, '_get_pool')
    def test_updates_hmac(self, mock_pool):
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_cur.rowcount = 1
        mock_conn.__enter__ = lambda s: mock_conn
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_cur.__enter__ = lambda s: mock_cur
        mock_cur.__exit__ = MagicMock(return_value=False)
        mock_conn.cursor.return_value = mock_cur
        mock_pool.return_value.connection.return_value = mock_conn

        result = db.update_slide_hmac('S26-0001_A1_S1', 'a' * 64)
        assert result is True
        mock_cur.execute.assert_called_once()
        sql = mock_cur.execute.call_args.args[0]
        assert 'UPDATE wsi.slides SET hmac' in sql

    def test_returns_false_without_pool(self):
        from large_image_server.config import configure_settings
        configure_settings(image_dir='/tmp')
        assert db.update_slide_hmac('X', 'a' * 64) is False


# ---------------------------------------------------------------------------
# list_slides_missing_metadata()
# ---------------------------------------------------------------------------

class TestListSlidesMissingMetadata:

    @patch.object(db, '_fetchall')
    def test_returns_null_metadata_slides(self, mock_fetch):
        mock_fetch.return_value = [
            {'slide_id': 'S26-0001_A1_S1', 'relative_path': '2026/S26-0001/S26-0001_A1_S1.svs'},
        ]

        result = db.list_slides_missing_metadata()
        assert len(result) == 1
        sql = mock_fetch.call_args.args[0]
        assert 'width_px IS NULL' in sql

    def test_returns_empty_without_pool(self):
        from large_image_server.config import configure_settings
        configure_settings(image_dir='/tmp')
        assert db.list_slides_missing_metadata() == []


# ---------------------------------------------------------------------------
# update_slide_metadata()
# ---------------------------------------------------------------------------

class TestUpdateSlideMetadata:

    @patch.object(db, '_get_pool')
    def test_updates_metadata(self, mock_pool):
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_cur.rowcount = 1
        mock_conn.__enter__ = lambda s: mock_conn
        mock_conn.__exit__ = MagicMock(return_value=False)
        mock_cur.__enter__ = lambda s: mock_cur
        mock_cur.__exit__ = MagicMock(return_value=False)
        mock_conn.cursor.return_value = mock_cur
        mock_pool.return_value.connection.return_value = mock_conn

        result = db.update_slide_metadata(
            'S26-0001_A1_S1',
            width_px=50000,
            height_px=40000,
            magnification=40.0,
            mpp_x=0.25,
            mpp_y=0.25,
        )
        assert result is True
        mock_cur.execute.assert_called_once()
        sql = mock_cur.execute.call_args.args[0]
        assert 'UPDATE wsi.slides' in sql
        assert 'width_px' in sql
        params = mock_cur.execute.call_args.args[1]
        assert params[0] == 50000  # width_px
        assert params[1] == 40000  # height_px

    def test_returns_false_without_pool(self):
        from large_image_server.config import configure_settings
        configure_settings(image_dir='/tmp')
        assert db.update_slide_metadata('X', width_px=100) is False
