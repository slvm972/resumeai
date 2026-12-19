"""
Цикл P2: вебхук Dodo Payments (app/services/dodo_webhook.py и маршрут POST /webhooks/dodo).
Подпись считается в самом тесте по алгоритму Standard Webhooks. Секрет и product_id придуманы для тестов.
Без сети, без жёстких путей.

Запуск: python -m pytest tests/test_dodo_webhook.py -q
"""
import base64
import hashlib
import hmac
import importlib
import json
import os
import sys
import time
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
from app.services.dodo_webhook import plan_for_dodo_order, verify_signature

KEY = b'test-dodo-webhook-key-0123456789'
SECRET = 'whsec_' + base64.b64encode(KEY).decode()
PRODUCT_MAP_JSON = json.dumps({'pdt_test_pack10': 'credits5', 'pdt_test_pack30': 'credits30'})


def sign(body, msg_id='msg_1', ts=None, key=KEY):
    ts = int(time.time()) if ts is None else ts
    signed = ('%s.%s.' % (msg_id, ts)).encode() + body
    sig = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    return msg_id, str(ts), 'v1,' + sig


def headers_for(body, prefix='webhook-', **kw):
    msg_id, ts, sig = sign(body, **kw)
    return {prefix + 'id': msg_id, prefix + 'timestamp': ts, prefix + 'signature': sig}


def payload(payment_id='pay_1', email='Buyer@Example.com', total=999, cart=None, event_type='payment.succeeded',
            status='succeeded', currency='USD'):
    if cart is None:
        cart = [{'product_id': 'pdt_test_pack10', 'quantity': 1}]
    data = {'payment_id': payment_id, 'total_amount': total, 'currency': currency,
            'customer': {'email': email}, 'product_cart': cart}
    if status is not None:
        data['status'] = status
    return {'business_id': 'biz_test', 'type': event_type, 'timestamp': '2026-12-19T10:00:00Z', 'data': data}


# ---------------- юнит-тесты без Flask ----------------

NOW = 1_800_000_000


def _unit_headers(body, ts=NOW, **kw):
    return headers_for(body, ts=ts, **kw)


def test_verify_ok_and_wrong_secret_and_changed_body():
    body = b'{"a": 1}'
    assert verify_signature(body, _unit_headers(body), SECRET, now=NOW) is True
    assert verify_signature(body, _unit_headers(body), 'whsec_' + base64.b64encode(b'other-key').decode(), now=NOW) is False
    assert verify_signature(body + b' ', _unit_headers(body), SECRET, now=NOW) is False


def test_verify_secret_without_prefix_is_plain_base64():
    body = b'{}'
    assert verify_signature(body, _unit_headers(body), base64.b64encode(KEY).decode(), now=NOW) is True


def test_verify_time_window_is_300_seconds_both_ways():
    body = b'{}'
    assert verify_signature(body, _unit_headers(body, ts=NOW - 300), SECRET, now=NOW) is True
    assert verify_signature(body, _unit_headers(body, ts=NOW - 301), SECRET, now=NOW) is False
    assert verify_signature(body, _unit_headers(body, ts=NOW + 300), SECRET, now=NOW) is True
    assert verify_signature(body, _unit_headers(body, ts=NOW + 301), SECRET, now=NOW) is False
    assert verify_signature(body, _unit_headers(body, ts=NOW - 1000), SECRET, now=NOW, tolerance=2000) is True


def test_verify_multiple_signatures_any_v1_is_enough():
    body = b'{}'
    h = _unit_headers(body)
    good = h['webhook-signature']
    h['webhook-signature'] = 'v1,AAAA ' + good
    assert verify_signature(body, h, SECRET, now=NOW) is True
    h['webhook-signature'] = good + ' v1,AAAA'
    assert verify_signature(body, h, SECRET, now=NOW) is True
    h['webhook-signature'] = 'v2,' + good.split(',', 1)[1]           # другая версия подписи не считается
    assert verify_signature(body, h, SECRET, now=NOW) is False


def test_verify_svix_prefix_and_header_case():
    body = b'{}'
    assert verify_signature(body, _unit_headers(body, prefix='svix-'), SECRET, now=NOW) is True
    upper = {k.upper(): v for k, v in _unit_headers(body).items()}
    assert verify_signature(body, upper, SECRET, now=NOW) is True


@pytest.mark.parametrize('mutate', ['no_id', 'no_ts', 'no_sig', 'bad_ts', 'float_ts', 'empty_sig', 'garbage_sig'])
def test_verify_bad_headers_give_false_without_exception(mutate):
    body = b'{}'
    h = _unit_headers(body)
    if mutate == 'no_id':
        del h['webhook-id']
    elif mutate == 'no_ts':
        del h['webhook-timestamp']
    elif mutate == 'no_sig':
        del h['webhook-signature']
    elif mutate == 'bad_ts':
        h['webhook-timestamp'] = 'abc'
    elif mutate == 'float_ts':
        h['webhook-timestamp'] = '1800000000.5'
    elif mutate == 'empty_sig':
        h['webhook-signature'] = ''
    else:
        h['webhook-signature'] = 'v1,\u0434\u0430'
    assert verify_signature(body, h, SECRET, now=NOW) is False


@pytest.mark.parametrize('secret', [None, '', '   ', 'whsec_', 'whsec_!!!not-base64!!!', 123])
def test_verify_bad_secret_gives_false(secret):
    body = b'{}'
    assert verify_signature(body, _unit_headers(body), secret, now=NOW) is False


def test_verify_bad_inputs_never_raise():
    assert verify_signature('not bytes', {}, SECRET, now=NOW) is False
    assert verify_signature(b'{}', None, SECRET, now=NOW) is False
    assert verify_signature(b'{}', {}, SECRET, now=NOW) is False


MAP = {'pdt_a': 'credits5', 'pdt_b': 'credits30'}


@pytest.mark.parametrize('cart,expected', [
    ([{'product_id': 'pdt_a', 'quantity': 1}], 'credits5'),
    ([{'product_id': 'pdt_b'}], 'credits30'),
    ([{'product_id': ' pdt_b ', 'quantity': 1}], 'credits30'),
    ([{'product_id': 'pdt_a', 'quantity': 2}], None),
    ([{'product_id': 'pdt_a', 'quantity': 0}], None),
    ([{'product_id': 'pdt_a', 'quantity': True}], None),
    ([{'product_id': 'pdt_a', 'quantity': 1}, {'product_id': 'pdt_b', 'quantity': 1}], None),
    ([{'product_id': 'pdt_unknown', 'quantity': 1}], None),
    ([{'quantity': 1}], None),
    ([{'product_id': 5}], None),
    (['pdt_a'], None),
    ([], None),
    (None, None),
    ('pdt_a', None),
    ({'product_id': 'pdt_a'}, None),
])
def test_plan_for_dodo_order(cart, expected):
    assert plan_for_dodo_order(cart, MAP) == expected


def test_plan_for_dodo_order_bad_map():
    cart = [{'product_id': 'pdt_a', 'quantity': 1}]
    assert plan_for_dodo_order(cart, {}) is None
    assert plan_for_dodo_order(cart, None) is None


def test_product_map_comes_from_parse_variant_map():
    from app.utils.plans import parse_variant_map
    assert plan_for_dodo_order([{'product_id': 'pdt_test_pack30'}], parse_variant_map(PRODUCT_MAP_JSON)) == 'credits30'
    assert parse_variant_map('{"pdt_x": "no_such_plan"}') == {}


# ---------------- маршрут /webhooks/dodo ----------------

@pytest.fixture
def app_ctx():
    app = create_app('testing')
    app.config['TESTING'] = True
    app.config['DODO_WEBHOOK_SECRET'] = SECRET
    app.config['DODO_PRODUCT_PLANS'] = PRODUCT_MAP_JSON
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


def _payments():
    from app.models.payment import Payment
    return Payment.query.order_by(Payment.id).all()


def _post(app, body_obj=None, raw=None, headers=None, **sign_kw):
    body = raw if raw is not None else json.dumps(body_obj).encode('utf-8')
    h = headers_for(body, **sign_kw) if headers is None else headers
    return app.test_client().post('/webhooks/dodo', data=body, headers=h, content_type='application/json')


def test_valid_signature_credits_user_by_product_map(app_ctx):
    user = _register('buyer@example.com')
    r = _post(app_ctx, payload())
    assert r.status_code == 200 and r.data == b''
    assert _sub(user).credits_granted == 2 + 10 and _sub(user).improvement_credits == 5
    (p,) = _payments()
    assert p.provider == 'dodo' and p.status == 'completed' and p.plan_name == 'credits5'
    assert p.description == 'Dodo Payments order' and p.external_id == 'pay_1' and p.user_id == user.id


def test_second_package_by_product_id(app_ctx):
    user = _register('buyer@example.com')
    r = _post(app_ctx, payload(cart=[{'product_id': 'pdt_test_pack30', 'quantity': 1}], total=2499))
    assert r.status_code == 200
    assert _sub(user).credits_granted == 2 + 30 and _payments()[0].plan_name == 'credits30'


def test_total_amount_999_gives_amount_9_99_and_currency_lowercase(app_ctx):
    _register('buyer@example.com')
    assert _post(app_ctx, payload(total=999, currency='EUR')).status_code == 200
    (p,) = _payments()
    assert p.amount == 9.99 and p.currency == 'eur'


@pytest.mark.parametrize('total', [None, 'abc', True])
def test_non_numeric_total_amount_gives_zero(app_ctx, total):
    _register('buyer@example.com')
    assert _post(app_ctx, payload(total=total)).status_code == 200
    assert _payments()[0].amount == 0.0


def test_currency_defaults_to_usd(app_ctx):
    body = payload()
    del body['data']['currency']
    assert _post(app_ctx, body).status_code == 200
    assert _payments()[0].currency == 'usd'


def test_total_amount_with_tax_still_gets_package_by_product_not_by_amount(app_ctx):
    user = _register('buyer@example.com')
    assert _post(app_ctx, payload(total=1199)).status_code == 200          # 11.99 = 9.99 + налог
    assert _sub(user).credits_granted == 12 and _payments()[0].plan_name == 'credits5'
    assert _post(app_ctx, payload(payment_id='pay_2', total=2499, cart=[{'product_id': 'pdt_unknown'}])).status_code == 200
    p = _payments()[1]
    assert p.plan_name == 'unknown'                                     # сумма 24.99 совпадает с пакетом, но по сумме не определяем
    assert _sub(user).credits_granted == 12


# ----- подпись: 401 -----

def test_wrong_signature_401(app_ctx):
    body = json.dumps(payload()).encode()
    h = headers_for(body)
    h['webhook-signature'] = 'v1,' + base64.b64encode(b'x' * 32).decode()
    assert _post(app_ctx, raw=body, headers=h).status_code == 401
    assert _payments() == []


def test_signature_with_other_secret_401(app_ctx):
    assert _post(app_ctx, payload(), key=b'another-key').status_code == 401


def test_no_headers_401(app_ctx):
    assert _post(app_ctx, payload(), headers={}).status_code == 401


def test_secret_not_configured_401(app_ctx):
    app_ctx.config['DODO_WEBHOOK_SECRET'] = None
    assert _post(app_ctx, payload()).status_code == 401
    app_ctx.config['DODO_WEBHOOK_SECRET'] = ''
    assert _post(app_ctx, payload()).status_code == 401


def test_old_timestamp_401(app_ctx):
    assert _post(app_ctx, payload(), ts=int(time.time()) - 400).status_code == 401


def test_future_timestamp_401(app_ctx):
    assert _post(app_ctx, payload(), ts=int(time.time()) + 400).status_code == 401


def test_body_changed_after_signing_401(app_ctx):
    body = json.dumps(payload()).encode()
    h = headers_for(body)
    assert _post(app_ctx, raw=body + b' ', headers=h).status_code == 401
    assert _payments() == []


def test_two_signatures_only_second_valid_is_accepted(app_ctx):
    _register('buyer@example.com')
    body = json.dumps(payload()).encode()
    h = headers_for(body)
    h['webhook-signature'] = 'v1,' + base64.b64encode(b'y' * 32).decode() + ' ' + h['webhook-signature']
    assert _post(app_ctx, raw=body, headers=h).status_code == 200
    assert len(_payments()) == 1


def test_svix_prefix_is_accepted(app_ctx):
    _register('buyer@example.com')
    body = json.dumps(payload()).encode()
    assert _post(app_ctx, raw=body, headers=headers_for(body, prefix='svix-')).status_code == 200
    assert len(_payments()) == 1


def test_raw_body_bytes_are_used_not_rebuilt_json(app_ctx):
    _register('buyer@example.com')
    body = json.dumps(payload(), indent=3, ensure_ascii=False).encode('utf-8')     # нестандартные пробелы
    assert _post(app_ctx, raw=body).status_code == 200


def test_unsigned_json_error_is_401_not_400(app_ctx):
    assert _post(app_ctx, raw=b'not json', headers={}).status_code == 401


# ----- разбор и события -----

def test_signed_non_json_is_400(app_ctx):
    assert _post(app_ctx, raw=b'not json').status_code == 400
    assert _post(app_ctx, raw=b'[1, 2]').status_code == 400


@pytest.mark.parametrize('event_type,status', [('refund.succeeded', 'succeeded'), ('payment.failed', 'failed'),
                                              ('dispute.opened', None), ('payment.processing', 'processing')])
def test_other_events_are_200_without_record(app_ctx, event_type, status):
    _register('buyer@example.com')
    assert _post(app_ctx, payload(event_type=event_type, status=status)).status_code == 200
    assert _payments() == []


def test_payment_succeeded_with_non_succeeded_status_is_200_without_record(app_ctx):
    _register('buyer@example.com')
    assert _post(app_ctx, payload(status='failed')).status_code == 200
    assert _payments() == []


def test_missing_status_is_accepted(app_ctx):
    _register('buyer@example.com')
    assert _post(app_ctx, payload(status=None)).status_code == 200
    assert len(_payments()) == 1


@pytest.mark.parametrize('mutate', ['no_payment_id', 'empty_payment_id', 'no_email', 'empty_email', 'no_customer', 'no_data'])
def test_missing_payment_id_or_email_is_400(app_ctx, mutate):
    body = payload()
    if mutate == 'no_payment_id':
        del body['data']['payment_id']
    elif mutate == 'empty_payment_id':
        body['data']['payment_id'] = ''
    elif mutate == 'no_email':
        del body['data']['customer']['email']
    elif mutate == 'empty_email':
        body['data']['customer']['email'] = ''
    elif mutate == 'no_customer':
        del body['data']['customer']
    else:
        del body['data']
    assert _post(app_ctx, body).status_code == 400
    assert _payments() == []


def test_400_log_does_not_contain_the_email(app_ctx, caplog):
    body = payload(email='secret.person@example.com')
    del body['data']['payment_id']
    with caplog.at_level('ERROR'):
        assert _post(app_ctx, body).status_code == 400
    assert 'secret.person' not in caplog.text


# ----- записи -----

def test_repeat_of_same_payment_id_is_200_and_credits_not_doubled(app_ctx):
    user = _register('buyer@example.com')
    assert _post(app_ctx, payload()).status_code == 200
    assert _post(app_ctx, payload(), msg_id='msg_2').status_code == 200
    assert _sub(user).credits_granted == 12 and len(_payments()) == 1


def test_unknown_product_id_records_payment_without_credits(app_ctx):
    user = _register('buyer@example.com')
    assert _post(app_ctx, payload(cart=[{'product_id': 'pdt_unknown', 'quantity': 1}])).status_code == 200
    assert _sub(user).credits_granted == 2
    (p,) = _payments()
    assert p.plan_name == 'unknown' and 'needs manual review' in p.description


@pytest.mark.parametrize('cart', [
    [{'product_id': 'pdt_test_pack10', 'quantity': 2}],
    [{'product_id': 'pdt_test_pack10', 'quantity': 1}, {'product_id': 'pdt_test_pack30', 'quantity': 1}],
    [], None,
])
def test_quantity_two_or_two_items_or_no_cart_gives_no_credits(app_ctx, cart):
    user = _register('buyer@example.com')
    body = payload(cart=cart if cart is not None else [])
    if cart is None:
        del body['data']['product_cart']
    assert _post(app_ctx, body).status_code == 200
    assert _sub(user).credits_granted == 2
    (p,) = _payments()
    assert p.plan_name == 'unknown'


def test_email_case_and_spaces_are_normalized(app_ctx):
    user = _register('mixed@example.com')
    assert _post(app_ctx, payload(email='  Mixed@Example.COM  ')).status_code == 200
    (p,) = _payments()
    assert p.payer_email == 'mixed@example.com' and p.user_id == user.id and p.status == 'completed'
    assert _sub(user).credits_granted == 12


def test_unregistered_user_is_unclaimed_then_registration_claims_credits(app_ctx):
    assert _post(app_ctx, payload(email='Later@Example.com', cart=[{'product_id': 'pdt_test_pack30'}], total=2499)).status_code == 200
    (p,) = _payments()
    assert p.status == 'completed_unclaimed' and p.user_id is None and p.provider == 'dodo'
    user = _register('later@example.com')
    assert _sub(user).credits_granted == 2 + 30
    p = _payments()[0]
    assert p.user_id == user.id and p.status == 'completed' and p.description.endswith('(claimed at registration)')


def test_service_error_gives_500(app_ctx):
    with patch('app.routes.webhooks.record_paid_order', return_value='error') as m:
        assert _post(app_ctx, payload()).status_code == 500
    kw = m.call_args.kwargs
    assert kw['provider'] == 'dodo' and kw['external_id'] == 'pay_1' and kw['email'] == 'Buyer@Example.com'
    assert kw['plan'] == 'credits5' and kw['amount'] == 9.99 and kw['currency'] == 'usd'


def test_commit_error_gives_500_and_retry_succeeds(app_ctx):
    user = _register('buyer@example.com')
    with patch.object(db.session, 'commit', side_effect=RuntimeError('boom')):
        assert _post(app_ctx, payload()).status_code == 500
    assert _payments() == []
    assert _post(app_ctx, payload(), msg_id='msg_retry').status_code == 200
    assert _sub(user).credits_granted == 12


def test_lemonsqueezy_route_is_not_affected(app_ctx):
    """Маршрут Lemon Squeezy по-прежнему требует свою подпись и не принимает подпись Dodo."""
    body = json.dumps(payload()).encode()
    r = app_ctx.test_client().post('/webhooks/lemonsqueezy', data=body, headers=headers_for(body),
                                   content_type='application/json')
    assert r.status_code == 401
