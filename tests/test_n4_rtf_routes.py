"""
Cycle N4b-1: вход RTF в /api/improve, /api/improve/{docx,odt,rtf,pdf} и в extract_resume_text.
RTF нормализуется в DOCX адаптером app/utils/rtf_to_docx.py (зарегистрирован в ADAPTERS), дальше цепочка DOCX.
Без сети (Groq подменён), без жёстко прописанных путей. Страница (index.html) проверяется в цикле N4b-2.
Запуск: FLASK_ENV=testing python -m pytest tests/test_n4_rtf_routes.py -q
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from unittest.mock import patch

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ['FLASK_ENV'] = 'testing'
os.environ.setdefault('SECRET_KEY', 'test-secret-key-for-tests-only')
os.environ.setdefault('JWT_SECRET_KEY', 'test-jwt-secret-for-tests-only')

from docx import Document

from app import create_app
from app.missing_routes4 import _extract_structured, _apply_improved_text_to_docx
from app.utils.normalize_input import normalize_to_docx
from app.utils import docx_to_odt, docx_to_rtf
from app.utils.creative_docx_builder import build_creative_docx

DATA = os.path.join(ROOT, 'tests', 'data', 'matrix')
EXTRA = os.path.join(ROOT, 'tests', 'data', 'n4_rtf')
INDEX = os.path.join(ROOT, 'index.html')
ROUTES = ['docx', 'odt', 'rtf', 'pdf']
CORPUS = ['ua', 'designer', 'engineer', 'tabdates', 'hebrew_rtl']
FILES = [(n, os.path.join(DATA, n + '.rtf')) for n in CORPUS] + \
        [(n, os.path.join(EXTRA, n + '.rtf')) for n in ('cp1251', 'own_designer')]
OLD_WORD, NEW_WORD = 'Led redesign', 'Directed redesign'


def _read(path):
    with open(path, 'rb') as f:
        return f.read()


def _b(x):
    return x.getvalue() if hasattr(x, 'getvalue') else x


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
    return _Resp('\n\n'.join(blocks).replace(OLD_WORD, NEW_WORD))


def _improve(client, raw, filename, mode='precise'):
    with patch('requests.post', side_effect=_fake_groq):
        return client.post('/api/improve', data={'file': (io.BytesIO(raw), filename), 'creativity_mode': mode},
                           content_type='multipart/form-data')


def _export(client, route, text, original=None, filename='x.rtf', item_ids=None):
    data = {'improved_resume': text}
    if original is not None:
        data['original_file'] = (io.BytesIO(original), filename)
    if item_ids is not None:
        data['item_ids'] = json.dumps(item_ids)
    return client.post('/api/improve/' + route, data=data, content_type='multipart/form-data')


def _flat(s):
    return re.sub(r'[\s\u2022\u00b7*\-\u2013\u2014,;|:\\{}]+', '', s)


def _text(route, body):
    if route == 'docx':
        d = Document(io.BytesIO(body))
        parts = [p.text for p in d.paragraphs]
        for t in d.tables:
            for row in t.rows:
                parts.extend(c.text for c in row.cells)
        return '\n'.join(parts)
    if route == 'odt':
        from lxml import etree
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            return ''.join(etree.fromstring(z.read('content.xml')).itertext())
    if route == 'rtf':
        s = body.decode('ascii')
        return re.sub(r'\\u(-?\d+)\?', lambda m: chr(int(m.group(1)) % 65536), s)
    pypdf = pytest.importorskip('PyPDF2')
    return '\n'.join(p.extract_text() or '' for p in pypdf.PdfReader(io.BytesIO(body)).pages)


def _doc_zip(body, part):
    return zipfile.ZipFile(io.BytesIO(body)).read(part)


# ---------------- /api/improve для RTF ----------------

def _fake_pipeline_factory(seen, has_docx=False):
    def fake_pipeline(original_bytes, filename, text, key, mode='precise'):
        seen.update(b=original_bytes, n=filename)
        return {'success': True, 'improved_resume': 'x', 'display_text': 'x', 'detected_language': 'English',
                'item_ids': ['001'] if has_docx else [], 'quality_report': None, 'has_original_docx': has_docx,
                'tokens_used': 1}
    return fake_pipeline


@pytest.mark.parametrize('name,path', FILES)
def test_improve_rtf_passes_normalized_docx_to_pipeline(client, name, path):
    seen = {}
    with patch('app.missing_routes4._run_improve_pipeline', side_effect=_fake_pipeline_factory(seen, True)):
        r = client.post('/api/improve', data={'file': (io.BytesIO(_read(path)), name + '.rtf')},
                        content_type='multipart/form-data')
    assert r.status_code == 200
    assert seen['n'] == 'resume.docx' and zipfile.is_zipfile(io.BytesIO(seen['b']))
    # байты архива зависят от времени записи в zip, поэтому сравниваем содержимое документа
    assert _doc_zip(seen['b'], 'word/document.xml') == _doc_zip(normalize_to_docx(_read(path), name + '.rtf'), 'word/document.xml')
    body = r.get_json()
    assert body['original_format'] == 'rtf' and body['has_original_docx'] is True


def test_improve_rtf_creative_goes_through_creative_v2_with_normalized_docx(client):
    seen = {}

    def fake_creative(original_bytes, filename, text, cfg):
        seen.update(n=filename, docx=zipfile.is_zipfile(io.BytesIO(original_bytes)))
        return {'attempted': True, 'acceptable': True, 'status': 'ok', 'improved_resume': 'Creative text',
                'display_text': 'Creative text', 'detected_language': 'English', 'rounds': 1, 'calls': 1}
    client.application.config['CREATIVE_V2_ENABLED'] = True
    with patch('app.creative_bridge.creative_improve', side_effect=fake_creative):
        r = client.post('/api/improve', data={'file': (io.BytesIO(_read(FILES[1][1])), 'designer.rtf'),
                                              'creativity_mode': 'creative'}, content_type='multipart/form-data')
    assert r.status_code == 200 and r.get_json()['engine'] == 'creative_v2'
    assert seen == {'n': 'resume.docx', 'docx': True}
    assert r.get_json()['original_format'] == 'rtf'


# ---------------- Precise: item_ids и экспорт ----------------

@pytest.mark.parametrize('name,path', FILES)
def test_improve_rtf_item_ids_match_normalized_paragraphs_on_export(client, name, path):
    raw = _read(path)
    r = _improve(client, raw, name + '.rtf')
    assert r.status_code == 200
    body = r.get_json()
    assert body['success'] and body['original_format'] == 'rtf' and body['has_original_docx'] is True
    ids = body['item_ids']
    items = _extract_structured(Document(io.BytesIO(normalize_to_docx(raw, name + '.rtf'))))
    assert len(ids) == len(items) and ids == [str(i + 1).zfill(3) for i in range(len(items))]
    exp = _export(client, 'docx', body['improved_resume'], raw, name + '.rtf', ids)
    assert exp.status_code == 200
    out = [i['text'] for i in _extract_structured(Document(io.BytesIO(exp.data)))]
    assert len(out) == len(items)
    if name == 'designer':
        assert any(NEW_WORD in t for t in out) and not any(OLD_WORD in t for t in out)


@pytest.mark.parametrize('route', ROUTES)
@pytest.mark.parametrize('name,path', FILES)
def test_precise_rtf_export_equals_direct_docx_chain(client, name, path, route):
    """Сквозной сценарий страницы: улучшение файлом, затем экспорт с original_file и item_ids.
    Экспорт для .rtf должен быть тем же, что даёт прямая цепочка DOCX над нормализованным файлом."""
    raw = _read(path)
    body = _improve(client, raw, name + '.rtf').get_json()
    ids = body['item_ids']
    exp = _export(client, route, body['improved_resume'], raw, name + '.rtf', ids)
    assert exp.status_code == 200
    direct_docx = _apply_improved_text_to_docx(normalize_to_docx(raw, name + '.rtf'), body['improved_resume'], ids).getvalue()
    if route == 'docx':
        assert _doc_zip(exp.data, 'word/document.xml') == _doc_zip(direct_docx, 'word/document.xml')
    elif route == 'odt':
        assert _doc_zip(exp.data, 'content.xml') == _doc_zip(_b(docx_to_odt.docx_bytes_to_odt(direct_docx)), 'content.xml')
    elif route == 'rtf':
        assert exp.data == _b(docx_to_rtf.docx_bytes_to_rtf(direct_docx))
    else:
        assert exp.data[:4] == b'%PDF'
        pypdf = pytest.importorskip('PyPDF2')
        assert len(pypdf.PdfReader(io.BytesIO(exp.data)).pages) >= 1
    if name == 'designer':
        assert _flat(NEW_WORD) in _flat(_text(route, exp.data))


# ---------------- Creative: экспорт ----------------

@pytest.mark.parametrize('route', ROUTES)
@pytest.mark.parametrize('name,path', FILES)
def test_creative_rtf_export_builds_from_original_layout(client, name, path, route):
    raw = _read(path)
    norm = normalize_to_docx(raw, name + '.rtf')
    items = _extract_structured(Document(io.BytesIO(norm)))
    ctext = '\n'.join(i['text'] for i in items)                      # Creative-текст без меток ###ITEM_
    try:
        direct = build_creative_docx(norm, ctext)
    except Exception:
        pytest.skip('сборщик Creative не принимает этот файл (прежний путь)')
    exp = _export(client, route, ctext, raw, name + '.rtf')
    assert exp.status_code == 200
    if route == 'docx':
        assert _doc_zip(exp.data, 'word/document.xml') == _doc_zip(direct, 'word/document.xml')
    elif route == 'odt':
        assert _doc_zip(exp.data, 'content.xml') == _doc_zip(_b(docx_to_odt.docx_bytes_to_odt(direct)), 'content.xml')
    elif route == 'rtf':
        assert exp.data == _b(docx_to_rtf.docx_bytes_to_rtf(direct))
    else:
        assert exp.data[:4] == b'%PDF'


# ---------------- чтение текста для анализа ----------------

def test_extract_resume_text_reads_hebrew_rtf_correctly():
    from app.utils.resume_text import extract_resume_text
    text = extract_resume_text('hebrew_rtl.rtf', _read(os.path.join(DATA, 'hebrew_rtl.rtf')))
    assert 'יוסי כהן' in text and 'מהנדס תוכנה' in text
    assert 'י?ו?ס?י?' not in text


def test_extract_resume_text_reads_cp1251_and_cp1255_rtf():
    from app.utils.resume_text import extract_resume_text
    t1 = extract_resume_text('cp1251.rtf', _read(os.path.join(EXTRA, 'cp1251.rtf')))
    assert 'Привет, мир' in t1 and 'Москва' in t1
    t2 = extract_resume_text('hebrew_cp1255.rtf', _read(os.path.join(EXTRA, 'hebrew_cp1255.rtf')))
    assert re.search('[\u05d0-\u05ea]{3,}', t2)


def test_extract_resume_text_keeps_tables_in_body_order():
    from app.utils.resume_text import extract_resume_text
    t = extract_resume_text('tabdates.rtf', _read(os.path.join(DATA, 'tabdates.rtf')))
    assert t.strip() and len(t.splitlines()) > 3


@pytest.mark.parametrize('blob', [b'{\\rtf1\\ansi Jane Doe Engineer}', b'Jane Doe plain text', b'\x00\x01\xff' * 10, b''])
def test_extract_resume_text_falls_back_when_not_normalizable(blob):
    from app.utils.resume_text import extract_resume_text
    try:
        r = extract_resume_text('cv.rtf', blob)      # прежнее чтение: строка или прежний ValueError
    except ValueError as e:
        assert 'RTF' in str(e)
    else:
        assert isinstance(r, str)


# ---------------- прежнее поведение ----------------

@pytest.mark.parametrize('ext,expected', [('odt', 'odt'), ('rtf', 'rtf'), ('txt', 'txt'), ('docx', 'docx'), ('pdf', 'pdf'),
                                          ('doc', 'doc')])
def test_original_format_is_explicit_by_extension(client, ext, expected):
    blob = {'odt': _read(os.path.join(DATA, 'ua.odt')), 'txt': b'Jane Doe\nEngineer with many years of experience',
            'rtf': _read(FILES[0][1]), 'pdf': b'%PDF-1.4 fake', 'doc': b'binary-doc',
            'docx': _read(os.path.join(DATA, 'ua.docx'))}[ext]
    with patch('app.missing_routes4._run_improve_pipeline', side_effect=_fake_pipeline_factory({})):
        r = client.post('/api/improve', data={'file': (io.BytesIO(blob), 'cv.' + ext)}, content_type='multipart/form-data')
    assert r.status_code == 200 and r.get_json()['original_format'] == expected


def test_improve_pdf_keeps_old_path(client):
    seen = {}
    blob = b'%PDF-1.4 fake pdf content that is long enough here'
    with patch('app.missing_routes4._run_improve_pipeline', side_effect=_fake_pipeline_factory(seen)):
        r = client.post('/api/improve', data={'file': (io.BytesIO(blob), 'cv.pdf')}, content_type='multipart/form-data')
    assert r.status_code == 200 and seen == {'b': blob, 'n': 'cv.pdf'}
    assert r.get_json()['has_original_docx'] is False


@pytest.mark.parametrize('route', ROUTES)
def test_export_without_original_file_unchanged(client, route):
    exp = _export(client, route, 'Jordan Ellis\nManaged inventory reports')
    assert exp.status_code == 200
    assert _flat('Managed inventory reports') in _flat(_text(route, exp.data))


@pytest.mark.parametrize('route', ROUTES)
def test_pdf_original_gives_previous_text_path(client, route):
    exp = _export(client, route, '###ITEM_001###\nJordan Ellis\n\n###ITEM_002###\nManaged reports', b'%PDF-1.4 fake',
                  'resume.pdf', ['001', '002'])
    assert exp.status_code == 200
    assert _flat('Managed reports') in _flat(_text(route, exp.data))


def test_docx_odt_and_txt_inputs_unchanged(client):
    raw = _read(os.path.join(DATA, 'ua.docx'))
    items = _extract_structured(Document(io.BytesIO(raw)))
    ids = [str(i + 1).zfill(3) for i in range(len(items))]
    text = '\n\n'.join('###ITEM_%s###\n%s' % (ids[i], items[i]['text']) for i in range(len(items)))
    exp = _export(client, 'docx', text, raw, 'ua.docx', ids)
    ref = _apply_improved_text_to_docx(raw, text, ids).getvalue()
    assert _doc_zip(exp.data, 'word/document.xml') == _doc_zip(ref, 'word/document.xml')
    odt = _read(os.path.join(DATA, 'designer.odt'))
    ro = _improve(client, odt, 'designer.odt').get_json()
    assert ro['original_format'] == 'odt' and ro['has_original_docx'] is True
    txt = _read(os.path.join(DATA, 'designer.txt'))
    body = _improve(client, txt, 'designer.txt').get_json()
    assert body['original_format'] == 'txt' and body['has_original_docx'] is True
    exp2 = _export(client, 'docx', body['improved_resume'], txt, 'designer.txt', body['item_ids'])
    d = Document(io.BytesIO(exp2.data))
    assert d.paragraphs[0].alignment is not None and int(d.paragraphs[0].alignment) == 1


# ---------------- не-RTF под видом .rtf ----------------

def _fake_rtf_variants():
    ok = _read(FILES[0][1])
    return {
        'docx_named_rtf': _read(os.path.join(DATA, 'ua.docx')),
        'odt_named_rtf': _read(os.path.join(DATA, 'ua.odt')),
        'txt_named_rtf': b'Jane Doe\nEngineer with a long history of experience in many fields',
        'garbage': b'\x00\x01\x02\xff\xfe' * 10,
        'empty': b'',
        'truncated': ok[:len(ok) // 3],
    }


@pytest.mark.parametrize('route', ROUTES)
@pytest.mark.parametrize('kind', ['docx_named_rtf', 'odt_named_rtf', 'txt_named_rtf', 'garbage', 'empty', 'truncated'])
def test_bad_or_fake_rtf_gives_200_without_error_text_on_export(client, route, kind):
    blob = _fake_rtf_variants()[kind]
    exp = _export(client, route, '###ITEM_001###\nIvan Petrov\n\n###ITEM_002###\nEngineer', blob, 'cv.rtf', ['001', '002'])
    assert exp.status_code == 200
    assert not exp.data.startswith(b'{"') and b'Traceback' not in exp.data[:300]
    assert _flat('Engineer') in _flat(_text(route, exp.data))


@pytest.mark.parametrize('kind', ['docx_named_rtf', 'odt_named_rtf', 'txt_named_rtf', 'garbage'])
def test_improve_fake_rtf_keeps_old_path(client, kind):
    seen = {}
    blob = _fake_rtf_variants()[kind]
    with patch('app.missing_routes4._run_improve_pipeline', side_effect=_fake_pipeline_factory(seen)):
        r = client.post('/api/improve', data={'file': (io.BytesIO(blob), 'cv.rtf')}, content_type='multipart/form-data')
    assert r.status_code == 200 and seen == {'b': blob, 'n': 'cv.rtf'}
    assert r.get_json()['has_original_docx'] is False and r.get_json()['original_format'] == 'rtf'


@pytest.mark.parametrize('kind', ['empty', 'truncated'])
def test_improve_empty_or_truncated_rtf_does_not_leak_errors(client, kind):
    blob = _fake_rtf_variants()[kind]
    with patch('requests.post', side_effect=_fake_groq):
        r = client.post('/api/improve', data={'file': (io.BytesIO(blob), 'cv.rtf')}, content_type='multipart/form-data')
    assert r.status_code in (200, 400)
    assert b'Traceback' not in r.data
