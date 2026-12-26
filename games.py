"""Pure casino game logic (no Telegram, no DB) — fully unit-testable."""
from __future__ import annotations

import random
from collections import Counter

# ---------------------------------------------------------------- slot
SLOT_SYMBOLS = ["🍒", "🍋", "🍇", "⭐", "💎", "7️⃣"]
SLOT_WEIGHTS = [30, 25, 20, 12, 8, 5]
# total return multiplier (bet + profit) for three of a kind
SLOT_TRIPLE_PAYOUT = {
    "🍒": 10,
    "🍋": 15,
    "🍇": 20,
    "⭐": 30,
    "💎": 50,
    "7️⃣": 100,
}
SLOT_PAIR_PAYOUT = 2  # any pair returns double


def slot_multiplier(reels) -> float:
    """Given 3 symbols, return payout multiplier (0 = lose)."""
    counts = Counter(reels)
    if len(counts) == 1:  # three of a kind
        return float(SLOT_TRIPLE_PAYOUT[reels[0]])
    if 2 in counts.values():  # exactly one pair
        return float(SLOT_PAIR_PAYOUT)
    return 0.0


def slot_spin(rng: random.Random | None = None):
    rng = rng or random
    reels = tuple(rng.choices(SLOT_SYMBOLS, weights=SLOT_WEIGHTS, k=3))
    return reels, slot_multiplier(reels)


# ---------------------------------------------------------------- dice
def roll_dice(rng: random.Random | None = None) -> int:
    rng = rng or random
    return rng.randint(1, 6)


DICE_EXACT_PAYOUT = 6


# ---------------------------------------------------------------- coin flip
def flip_coin(rng: random.Random | None = None) -> str:
    rng = rng or random
    return rng.choice(["heads", "tails"])


# ---------------------------------------------------------------- roulette
RED_NUMBERS = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}
BLACK_NUMBERS = set(range(1, 37)) - RED_NUMBERS


def spin_roulette(rng: random.Random | None = None) -> int:
    rng = rng or random
    return rng.randint(0, 36)


def roulette_multiplier(choice: str, winning: int) -> float:
    """choice: red|black|even|odd|green(0)|num:<n>  -> total payout multiplier."""
    choice = str(choice).lower()
    if choice.startswith("num:"):
        try:
            n = int(choice.split(":", 1)[1])
        except (ValueError, IndexError):
            return 0.0
        return 36.0 if winning == n else 0.0
    if choice == "green":
        return 36.0 if winning == 0 else 0.0
    if winning == 0:  # 0 loses every colour/parity bet
        return 0.0
    if choice == "red":
        return 2.0 if winning in RED_NUMBERS else 0.0
    if choice == "black":
        return 2.0 if winning in BLACK_NUMBERS else 0.0
    if choice == "even":
        return 2.0 if winning % 2 == 0 else 0.0
    if choice == "odd":
        return 2.0 if winning % 2 == 1 else 0.0
    return 0.0


def roulette_color(n: int) -> str:
    if n == 0:
        return "🟢 سبز (۰)"
    return "🔴 قرمز" if n in RED_NUMBERS else "⚫ سیاه"


# ---------------------------------------------------------------- crash
def crash_point(rng: random.Random | None = None) -> float:
    """Standard crash-game distribution, capped at 100x, ~3% instant crash."""
    rng = rng or random
    if rng.random() < 0.03:
        return 1.0
    cp = 0.99 / (1.0 - rng.random())
    return round(min(max(cp, 1.0), 100.0), 2)


# ---------------------------------------------------------------- blackjack
RANKS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]
SUITS = ["♠", "♥", "♦", "♣"]
RANK_VALUES = {
    "A": 11, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7,
    "8": 8, "9": 9, "10": 10, "J": 10, "Q": 10, "K": 10,
}


def draw_card(rng: random.Random | None = None):
    """Return (label, value) e.g. ('A♠', 11). Infinite-deck sampling is fine
    for a casual virtual-coin bot."""
    rng = rng or random
    rank = rng.choice(RANKS)
    suit = rng.choice(SUITS)
    return f"{rank}{suit}", RANK_VALUES[rank]


def hand_value(values) -> int:
    """Blackjack total; aces count 11, downgraded to 1 when busting."""
    total = sum(values)
    aces = list(values).count(11)
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


def is_blackjack(values) -> bool:
    return len(values) == 2 and hand_value(values) == 21


def dealer_should_hit(values) -> bool:
    return hand_value(values) < 17


def blackjack_settle(player_values, dealer_values, bet: int) -> tuple[float, str]:
    """Return (total payout multiplier, result_key).

    result_key: blackjack | win | push | lose | bust
    """
    p_bj, d_bj = is_blackjack(player_values), is_blackjack(dealer_values)
    p_total, d_total = hand_value(player_values), hand_value(dealer_values)
    if p_total > 21:
        return 0.0, "bust"
    if p_bj and d_bj:
        return 1.0, "push"
    if p_bj:
        return 2.5, "blackjack"  # stake back + 3:2 profit
    if d_bj:
        return 0.0, "lose"
    if d_total > 21:
        return 2.0, "win"
    if p_total > d_total:
        return 2.0, "win"
    if p_total == d_total:
        return 1.0, "push"
    return 0.0, "lose"
