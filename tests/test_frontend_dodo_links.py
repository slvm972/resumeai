"""
Кнопки покупки в index.html ведут на Dodo Payments (тестовый режим); Lemon Squeezy на странице больше нет. Без сети.
При переходе на боевые ссылки меняются ТОЛЬКО константы ниже (и хост: убрать "test.").
Запуск: python -m pytest tests/test_frontend_dodo_links.py -q
"""
import os
import re
from urllib.parse import urlparse

# --- менять здесь при переходе на боевые ссылки (другие pdt_ и хост checkout.dodopayments.com) ---
PRODUCT_10 = 'pdt_0NuRLEdfEug4vwCikjwko'
PRODUCT_30 = 'pdt_0NuRM9VvzXdluxe1D0lCJ'
CHECKOUT_HOST = 'test.checkout.dodopayments.com'
# ---------------------------------------------------------------------------------------------------

ALLOWED_HOSTS = ('test.checkout.dodopayments.com', 'checkout.dodopayments.com')
LINK_10 = 'https://%s/buy/%s?quantity=1' % (CHECKOUT_HOST, PRODUCT_10)
LINK_30 = 'https://%s/buy/%s?quantity=1' % (CHECKOUT_HOST, PRODUCT_30)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _html():
    with open(os.path.join(_ROOT, 'index.html'), 'rb') as f:           # побайтово: файл с CRLF
        return f.read().decode('utf-8').replace('\r\n', '\n')


def _href(label):
    hrefs = re.findall(r'<a href="([^"]+)"[^>]*>\s*' + re.escape(label) + r'\s*</a>', _html())
    assert len(hrefs) == 1, hrefs
    return hrefs[0]


def test_buy_10_credits_links_to_pack_10():
    assert _href('Buy 10 Credits') == LINK_10


def test_buy_30_credits_links_to_pack_30():
    assert _href('Buy 30 Credits') == LINK_30


def test_checkout_hosts_are_dodo():
    for label in ('Buy 10 Credits', 'Buy 30 Credits'):
        u = urlparse(_href(label))
        assert u.scheme == 'https' and u.hostname in ALLOWED_HOSTS and u.path.startswith('/buy/pdt_')
        assert u.query == 'quantity=1'


def test_packs_have_different_products():
    assert _href('Buy 10 Credits') != _href('Buy 30 Credits')


def test_no_lemon_squeezy_left_on_the_page():
    assert 'lemon' not in _html().lower()
    assert '\U0001F34B' not in _html()                                  # эмодзи лимона


def test_footer_says_secured_by_dodo_payments():
    h = _html()
    footer = h[h.index('<footer'):h.index('</footer>')]
    assert re.search(r'<a href="https://dodopayments\.com" target="_blank" rel="noopener">Secured by Dodo Payments</a>', footer)
    assert not re.search(r'[\U0001F300-\U0001FAFF]', footer[footer.index('Secured by') - 80:footer.index('Secured by')])


def test_test_links_comment_is_before_pricing_block():
    h = _html()
    i = h.index('id="pricing"')
    comment_pos = h.rindex('<!--', 0, i)
    assert 'ТЕСТОВЫЕ' in h[comment_pos:i] and 'test.' in h[comment_pos:i]


def test_contact_window_mentions_dodo_payments():
    # P6: окна Privacy и Terms убраны (тексты в privacy.html и terms.html, их проверяет test_legal_dodo.py)
    h = _html()
    info = h[h.index('const infoContent'):h.index('function openInfoModal')]
    assert 'please contact Dodo Payments support directly' in info


def test_page_keeps_crlf():
    with open(os.path.join(_ROOT, 'index.html'), 'rb') as f:
        raw = f.read()
    assert raw.count(b'\r\n') == raw.count(b'\n') > 2000
