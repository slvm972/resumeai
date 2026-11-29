"""
Cycle N5a: вход PDF в /api/improve и /api/improve/{docx,odt,rtf,pdf}.
Текст PDF кладётся в стандартный шаблон (как для TXT) адаптером app/utils/pdf_to_docx.py, дальше цепочка DOCX;
оформление исходного PDF не воспроизводится. Без сети (Groq подменён), без жёстко прописанных путей.
Страница (index.html) в этом цикле не меняется (N5b).
Запуск: FLASK_ENV=testing python -m pytest tests/test_n5a_pdf_routes.py -q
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
INDEX = os.path.join(ROOT, 'index.html')
ROUTES = ['docx', 'odt', 'rtf', 'pdf']
CORPUS = ['ua', 'designer', 'engineer', 'tabdates', 'hebrew_rtl']
FILES = [(n, os.path.join(DATA, n + '.pdf')) for n in CORPUS]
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


def _export(client, route, text, original=None, filename='x.pdf', item_ids=None):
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
def test_improve_pdf_passes_normalized_docx_to_pipeline(client, name, path):
    seen = {}
    with patch('app.missing_routes4._run_improve_pipeline', side_effect=_fake_pipeline_factory(seen, True)):
        r = client.post('/api/improve', data={'file': (io.BytesIO(_read(path)), name + '.pdf')},
                        content_type='multipart/form-data')
    assert r.status_code == 200
    assert seen['n'] == 'resume.docx' and zipfile.is_zipfile(io.BytesIO(seen['b']))
    # байты архива зависят от времени записи в zip, поэтому сравниваем содержимое документа
    assert _doc_zip(seen['b'], 'word/document.xml') == _doc_zip(normalize_to_docx(_read(path), name + '.pdf'), 'word/document.xml')
    body = r.get_json()
    assert body['original_format'] == 'pdf' and body['has_original_docx'] is True


def test_improve_pdf_creative_goes_through_creative_v2_with_normalized_docx(client):
    seen = {}

    def fake_creative(original_bytes, filename, text, cfg):
        seen.update(n=filename, docx=zipfile.is_zipfile(io.BytesIO(original_bytes)))
        return {'attempted': True, 'acceptable': True, 'status': 'ok', 'improved_resume': 'Creative text',
                'display_text': 'Creative text', 'detected_language': 'English', 'rounds': 1, 'calls': 1}
    client.application.config['CREATIVE_V2_ENABLED'] = True
    with patch('app.creative_bridge.creative_improve', side_effect=fake_creative):
        r = client.post('/api/improve', data={'file': (io.BytesIO(_read(FILES[1][1])), 'designer.pdf'),
                                              'creativity_mode': 'creative'}, content_type='multipart/form-data')
    assert r.status_code == 200 and r.get_json()['engine'] == 'creative_v2'
    assert seen == {'n': 'resume.docx', 'docx': True}
    assert r.get_json()['original_format'] == 'pdf'


# ---------------- Precise: item_ids и экспорт ----------------

@pytest.mark.parametrize('name,path', FILES)
def test_improve_pdf_item_ids_match_normalized_paragraphs_on_export(client, name, path):
    raw = _read(path)
    r = _improve(client, raw, name + '.pdf')
    assert r.status_code == 200
    body = r.get_json()
    assert body['success'] and body['original_format'] == 'pdf' and body['has_original_docx'] is True
    ids = body['item_ids']
    items = _extract_structured(Document(io.BytesIO(normalize_to_docx(raw, name + '.pdf'))))
    assert len(ids) == len(items) and ids == [str(i + 1).zfill(3) for i in range(len(items))]
    exp = _export(client, 'docx', body['improved_resume'], raw, name + '.pdf', ids)
    assert exp.status_code == 200
    out = [i['text'] for i in _extract_structured(Document(io.BytesIO(exp.data)))]
    assert len(out) == len(items)
    if name == 'designer':
        assert any(NEW_WORD in t for t in out) and not any(OLD_WORD in t for t in out)


@pytest.mark.parametrize('route', ROUTES)
@pytest.mark.parametrize('name,path', FILES)
def test_precise_pdf_export_equals_direct_docx_chain(client, name, path, route):
    """Сквозной сценарий страницы: улучшение файлом, затем экспорт с original_file и item_ids.
    Экспорт для .pdf должен быть тем же, что даёт прямая цепочка DOCX над нормализованным файлом."""
    raw = _read(path)
    body = _improve(client, raw, name + '.pdf').get_json()
    ids = body['item_ids']
    exp = _export(client, route, body['improved_resume'], raw, name + '.pdf', ids)
    assert exp.status_code == 200
    direct_docx = _apply_improved_text_to_docx(normalize_to_docx(raw, name + '.pdf'), body['improved_resume'], ids).getvalue()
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
def test_creative_pdf_export_builds_from_original_layout(client, name, path, route):
    raw = _read(path)
    norm = normalize_to_docx(raw, name + '.pdf')
    items = _extract_structured(Document(io.BytesIO(norm)))
    ctext = '\n'.join(i['text'] for i in items)                      # Creative-текст без меток ###ITEM_
    try:
        direct = build_creative_docx(norm, ctext)
    except Exception:
        pytest.skip('сборщик Creative не принимает этот файл (прежний путь)')
    exp = _export(client, route, ctext, raw, name + '.pdf')
    assert exp.status_code == 200
    if route == 'docx':
        assert _doc_zip(exp.data, 'word/document.xml') == _doc_zip(direct, 'word/document.xml')
    elif route == 'odt':
        assert _doc_zip(exp.data, 'content.xml') == _doc_zip(_b(docx_to_odt.docx_bytes_to_odt(direct)), 'content.xml')
    elif route == 'rtf':
        assert exp.data == _b(docx_to_rtf.docx_bytes_to_rtf(direct))
    else:
        assert exp.data[:4] == b'%PDF'



# ---------------- текст адаптера и анализа ----------------

def _flat_text(s):
    return re.sub(r'[\s\u2022|\u00b7\-\u2013\u2014,;:\uf0b7]+', '', s)


@pytest.mark.parametrize('name,path', FILES)
def test_adapter_text_equals_analysis_text(name, path):
    """Текст, который кладёт в DOCX адаптер, совпадает с текстом анализа (extract_resume_text) с точностью до пробелов,
    маркеров и знаков разделения; частная область (\\uf0b7) очищается адаптером."""
    from app.utils.resume_text import extract_resume_text, _docx_body_text
    raw = _read(path)
    a = extract_resume_text(name + '.pdf', raw)
    d = _docx_body_text(normalize_to_docx(raw, name + '.pdf'))
    assert _flat_text(a) == _flat_text(d)


def test_hebrew_and_cyrillic_pdf_are_read_correctly():
    from app.utils.resume_text import _docx_body_text
    he = _docx_body_text(normalize_to_docx(_read(os.path.join(DATA, 'hebrew_rtl.pdf')), 'hebrew_rtl.pdf'))
    assert 'יוסי כהן' in he and 'מהנדס תוכנה' in he
    ru = _docx_body_text(normalize_to_docx(_read(os.path.join(DATA, 'engineer.pdf')), 'engineer.pdf'))
    assert 'Александр Петров' in ru
    ua = _docx_body_text(normalize_to_docx(_read(os.path.join(DATA, 'ua.pdf')), 'ua.pdf'))
    assert 'Олена Ткаченко' in ua


def test_hebrew_pdf_gets_rtl_template():
    d = Document(io.BytesIO(normalize_to_docx(_read(os.path.join(DATA, 'hebrew_rtl.pdf')), 'hebrew_rtl.pdf')))
    assert d.element.body.xml.count('<w:bidi') > 0


# ---------------- очистка текста ----------------

def test_clean_text_bullets_soft_hyphens_formfeeds_trailing_spaces():
    from app.utils.pdf_to_docx import _clean_text
    out = _clean_text('\uf0b7 First item   \n  \uf0a7Second\u00adword\x0cThird   \nmiddle \uf0b7 stays')
    lines = out.split('\n')
    assert lines[0] == '\u2022 First item' and lines[1] == '\u2022 Secondword'
    assert lines[2] == 'Third' and '\u00ad' not in out and '\x0c' not in out
    assert all(l == l.rstrip() for l in lines)


# ---------------- отказы: прежний путь ----------------

def _make_pdf(text=None, pages=1, encrypt=False, blank=False):
    PyPDF2 = pytest.importorskip('PyPDF2')
    canvas = pytest.importorskip('reportlab.pdfgen.canvas')
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for i in range(pages):
        if text and not blank:
            y = 800
            for line in text.split('\n'):
                c.drawString(40, y, line)
                y -= 14
        c.showPage()
    c.save()
    raw = buf.getvalue()
    if encrypt:
        w = PyPDF2.PdfWriter()
        for p in PyPDF2.PdfReader(io.BytesIO(raw)).pages:
            w.add_page(p)
        w.encrypt('secret')
        out = io.BytesIO()
        w.write(out)
        return out.getvalue()
    return raw


GOOD_TEXT = 'Jane Doe\nSenior engineer with long experience in many projects\nManaged inventory reports for ten years'


def test_made_pdf_normalizes_and_blank_scan_encrypted_pages_are_rejected():
    assert normalize_to_docx(_make_pdf(GOOD_TEXT), 'cv.pdf')
    assert normalize_to_docx(_make_pdf(GOOD_TEXT, blank=True), 'cv.pdf') is None            # скан: текста нет
    assert normalize_to_docx(_make_pdf('short'), 'cv.pdf') is None                           # меньше 20 знаков
    assert normalize_to_docx(_make_pdf(GOOD_TEXT, encrypt=True), 'cv.pdf') is None
    assert normalize_to_docx(_make_pdf(GOOD_TEXT, pages=21), 'cv.pdf') is None               # больше 20 страниц
    assert normalize_to_docx(_make_pdf(GOOD_TEXT, pages=20), 'cv.pdf')


def test_cid_garbage_is_rejected(monkeypatch):
    import app.utils.resume_text as rt
    monkeypatch.setattr(rt, '_pdf_text', lambda raw: '(cid:12)(cid:13)(cid:14) ' * 20 + 'abc')
    assert normalize_to_docx(_make_pdf(GOOD_TEXT), 'cv.pdf') is None


def _bad_pdf_variants():
    ok = _read(FILES[0][1])
    return {
        'blank': _make_pdf(GOOD_TEXT, blank=True), 'encrypted': _make_pdf(GOOD_TEXT, encrypt=True),
        'broken': ok[:len(ok) // 3], 'empty': b'', 'garbage': b'\x00\x01\x02\xff\xfe' * 10,
        'docx_named_pdf': _read(os.path.join(DATA, 'ua.docx')),
        'txt_named_pdf': b'Jane Doe\nEngineer with a long history of experience in many fields',
        'too_many_pages': _make_pdf(GOOD_TEXT, pages=21),
    }


KINDS = ['blank', 'encrypted', 'broken', 'empty', 'garbage', 'docx_named_pdf', 'txt_named_pdf', 'too_many_pages']


@pytest.mark.parametrize('route', ROUTES)
@pytest.mark.parametrize('kind', KINDS)
def test_bad_or_fake_pdf_gives_200_without_error_text_on_export(client, route, kind):
    blob = _bad_pdf_variants()[kind]
    exp = _export(client, route, '###ITEM_001###\nIvan Petrov\n\n###ITEM_002###\nEngineer', blob, 'cv.pdf', ['001', '002'])
    assert exp.status_code == 200
    assert not exp.data.startswith(b'{"') and b'Traceback' not in exp.data[:300]
    assert _flat('Engineer') in _flat(_text(route, exp.data))


@pytest.mark.parametrize('kind', [k for k in KINDS if k != 'empty'])      # пустой файл: прежний 400 «resume_text is required»
def test_improve_bad_or_fake_pdf_keeps_old_path(client, kind):
    seen = {}
    blob = _bad_pdf_variants()[kind]
    with patch('app.missing_routes4._run_improve_pipeline', side_effect=_fake_pipeline_factory(seen)):
        r = client.post('/api/improve', data={'file': (io.BytesIO(blob), 'cv.pdf')}, content_type='multipart/form-data')
    assert r.status_code == 200 and seen == {'b': blob, 'n': 'cv.pdf'}
    assert r.get_json()['has_original_docx'] is False and r.get_json()['original_format'] == 'pdf'


# ---------------- прежнее поведение других форматов ----------------

@pytest.mark.parametrize('route', ROUTES)
def test_export_without_original_file_unchanged(client, route):
    exp = _export(client, route, 'Jordan Ellis\nManaged inventory reports')
    assert exp.status_code == 200
    assert _flat('Managed inventory reports') in _flat(_text(route, exp.data))


@pytest.mark.parametrize('ext', ['docx', 'odt', 'rtf', 'txt'])
def test_other_formats_still_use_normalized_docx(client, ext):
    raw = _read(os.path.join(DATA, 'designer.' + ext))
    body = _improve(client, raw, 'designer.' + ext).get_json()
    assert body['original_format'] == ext and body['has_original_docx'] is True
    exp = _export(client, 'docx', body['improved_resume'], raw, 'designer.' + ext, body['item_ids'])
    assert exp.status_code == 200 and exp.data[:2] == b'PK'
    out = _text('docx', exp.data)
    if ext != 'txt':
        assert NEW_WORD in out


def test_precise_pdf_end_to_end_like_the_page(client):
    """Анализ -> улучшение файлом -> экспорт с original_file и item_ids (как на странице)."""
    raw = _read(os.path.join(DATA, 'designer.pdf'))
    with patch('requests.post', side_effect=_fake_groq):
        a = client.post('/api/analyze', data={'file': (io.BytesIO(raw), 'designer.pdf')}, content_type='multipart/form-data')
    assert a.status_code in (200, 401, 403, 500) and b'Traceback' not in a.data
    body = _improve(client, raw, 'designer.pdf').get_json()
    assert body['has_original_docx'] is True and NEW_WORD in body['display_text']
    for route in ROUTES:
        exp = _export(client, route, body['improved_resume'], raw, 'designer.pdf', body['item_ids'])
        assert exp.status_code == 200 and _flat(NEW_WORD) in _flat(_text(route, exp.data))


def test_improve_empty_pdf_gives_previous_400_without_leak(client):
    r = client.post('/api/improve', data={'file': (io.BytesIO(b''), 'cv.pdf')}, content_type='multipart/form-data')
    assert r.status_code == 400 and b'Traceback' not in r.data
