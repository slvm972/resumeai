"""
Privacy и Terms в подвале index.html ведут на настоящие страницы (/privacy.html, /terms.html); копий текстов в окнах
(infoContent) нет, остались только about и contact. Путь от __file__, файл читается побайтово (CRLF).
Запуск: python -m pytest tests/test_frontend_legal_links.py -q
"""
import os
import re

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _raw():
    with open(os.path.join(_ROOT, 'index.html'), 'rb') as f:
        return f.read()


def _html():
    return _raw().decode('utf-8').replace('\r\n', '\n')


def _footer():
    h = _html()
    return h[h.index('<footer'):h.index('</footer>')]


def test_footer_has_plain_links_to_privacy_and_terms():
    f = _footer()
    assert re.search(r'<a href="/privacy\.html">Privacy</a>', f)
    assert re.search(r'<a href="/terms\.html">Terms</a>', f)


def test_legal_links_have_no_onclick_and_no_target_blank():
    for tag in re.findall(r'<a [^>]*href="/(?:privacy|terms)\.html"[^>]*>', _html()):
        assert 'onclick' not in tag and 'target=' not in tag and 'return false' not in tag


def test_no_open_info_modal_for_privacy_or_terms():
    h = _html()
    assert "openInfoModal('privacy')" not in h and "openInfoModal('terms')" not in h
    assert 'openInfoModal("privacy")' not in h and 'openInfoModal("terms")' not in h


def test_info_content_has_only_about_and_contact():
    h = _html()
    info = h[h.index('const infoContent'):h.index('function openInfoModal')]
    assert re.findall(r'^    (\w+): `', info, re.M) == ['about', 'contact']
    assert 'Privacy Policy' not in info and 'Terms of Service' not in info and 'Last updated' not in info


def test_about_and_contact_windows_still_open_from_footer():
    f = _footer()
    assert "onclick=\"openInfoModal('about');return false;\"" in f
    assert "onclick=\"openInfoModal('contact');return false;\"" in f
    assert 'function openInfoModal(key)' in _html()


def test_page_keeps_crlf():
    raw = _raw()
    assert raw.count(b'\r\n') == raw.count(b'\n') > 2000
