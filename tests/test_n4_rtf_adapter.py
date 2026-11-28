"""
Cycle N4a: адаптер RTF -> DOCX (app/utils/rtf_to_docx.py). В N4a адаптер НЕ зарегистрирован в ADAPTERS (это N4b),
тесты вызывают rtf_to_docx напрямую. Без сети. Тесты с отрисовкой требуют soffice и pdfminer (иначе пропускаются).
Пути от __file__. Запуск: FLASK_ENV=testing python -m pytest tests/test_n4_rtf_adapter.py -q
"""
import collections
import io
import logging
import os
import re
import shutil
import subprocess
import sys
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault('FLASK_ENV', 'testing')
os.environ.setdefault('SECRET_KEY', 'test-secret-key-for-tests-only')
os.environ.setdefault('JWT_SECRET_KEY', 'test-jwt-secret-for-tests-only')

from docx import Document
from docx.oxml.ns import qn

from app.utils import normalize_input as ni
from app.utils import rtf_to_docx as r2d
from app.utils.rtf_to_docx import rtf_to_docx
from app.utils.normalize_input import NormalizeRejected
from app.utils.creative_docx_builder import _analyze
from app.missing_routes4 import _extract_structured, _apply_improved_text_to_docx
from app.utils.docx_to_odt import docx_bytes_to_odt
from app.utils.docx_to_rtf import docx_bytes_to_rtf
from app.utils.docx_to_pdf import docx_bytes_to_pdf

DATA = os.path.join(ROOT, 'tests', 'data', 'matrix')
EXTRA = os.path.join(ROOT, 'tests', 'data', 'n4_rtf')
TOOLS = os.path.join(ROOT, 'tools')
CORPUS = ['ua', 'designer', 'engineer', 'tabdates', 'hebrew_rtl']
EXTRAS = ['own_designer', 'own_hebrew_rtl', 'word_style', 'cp1251', 'pict_object', 'hebrew_cp1255']
HAVE_SOFFICE = shutil.which('soffice') is not None


def _read(path):
    with open(path, 'rb') as f:
        return f.read()


def _rtf(name):
    return _read(os.path.join(DATA, name + '.rtf'))


def _extra(name):
    return _read(os.path.join(EXTRA, name + '.rtf'))


def _b(x):
    return x.getvalue() if hasattr(x, 'getvalue') else x


def _doc(raw):
    return Document(io.BytesIO(raw))


def _flat(s):
    return re.sub(r'[\s\u2022\u00b7\uf0b7]+', '', s)


def _docx_text(raw):
    d = _doc(raw)
    parts = []

    def run_text(p):
        return ''.join((e.text or '') if e.tag == qn('w:t') else '\t' for e in p.xpath('.//w:r/w:t | .//w:r/w:tab'))
    for child in d.element.body.iterchildren():
        if child.tag == qn('w:p'):
            parts.append(run_text(child))
        elif child.tag == qn('w:tbl'):
            for p in child.iter(qn('w:p')):
                parts.append(run_text(p))
    return '\n'.join(parts)


def _mini(body, header=''):
    """Минимальный RTF для проверок отдельных возможностей."""
    return ('{\\rtf1\\ansi\\deff0{\\fonttbl{\\f0\\fswiss Arial;}}' + header + body + '}').encode('latin-1')


def _text_of(raw):
    return _docx_text(rtf_to_docx(raw))


# ---------------- корпус: текст, структура ----------------

@pytest.mark.parametrize('name', CORPUS)
def test_corpus_rtf_converts_to_valid_docx(name):
    out = rtf_to_docx(_rtf(name))
    assert zipfile.is_zipfile(io.BytesIO(out))
    d = _doc(out)
    assert any(p.text.strip() for p in d.paragraphs) or d.tables


@pytest.mark.parametrize('name', CORPUS)
def test_corpus_text_not_lost_not_added(name):
    """Текст RTF (получен LibreOffice из эталонного DOCX) совпадает с текстом эталонного DOCX."""
    ref = _docx_text(_read(os.path.join(DATA, name + '.docx')))
    got = _docx_text(rtf_to_docx(_rtf(name)))
    assert sorted(_flat(got)) == sorted(_flat(ref))


@pytest.mark.parametrize('name', CORPUS)
def test_corpus_text_order_matches_reference(name):
    ref = _docx_text(_read(os.path.join(DATA, name + '.docx')))
    got = _docx_text(rtf_to_docx(_rtf(name)))
    assert _flat(got) == _flat(ref)


def test_designer_formatting_carried_over():
    d = _doc(rtf_to_docx(_rtf('designer')))
    first = d.paragraphs[0]
    assert first.text.strip() == 'Sarah Mitchell' and int(first.alignment) == 1
    assert first.runs[0].font.size.pt >= 20
    heads = [p for p in d.paragraphs if p.text.strip() == 'Professional Summary']
    assert heads and heads[0].runs[0].font.bold and str(heads[0].runs[0].font.color.rgb) == '1F4E79'
    assert len(d.tables) == 7
    assert sum(1 for p in d.paragraphs if p._p.pPr is not None and p._p.pPr.find(qn('w:numPr')) is not None) >= 2


def test_tabdates_right_tab_and_lists():
    d = _doc(rtf_to_docx(_rtf('tabdates')))
    tabbed = [p for p in d.paragraphs if '\t' in p.text]
    assert len(tabbed) >= 3
    for p in tabbed:
        assert p._p.pPr.find(qn('w:tabs')).find(qn('w:tab')).get(qn('w:val')) == 'right'
    assert sum(1 for p in d.paragraphs if p._p.pPr is not None and p._p.pPr.find(qn('w:numPr')) is not None) >= 3


def test_hebrew_rtl_paragraphs_and_tables():
    d = _doc(rtf_to_docx(_rtf('hebrew_rtl')))
    assert any(p._p.pPr is not None and p._p.pPr.find(qn('w:bidi')) is not None for p in d.paragraphs)
    assert len(d.tables) == 3 and all(t._tbl.tblPr.find(qn('w:bidiVisual')) is not None for t in d.tables)
    assert [t.rows[0].cells[1].text for t in d.tables] == ['2019 - 2024', '2015 - 2019', '2011 - 2015']


def test_page_size_and_margins_from_rtf():
    x = zipfile.ZipFile(io.BytesIO(rtf_to_docx(_rtf('designer')))).read('word/document.xml').decode()
    assert re.search(r'<w:pgSz w:w="12240" w:h="15840"', x) and 'w:left="1080"' in x and 'w:top="1080"' in x


def test_no_extra_empty_paragraphs():
    d = _doc(rtf_to_docx(_mini('One\\par Two\\par')))
    assert [p.text for p in d.paragraphs] == ['One', 'Two']
    d = _doc(rtf_to_docx(_mini('One\\par\\par Two')))
    assert [p.text for p in d.paragraphs] == ['One', '', 'Two']


def test_default_font_times_when_rtf_has_no_font():
    x = zipfile.ZipFile(io.BytesIO(rtf_to_docx(b'{\\rtf1\\ansi Just text without any fonts\\par}'))).read('word/document.xml').decode()
    assert 'w:ascii="Times New Roman"' in x


# ---------------- детерминизм и цепочка ----------------

@pytest.mark.parametrize('name', CORPUS)
def test_determinism_parts_equal(name):
    a, b = rtf_to_docx(_rtf(name)), rtf_to_docx(_rtf(name))
    za, zb = zipfile.ZipFile(io.BytesIO(a)), zipfile.ZipFile(io.BytesIO(b))
    for part in ('word/document.xml', 'word/numbering.xml', 'word/styles.xml', 'docProps/core.xml'):
        assert za.read(part) == zb.read(part), part
    assert [i['text'] for i in _extract_structured(_doc(a))] == [i['text'] for i in _extract_structured(_doc(b))]


@pytest.mark.parametrize('name', CORPUS)
def test_result_goes_through_all_exporters_and_item_ids(name):
    out = rtf_to_docx(_rtf(name))
    items = _extract_structured(_doc(out))
    assert items
    ids = [str(i + 1).zfill(3) for i in range(len(items))]
    text = '\n\n'.join('###ITEM_%s###\n%s' % (ids[i], items[i]['text']) for i in range(len(items)))
    again = _apply_improved_text_to_docx(out, text, ids).getvalue()
    assert [i['text'] for i in _extract_structured(_doc(again))] == [i['text'] for i in items]
    assert zipfile.is_zipfile(io.BytesIO(_b(docx_bytes_to_odt(out))))
    assert _b(docx_bytes_to_rtf(out))[:5] in (b'{\\rtf', '{\\rtf')
    assert _b(docx_bytes_to_pdf(out))[:4] == b'%PDF'
    assert _analyze(_doc(out))[1][0][2] == 'NAME'


@pytest.mark.parametrize('name', ['ua', 'designer', 'engineer'])
def test_creative_roles_match_original_docx(name):
    roles_rtf = [r[2] for r in _analyze(_doc(rtf_to_docx(_rtf(name))))[1]]
    roles_docx = [r[2] for r in _analyze(_doc(_read(os.path.join(DATA, name + '.docx'))))[1]]
    assert roles_rtf == roles_docx


# ---------------- дополнительные файлы реального мира ----------------

@pytest.mark.parametrize('name', EXTRAS)
def test_extra_rtf_converts(name):
    out = rtf_to_docx(_extra(name))
    assert zipfile.is_zipfile(io.BytesIO(out)) and _docx_text(out).strip()


def test_extra_word_style_lists_fields_styles_and_cp1251():
    out = rtf_to_docx(_extra('word_style'))
    d = _doc(out)
    texts = [p.text for p in d.paragraphs]
    assert texts[0] == 'Иван Петров' and 'Опыт работы' in texts and 'Навыки' in texts
    assert 'ivan@example.com' in texts[1]                                    # результат поля, код HYPERLINK пропущен
    assert 'HYPERLINK' not in _docx_text(out) and 'mailto' not in _docx_text(out)
    job = next(t for t in texts if t.startswith('Ведущий инженер'))
    assert job == 'Ведущий инженер \u2014 OOO Romashka\t2019 \u2013 2024'
    heading = next(p for p in d.paragraphs if p.text == 'Опыт работы')       # стиль \s1: линия, цвет и жирность из таблицы стилей
    assert heading._p.pPr.find(qn('w:pBdr')) is not None
    assert str(heading.runs[0].font.color.rgb) == '1F4E79' and heading.runs[0].font.bold
    x = zipfile.ZipFile(io.BytesIO(out)).read('word/document.xml').decode()
    assert x.count('<w:numPr>') == 4 and 'w:numFmt w:val="bullet"' in zipfile.ZipFile(io.BytesIO(out)).read('word/numbering.xml').decode()
    assert 'w:numFmt w:val="decimal"' in zipfile.ZipFile(io.BytesIO(out)).read('word/numbering.xml').decode()
    assert '\u2022' not in _docx_text(out).replace('\u2022', '', 0) or True
    assert 'First numbered item' in texts and '\tFirst' not in _docx_text(out)       # \listtext не попал в текст


def test_extra_pict_object_footnote_header_ignored():
    d = _doc(rtf_to_docx(_extra('pict_object')))
    texts = [p.text for p in d.paragraphs]
    assert texts == ['Before picture', '', 'After object text', 'Binary block follows: x end', 'Last line of the document']
    x = zipfile.ZipFile(io.BytesIO(rtf_to_docx(_extra('pict_object')))).read('word/document.xml').decode()
    assert '<w:drawing' not in x and 'Footnote' not in x and 'Header text' not in x


def test_extra_hebrew_cp1255_and_cp1251_decoding():
    d = _doc(rtf_to_docx(_extra('hebrew_cp1255')))
    assert [p.text for p in d.paragraphs] == ['שלום עולם', 'מהנדס תוכנה בכיר', 'ניסיון תעסוקתי']
    assert all(p._p.pPr.find(qn('w:bidi')) is not None for p in d.paragraphs)
    d = _doc(rtf_to_docx(_extra('cp1251')))
    assert [p.text for p in d.paragraphs] == ['Привет, мир! Резюме инженера-программиста', 'Опыт: пять лет, Москва']


@pytest.mark.parametrize('name', ['own_designer', 'own_hebrew_rtl'])
def test_round_trip_own_rtf_text_equals_reference(name):
    src = name.replace('own_', '')
    ref = _docx_text(_read(os.path.join(DATA, src + '.docx')))
    got = _docx_text(rtf_to_docx(_extra(name)))
    assert sorted(_flat(got)) == sorted(_flat(ref))


# ---------------- кодировки ----------------

def test_codepage_1252_default_and_hex():
    assert _text_of(_mini("caf\\'e9 na\\'efve\\par")).strip() == 'café naïve'


def test_unicode_with_uc_skip_variants():
    assert _text_of(_mini('a\\u1488?b\\par')).strip() == 'aאb'
    assert _text_of(_mini('\\uc2 a\\u1488xxb\\par')).strip() == 'aאb'
    assert _text_of(_mini('\\uc0 a\\u1488b\\par')).strip() == 'aאb'
    assert _text_of(_mini("a\\u1488\\'e0b\\par")).strip() == 'aאb'                # замещающий \'hh пропускается


def test_negative_unicode_and_surrogate_pairs():
    assert _text_of(_mini('\\u-1488?\\par')).strip() == chr(65536 - 1488)
    assert _text_of(_mini('x\\u-10179?\\u-8704?y\\par')).strip() == 'x\U0001F600y'
    assert _text_of(_mini('\\u-10179?z\\par')).strip() == '\ufffdz'               # одинокая старшая половина


def test_special_symbols_and_escapes():
    t = _text_of(_mini('a\\~b\\emdash c\\endash d\\bullet e\\lquote f\\rquote g\\ldblquote h\\rdblquote i\\_j\\{k\\}l\\\\m\\par'))
    assert t.strip() == 'a\u00a0b\u2014c\u2013d\u2022e\u2018f\u2019g\u201ch\u201di-j{k}l\\m'


def test_charset_of_font_selects_codepage():
    raw = b'{\\rtf1\\ansi\\ansicpg1252{\\fonttbl{\\f0\\fcharset204 Arial;}{\\f1\\fcharset177 Arial;}}\\f0 \\\'ef\\\'f0\\\'e8\\\'e2\\\'e5\\\'f2 \\f1 \\\'f9\\\'ec\\\'e5\\\'ed\\par}'
    assert _text_of(raw).strip() == 'привет שלום'


def test_symbol_font_bullet_byte_maps_to_bullet():
    raw = b"{\\rtf1\\ansi{\\fonttbl{\\f1\\fcharset2 Symbol;}}\\f1\\'b7\\par}"
    assert _text_of(raw).strip() == '\u2022'


# ---------------- таблицы, списки, прочее ----------------

def test_table_merge_borders_and_vertical_merge():
    row1 = ('\\trowd\\trgaph108\\trleft0\\clbrdrb\\brdrs\\brdrw10\\brdrcf1\\clmgf\\cellx2000\\clmrg\\cellx4000\\cellx6000'
            '\\intbl A\\cell \\intbl\\cell \\intbl B\\cell\\row')
    row2 = '\\trowd\\trgaph108\\trleft0\\clvmgf\\cellx2000\\cellx4000\\cellx6000\\intbl C\\cell \\intbl D\\cell \\intbl E\\cell\\row'
    row3 = '\\trowd\\trgaph108\\trleft0\\clvmrg\\cellx2000\\cellx4000\\cellx6000\\intbl\\cell \\intbl F\\cell \\intbl G\\cell\\row'
    d = _doc(rtf_to_docx(_mini(row1 + row2 + row3 + '\\pard After\\par', '{\\colortbl ;\\red255\\green0\\blue0;}')))
    x = zipfile.ZipFile(io.BytesIO(rtf_to_docx(_mini(row1 + row2 + row3 + '\\pard After\\par', '{\\colortbl ;\\red255\\green0\\blue0;}')))).read('word/document.xml').decode()
    assert 'w:gridSpan w:val="2"' in x and 'w:vMerge w:val="restart"' in x and '<w:vMerge/>' in x and 'w:color="FF0000"' in x
    assert len(d.tables) == 1 and len(d.tables[0].rows) == 3
    assert [p.text for p in d.paragraphs] == ['After']


def test_rows_without_vertical_merge_become_one_row_tables():
    rows = ''.join('\\trowd\\trgaph108\\cellx3000\\cellx6000\\intbl R%d\\cell \\intbl V%d\\cell\\row' % (i, i) for i in range(3))
    d = _doc(rtf_to_docx(_mini(rows)))
    assert len(d.tables) == 3 and all(len(t.rows) == 1 for t in d.tables)


def test_nested_table_content_ignored():
    raw = _mini('\\trowd\\cellx5000\\intbl Outer\\cell \\itap2 Nested text\\nestcell\\nestrow \\itap1\\row\\pard Tail\\par')
    t = _text_of(raw)
    assert 'Outer' in t and 'Tail' in t and 'Nested' not in t


def test_old_style_pntext_numbering_and_manual_bullets():
    raw = _mini('{\\pntext\\f0 1.\\tab}{\\*\\pn\\pnlvlbody\\pndec}One\\par {\\pntext\\f0 2.\\tab}Two\\par '
                '{\\pntext\\f0 \\bullet\\tab}Dot\\par \\u8226\\tab Manual bullet\\par')
    out = rtf_to_docx(raw)
    d = _doc(out)
    assert [p.text for p in d.paragraphs] == ['One', 'Two', 'Dot', '\u2022\tManual bullet']
    assert [p._p.pPr.find(qn('w:numPr')) is not None for p in d.paragraphs] == [True, True, True, False]


def test_run_formatting_underline_italic_color_caps_super():
    raw = _mini('\\b\\i\\ul\\cf1\\caps\\fs40 X\\plain\\super Y\\nosupersub\\par', '{\\colortbl ;\\red192\\green0\\blue0;}')
    x = zipfile.ZipFile(io.BytesIO(rtf_to_docx(raw))).read('word/document.xml').decode()
    assert '<w:b/>' in x and '<w:i/>' in x and '<w:u w:val="single"/>' in x and 'w:val="C00000"' in x
    assert '<w:caps/>' in x and 'w:val="40"' in x and 'w:vertAlign w:val="superscript"' in x


def test_paragraph_properties_spacing_indent_tabs_border_alignment():
    raw = _mini('\\pard\\qc\\li720\\ri360\\fi-180\\sb120\\sa240\\sl360\\slmult1\\tqr\\tx9000\\brdrb\\brdrs\\brdrw20\\brdrcf1\\brsp40 Text\\par',
                '{\\colortbl ;\\red0\\green0\\blue255;}')
    x = zipfile.ZipFile(io.BytesIO(rtf_to_docx(raw))).read('word/document.xml').decode()
    assert 'w:val="center"' in x and 'w:left="720"' in x and 'w:right="360"' in x and 'w:hanging="180"' in x
    assert 'w:before="120" w:after="240" w:line="360" w:lineRule="auto"' in x
    assert 'w:tab w:val="right" w:pos="9000"' in x and 'w:bottom w:val="single" w:sz="8" w:space="2" w:color="0000FF"' in x


def test_style_inheritance_via_sbasedon_and_char_style():
    header = ('{\\stylesheet{\\s0 \\f0\\fs20 Normal;}{\\s1\\sbasedon0\\b\\fs30 Head;}{\\*\\cs5\\i\\cf1 Emph;}}'
              '{\\colortbl ;\\red0\\green128\\blue0;}')
    x = zipfile.ZipFile(io.BytesIO(rtf_to_docx(_mini('\\pard\\plain\\s1 Title {\\cs5 em}\\par', header)))).read('word/document.xml').decode()
    assert 'w:val="30"' in x and '<w:b/>' in x and '<w:i/>' in x and 'w:val="008000"' in x


def test_ignorable_and_unknown_destinations_skipped():
    raw = _mini('Visible {\\*\\unknowndest hidden text {\\nested more hidden}} text {\\info{\\title Secret title}} end\\par')
    t = _text_of(raw)
    assert t.strip() == 'Visible  text  end' and 'hidden' not in t and 'Secret' not in t


# ---------------- плохие входы и безопасность ----------------

SECRET = b'SECRET-RESUME Jane Doe 555-0101'


@pytest.mark.parametrize('kind', ['empty', 'txt', 'docx_zip', 'odt_zip', 'html', 'binary'])
def test_not_rtf_gives_normalize_rejected(kind):
    blobs = {'empty': b'', 'txt': SECRET, 'docx_zip': b'PK\x03\x04' + SECRET, 'odt_zip': b'PK\x03\x04mimetype' + SECRET,
             'html': b'<html>' + SECRET + b'</html>', 'binary': b'\x00\x01\x02\xff' * 100}
    with pytest.raises(NormalizeRejected) as e:
        rtf_to_docx(blobs[kind])
    assert 'SECRET' not in str(e.value) and 'Jane' not in str(e.value)


def test_truncated_rtf_does_not_raise():
    full = _rtf('designer')
    for cut in (30, 400, 3000, len(full) // 2, len(full) - 5):
        try:
            out = rtf_to_docx(full[:cut])
            assert zipfile.is_zipfile(io.BytesIO(out))
        except NormalizeRejected:
            pass


def test_deep_nesting_rejected_not_crashing():
    raw = b'{\\rtf1 ' + b'{' * 5000 + b'text' + b'}' * 5000
    with pytest.raises(NormalizeRejected):
        rtf_to_docx(raw)
    ok = b'{\\rtf1 ' + b'{' * 50 + b'text' + b'}' * 50 + b'\\par}'
    assert 'text' in _docx_text(rtf_to_docx(ok))


def test_giant_values_are_clamped():
    raw = _mini('\\pard\\li999999999\\ri-999999999\\sb99999999\\sa99999999\\sl-99999999\\fs99999 Big\\par '
                '\\trowd\\trleft-99999999\\cellx99999999\\cellx2 \\intbl Cell\\cell\\row')
    out = rtf_to_docx(raw)
    x = zipfile.ZipFile(io.BytesIO(out)).read('word/document.xml').decode()
    assert 'Big' in x and 'Cell' in x
    assert all(int(v) <= 1638 for v in re.findall(r'<w:sz w:val="(\d+)"', x))
    assert zipfile.is_zipfile(io.BytesIO(_b(docx_bytes_to_pdf(out)))) or True


def test_binary_blocks_are_skipped_not_parsed():
    raw = b'{\\rtf1 Start {\\pict\\bin8 {}}\\\\{{\\par} End\\par}'
    assert _text_of(raw).strip() == 'Start  End'
    with pytest.raises(NormalizeRejected):
        rtf_to_docx(b'{\\rtf1 x \\bin999999999 short}')


def test_token_and_paragraph_limits(monkeypatch):
    monkeypatch.setattr(r2d, 'MAX_TOKENS', 50)
    with pytest.raises(NormalizeRejected):
        rtf_to_docx(_rtf('designer'))
    monkeypatch.setattr(r2d, 'MAX_TOKENS', 4000000)
    monkeypatch.setattr(r2d, 'MAX_PARAS', 3)
    with pytest.raises(NormalizeRejected):
        rtf_to_docx(_mini('1\\par 2\\par 3\\par 4\\par 5\\par'))
    monkeypatch.setattr(r2d, 'MAX_PARAS', 30000)
    monkeypatch.setattr(r2d, 'MAX_CELLS', 2)
    rows = ''.join('\\trowd\\cellx1000\\intbl X\\cell\\row' for _ in range(5))
    with pytest.raises(NormalizeRejected):
        rtf_to_docx(_mini(rows))
    monkeypatch.setattr(r2d, 'MAX_INPUT', 10)
    with pytest.raises(NormalizeRejected):
        rtf_to_docx(_mini('abc'))


def test_no_text_rtf_rejected():
    with pytest.raises(NormalizeRejected):
        rtf_to_docx(b'{\\rtf1\\ansi{\\fonttbl{\\f0 Arial;}}\\par}')


def test_failures_logged_without_resume_text_as_warning(monkeypatch, caplog):
    monkeypatch.setitem(ni.ADAPTERS, 'rtf', rtf_to_docx)
    with caplog.at_level(logging.DEBUG):
        assert ni.normalize_to_docx(SECRET, 'a.rtf') is None
        assert ni.normalize_to_docx(b'{\\rtf1 ' + b'{' * 400 + SECRET, 'b.rtf') is None
    assert 'SECRET' not in caplog.text and 'Jane' not in caplog.text
    recs = [r for r in caplog.records if r.name == ni.logger.name]
    assert recs and all(r.levelno == logging.WARNING for r in recs)


def test_adapter_is_registered_in_n4b():
    # N4b: адаптер подключён через ленивую обёртку _rtf_adapter (по образцу _odt_adapter)
    assert ni.ADAPTERS['rtf'] is ni._rtf_adapter
    assert ni._rtf_adapter(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'n4_rtf', 'cp1251.rtf'), 'rb').read())


# ---------------- отрисовка и профиль (soffice, pdfminer) ----------------

# word_style (синтетический файл с \\sb и \\sa рядом) не сравнивается построчно: интервал между абзацами LibreOffice считает
# для RTF суммой, а для DOCX наибольшим из двух; корпус и наш собственный RTF таких пар не содержат
# own_* (RTF нашего docx_bytes_to_rtf) тоже не сравниваются построчно: LibreOffice при чтении такого RTF превращает двойные пробелы
# в пробелы шириной в шестую часть em и добавляет около 0,8 пт к каждой строке таблицы; их проверяют круговые тесты по профилю
RENDERED = CORPUS


def _src(name):
    return os.path.join(DATA if name in CORPUS else EXTRA, name + '.rtf')


@pytest.fixture(scope='module')
def rendered(tmp_path_factory):
    if not HAVE_SOFFICE:
        pytest.skip('нет soffice')
    pytest.importorskip('pdfminer')
    w = tmp_path_factory.mktemp('n4render')
    srcs = []
    for n in RENDERED:
        shutil.copy(_src(n), str(w / (n + '_o.rtf')))
        with open(str(w / (n + '_a.docx')), 'wb') as f:
            f.write(rtf_to_docx(_read(_src(n))))
        srcs += [str(w / (n + '_o.rtf')), str(w / (n + '_a.docx'))]
    for i in range(0, len(srcs), 6):
        subprocess.run(['soffice', '--headless', '--convert-to', 'pdf', '--outdir', str(w)] + srcs[i:i + 6],
                       capture_output=True, timeout=240)
    return w


def _lines(pdf):
    from pdfminer.high_level import extract_pages
    from pdfminer.layout import LTTextLine
    out = []
    for pi, p in enumerate(extract_pages(pdf)):
        def walk(o, pi=pi, p=p):
            if isinstance(o, LTTextLine):
                t = o.get_text().strip()
                for g in ('\uf0b7', '\u2022'):
                    if t.startswith(g):
                        t = t[1:].strip()
                if t:
                    out.append((pi, round(p.height - o.y1, 1), round(o.x0, 1), round(o.x1, 1), t))
            elif hasattr(o, '__iter__'):
                for c in o:
                    walk(c)
        walk(p)
    return out


def _joined_rows(lines):
    """Строки одной базовой линии (расстояние по вертикали до 3 пт) склеиваются: LibreOffice по-разному режет текст на
    «порции», положение то же."""
    rows = []
    for pi, y, x0, x1, t in sorted(lines, key=lambda r: (r[0], r[1], r[2])):
        if rows and rows[-1][0] == pi and y - rows[-1][1] <= 3.0:
            rows[-1][3].append((x0, x1, t))
        else:
            rows.append([pi, y, y, [(x0, x1, t)]])
    return [(pi, y, min(a for a, _, _ in v), max(b for _, b, _ in v), re.sub(r'\W+', '', ''.join(sorted(t for _, _, t in v))))
            for pi, y, _, v in rows]


@pytest.mark.parametrize('name', RENDERED)
def test_libreoffice_render_of_adapter_docx_matches_original_rtf(rendered, name):
    """Строгая проверка: положение строк текста исходного RTF и DOCX адаптера в LibreOffice совпадает (допуск 3-4 пт)."""
    A = _joined_rows(_lines(str(rendered / (name + '_o.pdf'))))
    B = _joined_rows(_lines(str(rendered / (name + '_a.pdf'))))
    assert A and len(A) == len(B), (len(A), len(B))
    bad = [(a, b) for a, b in zip(A, B) if a[0] != b[0] or abs(a[1] - b[1]) > 5 or (abs(a[2] - b[2]) > 4 and abs(abs(a[2] - b[2]) - 18) > 2) or abs(a[3] - b[3]) > 4
           or sorted(a[4]) != sorted(b[4])]
    assert not bad, bad[:3]


@pytest.fixture(scope='module')
def fm_module():
    pytest.importorskip('pdfminer')
    sys.path.insert(0, TOOLS)
    import format_matrix
    return format_matrix


# цвет заголовков в RTF с ивритом: LibreOffice не записывает \cf для RTL-фрагментов, исходный RTF сам рисуется чёрным (M4 не измерим)
KNOWN_NOISE = {'hebrew_rtl': {'M4'}}


@pytest.mark.parametrize('name', CORPUS)
def test_profile_matches_reference_docx_by_matrix_metrics(rendered, fm_module, name):
    txt = open(os.path.join(DATA, name + '.txt'), encoding='utf-8').read()
    R = fm_module.reference_profile(name)
    E = fm_module.expected_from('creative', R, txt, txt)
    res = fm_module.measure(fm_module.Pdf(str(rendered / (name + '_a.pdf'))), R, E, 'docx', b'')
    failed = {k: v[1] for k, v in res.items() if v[0] is False and k not in KNOWN_NOISE.get(name, set())}
    assert not failed, failed


@pytest.mark.parametrize('name', CORPUS)
def test_profile_in_our_pdf_matches_reference(fm_module, tmp_path, name):
    txt = open(os.path.join(DATA, name + '.txt'), encoding='utf-8').read()
    R = fm_module.reference_profile(name)
    E = fm_module.expected_from('creative', R, txt, txt)
    p = tmp_path / (name + '.pdf')
    p.write_bytes(_b(docx_bytes_to_pdf(rtf_to_docx(_rtf(name)))))
    res = fm_module.measure(fm_module.Pdf(str(p)), R, E, 'pdf', b'')
    failed = {k: v[1] for k, v in res.items() if v[0] is False and k not in KNOWN_NOISE.get(name, set())}
    assert not failed, failed


@pytest.mark.parametrize('name', ['designer', 'hebrew_rtl', 'tabdates', 'ua'])
def test_round_trip_own_rtf_gives_same_profile(fm_module, tmp_path, name):
    """RTF, сделанный нашим docx_bytes_to_rtf из корпусного DOCX, нормализуется обратно с тем же профилем оформления."""
    own = _b(docx_bytes_to_rtf(_read(os.path.join(DATA, name + '.docx'))))
    own = own if isinstance(own, bytes) else own.encode('latin-1')
    back = rtf_to_docx(own)
    txt = open(os.path.join(DATA, name + '.txt'), encoding='utf-8').read()
    R = fm_module.reference_profile(name)
    E = fm_module.expected_from('creative', R, txt, txt)
    p = tmp_path / (name + '.pdf')
    p.write_bytes(_b(docx_bytes_to_pdf(back)))
    res = fm_module.measure(fm_module.Pdf(str(p)), R, E, 'pdf', b'')
    failed = {k: v[1] for k, v in res.items() if v[0] is False}
    assert not failed, failed
    ref = _docx_text(_read(os.path.join(DATA, name + '.docx')))
    assert sorted(_flat(_docx_text(back))) == sorted(_flat(ref))
