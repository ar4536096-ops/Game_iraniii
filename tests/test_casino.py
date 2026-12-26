"""Offline tests: run with  python -m unittest discover -s tests -v"""
import os
import random
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import games
from db import DAILY_BONUS, START_BALANCE, Database


class TestSlot(unittest.TestCase):
    def test_triple_payout(self):
        self.assertEqual(games.slot_multiplier(("💎", "💎", "💎")), 50)
        self.assertEqual(games.slot_multiplier(("7️⃣", "7️⃣", "7️⃣")), 100)
        self.assertEqual(games.slot_multiplier(("🍒", "🍒", "🍒")), 10)

    def test_pair_and_lose(self):
        self.assertEqual(games.slot_multiplier(("🍒", "🍒", "🍋")), 2)
        self.assertEqual(games.slot_multiplier(("🍒", "🍋", "🍇")), 0)

    def test_spin_shape(self):
        rng = random.Random(1)
        for _ in range(200):
            reels, mult = games.slot_spin(rng)
            self.assertEqual(len(reels), 3)
            self.assertEqual(mult, games.slot_multiplier(reels))


class TestDiceCoin(unittest.TestCase):
    def test_dice_range(self):
        rng = random.Random(2)
        rolls = {games.roll_dice(rng) for _ in range(200)}
        self.assertEqual(rolls, {1, 2, 3, 4, 5, 6})

    def test_coin(self):
        rng = random.Random(3)
        self.assertEqual({games.flip_coin(rng) for _ in range(50)}, {"heads", "tails"})


class TestRoulette(unittest.TestCase):
    def test_colors_partition(self):
        self.assertEqual(games.RED_NUMBERS | games.BLACK_NUMBERS, set(range(1, 37)))
        self.assertFalse(games.RED_NUMBERS & games.BLACK_NUMBERS)

    def test_payouts(self):
        self.assertEqual(games.roulette_multiplier("red", 1), 2)
        self.assertEqual(games.roulette_multiplier("red", 2), 0)
        self.assertEqual(games.roulette_multiplier("black", 2), 2)
        self.assertEqual(games.roulette_multiplier("even", 2), 2)
        self.assertEqual(games.roulette_multiplier("odd", 3), 2)
        self.assertEqual(games.roulette_multiplier("red", 0), 0)
        self.assertEqual(games.roulette_multiplier("even", 0), 0)
        self.assertEqual(games.roulette_multiplier("num:17", 17), 36)
        self.assertEqual(games.roulette_multiplier("num:17", 18), 0)
        self.assertEqual(games.roulette_multiplier("green", 0), 36)


class TestCrash(unittest.TestCase):
    def test_range(self):
        rng = random.Random(4)
        for _ in range(500):
            cp = games.crash_point(rng)
            self.assertGreaterEqual(cp, 1.0)
            self.assertLessEqual(cp, 100.0)


class TestBlackjack(unittest.TestCase):
    def test_hand_value_aces(self):
        self.assertEqual(games.hand_value([11, 6]), 17)
        self.assertEqual(games.hand_value([11, 11]), 12)
        self.assertEqual(games.hand_value([10, 11]), 21)
        self.assertEqual(games.hand_value([10, 9, 5]), 24)
        self.assertEqual(games.hand_value([11, 5, 10]), 16)

    def test_settle(self):
        self.assertEqual(games.blackjack_settle([11, 10], [10, 7], 100), (2.5, "blackjack"))
        self.assertEqual(games.blackjack_settle([10, 10], [10, 9], 100), (2.0, "win"))
        self.assertEqual(games.blackjack_settle([10, 9], [10, 10], 100), (0.0, "lose"))
        self.assertEqual(games.blackjack_settle([10, 9], [10, 9], 100), (1.0, "push"))
        self.assertEqual(games.blackjack_settle([10, 9, 5], [10, 7], 100), (0.0, "bust"))
        self.assertEqual(games.blackjack_settle([10, 9], [10, 6, 10], 100), (2.0, "win"))  # dealer bust
        self.assertTrue(games.dealer_should_hit([10, 6]))
        self.assertFalse(games.dealer_should_hit([10, 7]))


class TestDatabase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self.tmp.name, "test.db"))

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_new_user_balance(self):
        u = self.db.get_or_create_user(42, "ali")
        self.assertEqual(u["balance"], START_BALANCE)

    def test_debit_credit(self):
        self.db.get_or_create_user(1)
        self.assertTrue(self.db.debit(1, 100))
        self.assertEqual(self.db.get_balance(1), START_BALANCE - 100)
        self.assertFalse(self.db.debit(1, START_BALANCE))  # insufficient (only 900 left)
        self.assertEqual(self.db.get_balance(1), START_BALANCE - 100)  # unchanged
        self.assertEqual(self.db.credit(1, 250), START_BALANCE + 150)

    def test_daily_once(self):
        self.db.get_or_create_user(2)
        self.assertTrue(self.db.claim_daily(2, today="2026-12-26"))
        self.assertFalse(self.db.claim_daily(2, today="2026-12-26"))
        self.assertTrue(self.db.claim_daily(2, today="2026-12-27"))
        self.assertEqual(self.db.get_balance(2), START_BALANCE + 2 * DAILY_BONUS)

    def test_record_result_and_top(self):
        self.db.get_or_create_user(1, "a")
        self.db.get_or_create_user(2, "b")
        self.db.credit(2, 5000)
        self.db.record_result(1, 100, 250)
        top = self.db.top_users(2)
        self.assertEqual(top[0]["username"], "b")
        u = self.db.get_or_create_user(1)
        self.assertEqual((u["wins"], u["losses"], u["biggest_win"]), (1, 0, 150))


if __name__ == "__main__":
    unittest.main()
