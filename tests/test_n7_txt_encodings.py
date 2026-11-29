"""
Cycle N7: TXT в кодировках UTF-16 (с BOM и без), cp1251 (кириллица), cp1255 (иврит) читается правильно:
нормализация в DOCX, текст для анализа и /api/improve. Неопределимая кодировка и двоичные данные идут прежним путём.
Без сети (Groq подменён), без жёстко прописанных путей.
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
from app.utils.normalize_input import decode_txt_bytes, normalize_to_docx
from app.utils.resume_text import extract_resume_text

RU = 'Иван Петров\nИнженер-программист\nОпыт работы: разработка систем, Python, Docker\nВысшее образование, Киев'
UK = 'Олександр Шевченко\nІнженер, їжак, ґанок, єдність\nДосвід роботи: розробка систем'
HE = 'ישראל ישראלי\nמהנדס תוכנה\nניסיון: פיתוח מערכות, Python, Docker\nתואר ראשון, תל אביב'

CASES = {
    'ru_cp1251': (RU, RU.encode('cp1251')),
    'uk_cp1251': (UK, UK.encode('cp1251')),
    'he_cp1255': (HE, HE.encode('cp1255')),
    'ru_utf16_bom': (RU, RU.encode('utf-16')),
    'he_utf16_bom': (HE, HE.encode('utf-16')),
    'ru_utf16le_nobom': (RU, RU.encode('utf-16-le')),
    'he_utf16be_nobom': (HE, HE.encode('utf-16-be')),
    'ru_utf8': (RU, RU.encode('utf-8')),
    'ru_utf8_bom': (RU, b'\xef\xbb\xbf' + RU.encode('utf-8')),
}
UNDECIDABLE = {
    'cp1252_accents': 'Jose Garcia\ncafé résumé naïve'.encode('cp1252'),
    'binary': bytes(range(256)) * 4,
}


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


def _lines(t):
    return [l.strip() for l in t.split('\n') if l.strip()]


@pytest.mark.parametrize('name', sorted(CASES))
def test_decode_txt_bytes(name):
    text, raw = CASES[name]
    assert decode_txt_bytes(raw).lstrip('\ufeff') == text


@pytest.mark.parametrize('name', sorted(UNDECIDABLE))
def test_undecidable_encoding_returns_none(name):
    assert decode_txt_bytes(UNDECIDABLE[name]) is None
    assert normalize_to_docx(UNDECIDABLE[name], 'cv.txt') is None


@pytest.mark.parametrize('name', sorted(CASES))
def test_normalized_docx_has_correct_text(name):
    text, raw = CASES[name]
    doc = Document(io.BytesIO(normalize_to_docx(raw, 'cv.txt')))
    got = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    for line in _lines(text):
        assert any(line in g for g in got), (line, got)


@pytest.mark.parametrize('name', sorted(CASES))
def test_extract_resume_text_for_analysis(name):
    text, raw = CASES[name]
    assert _lines(extract_resume_text('cv.txt', raw)) == _lines(text)


def test_extract_resume_text_undecidable_keeps_old_reading():
    raw = UNDECIDABLE['cp1252_accents']
    assert extract_resume_text('cv.txt', raw) == raw.decode('utf-8', errors='ignore').strip()


@pytest.mark.parametrize('mode', ['precise', 'creative'])
@pytest.mark.parametrize('name', ['ru_cp1251', 'he_cp1255', 'ru_utf16_bom', 'he_utf16le_nobom'.replace('le', 'be')])
def test_improve_file_uses_normalized_docx(client, name, mode):
    text, raw = CASES[name if name in CASES else 'he_utf16be_nobom']
    with patch('requests.post', side_effect=_fake_groq):
        r = client.post('/api/improve', data={'file': (io.BytesIO(raw), 'cv.txt'), 'creativity_mode': mode},
                        content_type='multipart/form-data')
    assert r.status_code == 200
    body = r.get_json()
    assert body['success'] is True and body['has_original_docx'] is True
    assert body['original_format'] == 'txt'
    shown = body['display_text']
    for line in _lines(text):
        assert line in shown, line


def test_improve_undecidable_txt_keeps_old_path(client):
    raw = UNDECIDABLE['cp1252_accents']
    seen = {}

    def fake_pipeline(original_bytes, filename, text, key, mode='precise'):
        seen.update(b=original_bytes, n=filename)
        return {'success': True, 'improved_resume': 'x', 'display_text': 'x', 'detected_language': 'English',
                'item_ids': [], 'quality_report': None, 'has_original_docx': False, 'tokens_used': 1}
    with patch('app.missing_routes4._run_improve_pipeline', side_effect=fake_pipeline):
        r = client.post('/api/improve', data={'file': (io.BytesIO(raw), 'cv.txt')}, content_type='multipart/form-data')
    assert r.status_code == 200 and seen == {'b': raw, 'n': 'cv.txt'}
    assert r.get_json()['has_original_docx'] is False
