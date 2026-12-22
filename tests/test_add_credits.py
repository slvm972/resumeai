"""
Цикл P9: tools/add_credits.py на временной SQLite. Боевая база и сеть не используются.
Запуск: python -m pytest tests/test_add_credits.py -q
"""
import importlib.util
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
SCRIPT = os.path.join(ROOT, 'tools', 'add_credits.py')

spec = importlib.util.spec_from_file_location('add_credits_tool', SCRIPT)
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

from app import db
from app.models import Payment, User
from app.services.auth_service import AuthService
from app.services.payment_service import record_paid_order

EMAIL = 'buyer@example.com'


@pytest.fixture
def env(tmp_path):
    url = 'sqlite:///' + str(tmp_path / 'test.db').replace('\\', '/')
    app = tool.make_app(url)
    with app.app_context():
        db.create_all()                       # только в тесте: сам скрипт таблиц не создаёт
        assert AuthService.register(EMAIL, 'somepassword123')['success']
    yield app, url
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


def run(url, *args, answer='ДА'):
    lines, asked = [], []

    def ask(prompt):
        asked.append(prompt)
        return answer
    code = tool.main(list(args), input_fn=ask, secret_fn=lambda p: url, out=lines.append)
    return code, '\n'.join(lines), asked


def state(app, email=EMAIL):
    with app.app_context():
        sub = User.query.filter_by(email=email).first().get_active_subscription()
        return sub.credits_granted, sub.improvement_credits


def rows(app):
    with app.app_context():
        return {p.external_id: (p.provider, p.status, p.user_id, p.amount, p.plan_name, p.description)
                for p in Payment.query.all()}


def add_payment(app, external_id='pay_x', email=EMAIL, status='completed_unclaimed', plan='credits5', user_id=None):
    with app.app_context():
        db.session.add(Payment(user_id=user_id, payer_email=email, amount=9.99, currency='usd', status=status,
                               provider='dodo', external_id=external_id, plan_name=plan, description='Dodo Payments order'))
        db.session.commit()


@pytest.mark.parametrize('answer', ['ДА', ' да ', 'YES', 'yes'])
def test_credits_are_added_and_manual_record_is_written(env, answer):
    app, url = env
    code, text, asked = run(url, '  Buyer@Example.COM ', '10', answer=answer)
    assert code == 0 and len(asked) == 1
    assert state(app) == (12, 5) and 'Было 2, стало 12.' in text
    (ext, row), = rows(app).items()
    assert ext.startswith('manual-') and row[:4] == ('manual', 'completed', 1, 0.0)
    assert row[4] == 'manual'


@pytest.mark.parametrize('answer', ['', 'нет', 'y', 'Д', 'ok'])
def test_any_other_answer_changes_nothing(env, answer):
    app, url = env
    code, text, _ = run(url, EMAIL, '10', answer=answer)
    assert code == 1 and 'Отменено' in text and 'Было 2, станет 12' in text
    assert state(app) == (2, 0) and rows(app) == {}


def test_unknown_email_creates_nothing(env):
    app, url = env
    code, text, asked = run(url, 'nobody@example.com', '10')
    assert code == 1 and 'не найден' in text and asked == []
    with app.app_context():
        assert User.query.count() == 1 and Payment.query.count() == 0


@pytest.mark.parametrize('value', ['0', '101', '-1', '1.5', 'abc', '', '²'])
def test_credits_out_of_bounds_refused_before_asking_for_the_database(value):
    called = []
    code = tool.main([EMAIL, value], secret_fn=lambda p: called.append(p), out=lambda s: None)
    assert code == 2 and called == []


@pytest.mark.parametrize('value,granted', [('1', 3), ('100', 102)])
def test_credits_bounds_accepted(env, value, granted):
    app, url = env
    assert run(url, EMAIL, value)[0] == 0
    assert state(app)[0] == granted


def test_history_is_listed_with_double_credit_warning(env):
    app, url = env
    add_payment(app, 'pay_unclaimed')
    add_payment(app, 'pay_unknown', status='completed', plan='unknown', user_id=1)
    code, text, _ = run(url, EMAIL, '10', answer='нет')
    for part in ('pay_unclaimed', 'pay_unknown', 'completed_unclaimed', 'unknown', '9.99', 'двойное начисление'):
        assert part in text


def test_payment_option_marks_payment_so_nothing_is_credited_twice(env):
    app, url = env
    add_payment(app, 'pay_x')
    assert run(url, EMAIL, '10', '--payment', 'pay_x')[0] == 0
    row = rows(app)['pay_x']
    assert row[1] == 'completed' and row[2] == 1 and row[5].endswith('(credited manually)')
    with app.app_context():                                             # повторный вебхук того же платежа
        assert record_paid_order('dodo', 'pay_x', EMAIL, 9.99, 'usd', 'credits5') == 'duplicate'
    assert state(app) == (12, 5)
    code, text, _ = run(url, EMAIL, '10', '--payment', 'pay_x')         # повторный запуск скрипта
    assert code == 1 and 'уже зачтён' in text and state(app) == (12, 5)
    with app.app_context():                                             # регистрация платёж повторно не забирает
        db.session.delete(User.query.filter_by(email=EMAIL).first().get_active_subscription())
        db.session.delete(User.query.filter_by(email=EMAIL).first())
        db.session.commit()
        assert AuthService.register(EMAIL, 'somepassword123')['success']
    assert state(app) == (2, 0)


def test_unknown_plan_payment_can_be_credited_once(env):
    app, url = env
    add_payment(app, 'pay_u', status='completed', plan='unknown', user_id=1)
    assert run(url, EMAIL, '30', '--payment', 'pay_u')[0] == 0
    assert run(url, EMAIL, '30', '--payment', 'pay_u')[0] == 1
    assert state(app) == (32, 15)


@pytest.mark.parametrize('kwargs', [
    dict(email='other@example.com'),
    dict(status='completed', user_id=1),                # уже начислен вебхуком
    dict(status='refunded'),
])
def test_foreign_or_credited_payment_is_refused(env, kwargs):
    app, url = env
    add_payment(app, 'pay_x', **kwargs)
    before = rows(app)
    code, text, asked = run(url, EMAIL, '10', '--payment', 'pay_x')
    assert code == 1 and asked == [] and state(app) == (2, 0) and rows(app) == before


def test_missing_payment_number_is_refused(env):
    app, url = env
    code, text, asked = run(url, EMAIL, '10', '--payment', 'no_such')
    assert code == 1 and asked == [] and state(app) == (2, 0)


@pytest.mark.parametrize('url', [
    'postgres://owner:S3cretPass@127.0.0.1:1/db',
    'postgresql://owner:S3cretPass@127.0.0.1:1/db?bad_option=S3cretPass',
    'nonsense://owner:S3cretPass@host/db',
    'S3cretPass is not an url',
])
def test_database_address_never_appears_in_output(url, capsys, caplog):
    code, text, asked = run(url, EMAIL, '10')
    captured = capsys.readouterr()
    everything = text + captured.out + captured.err + caplog.text
    assert code == 1 and asked == []
    assert 'S3cretPass' not in everything and 'owner' not in everything


def test_local_dotenv_and_environment_do_not_replace_typed_address(env, monkeypatch):
    app, url = env
    monkeypatch.setenv('DATABASE_URL', 'postgresql://wrong:wrong@127.0.0.1:1/wrong')
    assert run(url, EMAIL, '10')[0] == 0
    assert state(app)[0] == 12


def test_script_does_not_create_tables(tmp_path):
    url = 'sqlite:///' + str(tmp_path / 'empty.db').replace('\\', '/')
    code, text, _ = run(url, EMAIL, '10')
    assert code == 1 and 'OperationalError' in text
    path = tmp_path / 'empty.db'
    assert not path.exists() or path.stat().st_size == 0


def test_run_without_arguments_prints_help_on_narrow_console():
    env_vars = dict(os.environ, PYTHONIOENCODING='ascii')
    res = subprocess.run([sys.executable, SCRIPT], capture_output=True, env=env_vars, timeout=60)
    assert res.returncode == 2 and b'--payment' in res.stdout and b'Traceback' not in res.stderr
