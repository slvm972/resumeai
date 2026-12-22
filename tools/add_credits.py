# tools/add_credits.py
"""
Ручное начисление кредитов по email, когда платёж прошёл, а кредиты не пришли.

    python tools/add_credits.py EMAIL CREDITS [--payment EXTERNAL_ID]

Адрес базы спрашивается скрытым вводом при каждом запуске и нигде не сохраняется. Таблицы не создаются и не меняются.
Начисление идёт в те же поля, что и вебхук (payment_service.record_paid_order): credits_granted += N,
improvement_credits += N // 2 у активной подписки.
"""
import getpass
import os
import sys
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from flask import Flask
from sqlalchemy import func, or_
from sqlalchemy.engine import make_url

from app import db
from app.models import Payment, Subscription, User

MIN_CREDITS, MAX_CREDITS = 1, 100
YES = ('ДА', 'YES')
MARK = ' (credited manually)'

USAGE = """Ручное начисление кредитов.

  python tools/add_credits.py EMAIL CREDITS [--payment EXTERNAL_ID]

  EMAIL      email аккаунта на сайте
  CREDITS    сколько кредитов добавить (целое от 1 до 100)
  --payment  номер платежа из списка: пометить его зачтённым, чтобы он не начислился ещё раз

Адрес базы программа спросит сама (ввод скрыт)."""


class Refused(Exception):
    """Понятный отказ: текст безопасно показывать (в нём нет адреса базы)."""


def _parse(argv):
    args, payment = list(argv), None
    if '--payment' in args:
        i = args.index('--payment')
        if i + 1 >= len(args) or not args[i + 1].strip():
            raise Refused('После --payment нужен номер платежа.')
        payment = args[i + 1].strip()
        del args[i:i + 2]
    if len(args) != 2:
        raise Refused('Нужны ровно два значения: EMAIL и CREDITS.')
    email = args[0].strip().lower()
    if '@' not in email:
        raise Refused('Это не похоже на email.')
    text = args[1].strip()
    if not (text.isascii() and text.isdigit()) or not MIN_CREDITS <= int(text) <= MAX_CREDITS:
        raise Refused('CREDITS должно быть целым числом от %d до %d.' % (MIN_CREDITS, MAX_CREDITS))
    return email, int(text), payment


def make_app(url):
    """Минимальное приложение только для доступа к базе: без .env, без create_all, без маршрутов."""
    url = url.strip()
    if url.startswith('postgres://'):
        url = 'postgresql://' + url[len('postgres://'):]
    app = Flask('add_credits')
    app.config['SQLALCHEMY_DATABASE_URI'] = url
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    options = {'pool_pre_ping': True}
    if url.startswith('postgresql'):
        options['connect_args'] = {'connect_timeout': 20}
    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = options
    db.init_app(app)
    return app


def _find_user(email):
    return User.query.filter(func.lower(func.trim(User.email)) == email).first()


def _payments(email, user):
    by_email = func.lower(func.trim(Payment.payer_email)) == email
    return Payment.query.filter(or_(by_email, Payment.user_id == user.id)).order_by(Payment.id).all()


def _check_payment(external_id, email):
    """Платёж, который можно зачесть, или Refused."""
    p = Payment.query.filter_by(external_id=external_id).with_for_update().first()
    if p is None:
        raise Refused('Платежа с таким номером в базе нет. Проверьте номер или запустите без --payment.')
    if (p.payer_email or '').strip().lower() != email:
        raise Refused('Этот платёж оформлен на другой email. Ничего не изменено.')
    credited = MARK in (p.description or '') or (p.user_id is not None and p.plan_name != 'unknown')
    if credited or p.status not in ('completed', 'completed_unclaimed') or p.provider == 'manual':
        raise Refused('Этот платёж уже зачтён или не является успешной оплатой. Ничего не изменено.')
    return p


def _run(email, credits, payment_id, input_fn, out):
    user = _find_user(email)
    if user is None:
        raise Refused('Аккаунт с таким email не найден. Ничего не создано и не изменено.')
    sub = user.get_active_subscription()
    if sub is None:
        raise Refused('У аккаунта нет активной подписки, начислять некуда. Ничего не изменено.')
    before = sub.credits_remaining()
    out('Аккаунт найден: %s (номер %s)' % (email, user.id))
    out('Сейчас доступно кредитов: %d (выдано всего %d, потрачено %d)' % (before, sub.credits_granted, sub.credits_used))

    rows = _payments(email, user)
    out('Платежи (%d):' % len(rows))
    for p in rows:
        date = p.created_at.strftime('%Y-%m-%d %H:%M') if p.created_at else '-'
        out('  %s | %s | %s | %s | пакет: %s | %.2f %s%s' % (
            date, p.provider, p.external_id, p.status, p.plan_name, p.amount or 0, p.currency,
            ' | зачтён вручную' if MARK in (p.description or '') else ''))
    risky = [p for p in rows if (p.status == 'completed_unclaimed' or p.plan_name == 'unknown')
             and MARK not in (p.description or '')]
    if risky:
        out('ВНИМАНИЕ: есть платежи без начисления (completed_unclaimed или пакет unknown): '
            + ', '.join(str(p.external_id) for p in risky))
        out('Если начисляете за один из них, укажите --payment НОМЕР, иначе возможно двойное начисление.')
    if payment_id:
        _check_payment(payment_id, email)
        out('Платёж %s будет помечен зачтённым.' % payment_id)

    user_id = user.id
    out('Было %d, станет %d (добавляется %d).' % (before, before + credits, credits))
    db.session.rollback()          # не держим транзакцию, пока человек думает
    answer = input_fn('Начислить? Напишите ДА (или YES): ')
    if (answer or '').strip().upper() not in YES:
        out('Отменено. Ничего не изменено.')
        return 1

    # Всё одной транзакцией: строка подписки и платёж блокируются до commit.
    sub = Subscription.query.filter_by(user_id=user_id, status='active').with_for_update().first()
    if sub is None:
        raise Refused('Активная подписка исчезла. Ничего не изменено.')
    payment = _check_payment(payment_id, email) if payment_id else None
    before = sub.credits_remaining()
    sub.credits_granted += credits
    sub.improvement_credits = (sub.improvement_credits or 0) + credits // 2     # как в record_paid_order
    if payment is not None:
        payment.user_id = user_id
        payment.status = 'completed'
        payment.description = (payment.description or '')[:255 - len(MARK)] + MARK
    note = 'Manual credit: +%d' % credits
    if payment_id:
        note += ' for payment %s' % payment_id
    db.session.add(Payment(user_id=user_id, payer_email=email, amount=0.0, currency='usd', status='completed',
                           provider='manual', external_id='manual-' + uuid.uuid4().hex, plan_name='manual',
                           description=note[:255]))
    db.session.commit()

    db.session.expire_all()
    after = Subscription.query.filter_by(user_id=user_id, status='active').first().credits_remaining()
    out('Готово. Было %d, стало %d.' % (before, after))
    return 0


def main(argv=None, input_fn=input, secret_fn=getpass.getpass, out=print):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        out(USAGE)
        return 2
    try:
        email, credits, payment_id = _parse(argv)
    except Refused as e:
        out(str(e))
        out(USAGE)
        return 2

    try:
        url = (secret_fn('Адрес базы (ввод скрыт, вставьте и нажмите Enter): ') or '').strip()
        if not url:
            out('Адрес не введён. Ничего не изменено.')
            return 1
        app = make_app(url)
        host = make_url(app.config['SQLALCHEMY_DATABASE_URI']).host
        out('Подключение к базе: %s' % (host or 'локальный файл'))
        with app.app_context():
            try:
                return _run(email, credits, payment_id, input_fn, out)
            finally:
                db.session.rollback()
    except Refused as e:
        out(str(e))
    except (KeyboardInterrupt, EOFError):
        out('\nПрервано. Проверьте баланс повторным запуском.')
    except Exception as e:
        # Только тип ошибки: текст исключения может содержать адрес базы с паролем.
        out('Ошибка базы или подключения (%s). Проверьте адрес базы и интернет.' % type(e).__name__)
        out('Чтобы узнать, прошло ли начисление, запустите команду ещё раз и ответьте НЕТ.')
    return 1


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='replace')        # консоль Windows без нужной кодировки не роняет скрипт
        except Exception:
            pass
    sys.exit(main())
