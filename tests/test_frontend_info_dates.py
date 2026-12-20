"""
Окна Privacy и Terms на главной странице (index.html, объект infoContent): дата "Last updated: December 2026".
Путь от __file__, файл читается побайтово (CRLF). Запуск: python -m pytest tests/test_frontend_info_dates.py -q
"""
import os
import re

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _html():
    with open(os.path.join(_ROOT, 'index.html'), 'rb') as f:
        return f.read().decode('utf-8').replace('\r\n', '\n')


def _window(key):
    h = _html()
    info = h[h.index('const infoContent'):h.index('function openInfoModal')]
    return re.search(key + r': `(.*?)`', info, re.S).group(1)


def test_privacy_window_date_is_december_2026():
    assert 'Last updated: December 2026' in _window('privacy')


def test_terms_window_date_is_december_2026():
    assert 'Last updated: December 2026' in _window('terms')


def test_old_dates_are_gone_from_the_page():
    h = _html()
    assert 'January 2026' not in h and 'October 2026' not in h


def test_page_keeps_crlf():
    with open(os.path.join(_ROOT, 'index.html'), 'rb') as f:
        raw = f.read()
    assert raw.count(b'\r\n') == raw.count(b'\n') == 2214
