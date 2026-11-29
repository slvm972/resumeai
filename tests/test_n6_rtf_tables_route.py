"""
Cycle N6/N6b: ячейки таблиц RTF остаются отдельными строками и в анализе (extract_resume_text), и в улучшении
(/api/improve, item_ids), без склейки через "|" и без слипания вложенных ячеек (\\nestcell вне \\trowd).
Без сети (Groq подменён), без жёстко прописанных путей.
Запуск: FLASK_ENV=testing python -m pytest tests/test_n6_rtf_tables_route.py -q
"""
import io
import os
import re
import sys
from unittest.mock import patch

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ['FLASK_ENV'] = 'testing'
os.environ.setdefault('SECRET_KEY', 'test-secret-key-for-tests-only')
os.environ.setdefault('JWT_SECRET_KEY', 'test-jwt-secret-for-tests-only')

from docx import Document

from app import create_app
from app.missing_routes4 import _extract_structured
from app.utils.normalize_input import normalize_to_docx
from app.utils.resume_text import extract_resume_text


def _rtf(body):
    return (r"{\rtf1\ansi\ansicpg1252\deff0{\fonttbl{\f0 Arial;}}" + body + "}").encode('latin-1')


def _row(*cells):
    head = r"\trowd " + "".join(r"\cellx%d" % (2000 * (i + 1)) for i in range(len(cells)))
    body = "".join(r"\pard\intbl %s\cell " % c for c in cells)
    return head + body + r"\row "


TABLE = _rtf(r"\pard Jane Smith Resume Header\par " + _row("Operations Analyst", "2021 - Present")
             + _row("Support Engineer", "2018 - 2021") + r"\pard Closing paragraph text\par")
NESTED = _rtf(r"\pard\intbl Outer cell text\nestcell \pard\intbl Inner cell text\nestcell \nestrow "
              r"\pard\intbl Last cell text\cell \row ")


@pytest.fixture
def client():
    app = create_app('testing')
    app.config['TESTING'] = True
    app.config['GROQ_API_KEY'] = 'test-groq-key-not-used-mocked-out'
    with app.test_client() as c:
        with c.session_transaction() as sess:
            sess['admin'] = 'admin'
        yield c


class _Resp:
    status_code = 200

    def __init__(self, content):
        self._c = content

    def json(self):
        return {'choices': [{'message': {'content': self._c}}], 'usage': {'total_tokens': 7}}


def _fake_groq(url, headers=None, json=None, timeout=None, **kw):
    user = json['messages'][-1]['content']
    blocks = re.findall(r'###ITEM_\d+###\n.*?(?=\n\n###ITEM_|\n\nOUTPUT|\Z)', user, re.S)
    return _Resp('\n\n'.join(blocks))


def _improve(client, raw, mode):
    with patch('requests.post', side_effect=_fake_groq):
        return client.post('/api/improve', data={'file': (io.BytesIO(raw), 'cv.rtf'), 'creativity_mode': mode},
                           content_type='multipart/form-data')


def _lines(text):
    return [l.strip() for l in text.split('\n') if l.strip()]


def test_analysis_text_keeps_cells_as_separate_lines():
    lines = _lines(extract_resume_text('cv.rtf', TABLE))
    assert 'Operations Analyst' in lines and '2021 - Present' in lines
    assert 'Support Engineer' in lines and '2018 - 2021' in lines
    assert not any('|' in l for l in lines)
    assert lines.index('Operations Analyst') < lines.index('Support Engineer') < lines.index('Closing paragraph text')


def test_nested_cells_not_glued_in_analysis_text():
    lines = _lines(extract_resume_text('cv.rtf', NESTED))
    assert lines == ['Outer cell text', 'Inner cell text', 'Last cell text']


def test_nested_cells_are_separate_paragraphs_in_normalized_docx():
    doc = Document(io.BytesIO(normalize_to_docx(NESTED, 'cv.rtf')))
    texts = [p.text for p in doc.paragraphs if p.text.strip()]
    assert texts == ['Outer cell text', 'Inner cell text', 'Last cell text']


@pytest.mark.parametrize('mode', ['precise', 'creative'])
@pytest.mark.parametrize('raw', [TABLE, NESTED], ids=['table', 'nested'])
def test_improve_has_no_pipes_and_item_ids_match_normalized_docx(client, raw, mode):
    r = _improve(client, raw, mode)
    assert r.status_code == 200
    body = r.get_json()
    assert body['success'] is True and body['has_original_docx'] is True
    assert '|' not in body['display_text']
    items = _extract_structured(Document(io.BytesIO(normalize_to_docx(raw, 'cv.rtf'))))
    assert len(body['item_ids']) == len(items)
    shown = _lines(body['display_text'])
    for it in items:
        assert it['text'].strip() in shown
