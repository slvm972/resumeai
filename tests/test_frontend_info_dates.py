"""
Главная страница (index.html): старых дат "January 2026" и "October 2026" нет. Тексты Privacy и Terms живут только в privacy.html и terms.html (цикл P6).
Путь от __file__, файл читается побайтово (CRLF). Запуск: python -m pytest tests/test_frontend_info_dates.py -q
"""
import os

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _html():
    with open(os.path.join(_ROOT, 'index.html'), 'rb') as f:
        return f.read().decode('utf-8').replace('\r\n', '\n')


def test_old_dates_are_gone_from_the_page():
    h = _html()
    assert 'January 2026' not in h and 'October 2026' not in h


def test_page_keeps_crlf():
    with open(os.path.join(_ROOT, 'index.html'), 'rb') as f:
        raw = f.read()
    assert raw.count(b'\r\n') == raw.count(b'\n') > 2000
