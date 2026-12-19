"""
Цикл P1: зачисление оплаты, не привязанное к провайдеру (app/services/payment_service.record_paid_order).

Проверяет общую функцию (пользователь есть / нет, повтор, неизвестный пакет, ошибка commit, регистр и пробелы в email,
привязка платежа при регистрации для lemonsqueezy и dodo) и то, что маршрут /webhooks/lemonsqueezy ведёт себя как раньше
(401, 400, 200, 500). Без сети, без жёстких путей.

Запуск: python -m pytest tests/test_payment_service.py -q
"""
import hashlib
import hmac
import importlib
import json
import os
import sys
from unittest.mock import patch

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ['FLASK_ENV'] = 'testing'
os.environ.setdefault('SECRET_KEY', 'test-secret-key-for-tests-only')
os.environ.setdefault('JWT_SECRET_KEY', 'test-jwt-secret-for-tests-only')
os.environ.setdefault('GROQ_API_KEY', 'test-groq-key-not-used-mocked-out')

import config as config_module
importlib.reload(config_module)

from app import create_app, db

SECRET = 'test-webhook-secret'


@pytest.fixture
def app_ctx():
    app = create_app('testing')
    app.config['TESTING'] = True
    app.config['LEMONSQUEEZY_WEBHOOK_SECRET'] = SECRET
    with app.app_context():
        yield app


def _register(email):
    from app.services.auth_service import AuthService
    result = AuthService.register(email, 'somepassword123')
    assert result['success'] is True
    return result['user']


def _sub(user):
    db.session.refresh(user)
    return user.get_active_subscription()


def _record(**kw):
    from app.services.payment_service import record_paid_order
    args = dict(provider='lemonsqueezy', external_id='order-1', email='buyer@example.com', amount=9.99,
                currency='usd', plan='credits5')
    args.update(kw)
    return record_paid_order(**args)


def _payments():
    from app.models.payment import Payment
    return Payment.query.order_by(Payment.id).all()


# ---------------- общая функция ----------------

def test_existing_user_gets_credits_and_completed_payment(app_ctx):
    user = _register('buyer@example.com')
    assert _record() == 'ok'
    sub = _sub(user)
    assert sub.credits_granted == 2 + 10 and sub.improvement_credits == 5
    (p,) = _payments()
    assert p.status == 'completed' and p.user_id == user.id and p.provider == 'lemonsqueezy'
    assert p.plan_name == 'credits5' and p.description == 'Lemon Squeezy order' and p.payer_email == 'buyer@example.com'
    assert p.amount == 9.99 and p.currency == 'usd' and p.external_id == 'order-1'


def test_second_package_gives_30_credits(app_ctx):
    user = _register('buyer@example.com')
    assert _record(plan='credits30', amount=24.99) == 'ok'
    sub = _sub(user)
    assert sub.credits_granted == 2 + 30 and sub.improvement_credits == 15


def test_repeat_of_same_external_id_is_duplicate_and_changes_nothing(app_ctx):
    user = _register('buyer@example.com')
    assert _record() == 'ok'
    assert _record() == 'duplicate'
    assert _sub(user).credits_granted == 12 and len(_payments()) == 1


def test_unknown_user_payment_is_unclaimed(app_ctx):
    assert _record(email='nobody@example.com') == 'ok'
    (p,) = _payments()
    assert p.status == 'completed_unclaimed' and p.user_id is None and p.payer_email == 'nobody@example.com'
    assert p.description == 'Lemon Squeezy order (unclaimed, waiting for registration)'


@pytest.mark.parametrize('provider,label', [('lemonsqueezy', 'Lemon Squeezy'), ('dodo', 'Dodo Payments'), ('polar', 'Polar')])
def test_unclaimed_payment_is_claimed_at_registration(app_ctx, provider, label):
    assert _record(provider=provider, email='later@example.com', plan='credits30', amount=24.99) == 'ok'
    (p,) = _payments()
    assert p.status == 'completed_unclaimed' and p.provider == provider
    assert p.description.startswith(label + ' order (unclaimed')
    user = _register('later@example.com')
    sub = _sub(user)
    assert sub.credits_granted == 2 + 30 and sub.improvement_credits == 15
    p = _payments()[0]
    assert p.user_id == user.id and p.status == 'completed' and p.description.endswith('(claimed at registration)')


def test_registration_claims_payments_of_several_providers_once(app_ctx):
    _record(provider='dodo', external_id='d1', email='multi@example.com')
    _record(provider='lemonsqueezy', external_id='l1', email='multi@example.com', plan='credits30')
    user = _register('multi@example.com')
    assert _sub(user).credits_granted == 2 + 10 + 30
    assert all(p.user_id == user.id and p.status == 'completed' for p in _payments())


@pytest.mark.parametrize('plan', [None, 'bogus', '', 5])
def test_unknown_plan_records_payment_without_credits(app_ctx, plan):
    user = _register('buyer@example.com')
    assert _record(plan=plan) == 'ok'
    assert _sub(user).credits_granted == 2 and _sub(user).improvement_credits == 0
    (p,) = _payments()
    assert p.plan_name == 'unknown' and p.status == 'completed'
    assert p.description == 'Lemon Squeezy order - unknown plan: credits NOT applied, needs manual review'


def test_unknown_plan_unclaimed_then_registration_gives_no_credits(app_ctx):
    assert _record(email='later@example.com', plan=None) == 'ok'
    (p,) = _payments()
    assert p.status == 'completed_unclaimed' and p.plan_name == 'unknown'
    assert p.description == ('Lemon Squeezy order (unclaimed, waiting for registration)'
                             ' - unknown plan: credits NOT applied, needs manual review')
    user = _register('later@example.com')
    assert _sub(user).credits_granted == 2
    assert _payments()[0].user_id == user.id


def test_commit_error_gives_error_and_no_payment(app_ctx):
    user = _register('buyer@example.com')
    with patch.object(db.session, 'commit', side_effect=RuntimeError('boom')):
        assert _record() == 'error'
    assert _payments() == []
    assert _sub(user).credits_granted == 2 and _sub(user).improvement_credits == 0
    assert _record() == 'ok'                       # повтор провайдера после ошибки проходит
    assert _sub(user).credits_granted == 12


def test_email_is_compared_lowercase_and_trimmed(app_ctx):
    user = _register('mixed@example.com')
    assert _record(email='  Mixed@Example.COM  ') == 'ok'
    (p,) = _payments()
    assert p.status == 'completed' and p.user_id == user.id and p.payer_email == 'mixed@example.com'
    assert _sub(user).credits_granted == 12


def test_unclaimed_email_with_spaces_and_case_is_claimed_at_registration(app_ctx):
    assert _record(email='  Later@Example.COM ') == 'ok'
    assert _payments()[0].payer_email == 'later@example.com'
    user = _register('LATER@example.com')
    assert _sub(user).credits_granted == 12


def test_currency_defaults_to_usd(app_ctx):
    assert _record(email='nobody@example.com', currency=None) == 'ok'
    assert _payments()[0].currency == 'usd'


def test_provider_constants():
    from app.utils.constants import PAYMENT_PROVIDERS, PROVIDER_LABELS
    assert PAYMENT_PROVIDERS == ('lemonsqueezy', 'dodo', 'polar')
    assert PROVIDER_LABELS == {'lemonsqueezy': 'Lemon Squeezy', 'dodo': 'Dodo Payments', 'polar': 'Polar'}


# ---------------- маршрут Lemon Squeezy: поведение прежнее ----------------

def _post(client, payload, event='order_created', secret=SECRET, sign=True, raw=None):
    body = raw if raw is not None else json.dumps(payload).encode('utf-8')
    headers = {'X-Event-Name': event}
    if sign:
        headers['X-Signature'] = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post('/webhooks/lemonsqueezy', data=body, headers=headers, content_type='application/json')


def _order(identifier='ls-1', email='Buyer@Example.com', total=999, status='paid', variant=None):
    attrs = {'identifier': identifier, 'user_email': email, 'total': total, 'status': status, 'currency': 'usd'}
    if variant is not None:
        attrs['first_order_item'] = {'variant_id': variant}
    return {'data': {'attributes': attrs}}


def test_route_paid_order_credits_user_and_returns_200(app_ctx):
    user = _register('buyer@example.com')
    r = _post(app_ctx.test_client(), _order())
    assert r.status_code == 200
    assert _sub(user).credits_granted == 12
    (p,) = _payments()
    assert p.provider == 'lemonsqueezy' and p.status == 'completed' and p.amount == 9.99


def test_route_second_package_by_amount_and_by_variant_map(app_ctx):
    user = _register('buyer@example.com')
    assert _post(app_ctx.test_client(), _order(identifier='a', total=2499)).status_code == 200
    assert _sub(user).credits_granted == 2 + 30
    app_ctx.config['LEMONSQUEEZY_VARIANT_PLANS'] = '{"777":"credits5"}'
    assert _post(app_ctx.test_client(), _order(identifier='b', total=100, variant=777)).status_code == 200
    assert _sub(user).credits_granted == 2 + 30 + 10


def test_route_repeat_is_200_without_double_credit(app_ctx):
    user = _register('buyer@example.com')
    c = app_ctx.test_client()
    assert _post(c, _order()).status_code == 200
    assert _post(c, _order()).status_code == 200
    assert _sub(user).credits_granted == 12 and len(_payments()) == 1


def test_route_unknown_amount_records_payment_without_credits(app_ctx):
    user = _register('buyer@example.com')
    assert _post(app_ctx.test_client(), _order(total=1234)).status_code == 200
    assert _sub(user).credits_granted == 2 and _payments()[0].plan_name == 'unknown'


def test_route_unclaimed_then_registration_claims(app_ctx):
    assert _post(app_ctx.test_client(), _order(email='later@example.com')).status_code == 200
    assert _payments()[0].status == 'completed_unclaimed'
    user = _register('later@example.com')
    assert _sub(user).credits_granted == 12


def test_route_response_codes_401_400_200(app_ctx):
    c = app_ctx.test_client()
    assert _post(c, _order(), sign=False).status_code == 401                       # нет подписи
    assert _post(c, _order(), secret='wrong').status_code == 401                   # неверная подпись
    app_ctx.config['LEMONSQUEEZY_WEBHOOK_SECRET'] = None
    assert _post(c, _order()).status_code == 401                                   # нет секрета
    app_ctx.config['LEMONSQUEEZY_WEBHOOK_SECRET'] = SECRET
    assert _post(c, None, raw=b'not json').status_code == 400                      # невалидный JSON
    assert _post(c, _order(identifier='')).status_code == 400                      # нет identifier
    assert _post(c, _order(email='')).status_code == 400                           # нет email
    assert _post(c, _order(), event='order_refunded').status_code == 200           # не наше событие
    assert _post(c, _order(status='pending')).status_code == 200                   # не оплачен
    assert _payments() == []


def test_route_returns_500_when_service_reports_error(app_ctx):
    with patch('app.routes.webhooks.record_paid_order', return_value='error') as m:
        r = _post(app_ctx.test_client(), _order())
    assert r.status_code == 500
    assert m.call_args.kwargs['provider'] == 'lemonsqueezy' and m.call_args.kwargs['external_id'] == 'ls-1'
    assert m.call_args.kwargs['email'] == 'buyer@example.com' and m.call_args.kwargs['plan'] == 'credits5'


def test_route_returns_500_on_commit_error_and_retry_succeeds(app_ctx):
    user = _register('buyer@example.com')
    c = app_ctx.test_client()
    with patch.object(db.session, 'commit', side_effect=RuntimeError('boom')):
        assert _post(c, _order()).status_code == 500
    assert _payments() == []
    assert _post(c, _order()).status_code == 200
    assert _sub(user).credits_granted == 12
