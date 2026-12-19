# app/routes/webhooks.py
import hmac
import hashlib
import json
import logging

from flask import Blueprint, request, current_app

from app.services.dodo_webhook import plan_for_dodo_order, verify_signature
from app.services.payment_service import record_paid_order
from app.utils.plans import parse_variant_map, plan_for_order

logger = logging.getLogger(__name__)

webhooks_bp = Blueprint('webhooks', __name__)


@webhooks_bp.route('/lemonsqueezy', methods=['POST'])
def lemonsqueezy_webhook():
    # --- 1. Сырое тело — подпись считается от байт, не от JSON ---
    raw_body = request.get_data()

    # --- 2. Проверка подписи ДО любого парсинга ---
    secret = current_app.config.get('LEMONSQUEEZY_WEBHOOK_SECRET')
    signature = request.headers.get('X-Signature')

    if not secret or not signature:
        return '', 401

    expected_signature = hmac.new(
        secret.encode('utf-8'), raw_body, hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected_signature, signature):
        return '', 401

    # --- 3. Теперь можно парсить JSON ---
    try:
        event = json.loads(raw_body)
    except (ValueError, TypeError):
        return '', 400

    # --- 4. Интересует только оплаченный order_created ---
    event_name = request.headers.get('X-Event-Name')
    attributes = event.get('data', {}).get('attributes', {})

    if event_name != 'order_created' or attributes.get('status') != 'paid':
        # Не наше событие — 200, чтобы Lemon Squeezy не ретраил
        return '', 200

    # --- 5. Извлечение полей ---
    # ДОПУЩЕНИЕ, ТРЕБУЮЩЕЕ ПРОВЕРКИ: по документации Lemon Squeezy поле
    # `total` приходит в минорных единицах (центах), поэтому делим на 100.
    # Свериться на первом реальном тестовом вебхуке после деплоя и поправить
    # здесь, если формат окажется другим.
    external_id = attributes.get('identifier')
    user_email = (attributes.get('user_email') or '').strip().lower()
    total_cents = attributes.get('total', 0)
    amount = round(total_cents / 100, 2)

    if not external_id or not user_email:
        logger.error(
            "Lemon Squeezy webhook: missing identifier or user_email in payload"
        )
        return '', 400

    # --- 5a. Какой пакет куплен (variant_id по карте из конфига, затем точная сумма) ---
    # None = пакет не определён: платёж записывается, кредиты НЕ начисляются
    # (plan_name='unknown' -> credits_for_plan даёт 0 и при регистрации).
    variant_map = parse_variant_map(current_app.config.get('LEMONSQUEEZY_VARIANT_PLANS', ''))
    plan = plan_for_order(attributes, amount, variant_map)

    # --- 6-8. Зачисление: общая функция, не привязанная к провайдеру ---
    result = record_paid_order(
        provider='lemonsqueezy',
        external_id=external_id,
        email=user_email,
        amount=amount,
        currency=attributes.get('currency', 'usd'),
        plan=plan,
    )

    if result == 'error':
        # 500 -> Lemon Squeezy повторит запрос; идемпотентность через
        # external_id защитит от задвоения при повторе.
        return '', 500

    return '', 200


@webhooks_bp.route('/dodo', methods=['POST'])
def dodo_webhook():
    # --- 1. Сырое тело: подпись считается от байт как пришли, JSON не пересобираем ---
    raw_body = request.get_data()

    # --- 2. Подпись (Standard Webhooks) ДО любого разбора ---
    secret = current_app.config.get('DODO_WEBHOOK_SECRET')
    if not secret or not verify_signature(raw_body, request.headers, secret):
        return '', 401

    # --- 3. JSON ---
    try:
        event = json.loads(raw_body)
    except (ValueError, TypeError):
        return '', 400
    if not isinstance(event, dict):
        return '', 400

    # --- 4. Интересует только успешный платёж; refund, dispute и прочее: 200 без записи ---
    if event.get('type') != 'payment.succeeded':
        return '', 200
    data = event.get('data')
    if not isinstance(data, dict):
        return '', 400
    status = data.get('status')
    if status is not None and status != 'succeeded':
        return '', 200

    # --- 5. Поля ---
    payment_id = data.get('payment_id')
    customer = data.get('customer')
    email = customer.get('email') if isinstance(customer, dict) else None
    if not payment_id or not isinstance(payment_id, str) or not email or not isinstance(email, str):
        logger.error("Dodo webhook: missing payment_id or customer.email in payload")   # содержимое письма в лог не пишем
        return '', 400

    total = data.get('total_amount')
    # total_amount в минимальных единицах (центах) и может включать налог: пакет по сумме НЕ определяется.
    amount = round(total / 100, 2) if isinstance(total, (int, float)) and not isinstance(total, bool) else 0.0
    currency = data.get('currency')
    currency = currency.lower() if isinstance(currency, str) and currency.strip() else 'usd'

    # --- 6. Пакет только по product_id (одна позиция, quantity 1, product_id из карты) ---
    product_map = parse_variant_map(current_app.config.get('DODO_PRODUCT_PLANS', ''))
    plan = plan_for_dodo_order(data.get('product_cart'), product_map)

    # --- 7. Зачисление: общая функция, не привязанная к провайдеру ---
    result = record_paid_order(
        provider='dodo',
        external_id=payment_id,
        email=email,
        amount=amount,
        currency=currency,
        plan=plan,
    )
    if result == 'error':
        return '', 500          # провайдер повторит запрос; идемпотентность по payment_id защитит от задвоения
    return '', 200
