"""
Цикл P8: залогиненному пользователю в ссылки оплаты Dodo подставляется email аккаунта и блокируется поле
(email, disableEmail=true, redirect_url); без входа ссылки базовые. Статические href в HTML не меняются.
Путь от __file__, файл читается побайтово (CRLF). Поведенческий тест идёт в jsdom и пропускается, если нет node или jsdom.
Запуск: python -m pytest tests/test_frontend_buy_email.py -q
"""
import json
import os
import re
import shutil
import subprocess
import tempfile

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_INDEX = os.path.join(_ROOT, 'index.html')
NODE = shutil.which('node')
LINK_10 = 'https://checkout.dodopayments.com/buy/pdt_0Nub83H5N3hZb0pHAoej6?quantity=1'
LINK_30 = 'https://checkout.dodopayments.com/buy/pdt_0Nub8aNTtG8pIBEvYvtVn?quantity=1'
HINT_OUT = 'Tip: sign in first so credits go straight to your account. At checkout, use the same email as your account.'
HINT_IN = 'Credits will be added to your account: '


def _html():
    with open(_INDEX, 'rb') as f:
        return f.read().decode('utf-8').replace('\r\n', '\n')


def _func(name):
    h = _html()
    m = re.search(r'(?:async )?function ' + name + r'\(.*?\n  \}\n', h, re.S)
    assert m, name
    return m.group(0)


def test_update_buy_links_exists_with_required_parts():
    f = _func('updateBuyLinks')
    for part in ('disableEmail=true', 'encodeURIComponent', 'redirect_url', '&email=', 'buyHint', 'data-buy-link',
                 '/dashboard.html', 'baseHref'):
        assert part in f or part in _html(), part
    assert 'id="buyHint"' in _html()
    assert HINT_OUT in _html() and HINT_IN in f


def test_static_hrefs_of_buy_buttons_stay_base_links():
    h = _html()
    hrefs = re.findall(r'<a href="([^"]+)"[^>]*data-buy-link[^>]*>\s*Buy (?:10|30) Credits\s*</a>', h)
    assert hrefs == [LINK_10, LINK_30]
    assert all('email=' not in x and 'disableEmail' not in x for x in hrefs)


@pytest.mark.parametrize('name', ['checkSession', 'doLogin', 'doRegister', 'doLogout'])
def test_update_buy_links_is_called_from(name):
    assert 'updateBuyLinks()' in _func(name)


def test_update_buy_links_called_once_at_page_load():
    h = _html()
    i = h.index('  // Init: check if already logged in')
    assert 'updateBuyLinks();' in h[i:i + 200]


def test_hint_email_is_not_inserted_through_inner_html():
    f = _func('updateBuyLinks')
    assert 'innerHTML' not in f and 'insertAdjacentHTML' not in f and 'hint.textContent' in f
    h = _html()
    for m in re.finditer('buyHint', h):
        assert 'innerHTML' not in h[max(0, m.start() - 80):m.end() + 80]


def test_page_keeps_crlf():
    with open(_INDEX, 'rb') as f:
        raw = f.read()
    assert raw.count(b'\r\n') == raw.count(b'\n') > 2000


# ---------------- поведение в jsdom ----------------

def _jsdom_available():
    if not NODE:
        return False
    r = subprocess.run([NODE, '-e', "require.resolve('jsdom')"], capture_output=True, text=True, timeout=30)
    return r.returncode == 0


JS = r"""
const fs = require('fs');
const { JSDOM } = require('jsdom');
const html = fs.readFileSync(process.argv[2], 'utf8');
const dom = new JSDOM(html, {
  runScripts: 'dangerously', url: 'http://localhost:5000/',
  beforeParse(window) {
    window.fetch = () => Promise.resolve({ ok: true, json: () => Promise.resolve({ success: false }) });
    window.confirm = () => false;
  }
});
const w = dom.window;
const links = () => Array.from(w.document.querySelectorAll('a[data-buy-link]')).map(a => a.getAttribute('href'));
const out = {};
out.initial = links();
out.initialHint = w.document.getElementById('buyHint').textContent;
w.eval('currentUser = {email: "a+b@test.com", name: "A B"}');
w.updateBuyLinks();
out.loggedIn = links();
out.loggedInHint = w.document.getElementById('buyHint').textContent;
w.updateBuyLinks();
out.twice = links();
w.eval('currentUser = {email: "x<b>y@t.com"}');
w.updateBuyLinks();
const hint = w.document.getElementById('buyHint');
out.htmlHintChildren = hint.children.length;
out.htmlHintText = hint.textContent;
w.eval('currentUser = null');
w.updateBuyLinks();
out.loggedOut = links();
out.loggedOutHint = w.document.getElementById('buyHint').textContent;
out.staticAfter = Array.from(w.document.querySelectorAll('a[data-buy-link]')).map(a => a.dataset.baseHref);
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not NODE, reason='node не найден')
def test_links_in_jsdom_with_and_without_user():
    if not _jsdom_available():
        pytest.skip('jsdom не установлен (npm install jsdom): поведенческий тест пропущен')
    with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False, encoding='utf-8') as tmp:
        tmp.write(JS)
    try:
        res = subprocess.run([NODE, tmp.name, _INDEX], capture_output=True, text=True, timeout=60)
    finally:
        os.unlink(tmp.name)
    assert res.returncode == 0, res.stderr[:500]
    out = json.loads(res.stdout.strip().splitlines()[-1])
    base = [LINK_10, LINK_30]
    assert out['initial'] == base and out['initialHint'] == HINT_OUT
    tail = '&email=a%2Bb%40test.com&disableEmail=true&redirect_url=http%3A%2F%2Flocalhost%3A5000%2Fdashboard.html'
    assert out['loggedIn'] == [LINK_10 + tail, LINK_30 + tail]
    assert out['loggedInHint'] == HINT_IN + 'a+b@test.com'
    assert out['twice'] == out['loggedIn']                      # повторный вызов не наращивает параметры
    assert out['htmlHintChildren'] == 0 and out['htmlHintText'] == HINT_IN + 'x<b>y@t.com'
    assert out['loggedOut'] == base and out['loggedOutHint'] == HINT_OUT
    assert out['staticAfter'] == base
