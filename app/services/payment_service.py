# app/services/payment_service.py
"""
Зачисление оплаченного заказа, не привязанное к провайдеру (Lemon Squeezy, позже Dodo Payments, Polar).

Маршрут провайдера только проверяет подпись, разбирает payload и определяет пакет (app/utils/plans.py),
затем вызывает record_paid_order(...). Вся логика "оплачено -> начислить кредиты" живёт здесь.
"""
import logging

from app import db
from app.models.user import User
from app.models.payment import Payment
from app.utils.constants import PROVIDER_LABELS
from app.utils.plans import credits_for_plan

logger = logging.getLogger(__name__)

RESULT_OK = 'ok'
RESULT_DUPLICATE = 'duplicate'
RESULT_ERROR = 'error'


def record_paid_order(provider, external_id, email, amount, currency, plan):
    """
    Записать оплаченный заказ и начислить кредиты.

    provider    -- 'lemonsqueezy' | 'dodo' | 'polar' (значение Payment.provider)
    external_id -- id заказа у провайдера (идемпотентность)
    email       -- email покупателя (сравнивается в нижнем регистре, без пробелов по краям)
    amount      -- сумма в основных единицах (доллары)
    currency    -- код валюты ('usd' по умолчанию)
    plan        -- имя пакета ('credits5', 'credits30') или None, если пакет не определён

    Возвращает 'ok', 'duplicate' или 'error' ('error' -> вызывающий отвечает 500, провайдер повторит запрос).
    Пакет не определён: платёж записывается, кредиты НЕ начисляются (plan_name='unknown').
    """
    label = PROVIDER_LABELS.get(provider, provider)
    user_email = (email or '').strip().lower()
    currency = currency or 'usd'

    # Неизвестное имя пакета приравнивается к "пакет не определён" (credits_for_plan даёт 0).
    if not isinstance(plan, str) or not plan.strip() or credits_for_plan(plan) == 0:
        plan = None

    credits = credits_for_plan(plan) if plan is not None else 0
    plan_name = plan if plan is not None else 'unknown'
    order_description = '%s order' % label
    unclaimed_description = '%s order (unclaimed, waiting for registration)' % label
    if plan is None:
        note = ' - unknown plan: credits NOT applied, needs manual review'
        order_description += note
        unclaimed_description += note

    try:
        # --- Идемпотентность ---
        existing = Payment.query.filter_by(external_id=external_id).first()
        if existing:
            return RESULT_DUPLICATE

        # --- Найти пользователя, создать Payment ---
        user = User.query.filter_by(email=user_email).first()

        if plan is None:
            # Без email: только id заказа и сумма.
            logger.error(
                "%s webhook: unknown plan, credits NOT applied "
                "(order %s, amount %s)", label, external_id, amount
            )

        if user:
            subscription = user.get_active_subscription()
            if subscription:
                subscription.improvement_credits += credits // 2   # legacy-статистика, читается /subscription/current
                subscription.credits_granted += credits            # новый единый пул — реальный источник доступа
            else:
                # Защитный случай — не должен происходить в норме
                # (подписка создаётся при регистрации), но не роняем вебхук.
                logger.error(
                    "%s webhook: user %s has no active subscription, "
                    "credits not applied (order %s)", label, user_email, external_id
                )

            payment = Payment(
                user_id=user.id,
                payer_email=user_email,
                amount=amount,
                currency=currency,
                status='completed',
                provider=provider,
                external_id=external_id,
                plan_name=plan_name,
                description=order_description,
            )
        else:
            logger.warning(
                "%s payment for unknown user: %s, order %s",
                label, user_email, external_id
            )
            # Платёж запоминается как "unclaimed": кредиты начислит
            # AuthService.register, когда пользователь с этим email
            # зарегистрируется (сопоставление по payer_email).
            payment = Payment(
                user_id=None,
                payer_email=user_email,
                amount=amount,
                currency=currency,
                status='completed_unclaimed',
                provider=provider,
                external_id=external_id,
                plan_name=plan_name,
                description=unclaimed_description,
            )

        db.session.add(payment)
        db.session.commit()

    except Exception:
        # Ошибка ДО успешного commit — платёж точно не сохранён.
        # Вызывающий вернёт 500 -> провайдер повторит запрос; идемпотентность через
        # external_id защитит от задвоения при повторе.
        db.session.rollback()
        logger.exception(
            "%s webhook failed before commit (order %s)", label, external_id
        )
        return RESULT_ERROR

    return RESULT_OK
