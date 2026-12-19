# app/services/dodo_webhook.py
"""
Dodo Payments: проверка подписи вебхука (Standard Webhooks) и определение пакета по корзине.
Чистые функции: без Flask и без БД. Маршрут POST /webhooks/dodo (app/routes/webhooks.py) вызывает их,
затем общую функцию app/services/payment_service.record_paid_order.

Подпись: base64(HMAC-SHA256(ключ, "<webhook-id>.<webhook-timestamp>.<сырое тело>")), ключ = base64-декодированная
часть секрета после "whsec_". Заголовки webhook-id / webhook-timestamp / webhook-signature (допустим префикс svix-).
"""
import base64
import binascii
import hashlib
import hmac
import time

TOLERANCE_SECONDS = 300


def _header(lowered, name):
    return lowered.get('webhook-' + name) or lowered.get('svix-' + name)


def verify_signature(raw_body, headers, secret, now=None, tolerance=TOLERANCE_SECONDS):
    """True, если подпись верна и timestamp в пределах tolerance секунд в обе стороны. Исключений наружу нет."""
    try:
        if not secret or not isinstance(secret, str) or not isinstance(raw_body, (bytes, bytearray)):
            return False
        lowered = {str(k).lower(): v for k, v in dict(headers.items()).items()}
        msg_id = _header(lowered, 'id')
        timestamp = _header(lowered, 'timestamp')
        signature_header = _header(lowered, 'signature')
        if not msg_id or not timestamp or not signature_header:
            return False

        ts = int(str(timestamp).strip())
        current = time.time() if now is None else now
        if abs(current - ts) > tolerance:
            return False

        key_text = secret.strip()
        if key_text.startswith('whsec_'):
            key_text = key_text[len('whsec_'):]
        key = base64.b64decode(key_text)
        if not key:
            return False

        signed = ('%s.%s.' % (str(msg_id).strip(), str(timestamp).strip())).encode('utf-8') + bytes(raw_body)
        expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest())

        for token in str(signature_header).split():
            version, sep, sig = token.partition(',')
            if sep and version == 'v1' and hmac.compare_digest(sig.encode('utf-8'), expected):
                return True
        return False
    except Exception:
        return False


def plan_for_dodo_order(product_cart, product_map):
    """
    Имя пакета или None. Пакет есть, только если в корзине ровно одна позиция, quantity равно 1 (или не указано)
    и её product_id есть в карте. Сумма не используется (в total_amount может быть налог).
    product_map: dict из parse_variant_map (app/utils/plans.py): {"pdt_xxx": "credits5", ...}.
    """
    if not isinstance(product_cart, list) or len(product_cart) != 1 or not isinstance(product_map, dict):
        return None
    item = product_cart[0]
    if not isinstance(item, dict):
        return None
    quantity = item.get('quantity')
    if quantity is not None and (isinstance(quantity, bool) or quantity != 1):
        return None
    product_id = item.get('product_id')
    if not isinstance(product_id, str) or not product_id.strip():
        return None
    return product_map.get(product_id.strip())
