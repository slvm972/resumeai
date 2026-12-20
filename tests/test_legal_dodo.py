"""
Юридические страницы (privacy.html, terms.html, help.html): платёжный провайдер Dodo Payments, Lemon Squeezy не упоминается.
Пути от __file__, файлы читаются побайтово (CRLF). Запуск: python -m pytest tests/test_legal_dodo.py -q
"""
import os

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGES = ['privacy.html', 'terms.html', 'help.html']


def _read(name):
    with open(os.path.join(_ROOT, name), 'rb') as f:
        return f.read().decode('utf-8').replace('\r\n', '\n')


@pytest.mark.parametrize('page', PAGES)
def test_no_lemon_squeezy(page):
    assert 'lemon' not in _read(page).lower()


@pytest.mark.parametrize('page', PAGES)
def test_dodo_payments_is_named(page):
    assert 'Dodo Payments' in _read(page)


def test_terms_keeps_refund_clauses():
    t = _read('terms.html')
    assert 'Refunds: if you have not used any credits since your purchase' in t
    assert 'within 14 days of the purchase date by emailing slvm972@gmail.com' in t
    assert 'Used credits are not refundable' in t
    assert 'Approved refunds are processed through Dodo Payments.' in t


def test_terms_names_dodo_as_merchant_of_record():
    t = _read('terms.html')
    assert 'Payments and receipts are handled by Dodo Payments' in t
    assert 'Merchant of Record' in t


def test_privacy_lists_dodo_as_payment_provider_and_keeps_card_statement():
    p = _read('privacy.html')
    assert 'Dodo Payments (payments)' in p
    assert 'Payments are processed by Dodo Payments' in p and 'we never see your card details' in p


def test_help_points_billing_issues_to_dodo_support():
    h = _read('help.html')
    assert 'contact Dodo Payments support' in h
    assert 'Refunds are described in the <a href="/terms.html">Terms of Service</a>.' in h


@pytest.mark.parametrize('page', ['privacy.html', 'terms.html'])
def test_last_updated_is_december_2026(page):
    assert 'Last updated: December 2026' in _read(page)


@pytest.mark.parametrize('page', PAGES)
def test_pages_keep_crlf(page):
    with open(os.path.join(_ROOT, page), 'rb') as f:
        raw = f.read()
    assert raw.count(b'\r\n') == raw.count(b'\n') > 10
