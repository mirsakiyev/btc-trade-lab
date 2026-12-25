"""Restart and retry through the fee-bearing exit and late payments."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from btclab.research import CloseRequest
from . import test_open_margin_journal as margin
from .fixtures import C, quote, rows, trade
from .test_open_margin import opening, payment, posted, uncertain
from .test_strategy_exit import FEES, SIDES, StrategyExitCase, trigger


class StrategyExitJournal(margin.JournalCase, StrategyExitCase):
    setUp = margin.MarginJournal.setUp
    controls = margin.MarginJournal.controls
    exercise = margin.MarginJournal.exercise

    def test_every_prefix_redelivery_and_abrupt_exit_during_fill(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            for short, side, price, stop in SIDES:
                tie = payment(600, -1, "tie", 450)
                calls = [*opening(short)[1:], ("advance", 220), CloseRequest("request", C, 240, 250),
                         trade(300, stop), quote(450, price, side, name="exit"), ("advance", 450),
                         payment(600, -1, effective=449), tie, payment(600, -1, "after", 451),
                         ("advance", 600)]
                with patch.object(margin, "OPTIONS", FEES):
                    plain, control = self.controls(side, calls)
                fee, fees, cash, fill_cash = (
                    ("2.47500000", "4.975", "10044.025", "10045.02500000") if short else
                    ("2.52500000", "5.025", "10043.975", "10044.97500000"))
                self.check_fill(plain, short, price, at=450, pending=trigger(250, 240, 450),
                                rate=".0005", fee=fee, fees=fees, cash=cash, fill_cash=fill_cash,
                                funding=-1, after=(posted(-1),), status="UNRESOLVED")
                self.assertEqual(rows(plain, "EXCLUDED"), [
                    uncertain(tie, 450, end=451),
                    (600, "EXCLUDED", dict(reason="AFTER_EXIT", exposure="FLAT",
                                           source_id="after", effective_at=451, amount=-1)),
                ])
                jobs = {b: pool.submit(self.exercise, side, calls, control, b) for b in margin.BOUNDARIES}
                for boundary, job in jobs.items():
                    with self.subTest(side=side, boundary=boundary):
                        job.result()
