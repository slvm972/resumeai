"""
Cycle N4b-2: страница (index.html) принимает RTF как файл для улучшения и экспорта.
Проверки: 'rtf' в константе NORMALIZABLE_EXTS, isNormalizableFile и canImproveFromFile (node), node --check скриптов,
баннер Creative для RTF (как для DOCX и ODT), CRLF в index.html. Без сети. node через skipif.
Запуск: FLASK_ENV=testing python -m pytest tests/test_n4b2_frontend.py -q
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


def test_rtf_and_pdf_are_in_the_constant():
    m = re.search(r"const NORMALIZABLE_EXTS = \[(.*?)\];", _html())
    assert m
    exts = re.findall(r"'([a-z]+)'", m.group(1))
    assert exts == ['docx', 'txt', 'odt', 'rtf', 'pdf']      # N5b: pdf добавлен


@needs_node
def test_helpers_in_node_rtf_true_doc_false():
    names = ['x.rtf', 'CV.RTF', 'My Resume.Rtf', 'x.pdf', 'x.doc', 'rtf', '', 'x.rtf.pdf', 'x.pdf.rtf', 'x.docx', 'x.odt', 'x.txt']
    script = _page_functions() + '\nconst names = %s;\nconst out = {};\nfor (const n of names) out[n] = [isNormalizableFile({name: n}), ' \
        'canImproveFromFile({name: n})];\nout.__null = [isNormalizableFile(null), canImproveFromFile(null)];\n' \
        'console.log(JSON.stringify(out));\n' % json.dumps(names)
    out = _run_node(script)
    for k in ('x.rtf', 'CV.RTF', 'My Resume.Rtf', 'x.pdf.rtf', 'x.rtf.pdf', 'x.pdf', 'x.docx', 'x.odt', 'x.txt'):
        assert out[k] == [True, True], k
    for k in ('x.doc', 'rtf', ''):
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


def test_creative_banner_condition_covers_rtf_like_docx_and_odt():
    h = _html()
    # условие isDocxInput: нормализуемый файл, кроме .txt; значит для RTF сработает «layout of your file is kept»
    assert "const isDocxInput = !!(selectedFile && isNormalizableFile(selectedFile) && !/\\.(txt|pdf)$/i.test(selectedFile.name));" in h
    assert 'The layout of your file is kept in the downloads (DOCX, ODT, RTF, PDF)' in h
    assert 'A clean default layout is applied in the downloads' in h          # прежний вариант для TXT


@needs_node
def test_banner_text_by_extension_in_node():
    h = _html()
    m = re.search(r"const isDocxInput = .*?'Please review the changes below before sending\.';", h, re.S)
    assert m
    expr = m.group(0).replace("noticeEl.textContent = ", "const text = ", 1)
    script = _page_functions() + '''
function banner(selectedFile) {
%s
  return text;
}
const out = {};
for (const n of ['a.rtf', 'a.docx', 'a.odt', 'a.txt', 'a.pdf']) out[n] = banner({name: n});
console.log(JSON.stringify(out));
''' % expr
    out = _run_node(script)
    for n in ('a.rtf', 'a.docx', 'a.odt'):
        assert 'The layout of your file is kept' in out[n], n
    assert 'clean default layout' in out['a.txt']
    assert 'clean default layout' in out['a.pdf']      # N5b: PDF как TXT (стандартное оформление)


def test_page_keeps_crlf_and_only_the_constant_changed_in_buttons():
    raw = _raw()
    assert raw.count(b'\r\n') == raw.count(b'\n') > 2000
    assert _html().count('isNormalizableFile(selectedFile)') >= 9              # условия кнопок опираются на ту же константу
