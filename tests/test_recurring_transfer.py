"""固定支出的转账规则：到期生成一笔带转入账户的转账。"""

from __future__ import annotations

import unittest
from datetime import date

from sqlalchemy import select

from app.db.models import Account, RecurringRule, Transaction
from app.db.repo import create
from app.db.session import session_scope
from app.services import budget as budget_service
from app.services.finance import account_balances

from tests.helpers import reset_db, seed


class RecurringTransferTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_db()
        self.ids = seed()

    def _target(self) -> str:
        with session_scope() as session:
            account = create(session, Account, name="现金", kind="现金", initial_balance=0)
            return account.id

    def test_due_transfer_moves_money_to_the_other_account(self) -> None:
        target_id = self._target()
        today = date(2026, 11, 21)
        with session_scope() as session:
            create(
                session,
                RecurringRule,
                name="还信用卡",
                kind="transfer",
                amount=200,
                category="转账",
                account_id=self.ids["account_id"],
                to_account_id=target_id,
                period="month",
                day=1,
                next_date=date(2026, 11, 1),
                active=True,
            )

        created = budget_service.generate_due(today)
        self.assertEqual(created, 1)
        with session_scope() as session:
            tx = session.scalar(select(Transaction).where(Transaction.note == "[周期] 还信用卡"))
            self.assertEqual(tx.kind, "transfer")
            self.assertEqual(tx.account_id, self.ids["account_id"])
            self.assertEqual(tx.to_account_id, target_id)
            self.assertEqual(tx.category, "转账")
            balances = account_balances(session)
        self.assertEqual(balances[self.ids["account_id"]], 9767.5)  # 10000 - 午饭 32.5 - 转出 200
        self.assertEqual(balances[target_id], 200.0)
        self.assertEqual(budget_service.monthly_fixed_total(), 0)

    def test_transfer_without_destination_is_not_generated(self) -> None:
        today = date(2026, 11, 21)
        with session_scope() as session:
            rule = create(
                session,
                RecurringRule,
                name="缺转入账户",
                kind="transfer",
                amount=50,
                account_id=self.ids["account_id"],
                to_account_id="",
                period="month",
                day=1,
                next_date=date(2026, 11, 1),
                active=True,
            )
            rule_id = rule.id

        self.assertEqual(budget_service.generate_due(today), 0)
        with session_scope() as session:
            stored = session.get(RecurringRule, rule_id)
            count = session.scalar(
                select(Transaction).where(Transaction.note == "[周期] 缺转入账户")
            )
            self.assertIsNone(count)
            self.assertEqual(stored.next_date, date(2026, 11, 1))
