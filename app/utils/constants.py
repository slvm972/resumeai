# app/utils/constants.py

# Планы подписки
PLAN_FREE = 'free'
PLAN_CREDITS_30 = 'credits30'  # второй разовый пакет: 30 кредитов за $24.99 (тоже НЕ подписка)
PLAN_CREDITS = 'credits5'  # разовая покупка (НЕ подписка). Имя 'credits5' — исторически
# сложившееся (не переименовывать: уже записано как plan_name в проде для существующих
# пользователей), реально означает пакет из 10 Improve-кредитов — см. credits_per_purchase ниже.

SUBSCRIPTION_PLANS = {
    PLAN_FREE: {
        'display_name': 'Free',
        'price_usd': 0,
        'analysis_quota': 2,
        'improvement_quota': 0,
        'custom_api_key': False,
        'features': ['2 free credits — use for analyses and improvements', 'Basic feedback', 'Server API key'],
    },
    PLAN_CREDITS: {
        'display_name': 'Improve Pack',
        'price_usd': 9.99,
        'billing_type': 'one_time',       # маркер: не подписка, без автопродления
        'credits_per_purchase': 10,       # сколько кредитов единого пула добавляет одна покупка
        'analysis_quota': -1,             # безлимит
        'improvement_quota': 0,           # поле читает /subscription/plans (без него был KeyError)
        'custom_api_key': False,
        'features': [
            '10 credits per purchase — use for analyses and improvements',
            'Credits never expire, stack with each purchase',
            'One-time payment — no subscription, no auto-renewal',
        ],
    },
    PLAN_CREDITS_30: {
        'display_name': 'Improve Pack 30',
        'price_usd': 24.99,
        'billing_type': 'one_time',       # маркер: не подписка, без автопродления
        'credits_per_purchase': 30,       # сколько кредитов единого пула добавляет одна покупка
        'analysis_quota': -1,             # безлимит
        'improvement_quota': 0,
        'custom_api_key': False,
        'features': [
            '30 credits per purchase — use for analyses and improvements',
            'Credits never expire, stack with each purchase',
            'One-time payment — no subscription, no auto-renewal',
        ],
    },
}

# Платёжные провайдеры (значения Payment.provider). Lemon Squeezy закрывается 31.03.2027; новый провайдер подключается
# маленьким маршрутом, который вызывает app/services/payment_service.record_paid_order.
PAYMENT_PROVIDERS = ('lemonsqueezy', 'dodo', 'polar')
PROVIDER_LABELS = {
    'lemonsqueezy': 'Lemon Squeezy',
    'dodo': 'Dodo Payments',
    'polar': 'Polar',
}

# Провайдеры API ключей
API_KEY_PROVIDERS = ['openrouter', 'anthropic']

# Роли пользователей
ROLE_USER = 'user'
ROLE_ADMIN = 'admin'
