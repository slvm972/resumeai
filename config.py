# config.py
import os
from datetime import timedelta


class Config:
    # Flask
    SECRET_KEY = os.environ.get('SECRET_KEY', 'change-this-in-production')
    FLASK_ENV = os.environ.get('FLASK_ENV', 'production')

    # Database
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        'DATABASE_URL',
        'sqlite:///resume_analyzer.db'
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        'pool_pre_ping': True,
        'pool_recycle': 300,
    }

    # JWT
    JWT_SECRET_KEY = os.environ.get('JWT_SECRET_KEY', 'jwt-secret-change-this')
    JWT_ACCESS_TOKEN_EXPIRES = timedelta(
        seconds=int(os.environ.get('JWT_ACCESS_TOKEN_EXPIRES', 86400))
    )
    JWT_REFRESH_TOKEN_EXPIRES = timedelta(
        seconds=int(os.environ.get('JWT_REFRESH_TOKEN_EXPIRES', 2592000))
    )

    # Groq API (БЕСПЛАТНО: 14,400 req/day)
    GROQ_API_KEY = os.environ.get('GROQ_API_KEY')
    GUARDRAIL_ENABLED = os.environ.get('GUARDRAIL_ENABLED', 'false').lower() == 'true'

    # Модели Groq - настройки (меняются переменными окружения без правки кода).
    # ANALYSIS - анализ резюме; EDITOR - улучшение (и его retry); FALLBACK -
    # запасная модель (429 или пустой ответ); JUDGE - судья Guardrail.
    GROQ_MODEL_ANALYSIS = os.environ.get('GROQ_MODEL_ANALYSIS', 'openai/gpt-oss-120b')
    GROQ_MODEL_EDITOR = os.environ.get('GROQ_MODEL_EDITOR', 'openai/gpt-oss-120b')
    GROQ_MODEL_FALLBACK = os.environ.get('GROQ_MODEL_FALLBACK', 'qwen/qwen3.8-27b')
    GROQ_MODEL_JUDGE = os.environ.get('GROQ_MODEL_JUDGE', 'openai/gpt-oss-120b')

    # Google Gemini API
    GOOGLE_API_KEY = os.environ.get('GOOGLE_API_KEY')

    # OpenRouter (платный, используем позже)
    OPENROUTER_API_KEY = os.environ.get('OPENROUTER_API_KEY')
    OPENROUTER_DEFAULT_MODEL = os.environ.get(
        'OPENROUTER_DEFAULT_MODEL',
        'google/gemini-1.5-flash'
    )

    # Email
    MAIL_SERVER = os.environ.get('MAIL_SERVER', 'smtp.gmail.com')
    MAIL_PORT = int(os.environ.get('MAIL_PORT', 587))
    MAIL_USE_TLS = os.environ.get('MAIL_USE_TLS', 'true').lower() == 'true'
    MAIL_USERNAME = os.environ.get('MAIL_USERNAME')
    MAIL_PASSWORD = os.environ.get('MAIL_PASSWORD')
    MAIL_DEFAULT_SENDER = os.environ.get('MAIL_DEFAULT_SENDER', 'noreply@resumeai.com')

    # Stripe
    STRIPE_API_KEY = os.environ.get('STRIPE_API_KEY')
    STRIPE_PUBLIC_KEY = os.environ.get('STRIPE_PUBLIC_KEY')
    STRIPE_WEBHOOK_SECRET = os.environ.get('STRIPE_WEBHOOK_SECRET')
    STRIPE_PRO_PRICE_ID = os.environ.get('STRIPE_PRO_PRICE_ID')
    STRIPE_ENTERPRISE_PRICE_ID = os.environ.get('STRIPE_ENTERPRISE_PRICE_ID')

    # PayPal
    PAYPAL_CLIENT_ID = os.environ.get('PAYPAL_CLIENT_ID')
    PAYPAL_CLIENT_SECRET = os.environ.get('PAYPAL_CLIENT_SECRET')
    PAYPAL_MODE = os.environ.get('PAYPAL_MODE', 'sandbox')
    PAYPAL_WEBHOOK_ID = os.environ.get('PAYPAL_WEBHOOK_ID')

    # Redis / Celery
    REDIS_URL = os.environ.get('REDIS_URL', 'redis://localhost:6379/0')
    CELERY_BROKER_URL = os.environ.get('CELERY_BROKER_URL', 'redis://localhost:6379/1')
    CELERY_RESULT_BACKEND = os.environ.get('CELERY_RESULT_BACKEND', 'redis://localhost:6379/2')

    # Server
    SERVER_URL = os.environ.get('SERVER_URL', 'http://localhost:5000')
    FRONTEND_URL = os.environ.get('FRONTEND_URL', 'http://localhost:5000')

    # Максимальный размер загружаемого запроса (Cycle S2): браузер проверяет 5 МБ,
    # сервер даёт запас на multipart-обвязку
    MAX_CONTENT_LENGTH = int(os.environ.get('MAX_UPLOAD_MB', 6)) * 1024 * 1024

    # Admin
    ADMIN_MODE = os.environ.get('ADMIN_MODE', 'false').lower() == 'true'
    # Creative v2 (улучшение резюме): по умолчанию выключен
    CREATIVE_V2_ENABLED = os.environ.get('CREATIVE_V2_ENABLED', 'false').lower() == 'true'
    CREATIVE_MAX_SECONDS = int(os.environ.get('CREATIVE_MAX_SECONDS', 60))
    ADMIN_EMAIL = os.environ.get('ADMIN_EMAIL', 'admin@resumeai.com')
    ADMIN_PASSWORD_HASH = os.environ.get('ADMIN_PASSWORD_HASH')  # bcrypt-хеш, не сам пароль

    # Lemon Squeezy
    LEMONSQUEEZY_WEBHOOK_SECRET = os.environ.get('LEMONSQUEEZY_WEBHOOK_SECRET')
    LEMONSQUEEZY_VARIANT_PLANS = os.environ.get('LEMONSQUEEZY_VARIANT_PLANS', '')  # JSON {"variant_id":"credits30"}; разбор в app/utils/plans.py

    # Dodo Payments (вебхук /webhooks/dodo; Lemon Squeezy закрывается 31.03.2027)
    DODO_WEBHOOK_SECRET = os.environ.get('DODO_WEBHOOK_SECRET')
    DODO_PRODUCT_PLANS = os.environ.get('DODO_PRODUCT_PLANS', '')  # JSON {"pdt_xxx":"credits5"}; разбор в app/utils/plans.py

    # Google OAuth 2.0 (вход через Google). Включено, только если заданы все три значения.
    GOOGLE_CLIENT_ID = os.environ.get('GOOGLE_CLIENT_ID')
    GOOGLE_CLIENT_SECRET = os.environ.get('GOOGLE_CLIENT_SECRET')   # секрет: не логировать, не отдавать клиенту
    GOOGLE_REDIRECT_URI = os.environ.get('GOOGLE_REDIRECT_URI')     # https://<домен>/auth/google/callback

    # CORS
    ALLOWED_ORIGINS = os.environ.get(
        'ALLOWED_ORIGINS',
        'http://localhost:3000,http://localhost:5000,http://127.0.0.1:5000'
    ).split(',')


class DevelopmentConfig(Config):
    DEBUG = True
    FLASK_ENV = 'development'


class ProductionConfig(Config):
    DEBUG = False
    FLASK_ENV = 'production'


class TestingConfig(Config):
    TESTING = True
    FLASK_ENV = 'testing'
    SQLALCHEMY_DATABASE_URI = 'sqlite:///:memory:'


config = {
    'development': DevelopmentConfig,
    'production': ProductionConfig,
    'testing': TestingConfig,
    'default': ProductionConfig,
}