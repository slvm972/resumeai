"""
Cycle N5b: страница принимает PDF как файл для улучшения и экспорта (текст кладётся в стандартный шаблон на сервере).
Проверки: 'pdf' в NORMALIZABLE_EXTS, isNormalizableFile и canImproveFromFile (node), node --check скриптов,
баннер Creative для PDF как для TXT (не «сохраняется»), для DOCX/ODT/RTF «сохраняется», заметка о PDF показывается только
для .pdf, CRLF сохранён. Без сети. node через skipif.
Запуск: FLASK_ENV=testing python -m pytest tests/test_n5b_frontend.py -q
"""
import json
import os
import re
import shutil
import subprocess
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX = os.path.join(ROOT, 'index.html')
NODE = shutil.which('node')
needs_node = pytest.mark.skipif(not NODE, reason='node не найден')
NOTE = 'PDF: the text is placed into a standard layout. Keeping the original PDF layout will come in a future version.'


def _raw():
    with open(INDEX, 'rb') as f:
        return f.read()


def _html():
    return _raw().decode('utf-8').replace('\r\n', '\n')


def _run_node(script):
    with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False, encoding='utf-8') as tmp:
        tmp.write(script)
    try:
        res = subprocess.run([NODE, tmp.name], capture_output=True, text=True, timeout=30)
    finally:
        os.unlink(tmp.name)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout.strip().splitlines()[-1])


def _page_functions():
    return re.search(r"const NORMALIZABLE_EXTS = .*?;\n\s*function isNormalizableFile\(f\) \{.*?\n\s*\}\n\s*"
                     r"(?:\s*//[^\n]*\n)*\s*function canImproveFromFile\(f\) \{.*?\n\s*\}\n", _html(), re.S).group(0)


def _note_function():
    return re.search(r"function updatePdfNote\(f\) \{.*?\n  \}\n", _html(), re.S).group(0)


def test_pdf_is_in_the_constant():
    m = re.search(r"const NORMALIZABLE_EXTS = \[(.*?)\];", _html())
    assert m
    assert re.findall(r"'([a-z]+)'", m.group(1)) == ['docx', 'txt', 'odt', 'rtf', 'pdf']


@needs_node
def test_helpers_in_node_pdf_true_doc_false():
    names = ['x.pdf', 'CV.PDF', 'My Resume.Pdf', 'x.doc', 'pdf', '', 'x.pdf.doc', 'x.docx', 'x.odt', 'x.rtf', 'x.txt']
    script = _page_functions() + '\nconst names = %s;\nconst out = {};\nfor (const n of names) out[n] = [isNormalizableFile({name: n}), ' \
        'canImproveFromFile({name: n})];\nout.__null = [isNormalizableFile(null), canImproveFromFile(null)];\n' \
        'console.log(JSON.stringify(out));\n' % json.dumps(names)
    out = _run_node(script)
    for k in ('x.pdf', 'CV.PDF', 'My Resume.Pdf', 'x.docx', 'x.odt', 'x.rtf', 'x.txt'):
        assert out[k] == [True, True], k
    for k in ('x.doc', 'pdf', '', 'x.pdf.doc'):
        assert out[k] == [False, False], k
    assert out['__null'] == [False, False]


@needs_node
def test_all_page_scripts_pass_node_check():
    scripts = re.findall(r'<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>', _html(), re.S)
    assert scripts
    for i, body in enumerate(scripts):
        with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False, encoding='utf-8') as tmp:
            tmp.write(body)
        try:
            res = subprocess.run([NODE, '--check', tmp.name], capture_output=True, text=True, timeout=30)
        finally:
            os.unlink(tmp.name)
        assert res.returncode == 0, 'script %d: %s' % (i, res.stderr[:300])


def test_banner_condition_excludes_txt_and_pdf():
    h = _html()
    assert "const isDocxInput = !!(selectedFile && isNormalizableFile(selectedFile) && !/\\.(txt|pdf)$/i.test(selectedFile.name));" in h
    assert 'A clean default layout is applied in the downloads' in h


@needs_node
def test_banner_text_by_extension_in_node():
    m = re.search(r"const isDocxInput = .*?'Please review the changes below before sending\.';", _html(), re.S)
    assert m
    expr = m.group(0).replace("noticeEl.textContent = ", "const text = ", 1)
    script = _page_functions() + '''
function banner(selectedFile) {
%s
  return text;
}
const out = {};
for (const n of ['a.pdf', 'A.PDF', 'a.docx', 'a.odt', 'a.rtf', 'a.txt']) out[n] = banner({name: n});
console.log(JSON.stringify(out));
''' % expr
    out = _run_node(script)
    for n in ('a.docx', 'a.odt', 'a.rtf'):
        assert 'The layout of your file is kept' in out[n], n
    for n in ('a.pdf', 'A.PDF', 'a.txt'):
        assert 'clean default layout' in out[n] and 'is kept' not in out[n], n


def test_pdf_note_markup_is_hidden_by_default_and_text_is_exact():
    h = _html()
    m = re.search(r'<div id="pdfNote" style="([^"]*)">(.*?)</div>', h, re.S)
    assert m and 'display:none' in m.group(1) and m.group(2) == NOTE
    assert h.index('id="dropZone"') < h.index('id="pdfNote"') < h.index('id="analyzeBtn"')       # под зоной загрузки


@needs_node
def test_pdf_note_shown_for_pdf_and_hidden_for_others_in_node():
    script = '''
const el = {style: {display: 'none'}};
const document = {getElementById: (id) => id === 'pdfNote' ? el : null};
%s
const out = {};
for (const n of ['cv.pdf', 'CV.PDF', 'cv.docx', 'cv.odt', 'cv.rtf', 'cv.txt', 'cv.pdf.docx', 'cv.docx.pdf']) {
  updatePdfNote({name: n}); out[n] = el.style.display;
}
updatePdfNote({name: 'a.pdf'}); updatePdfNote(null); out.reset = el.style.display;
updatePdfNote({name: 'a.pdf'}); updatePdfNote({name: 'a.docx'}); out.switched = el.style.display;
console.log(JSON.stringify(out));
''' % _note_function()
    out = _run_node(script)
    for n in ('cv.pdf', 'CV.PDF', 'cv.docx.pdf'):
        assert out[n] == 'block', n
    for n in ('cv.docx', 'cv.odt', 'cv.rtf', 'cv.txt', 'cv.pdf.docx', 'reset', 'switched'):
        assert out[n] == 'none', n


def test_set_file_calls_note_update_for_valid_and_rejected_files():
    h = _html()
    body = re.search(r"function setFile\(f\) \{.*?\n  \}\n", h, re.S).group(0)
    assert body.count('updatePdfNote(') == 2
    assert body.index('updatePdfNote(null)') < body.index('return;') < body.index('updatePdfNote(f)')


def test_page_keeps_crlf():
    raw = _raw()
    assert raw.count(b'\r\n') == raw.count(b'\n') > 2000
