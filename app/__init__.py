# app/__init__.py
from flask import Flask, send_from_directory, jsonify, request, session
from flask_sqlalchemy import SQLAlchemy
from flask_jwt_extended import JWTManager, verify_jwt_in_request, get_jwt_identity
from flask_cors import CORS
from flask_mail import Mail
from config import config
import logging
import os

# Метка блока в тексте improve: ###ITEM_001### или с типом ###ITEM_001:HEADING###
# (формат пайплайна, missing_routes4: ###ITEM_{id}:{TYPE}###).
_ITEM_MARKER_PATTERN = r"###ITEM_\d+(?::\w+)?###"


def _original_docx_from_upload(file_storage):
    """Cycle N1b: загруженный файл как DOCX-байты для цепочки DOCX (Precise, Creative, экспорт).

    DOCX возвращается как есть, TXT нормализуется в DOCX по шаблону (app/utils/normalize_input.py), для остальных
    форматов (ODT, RTF, PDF пока) и при любой ошибке возвращается None. Указатель файла после чтения
    возвращается в начало, исходный файл остаётся доступным. Тексты исключений в журнал не пишутся."""
    try:
        if file_storage is None:
            return None
        data = file_storage.read()
        try:
            file_storage.stream.seek(0)
        except Exception:
            pass
        if not data:
            return None
        from app.utils.normalize_input import normalize_to_docx
        return normalize_to_docx(data, file_storage.filename)
    except Exception as norm_err:
        logging.getLogger(__name__).error("[normalize] upload normalization failed: %s", type(norm_err).__name__)
        return None


def _creative_docx_from_request(improved_text):
    """Cycle C2: Creative-ветка экспорта. Если пришёл .docx-оригинал, item_ids пуст/отсутствует и в тексте
    нет меток ###ITEM_ (так отдаёт /api/improve в creative_v2), собирает новый DOCX с оформлением
    оригинала (build_creative_docx) и возвращает его bytes. Иначе или при любой ошибке возвращает None
    (ошибка пишется в лог, пользователю не показывается); вызывающий код идёт прежним путём."""
    try:
        import re as _re
        import json as _json
        original_file = request.files.get('original_file')
        if not original_file:
            return None
        if _re.search(_ITEM_MARKER_PATTERN, improved_text or ''):
            return None
        ids_raw = (request.form.get('item_ids') or '').strip()
        if ids_raw:
            ids = _json.loads(ids_raw)
            if not (isinstance(ids, list) and not ids):
                return None
        from app.utils.creative_docx_builder import build_creative_docx
        # Cycle N1b: .docx как есть, .txt нормализуется в DOCX; другие форматы -> None (прежний путь)
        original_docx = _original_docx_from_upload(original_file)
        if original_docx is None:
            return None
        return build_creative_docx(original_docx, improved_text)
    except Exception as creative_err:
        logging.getLogger(__name__).error(f"[creative_docx] build failed, fallback to text: {creative_err}")
        return None

db = SQLAlchemy()
jwt = JWTManager()
mail = Mail()

# Поддерживаемые форматы загрузки резюме. Всё остальное отклоняется ДО обращения к ИИ,
# поэтому кредит не списывается и в ИИ не уходит мусор (например, сырая разметка RTF).
_ALLOWED_UPLOAD_EXTENSIONS = ('.pdf', '.docx', '.odt', '.rtf', '.txt')
_UNSUPPORTED_FILE_MESSAGE = 'Unsupported file type. Please upload PDF, DOCX, ODT, RTF or TXT.'


def _is_supported_upload(filename):
    return bool(filename) and filename.lower().endswith(_ALLOWED_UPLOAD_EXTENSIONS)


def create_app(config_name=None):
    if config_name is None:
        # Безопасный дефолт: если FLASK_ENV физически не задана на сервере,
        # считаем это production, а не development. Иначе все security-
        # проверки ниже (RuntimeError для SECRET_KEY/JWT_SECRET_KEY,
        # блокировка ADMIN_MODE в _admin_mode_enabled) молча не сработают,
        # потому что обе сравнивают именно с FLASK_ENV == 'production'.
        config_name = os.environ.get('FLASK_ENV', 'production')

    app = Flask(__name__,
                static_folder=os.path.join(os.path.dirname(os.path.dirname(__file__)), 'static'),
                static_url_path='/static')

    app.config.from_object(config.get(config_name, config['default']))

    # -----------------------------------------------------------------
    # Проверка безопасности: в production SECRET_KEY и JWT_SECRET_KEY
    # обязаны быть заданы через переменные окружения. Если остались
    # небезопасные дефолтные значения из config.py — падаем сразу,
    # а не продолжаем работать со скомпрометированной безопасностью
    # сессий/токенов для всех пользователей.
    # -----------------------------------------------------------------
    if app.config.get('FLASK_ENV') == 'production':
        insecure_defaults = {
            'SECRET_KEY': 'change-this-in-production',
            'JWT_SECRET_KEY': 'jwt-secret-change-this',
        }
        for key, default_value in insecure_defaults.items():
            if app.config.get(key) == default_value:
                raise RuntimeError(
                    f"{key} must be set via environment variable in production"
                )

    db.init_app(app)
    jwt.init_app(app)
    mail.init_app(app)

    # -----------------------------------------------------------------
    # Logging: под gunicorn (prod на Render) app.logger по умолчанию
    # может не иметь handler'а с нужным уровнем, из-за чего
    # app.logger.info(...) молча не долетает до Render Logs. Подключаем
    # его к тем же handler'ам, что уже пишет gunicorn.error (видно в
    # Render Logs как "[INFO] Booting worker..." и т.п.), и явно
    # выставляем уровень INFO. Локально (без gunicorn) просто
    # используем стандартный StreamHandler на INFO.
    # -----------------------------------------------------------------
    gunicorn_logger = logging.getLogger('gunicorn.error')
    if gunicorn_logger.handlers:
        app.logger.handlers = gunicorn_logger.handlers
        app.logger.setLevel(gunicorn_logger.level or logging.INFO)
    else:
        app.logger.setLevel(logging.INFO)
        if not app.logger.handlers:
            app.logger.addHandler(logging.StreamHandler())

    CORS(app, origins=app.config.get('ALLOWED_ORIGINS', ['*']), supports_credentials=True)

    # Схема БД на production/development теперь управляется только через
    # Alembic (см. Procfile: 'alembic upgrade head && gunicorn ...').
    # db.create_all() остаётся только для TESTING — там нет и не должно
    # быть отдельного шага миграций (in-memory SQLite создаётся с нуля
    # на каждый прогон тестов).
    if app.config.get('TESTING'):
        with app.app_context():
            from app import models  # noqa: F401 — регистрирует все модели в metadata
            db.create_all()

    _register_blueprints(app)
    _register_legacy_routes(app)

    root_dir = os.path.dirname(os.path.dirname(__file__))

    @app.route('/')
    def index():
        return send_from_directory(root_dir, 'index.html')

    @app.route('/login')
    def login_page():
        return send_from_directory(root_dir, 'login.html')

    @app.route('/login.html')
    def login_page_html():
        return send_from_directory(root_dir, 'login.html')

    @app.route('/dashboard')
    def dashboard_page():
        return send_from_directory(root_dir, 'dashboard.html')
        
    @app.route('/dashboard.html')
    def dashboard_page_html():
        return send_from_directory(root_dir, 'dashboard.html')    

    @app.route('/admin')
    def admin_page():
        return send_from_directory(root_dir, 'admin.html')

    @app.route('/history')
    def history_page():
        return send_from_directory(root_dir, 'history.html')

    @app.route('/history.html')
    def history_page_html():
        return send_from_directory(root_dir, 'history.html')

    # Юридические страницы (ссылки в футере index.html и в настройках Google Cloud Console)
    @app.route('/privacy.html')
    def privacy_page():
        return send_from_directory(root_dir, 'privacy.html')

    @app.route('/terms.html')
    def terms_page():
        return send_from_directory(root_dir, 'terms.html')

    # Страница помощи (ссылки в меню и подвале index.html, якоря #quick-start ... #contact)
    @app.route('/help')
    @app.route('/help.html')
    def help_page():
        return send_from_directory(root_dir, 'help.html')

    # Поисковые роботы: что индексировать и список публичных страниц
    @app.route('/robots.txt')
    def robots_txt():
        return send_from_directory(root_dir, 'robots.txt')

    @app.route('/llms.txt')
    def llms_txt():
        return send_from_directory(root_dir, 'llms.txt')

    @app.route('/sitemap.xml')
    def sitemap_xml():
        return send_from_directory(root_dir, 'sitemap.xml')

    @app.route('/admin-login.html')
    def admin_login_page():
        # Старый admin использует этот файл
        if os.path.exists(os.path.join(root_dir, 'admin-login.html')):
            return send_from_directory(root_dir, 'admin-login.html')
        return send_from_directory(root_dir, 'admin.html')

    @app.route('/api/admin/status', methods=['GET'])
    def admin_status():
        """Статус admin панели."""
        is_admin = 'admin' in session
        return jsonify({
            'logged_in': is_admin,
            'admin': is_admin,
            'mode': 'admin' if is_admin else 'user',
        })

    @app.route('/health')
    def health():
        return {'status': 'ok', 'service': 'ResumeAI'}

    # Серверный лимит размера загрузки (Cycle S2). Заранее проверяем Content-Length,
    # иначе RequestEntityTooLarge всплывает внутри маршрутов и ловится их
    # общим except Exception как 500.
    _too_large_body = {'success': False, 'error': 'File is too large (max 5 MB).'}

    @app.before_request
    def _reject_oversized_upload():
        limit = app.config.get('MAX_CONTENT_LENGTH')
        if limit and request.content_length and request.content_length > limit:
            return jsonify(_too_large_body), 413

    @app.errorhandler(413)
    def _request_too_large(e):
        return jsonify(_too_large_body), 413

    

    return app


def _extract_text_from_request():
    """Извлечь текст резюме из запроса (JSON или файл)."""
    # Попробовать JSON
    if request.is_json:
        data = request.get_json() or {}
        return data.get('resume_text', '').strip()

    # Попробовать form data с текстом
    if request.form.get('resume_text'):
        return request.form.get('resume_text').strip()

    # Попробовать загруженный файл
    file = request.files.get('file') or request.files.get('resume')
    if file:
        filename = (file.filename or '').lower()
        if not _is_supported_upload(filename):
            raise ValueError(_UNSUPPORTED_FILE_MESSAGE)

        # Чтение файла по формату вынесено в app/utils/resume_text.py (Cycle S2):
        # один извлекатель для маршрутов и для конвейера улучшения.
        from app.utils.resume_text import extract_resume_text
        return extract_resume_text(filename, file.read())

    return ''


def _get_current_user():
    """Получить пользователя из сессии или JWT токена."""
    from app.models.user import User

    # Попробовать сессию (старый frontend)
    user_id = session.get('user_id')
    if user_id:
        return User.query.get(user_id)

    # Попробовать JWT (новый frontend)
    try:
        verify_jwt_in_request()
        user_id = int(get_jwt_identity())
        return User.query.get(user_id)
    except Exception:
        return None


def _admin_mode_enabled(app):
    """
    ADMIN_MODE разрешает бесплатный доступ без логина (для тестирования).
    Из соображений безопасности он ДОЛЖЕН игнорироваться в production,
    даже если переменная окружения ADMIN_MODE=true выставлена по ошибке
    или случайно осталась после тестов. Работает только при
    FLASK_ENV != 'production' (т.е. локально или в development/testing).
    """
    if app.config.get('FLASK_ENV') == 'production':
        return False
    return app.config.get('ADMIN_MODE', False)


def _creative_quality_report(result):
    """
    quality_report совместимой формы для creative-результата. Фронтенд читает
    quality_report.changes (original_text / improved_text); пары берутся из CHANGELOG,
    построенного кодом: «было» → «стало», + «добавлено», - «удалено».
    summary.accepted >= 1: результат принят (acceptable), иначе до этого места не дошли бы.
    """
    import re as _re
    changes = []
    for line in (result.get('changelog') or '').split('\n'):
        line = line.strip()
        m = _re.match(r"^\u00ab(.*)\u00bb \u2192 \u00ab(.*)\u00bb$", line)
        if m:
            changes.append({'original_text': m.group(1), 'improved_text': m.group(2)})
            continue
        m = _re.match(r"^\+ \u00ab(.*)\u00bb$", line)
        if m:
            changes.append({'original_text': '', 'improved_text': m.group(1)})
            continue
        m = _re.match(r"^- \u00ab(.*)\u00bb$", line)
        if m:
            changes.append({'original_text': m.group(1), 'improved_text': ''})
    return {
        'engine': 'creative_v2',
        'summary': {'accepted': max(len(changes), 1), 'kept_original': 0, 'rejected_facts': 0,
                    'needs_retry': 0, 'avg_similarity': None},
        'changes': changes,
    }


def _register_legacy_routes(app):
    """Совместимые маршруты для старого index.html."""

    def _do_login():
        from app.services.auth_service import AuthService
        data = request.get_json() or {}
        result = AuthService.login(data.get('email', ''), data.get('password', ''))
        if not result['success']:
            return jsonify({'success': False, 'error': result['error']}), 401

        user = result['user']
        session['user_id'] = user.id
        session['user_email'] = user.email
        session['user_name'] = user.email.split('@')[0]
        session['premium'] = user.get_plan_name() != 'free'
        session.permanent = True

        return jsonify({
            'success': True,
            'access_token': result['access_token'],
            'refresh_token': result['refresh_token'],
            'user': {
                'id': user.id,
                'email': user.email,
                'name': user.email.split('@')[0],
                'premium': session['premium'],
                'plan': user.get_plan_name(),
            }
        })

    @app.route('/api/user/login', methods=['POST'])
    def legacy_user_login():
        return _do_login()

    @app.route('/api/auth/login', methods=['POST'])
    def legacy_auth_login():
        return _do_login()

    @app.route('/api/login', methods=['POST'])
    def legacy_login():
        """Поддерживает и admin login (username/password) и user login (email/password)."""
        from flask import current_app
        data = request.get_json() or {}

        username = data.get('username', '').strip()
        password = data.get('password', '').strip()

        # Admin credentials: логин — из ADMIN_EMAIL (config.py), пароль —
        # bcrypt-хеш из ADMIN_PASSWORD_HASH. Ни хеш, ни пароль нигде в коде
        # не хранятся в открытом виде.
        admin_login = current_app.config.get('ADMIN_EMAIL', '')
        admin_password_hash = current_app.config.get('ADMIN_PASSWORD_HASH')

        if username and admin_login and username == admin_login:
            if not admin_password_hash:
                # ADMIN_PASSWORD_HASH не задан в production — админ-роут
                # недоступен, а не работает с дефолтным паролем.
                return jsonify({
                    'success': False,
                    'error': 'Admin login is not configured on this server',
                }), 403

            import bcrypt
            try:
                is_valid = bcrypt.checkpw(
                    password.encode('utf-8'),
                    admin_password_hash.encode('utf-8'),
                )
            except (ValueError, TypeError):
                # Битый/некорректный хеш в env — тоже считаем "не сконфигурировано"
                is_valid = False

            if is_valid:
                session['admin'] = 'admin'
                session['user_id'] = None
                session['user_name'] = 'admin'
                session.permanent = True
                return jsonify({
                    'success': True,
                    'message': 'Logged in successfully',
                    'is_admin': True,
                })

            return jsonify({'success': False, 'error': 'Invalid admin credentials'}), 401

        # Обычный user login
        return _do_login()

    @app.route('/api/admin/analyze', methods=['POST'])
    def legacy_admin_analyze():
        """Admin анализ без ограничений квоты."""
        if 'admin' not in session:
            return jsonify({'error': 'Unauthorized'}), 401

        try:
            from app.services.openrouter_service import OpenRouterService

            resume_text = _extract_text_from_request()

            if not resume_text or len(resume_text) < 20:
                return jsonify({'success': False, 'error': 'Resume text is too short'}), 400

            # Admin анализ — без квоты, без пользователя
            class FakeUser:
                id = 0
            result = OpenRouterService.analyze_resume(FakeUser(), resume_text)

            if not result['success']:
                return jsonify({'success': False, 'error': result.get('error')}), 500

            return jsonify({
                'success': True,
                'analysis': result.get('analysis', ''),
                'overall_score': result.get('overall_score', 0),
                'ats_score': result.get('ats_score', 0),
                'formatting': result.get('formatting', 0),
                'content': result.get('content', 0),
                'summary': result.get('summary', ''),
                'strengths': result.get('strengths', []),
                'improvements': result.get('improvements', []),
                'key_skills': result.get('key_skills', []),
                'is_admin': True,  # эндпоинт уже гейтится 'admin' in session выше — всегда True
            })

        except Exception as e:
            app.logger.error(f"[legacy_admin_analyze] failed: {e}")
            return jsonify({'success': False, 'error': 'Internal server error. Please try again.'}), 500

    @app.route('/api/admin/stats', methods=['GET'])
    def legacy_admin_stats():
        """Статистика для admin панели."""
        if 'admin' not in session:
            return jsonify({'error': 'Unauthorized'}), 401
        from app.models.user import User
        from app.models.usage_log import UsageLog
        user_count = User.query.count()
        analysis_count = UsageLog.query.filter_by(action='analysis').count()
        return jsonify({
            'success': True,
            'users': user_count,
            'analyses': analysis_count,
            'active_sessions': 1,
        })

    @app.route('/api/admin/users', methods=['GET'])
    def legacy_admin_users():
        """Список пользователей для admin."""
        if 'admin' not in session:
            return jsonify({'error': 'Unauthorized'}), 401
        from app.models.user import User
        users = User.query.all()
        return jsonify({
            'success': True,
            'users': [u.to_dict() for u in users],
        })

    # ВРЕМЕННЫЙ диагностический роут — раскрывает PII (email) через query param.
    # Убрать после того как баг 403 / зачисление improvement_credits разобраны.
    @app.route('/api/admin/debug/user-state', methods=['GET'])
    def legacy_admin_debug_user_state():
        if 'admin' not in session:
            return jsonify({'error': 'Unauthorized'}), 401

        email = request.args.get('email', '').strip().lower()
        if not email:
            return jsonify({'error': 'email query param required'}), 400

        from app.models.user import User
        from app.models.subscription import Subscription
        from app.models.payment import Payment

        users = User.query.filter(User.email.ilike(f'%{email}%')).all()
        users_data = []
        for u in users:
            subs = Subscription.query.filter_by(user_id=u.id).all()
            users_data.append({
                'id': u.id, 'email': u.email, 'is_active': u.is_active,
                'created_at': u.created_at.isoformat(),
                'subscriptions': [{
                    'sub_id': s.id, 'plan_name': s.plan_name, 'status': s.status,
                    # Легаси-поля (Improve-only счётчик, оставлены для обратной совместимости)
                    'analysis_used': s.analysis_used, 'improvement_used': s.improvement_used,
                    'improvement_credits': s.improvement_credits,
                    # Новый единый пул кредитов (analyze + improve вместе)
                    'credits_granted': s.credits_granted, 'credits_used': s.credits_used,
                    'credits_remaining': s.credits_remaining(),
                    'created_at': s.created_at.isoformat(), 'updated_at': s.updated_at.isoformat(),
                } for s in subs],
            })

        payments = Payment.query.filter(Payment.payer_email.ilike(f'%{email}%')).all()
        payments_data = [{
            'id': p.id, 'user_id': p.user_id, 'external_id': p.external_id,
            'amount': p.amount, 'status': p.status, 'provider': p.provider,
            'created_at': p.created_at.isoformat(),
        } for p in payments]

        return jsonify({'users': users_data, 'payments': payments_data})

    def _do_register():
        from app.services.auth_service import AuthService
        data = request.get_json() or {}
        result = AuthService.register(data.get('email', ''), data.get('password', ''))
        if not result['success']:
            return jsonify({'success': False, 'error': result['error']}), 400
        user = result['user']
        session['user_id'] = user.id
        session['user_email'] = user.email
        session['user_name'] = user.email.split('@')[0]
        session['premium'] = False
        return jsonify({'success': True, 'user': user.to_dict()}), 201

    @app.route('/api/user/register', methods=['POST'])
    def legacy_user_register():
        return _do_register()

    @app.route('/api/auth/register', methods=['POST'])
    def legacy_auth_register():
        return _do_register()

    @app.route('/api/user/logout', methods=['POST'])
    def legacy_logout():
        session.clear()
        return jsonify({'success': True})

    @app.route('/api/user/me', methods=['GET'])
    def legacy_user_me():
        user = _get_current_user()
        if not user:
            # Чистая admin-сессия (session['admin'] выставлена в legacy_login,
            # session['user_id'] явно None) — не настоящий User из БД, но
            # index.html нужен хоть какой-то объект, иначе currentUser
            # остаётся null и клик по "Analyze" уходит в showGuestDemo(),
            # даже когда серверная admin-сессия уже активна и лимит будет
            # обойдён в legacy_analyze через is_admin='admin' in session.
            # Намеренно НЕ меняем _get_current_user() — эта функция дергается
            # из множества других роутов (analyze/improve/docx и т.д.), где
            # предполагается либо настоящий User, либо None; расширять её
            # контракт синтетическим объектом рискованно для этих мест.
            # Здесь же, в /api/user/me, синтетический ответ используется
            # только фронтендом для отображения (имя в шапке, признак логина)
            # и ни к БД, ни к подписке не обращается.
            if session.get('admin') and not session.get('user_id'):
                return jsonify({
                    'success': True,
                    'user': {
                        'id': None,
                        'email': 'admin',
                        'name': 'Admin',
                        'premium': True,
                        'plan': 'admin',
                    },
                    'subscription': None,
                })
            return jsonify({'success': False, 'error': 'Unauthorized'}), 401
        subscription = user.get_active_subscription()
        return jsonify({
            'success': True,
            'user': {
                'id': user.id,
                'email': user.email,
                'name': user.email.split('@')[0],
                'premium': user.get_plan_name() != 'free',
                'plan': user.get_plan_name(),
            },
            'subscription': subscription.to_dict() if subscription else None,
        })

    @app.route('/api/reviews', methods=['GET'])
    def legacy_reviews():
        return jsonify({
            'success': True,
            'reviews': [
                {'author': 'Sarah M.', 'text': 'Got my dream job thanks to ResumeAI!', 'rating': 5},
                {'author': 'John D.', 'text': 'Incredible tool, highly recommend!', 'rating': 5},
                {'author': 'Anna K.', 'text': 'My resume improved dramatically.', 'rating': 5},
            ]
        })

    @app.route('/api/analyze', methods=['POST'])
    def legacy_analyze():
        from flask import current_app
        admin_mode = _admin_mode_enabled(current_app)
        is_admin = 'admin' in session

        user = _get_current_user()

        # В admin-режиме или при активной admin-сессии — пропускаем без логина
        if not user and not (admin_mode or is_admin):
            return jsonify({'success': False, 'error': 'Please log in first'}), 401

        try:
            from app.services.openrouter_service import OpenRouterService
            from app.models.usage_log import UsageLog

            # Извлечь текст из запроса (JSON или файл)
            resume_text = _extract_text_from_request()

            if not resume_text or len(resume_text) < 20:
                return jsonify({'success': False, 'error': 'Resume text is too short or empty'}), 400

            # Проверить квоту (только для обычных пользователей, не admin)
            if user and not is_admin:
                subscription = user.get_active_subscription()
                if subscription and subscription.credits_remaining() <= 0:
                    return jsonify({
                        'success': False,
                        'error': 'No credits remaining. Buy a credit pack to continue.'
                    }), 403

            # Использовать FakeUser если нет реального пользователя
            class FakeUser:
                id = 0
            active_user = user if user else FakeUser()

            result = OpenRouterService.analyze_resume(active_user, resume_text)
            if not result['success']:
                return jsonify({'success': False, 'error': result.get('error')}), 500

            if user and not is_admin:
                subscription = user.get_active_subscription()
                if subscription:
                    subscription.analysis_used += 1      # legacy-статистика, читается /users/usage
                    subscription.credits_used += 1        # новый единый пул — реальный источник доступа
                    db.session.commit()
                UsageLog.log(user_id=user.id, action='analysis',
                            tokens=result.get('tokens_used', 0), status='success')

            # Определить исходный формат файла
            file = request.files.get('file')
            original_format = 'txt'
            if file and file.filename:
                fname = file.filename.lower()
                if fname.endswith('.docx'):
                    original_format = 'docx'
                elif fname.endswith('.pdf'):
                    original_format = 'pdf'
                elif fname.endswith('.doc'):
                    original_format = 'doc'

            return jsonify({
                'success': True,
                'resume_text': resume_text,          # нужен фронтенду для improve
                'original_format': original_format,  # нужен для правильного download
                'analysis': result.get('analysis', ''),
                'overall_score': result.get('overall_score', 0),
                'ats_score': result.get('ats_score', 0),
                'formatting': result.get('formatting', 0),
                'formatting_score': result.get('formatting', 0),   # frontend ждёт это имя
                'content': result.get('content', 0),
                'content_score': result.get('content', 0),          # frontend ждёт это имя
                'summary': result.get('summary', ''),
                'strengths': result.get('strengths', []),
                'improvements': result.get('improvements', []),
                'key_skills': result.get('key_skills', []),
                'keywords': result.get('key_skills', []),           # saveToHistory ждёт keywords
                'detected_language': result.get('detected_language', 'en'),
                'is_admin': is_admin,
                'credits_remaining': subscription.credits_remaining() if (user and not is_admin and subscription) else None,
            })

        except ValueError as e:
            from app.missing_routes4 import _user_safe_error
            app.logger.warning(f"[legacy_analyze] ValueError: {e}")
            return jsonify({'success': False, 'error': _user_safe_error(e)}), 400
        except Exception as e:
            app.logger.error(f"[legacy_analyze] failed: {e}")
            return jsonify({'success': False, 'error': 'Internal server error. Please try again.'}), 500

    @app.route('/api/improve', methods=['POST'])
    def legacy_improve():
        from flask import current_app
        admin_mode = _admin_mode_enabled(current_app)
        is_admin = 'admin' in session

        user = _get_current_user()
        if not user and not (admin_mode or is_admin):
            return jsonify({'success': False, 'error': 'Please log in first'}), 401

        if user and not is_admin:
            subscription = user.get_active_subscription()
            if not subscription or subscription.credits_remaining() <= 0:
                return jsonify({'success': False, 'error': 'No credits remaining. Buy a credit pack to continue.'}), 403

        try:
            from app.missing_routes4 import _run_improve_pipeline

            original_bytes = None
            filename = None
            resume_text_fallback = None
            original_format = 'txt'

            # Cycle N1b: внутренние байты и имя для пайплайна. Для .txt это нормализованный DOCX (resume.docx),
            # иначе исходные: item_ids считаются по абзацам нормализованного DOCX, has_original_docx станет true.
            pipe_bytes = None
            pipe_name = None
            file = request.files.get('file') or request.files.get('resume')
            if file:
                filename = file.filename
                fname_lower = filename.lower()
                _n1b_norm = None if fname_lower.endswith('.docx') else _original_docx_from_upload(file)
                original_bytes = file.read()
                if fname_lower.endswith('.docx'):
                    original_format = 'docx'
                elif fname_lower.endswith('.pdf'):
                    original_format = 'pdf'
                elif fname_lower.endswith('.doc'):
                    original_format = 'doc'
                elif fname_lower.endswith('.odt'):
                    original_format = 'odt'            # Cycle N2b: явный формат (раньше для odt, rtf, txt было 'txt')
                elif fname_lower.endswith('.rtf'):
                    original_format = 'rtf'
                elif fname_lower.endswith('.txt'):
                    original_format = 'txt'
                creativity_mode = request.form.get('creativity_mode', 'precise')
                if _n1b_norm is not None:
                    pipe_bytes, pipe_name = _n1b_norm, 'resume.docx'
            else:
                data = request.get_json() or {}
                resume_text_fallback = data.get('resume_text', '').strip()
                original_format = data.get('original_format', 'txt')
                creativity_mode = data.get('creativity_mode', 'precise')
            if pipe_bytes is None:
                pipe_bytes, pipe_name = original_bytes, filename

            if not original_bytes and not resume_text_fallback:
                return jsonify({'success': False, 'error': 'resume_text is required'}), 400

            # --- Creative v2: только для creative + флаг CREATIVE_V2_ENABLED + (.docx или текст из JSON) ---
            creative_tried = False
            creative_result = None
            creative_status = None
            creative_source_ok = (
                (pipe_bytes is not None and (pipe_name or '').lower().endswith('.docx'))
                or (pipe_bytes is None and bool(resume_text_fallback))
            )
            if creativity_mode == 'creative' and creative_source_ok:
                try:
                    from app.creative_bridge import is_creative_v2_enabled, creative_improve
                    if is_creative_v2_enabled(current_app.config):
                        creative_result = creative_improve(
                            pipe_bytes, pipe_name, resume_text_fallback, current_app.config)
                        creative_tried = bool(creative_result.get('attempted'))
                        creative_status = creative_result.get('status') if creative_tried else None
                        if creative_tried and creative_status == 'error':
                            # C3: причина в самом creative_improve проглочена (creative_improve/creative_rewrite
                            # возвращают status=error); rounds/calls=0 в таком результате не доказывают,
                            # что запросов к модели не было: счётчик теряется при исключении.
                            app.logger.error(
                                "creative_v2 failed: status=error error=%s (rounds/calls in an error result are not reliable)",
                                creative_result.get('error'))
                except Exception as creative_exc:
                    # C3: тип и стек без текста исключения (в нём могут быть данные резюме)
                    import traceback as _c3_tb
                    app.logger.error("creative_v2 raised %s before a result:\n%s", type(creative_exc).__name__,
                                     ''.join(_c3_tb.format_tb(creative_exc.__traceback__)))
                    creative_tried = True
                    creative_result = None
                    creative_status = 'error'

            if creative_result and creative_result.get('acceptable'):
                if user and not is_admin and subscription:
                    subscription.improvement_used += 1
                    subscription.credits_used += 1
                    db.session.commit()
                # результат creative не связан с исходным файлом: старые токены не должны пережить запрос
                session.pop('original_docx_token', None)
                session.pop('item_ids', None)
                app.logger.info("improve engine=creative_v2 status=%s rounds=%s calls=%s",
                                creative_result.get('status'), creative_result.get('rounds'),
                                creative_result.get('calls'))
                return jsonify({
                    'success': True,
                    'improved_resume': creative_result['improved_resume'],
                    'display_text': creative_result['display_text'],
                    'original_format': original_format,
                    'original_language': creative_result.get('detected_language', 'en'),
                    'item_ids': [],
                    'quality_report': _creative_quality_report(creative_result),
                    'has_original_docx': False,
                    'creativity_mode': 'creative',
                    'guardrail_report': None,
                    'guardrail_rejected': False,
                    'engine': 'creative_v2',
                    'changelog': creative_result.get('changelog') or '',
                    'derived': creative_result.get('derived') or '',
                    'creative_status': creative_result.get('status'),
                    'creative_rounds': creative_result.get('rounds', 0),
                })

            if creative_tried:
                # creative пробовался и не принят: точный путь, creative_fallback в ответе
                creativity_mode = 'precise'
                app.logger.info("improve engine=precise creative_fallback=1 status=%s rounds=%s calls=%s",
                                creative_status,
                                (creative_result or {}).get('rounds'), (creative_result or {}).get('calls'))

            api_key = current_app.config.get('GROQ_API_KEY')
            result = _run_improve_pipeline(pipe_bytes, pipe_name, resume_text_fallback, api_key, creativity_mode)

            if not result.get('success'):
                return jsonify({'success': False, 'error': result.get('error')}), result.get('status', 500)

            # Списать один Improve-кредит — раньше этого шага не было вообще,
            # то есть кредиты/квота на improve никогда фактически не расходовались.
            quality_summary = (result.get('quality_report') or {}).get('summary') or {}
            no_real_improvement = quality_summary.get('accepted', 0) == 0

            if (
                user
                and not is_admin
                and subscription
                and not result.get('guardrail_rejected', False)
                and not no_real_improvement
            ):
                subscription.improvement_used += 1
                subscription.credits_used += 1
                db.session.commit()

            if pipe_bytes and (pipe_name or '').lower().endswith('.docx'):
                from app.missing_routes4 import _save_temp_upload
                session['original_docx_token'] = _save_temp_upload(pipe_bytes)
                session['item_ids'] = result['item_ids']
            else:
                # ODT/PDF/RTF/TXT и текст из JSON: исходник как DOCX открыть нельзя,
                # старые токены не должны пережить запрос (иначе /api/improve/docx даст 500)
                session.pop('original_docx_token', None)
                session.pop('original_docx_b64', None)
                session.pop('item_ids', None)

            response_body = {
                'success': True,
                'improved_resume': result['improved_resume'],
                'display_text': result['display_text'],
                'original_format': original_format,
                'original_language': result.get('detected_language', 'en'),
                'item_ids': result['item_ids'],
                'quality_report': result.get('quality_report'),
                'has_original_docx': result.get('has_original_docx', False),
                'creativity_mode': result.get('creativity_mode', 'precise'),
                'guardrail_report': result.get('guardrail_report'),
                'guardrail_rejected': result.get('guardrail_rejected', False),
            }
            if creative_tried:
                response_body['engine'] = 'precise'
                response_body['creative_fallback'] = True
                response_body['creative_status'] = creative_status or 'error'
            return jsonify(response_body)
        except Exception as e:
            import traceback
            app.logger.error("legacy_improve failed: %s\n%s", e, traceback.format_exc())
            return jsonify({'success': False, 'error': 'Internal server error. Please try again.'}), 500

    @app.route('/api/improve/docx', methods=['POST'])
    def legacy_improve_docx():
        from flask import current_app, send_file
        admin_mode = _admin_mode_enabled(current_app)
        is_admin = 'admin' in session

        user = _get_current_user()
        if not user and not (admin_mode or is_admin):
            return jsonify({'success': False, 'error': 'Please log in first'}), 401

        # экспорт результата уже оплаченного улучшения не зависит от остатка кредитов: кредит списывается в /api/improve

        try:
            from app.missing_routes4 import _apply_improved_text_to_docx, _load_temp_upload
            from docx import Document
            from docx.shared import Pt
            import io, json as json_lib
            import re as re_lib

            original_file = request.files.get('original_file')
            improved_text = request.form.get('improved_resume') or ''

            if not improved_text:
                data = request.get_json() or {}
                improved_text = data.get('improved_resume', '')

            if not improved_text:
                return jsonify({'success': False, 'error': 'No text provided'}), 400

            item_ids_raw = request.form.get('item_ids') or ''
            if item_ids_raw:
                try:
                    item_ids = json_lib.loads(item_ids_raw)
                except Exception:
                    item_ids = []
            else:
                item_ids = session.get('item_ids', [])

            _dbg_token = session.get('original_docx_token')

            # Defensive: одноразовое использование session-токена. Очищаем
            # сразу после чтения — даже если этот конкретный запрос его не
            # использует (original_file пришёл напрямую), унаследованные от
            # предыдущего запроса token/item_ids не должны пережить этот
            # вызов и попасть в следующий, не связанный с ним запрос.
            session.pop('original_docx_token', None)
            session.pop('item_ids', None)

            # Текст без меток ###ITEM_NNN### (creative-режим) к оригинальному файлу не применяется:
            # _apply_improved_text_to_docx вернул бы исходник без изменений -> простой текстовый DOCX.
            has_markers = bool(re_lib.search(_ITEM_MARKER_PATTERN, improved_text))

            if original_file and has_markers:
                # Cycle N1b: TXT нормализуется в DOCX заново (детерминированно), .docx и прочее как раньше
                _n1b_docx = _original_docx_from_upload(original_file)
                if _n1b_docx is None and (original_file.filename or '').lower().endswith('.docx'):
                    _n1b_docx = original_file.read()      # .docx как раньше (в том числе повреждённый)
                if _n1b_docx is not None:
                    buf = _apply_improved_text_to_docx(_n1b_docx, improved_text, item_ids)
                    return send_file(buf, as_attachment=True, download_name='improved_resume.docx',
                        mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document')
                # TXT не в UTF-8 и прочие ненормализуемые файлы: прежний текстовый путь ниже

            token = _dbg_token
            file_bytes = _load_temp_upload(token) if has_markers else None
            if file_bytes:
                buf = _apply_improved_text_to_docx(file_bytes, improved_text, item_ids)
                return send_file(buf, as_attachment=True, download_name='improved_resume.docx',
                    mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document')

            # Cycle C2: Creative (item_ids пуст, меток нет) + оригинал .docx -> DOCX с оформлением оригинала
            creative_docx = _creative_docx_from_request(improved_text)
            if creative_docx is not None:
                return send_file(io.BytesIO(creative_docx), as_attachment=True, download_name='improved_resume.docx',
                    mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document')

            # Fallback (Cycle F1): исходного DOCX нет (вход ODT/PDF/RTF/TXT или creative-текст без меток) ->
            # DOCX с заголовками, списками и RTL из типизированного текста, как в ODT/RTF/PDF
            from app.missing_routes4 import _generate_docx
            buf = _generate_docx(improved_text)
            return send_file(buf, as_attachment=True, download_name='improved_resume.docx',
                mimetype='application/vnd.openxmlformats-officedocument.wordprocessingml.document')

        except Exception as e:
            app.logger.error(f"[legacy_improve_docx] failed: {e}")
            return jsonify({'success': False, 'error': 'Internal server error. Please try again.'}), 500

    @app.route('/api/improve/apply_selection', methods=['POST'])
    def legacy_improve_apply_selection():
        """Вернуть оригинал для отклонённых правок (Cycle SA). Кредиты не списываются, сеть и LLM не используются."""
        from flask import current_app
        admin_mode = _admin_mode_enabled(current_app)
        is_admin = 'admin' in session

        user = _get_current_user()
        if not user and not (admin_mode or is_admin):
            return jsonify({'success': False, 'error': 'Please log in first'}), 401

        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'success': False, 'error': 'Invalid request body'}), 400

        try:
            from app.utils.selective_changes import apply_selection
            result = apply_selection(
                data.get('improved_resume'), data.get('display_text', ''),
                data.get('changes', []), data.get('rejected', []))
            return jsonify({'success': True, **result})
        except ValueError as e:
            from app.missing_routes4 import _user_safe_error
            app.logger.warning(f"[apply_selection] bad input: {e}")
            return jsonify({'success': False, 'error': _user_safe_error(e)}), 400
        except Exception as e:
            app.logger.error(f"[apply_selection] failed: {e}")
            return jsonify({'success': False, 'error': 'Internal server error. Please try again.'}), 500

    @app.route('/api/improve/odt', methods=['POST'])
    def legacy_improve_odt():
        from flask import current_app, send_file
        admin_mode = _admin_mode_enabled(current_app)
        is_admin = 'admin' in session

        user = _get_current_user()
        if not user and not (admin_mode or is_admin):
            return jsonify({'success': False, 'error': 'Please log in first'}), 401

        # экспорт результата уже оплаченного улучшения не зависит от остатка кредитов: кредит списывается в /api/improve

        try:
            improved_text = request.form.get('improved_resume') or ''
            if not improved_text:
                data = request.get_json() or {}
                improved_text = data.get('improved_resume', '')

            if not improved_text:
                return jsonify({'success': False, 'error': 'No text provided'}), 400

            import re as _re
            odt_mime = 'application/vnd.oasis.opendocument.text'

            # Cycle X1: исходный DOCX есть -> применяем текст к нему и переводим в ODT с сохранением
            # оформления. Любая ошибка конвертера: в лог и прежний путь (простой ODT из текста).
            original_file = request.files.get('original_file')
            # Cycle N1b: .docx как есть, .txt нормализуется в DOCX; ODT/RTF/PDF -> None (прежний путь)
            _n1b_docx = (_original_docx_from_upload(original_file)
                         if original_file and _re.search(_ITEM_MARKER_PATTERN, improved_text) else None)
            if _n1b_docx is not None:
                try:
                    import json as _json
                    from app.missing_routes4 import _apply_improved_text_to_docx
                    from app.utils import docx_to_odt as _d2o
                    ids_raw = request.form.get('item_ids') or ''
                    item_ids = _json.loads(ids_raw) if ids_raw else []
                    # Creative отдаёт item_ids=[]: без id применить текст к DOCX нельзя (улучшения потеряются),
                    # поэтому конвертер только при непустом списке, иначе прежний путь из текста.
                    if isinstance(item_ids, list) and item_ids:
                        improved_docx = _apply_improved_text_to_docx(_n1b_docx, improved_text, item_ids)
                        odt_buf = _d2o.docx_bytes_to_odt(improved_docx.getvalue())
                        return send_file(odt_buf, as_attachment=True, download_name='improved_resume.odt',
                                         mimetype=odt_mime)
                except Exception as conv_err:
                    app.logger.error(f"[legacy_improve_odt] docx->odt failed, fallback to text: {conv_err}")

            # Cycle C2: Creative-ветка (после Precise): оригинал .docx, item_ids пуст, меток нет
            creative_docx = _creative_docx_from_request(improved_text)
            if creative_docx is not None:
                try:
                    from app.utils import docx_to_odt as _c2_odt
                    return send_file(_c2_odt.docx_bytes_to_odt(creative_docx), as_attachment=True,
                                     download_name='improved_resume.odt', mimetype=odt_mime)
                except Exception as c2_err:
                    app.logger.error(f"[legacy_improve_odt] creative docx->odt failed, fallback to text: {c2_err}")

            from app.missing_routes4 import _generate_odt
            buf = _generate_odt(improved_text)
            return send_file(
                buf, as_attachment=True, download_name='improved_resume.odt',
                mimetype=odt_mime,
            )
        except Exception as e:
            app.logger.error(f"[legacy_improve_odt] failed: {e}")
            return jsonify({'success': False, 'error': 'Internal server error. Please try again.'}), 500

    @app.route('/api/improve/pdf', methods=['POST'])
    def legacy_improve_pdf():
        from flask import current_app, send_file
        admin_mode = _admin_mode_enabled(current_app)
        is_admin = 'admin' in session

        user = _get_current_user()
        if not user and not (admin_mode or is_admin):
            return jsonify({'success': False, 'error': 'Please log in first'}), 401

        # экспорт результата уже оплаченного улучшения не зависит от остатка кредитов: кредит списывается в /api/improve

        try:
            improved_text = request.form.get('improved_resume') or ''
            if not improved_text:
                data = request.get_json() or {}
                improved_text = data.get('improved_resume', '')

            if not improved_text:
                return jsonify({'success': False, 'error': 'No text provided'}), 400

            # Cycle X4: исходный DOCX и непустые item_ids -> PDF с оформлением оригинала (как ODT/RTF).
            # Creative отдаёт item_ids=[]: тогда прежний путь из текста. Любая ошибка: в лог и прежний путь.
            import re as _re
            original_file = request.files.get('original_file')
            # Cycle N1b: .docx как есть, .txt нормализуется в DOCX; ODT/RTF/PDF -> None (прежний путь)
            _n1b_docx = (_original_docx_from_upload(original_file)
                         if original_file and _re.search(_ITEM_MARKER_PATTERN, improved_text) else None)
            if _n1b_docx is not None:
                try:
                    import io as _io
                    import json as _json
                    from app.missing_routes4 import _apply_improved_text_to_docx
                    from app.utils import docx_to_pdf as _d2p
                    ids_raw = request.form.get('item_ids') or ''
                    item_ids = _json.loads(ids_raw) if ids_raw else []
                    if isinstance(item_ids, list) and item_ids:
                        improved_docx = _apply_improved_text_to_docx(_n1b_docx, improved_text, item_ids)
                        pdf_bytes = _d2p.docx_bytes_to_pdf(improved_docx.getvalue())
                        return send_file(_io.BytesIO(pdf_bytes), as_attachment=True,
                                         download_name='improved_resume.pdf', mimetype='application/pdf')
                except Exception as conv_err:
                    app.logger.error(f"[legacy_improve_pdf] docx->pdf failed, fallback to text: {conv_err}")

            # Cycle C2: Creative-ветка (после Precise): оригинал .docx, item_ids пуст, меток нет
            creative_docx = _creative_docx_from_request(improved_text)
            if creative_docx is not None:
                try:
                    import io as _c2_io
                    from app.utils import docx_to_pdf as _c2_pdf
                    return send_file(_c2_io.BytesIO(_c2_pdf.docx_bytes_to_pdf(creative_docx)), as_attachment=True,
                                     download_name='improved_resume.pdf', mimetype='application/pdf')
                except Exception as c2_err:
                    app.logger.error(f"[legacy_improve_pdf] creative docx->pdf failed, fallback to text: {c2_err}")

            from app.missing_routes4 import _generate_pdf
            buf = _generate_pdf(improved_text)
            return send_file(
                buf, as_attachment=True, download_name='improved_resume.pdf',
                mimetype='application/pdf',
            )
        except Exception as e:
            app.logger.error(f"[legacy_improve_pdf] failed: {e}")
            return jsonify({'success': False, 'error': 'Internal server error. Please try again.'}), 500

    @app.route('/api/improve/rtf', methods=['POST'])
    def legacy_improve_rtf():
        import io
        from flask import current_app, send_file
        admin_mode = _admin_mode_enabled(current_app)
        is_admin = 'admin' in session

        user = _get_current_user()
        if not user and not (admin_mode or is_admin):
            return jsonify({'success': False, 'error': 'Please log in first'}), 401

        # экспорт результата уже оплаченного улучшения не зависит от остатка кредитов: кредит списывается в /api/improve

        try:
            improved_text = request.form.get('improved_resume') or ''
            if not improved_text:
                data = request.get_json() or {}
                improved_text = data.get('improved_resume', '')

            if not improved_text:
                return jsonify({'success': False, 'error': 'No text provided'}), 400

            # Cycle X3: исходный DOCX есть -> применяем текст к нему и переводим в RTF с сохранением
            # оформления. Любая ошибка: в лог и прежний путь (простой RTF из текста).
            import re as _re
            original_file = request.files.get('original_file')
            # Cycle N1b: .docx как есть, .txt нормализуется в DOCX; ODT/RTF/PDF -> None (прежний путь)
            _n1b_docx = (_original_docx_from_upload(original_file)
                         if original_file and _re.search(_ITEM_MARKER_PATTERN, improved_text) else None)
            if _n1b_docx is not None:
                try:
                    import json as _json
                    from app.missing_routes4 import _apply_improved_text_to_docx
                    from app.utils import docx_to_rtf as _d2r
                    ids_raw = request.form.get('item_ids') or ''
                    item_ids = _json.loads(ids_raw) if ids_raw else []
                    # Creative отдаёт item_ids=[]: конвертер только при непустом списке (см. ODT выше).
                    if isinstance(item_ids, list) and item_ids:
                        improved_docx = _apply_improved_text_to_docx(_n1b_docx, improved_text, item_ids)
                        rtf_bytes = _d2r.docx_bytes_to_rtf(improved_docx.getvalue())
                        return send_file(io.BytesIO(rtf_bytes), as_attachment=True,
                                         download_name='improved_resume.rtf', mimetype='application/rtf')
                except Exception as conv_err:
                    app.logger.error(f"[legacy_improve_rtf] docx->rtf failed, fallback to text: {conv_err}")

            # Cycle C2: Creative-ветка (после Precise): оригинал .docx, item_ids пуст, меток нет
            creative_docx = _creative_docx_from_request(improved_text)
            if creative_docx is not None:
                try:
                    import io as _c2_io
                    from app.utils import docx_to_rtf as _c2_rtf
                    return send_file(_c2_io.BytesIO(_c2_rtf.docx_bytes_to_rtf(creative_docx)), as_attachment=True,
                                     download_name='improved_resume.rtf', mimetype='application/rtf')
                except Exception as c2_err:
                    app.logger.error(f"[legacy_improve_rtf] creative docx->rtf failed, fallback to text: {c2_err}")

            from app.missing_routes4 import _generate_rtf
            buf = _generate_rtf(improved_text)
            return send_file(
                io.BytesIO(buf), as_attachment=True, download_name='improved_resume.rtf',
                mimetype='application/rtf',
            )
        except Exception as e:
            app.logger.error(f"[legacy_improve_rtf] failed: {e}")
            return jsonify({'success': False, 'error': 'Internal server error. Please try again.'}), 500

    # Регистрируем дополнительные маршруты из missing_routes4 (включая /api/admin/improve)
    from app.missing_routes4 import register_missing_routes
    register_missing_routes(app, _extract_text_from_request, _get_current_user)


def _register_blueprints(app):
    from app.routes.auth import auth_bp
    app.register_blueprint(auth_bp, url_prefix='/auth')

    from app.routes.user import user_bp
    app.register_blueprint(user_bp, url_prefix='/users')

    from app.routes.subscription import subscription_bp
    app.register_blueprint(subscription_bp, url_prefix='/subscription')

    from app.routes.api_keys import api_keys_bp
    app.register_blueprint(api_keys_bp, url_prefix='/api-keys')

    from app.routes.analysis import analysis_bp
    app.register_blueprint(analysis_bp, url_prefix='/analysis')
    
    from app.routes.webhooks import webhooks_bp
    app.register_blueprint(webhooks_bp, url_prefix='/webhooks')

    from app.routes.google_auth import google_auth_bp
    app.register_blueprint(google_auth_bp)
