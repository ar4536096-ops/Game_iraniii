#!/usr/bin/env python3
"""
🎰 ربات کازینوی تلگرام — Fake-coin casino bot (no real money).

Activation:
  1) Open Telegram -> @BotFather -> /newbot -> copy the token.
  2) cp .env.example .env  and put TELEGRAM_BOT_TOKEN=<token> in it.
  3) pip install -r requirements.txt
  4) python bot.py

Never commit or share your token. Without a token the bot prints
activation instructions and exits (Telegram API is unreachable without it).
"""
from __future__ import annotations

import logging
import os
import random
import sys

try:  # optional .env support
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # pragma: no cover
    pass

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

import games
from db import DAILY_BONUS, Database

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s", level=logging.INFO
)
log = logging.getLogger("casino-bot")

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
DB_PATH = os.getenv("DATABASE_PATH", "casino.db")
ADMIN_IDS = {
    int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x.isdigit()
}
WEBHOOK_URL = os.getenv("WEBHOOK_URL", "").strip()  # e.g. https://example.com/hook
PORT = int(os.getenv("PORT", "8080"))

db = Database(DB_PATH)

BET_AMOUNTS = [10, 50, 100, 500, 1000, 5000]
# in-memory flow state: user_id -> {"game": str, "bet": int, "stage": str}
flow: dict[int, dict] = {}
# blackjack sessions: user_id -> {"bet", "player": [(label,val)], "dealer": [...]}
bj_sessions: dict[int, dict] = {}

# ------------------------------------------------------------------ helpers

def fmt(n: float) -> str:
    return f"{int(n):,}"


def user_of(update: Update) -> tuple[int, str]:
    u = update.effective_user
    return u.id, (u.username or u.first_name or "")


def balance_text(user_id: int, username: str = "") -> str:
    bal = db.get_balance(user_id, username)
    u = db.get_or_create_user(user_id, username)
    return (
        f"🪙 موجودی: {fmt(bal)} سکه\n"
        f"🎮 بازی‌ها: {u['games_played']} | ✅ برد: {u['wins']} | ❌ باخت: {u['losses']}\n"
        f"🏆 بزرگ‌ترین برد: {fmt(u['biggest_win'])}"
    )


def main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎰 اسلات", callback_data="g:slot"),
         InlineKeyboardButton("🎲 تاس", callback_data="g:dice")],
        [InlineKeyboardButton("🪙 شیر/خط", callback_data="g:coin"),
         InlineKeyboardButton("🎡 رولت", callback_data="g:roulette")],
        [InlineKeyboardButton("🃏 بلک‌جک", callback_data="g:bj"),
         InlineKeyboardButton("🚀 کرش", callback_data="g:crash")],
        [InlineKeyboardButton("💰 موجودی / جایزه روزانه", callback_data="menu:bal")],
    ])


def bet_keyboard() -> InlineKeyboardMarkup:
    row = [InlineKeyboardButton(f"{fmt(a)}", callback_data=f"b:{a}") for a in BET_AMOUNTS]
    return InlineKeyboardMarkup(
        [row[i:i + 3] for i in range(0, len(row), 3)]
        + [[InlineKeyboardButton("🏠 منوی اصلی", callback_data="menu:home")]]
    )


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔁 بازی دوباره", callback_data="menu:again"),
         InlineKeyboardButton("🏠 منوی اصلی", callback_data="menu:home")],
    ])


GAME_NAMES = {
    "slot": "🎰 اسلات",
    "dice": "🎲 تاس",
    "coin": "🪙 شیر/خط",
    "roulette": "🎡 رولت",
    "bj": "🃏 بلک‌جک",
    "crash": "🚀 کرش",
}


def settle(user_id: int, bet: int, payout_multiplier: float) -> tuple[int, int]:
    """Credit winnings (stake was debited at bet time) + record stats."""
    payout = int(bet * payout_multiplier)
    if payout > 0:
        db.credit(user_id, payout)
    db.record_result(user_id, bet, payout)
    return payout, db.get_balance(user_id)


def result_text(title: str, detail: str, bet: int, payout: int, balance: int) -> str:
    profit = payout - bet
    headline = "🎉 برد!" if profit > 0 else ("➖ تساوی (پول برگشت)" if profit == 0 else "😢 باخت")
    return (
        f"{title}\n{detail}\n\n"
        f"{headline}  {'+' if profit > 0 else ''}{fmt(profit)} سکه\n"
        f"💵 پرداخت: {fmt(payout)} | 🪙 موجودی جدید: {fmt(balance)}"
    )


def parse_bet(update: Update, args, default: int = 100) -> int | None:
    """Return bet from args[0] or default; None -> caller shows usage."""
    if not args:
        return default
    try:
        bet = int(args[0])
    except ValueError:
        return None
    return bet if bet > 0 else None


async def start_bet(update, user_id: int, username: str, game: str, bet: int,
                    choice: str = "") -> bool:
    """Debit stake. `update` may be an Update or a CallbackQuery."""
    message = getattr(update, "effective_message", None) or getattr(update, "message", None)
    if bet <= 0:
        await message.reply_text("⚠️ مبلغ شرط باید عدد مثبت باشد.")
        return False
    if not db.debit(user_id, bet):
        bal = db.get_balance(user_id, username)
        await message.reply_text(
            f"❌ موجودی کافی نیست! شرط: {fmt(bet)} | موجودی: {fmt(bal)}\n"
            f"با /daily هر روز {fmt(DAILY_BONUS)} سکه رایگان بگیر."
        )
        return False
    flow[user_id] = {"game": game, "bet": bet, "choice": choice}
    return True


# ------------------------------------------------------------------ game plays (shared by commands & buttons)
# Each returns (title, detail, payout_multiplier). Stake already debited.

def play_slot() -> tuple[str, str, float]:
    reels, mult = games.slot_spin()
    detail = f"{' | '.join(reels)}"
    if mult >= 100:
        detail += "\n💎💎💎 جک‌پات!!!"
    elif mult > 2:
        detail += "\n🔥 سه‌تای هم‌شکل!"
    elif mult == 2:
        detail += "\n✨ جفت!"
    return "🎰 نتیجه اسلات", detail, mult


def play_coin(choice: str) -> tuple[str, str, float]:
    result = games.flip_coin()
    fa = {"heads": "شیر 🦁", "tails": "خط 🌿"}
    detail = f"نتیجه: {fa[result]} | انتخاب تو: {fa.get(choice, choice)}"
    return "🪙 شیر/خط", detail, 2.0 if result == choice else 0.0


def play_dice(choice) -> tuple[str, str, float]:
    roll = games.roll_dice()
    faces = {1: "⚀", 2: "⚁", 3: "⚂", 4: "⚃", 5: "⚄", 6: "⚅"}
    if choice == "over":  # 4-6
        detail = f"تاس: {faces[roll]} ({roll}) | انتخاب: بزرگ (۴ تا ۶)"
        return "🎲 تاس", detail, 2.0 if roll >= 4 else 0.0
    if choice == "under":  # 1-3
        detail = f"تاس: {faces[roll]} ({roll}) | انتخاب: کوچک (۱ تا ۳)"
        return "🎲 تاس", detail, 2.0 if roll <= 3 else 0.0
    detail = f"تاس: {faces[roll]} ({roll}) | حدس تو: {choice}"
    return "🎲 تاس", detail, float(games.DICE_EXACT_PAYOUT) if roll == int(choice) else 0.0


def play_roulette(choice: str) -> tuple[str, str, float]:
    n = games.spin_roulette()
    labels = {"red": "🔴 قرمز", "black": "⚫ سیاه", "even": "زوج", "odd": "فرد",
              "green": "🟢 سبز (۰)"}
    label = labels.get(choice, f"عدد {choice.split(':')[-1]}" if choice.startswith("num:") else choice)
    detail = f"عدد برنده: {n} {games.roulette_color(n)} | انتخاب تو: {label}"
    return "🎡 رولت", detail, games.roulette_multiplier(choice, n)


def play_crash(target: float) -> tuple[str, str, float]:
    cp = games.crash_point()
    detail = f"💥 کرش روی: {cp:.2f}x | هدف تو: {target:.1f}x"
    if cp >= target:
        detail += "\n🚀 قبل از کرش برداشتی!"
        return "🚀 کرش", detail, target
    detail += "\n💥 بازی کرش کرد و تو برداشتی... دیر شد!"
    return "🚀 کرش", detail, 0.0


# ------------------------------------------------------------------ blackjack

def bj_hand_text(session: dict, hide_hole: bool = True) -> str:
    p_labels = [c[0] for c in session["player"]]
    p_total = games.hand_value([c[1] for c in session["player"]])
    if hide_hole:
        d_labels = [session["dealer"][0][0], "🂠"]
        d_total = session["dealer"][0][1]
    else:
        d_labels = [c[0] for c in session["dealer"]]
        d_total = games.hand_value([c[1] for c in session["dealer"]])
    return (
        f"🃏 بلک‌جک — شرط: {fmt(session['bet'])}\n\n"
        f"دیلر: {' '.join(d_labels)}  (نمایش: {d_total})\n"
        f"تو: {' '.join(p_labels)}  (مجموع: {p_total})"
    )


def bj_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ کارت بگیر (Hit)", callback_data="bj:h"),
         InlineKeyboardButton("✋ بایست (Stand)", callback_data="bj:s")],
    ])


async def start_blackjack(chat_message, user_id: int, bet: int) -> None:
    session = {
        "bet": bet,
        "player": [games.draw_card(), games.draw_card()],
        "dealer": [games.draw_card(), games.draw_card()],
    }
    bj_sessions[user_id] = session
    p_vals = [c[1] for c in session["player"]]
    if games.is_blackjack(p_vals) or games.hand_value(p_vals) == 21:
        await finish_blackjack(chat_message, user_id)
        return
    await chat_message.reply_text(bj_hand_text(session), reply_markup=bj_keyboard())


async def finish_blackjack(chat_message, user_id: int) -> None:
    session = bj_sessions.pop(user_id, None)
    if session is None:
        return
    # dealer plays (stands on all 17s)
    while games.dealer_should_hit([c[1] for c in session["dealer"]]):
        session["dealer"].append(games.draw_card())
    mult, key = games.blackjack_settle(
        [c[1] for c in session["player"]], [c[1] for c in session["dealer"]], session["bet"]
    )
    payout, balance = settle(user_id, session["bet"], mult)
    names = {"blackjack": "🃏 بلک‌جک! 🎉", "win": "✅ بردی!", "push": "➖ تساوی!",
             "lose": "❌ باختی", "bust": "💥 سوختنی (Bust)!"}
    profit = payout - session["bet"]
    text = (
        f"{bj_hand_text(session, hide_hole=False)}\n\n"
        f"{names.get(key, key)}\n"
        f"{'🎉' if profit > 0 else ''} {'+' if profit > 0 else ''}{fmt(profit)} سکه\n"
        f"💵 پرداخت: {fmt(payout)} | 🪙 موجودی جدید: {fmt(balance)}"
    )
    await chat_message.reply_text(text, reply_markup=back_keyboard())


# ------------------------------------------------------------------ commands

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id, username = user_of(update)
    u = db.get_or_create_user(user_id, username)
    await update.effective_message.reply_text(
        "🎰 به کازینوی تلگرام خوش آمدی!\n\n"
        "🪙 با سکه مجازی بازی کن (پول واقعی در کار نیست).\n"
        f"🎁 موجودی اولیه‌ات: {fmt(u['balance'])} سکه\n\n"
        "از منوی زیر بازی انتخاب کن یا /help را بزن.",
        reply_markup=main_menu_keyboard(),
    )


HELP_TEXT = (
    "🎰 دستورات ربات کازینو\n\n"
    "/start — شروع و منوی بازی\n"
    "/balance — موجودی و آمار\n"
    "/daily — جایزه روزانه ۵۰۰ سکه 🎁\n"
    "/top — برترین بازیکن‌ها 🏆\n\n"
    "بازی سریع (با مبلغ شرط):\n"
    "/slot 100\n"
    "/dice 100 4        ← حدس عدد تاس (۵ برابر) | /dice 100 over\n"
    "/coinflip 100 heads   (heads|tails)\n"
    "/roulette 100 red     (red|black|even|odd|0 تا 36)\n"
    "/crash 100 2          ← کرش: قبل از ضریب ۲ برداشت کن\n"
    "/blackjack 100\n\n"
    "یا از دکمه‌های منوی /start بازی کن. موفق باشی! 🍀"
)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(HELP_TEXT)


async def cmd_balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id, username = user_of(update)
    await update.effective_message.reply_text(balance_text(user_id, username))


async def cmd_daily(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id, username = user_of(update)
    if db.claim_daily(user_id, username):
        await update.effective_message.reply_text(
            f"🎁 جایزه روزانه: +{fmt(DAILY_BONUS)} سکه!\n🪙 موجودی جدید: {fmt(db.get_balance(user_id))}"
        )
    else:
        await update.effective_message.reply_text(
            f"⏰ جایزه امروز رو قبلاً گرفتی. فردا دوباره بیا!\n🪙 موجودی: {fmt(db.get_balance(user_id, username))}"
        )


async def cmd_top(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rows = db.top_users(10)
    if not rows:
        await update.effective_message.reply_text("هنوز بازیکنی نیست. اولین نفر باش! 🎰")
        return
    lines = ["🏆 برترین بازیکن‌ها\n"]
    medals = ["🥇", "🥈", "🥉"]
    for i, r in enumerate(rows):
        name = r["username"] or f"کاربر {r['user_id']}"
        lines.append(
            f"{medals[i] if i < 3 else f'{i + 1}.'} {name} — 🪙 {fmt(r['balance'])}"
        )
    await update.effective_message.reply_text("\n".join(lines))


async def cmd_admin_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id, _ = user_of(update)
    if user_id not in ADMIN_IDS:
        await update.effective_message.reply_text("⛔ فقط ادمین.")
        return
    args = context.args or []
    if len(args) != 2:
        await update.effective_message.reply_text("مثال: /admin_add 123456 1000")
        return
    try:
        target, amount = int(args[0]), int(args[1])
    except ValueError:
        await update.effective_message.reply_text("⚠️ عدد معتبر بفرست.")
        return
    db.get_or_create_user(target)
    bal = db.credit(target, amount)
    await update.effective_message.reply_text(f"✅ به {target} مبلغ {fmt(amount)} اضافه شد. موجودی: {fmt(bal)}")


# quick-play commands ------------------------------------------------

async def _quick(update: Update, args, game: str, play_fn, choice: str = ""):
    user_id, username = user_of(update)
    db.get_or_create_user(user_id, username)
    bet = parse_bet(update, args, default=100)
    if bet is None:
        await update.effective_message.reply_text("⚠️ مثال درست: مبلغ شرط رو بنویس، مثل: /slot 100")
        return
    if not await start_bet(update, user_id, username, game, bet, choice):
        return
    title, detail, mult = play_fn()
    payout, balance = settle(user_id, bet, mult)
    await update.effective_message.reply_text(
        result_text(title, detail, bet, payout, balance), reply_markup=back_keyboard()
    )


async def cmd_slot(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _quick(update, context.args or [], "slot", play_slot)


async def cmd_dice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = context.args or []
    bet = parse_bet(update, args, default=100)
    choice = args[1].lower() if len(args) > 1 else "over"
    if choice in ("over", "under", "بزرگ", "کوچک"):
        choice = "over" if choice in ("over", "بزرگ") else "under"
    elif not (choice.isdigit() and 1 <= int(choice) <= 6):
        await update.effective_message.reply_text("⚠️ مثال: /dice 100 4  یا  /dice 100 over")
        return
    await _quick(update, args, "dice", lambda: play_dice(choice), choice)


async def cmd_coinflip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = context.args or []
    choice = (args[1].lower() if len(args) > 1 else "heads")
    choice = {"شیر": "heads", "خط": "tails", "h": "heads", "t": "tails"}.get(choice, choice)
    if choice not in ("heads", "tails"):
        await update.effective_message.reply_text("⚠️ مثال: /coinflip 100 heads")
        return
    await _quick(update, args, "coin", lambda: play_coin(choice), choice)


async def cmd_roulette(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = context.args or []
    raw = (args[1].lower() if len(args) > 1 else "red")
    if raw.isdigit() and 0 <= int(raw) <= 36:
        choice = f"num:{int(raw)}"
    elif raw in ("red", "black", "even", "odd"):
        choice = raw
    else:
        await update.effective_message.reply_text("⚠️ مثال: /roulette 100 red  یا  /roulette 100 17")
        return
    await _quick(update, args, "roulette", lambda: play_roulette(choice), choice)


async def cmd_crash(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = context.args or []
    try:
        target = float(args[1]) if len(args) > 1 else 2.0
    except ValueError:
        await update.effective_message.reply_text("⚠️ مثال: /crash 100 2")
        return
    if target < 1.1 or target > 100:
        await update.effective_message.reply_text("⚠️ هدف کرش باید بین ۱.۱ تا ۱۰۰ باشد.")
        return
    await _quick(update, args, "crash", lambda: play_crash(target), str(target))


async def cmd_blackjack(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id, username = user_of(update)
    db.get_or_create_user(user_id, username)
    bet = parse_bet(update, context.args or [], default=100)
    if bet is None:
        await update.effective_message.reply_text("⚠️ مثال: /blackjack 100")
        return
    if not await start_bet(update, user_id, username, "bj", bet):
        return
    flow[user_id] = {"game": "bj", "bet": bet, "choice": ""}
    await start_blackjack(update.effective_message, user_id, bet)


# ------------------------------------------------------------------ callbacks

async def handle_callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user_id, username = user_of(update)
    db.get_or_create_user(user_id, username)
    data = query.data or ""

    if data == "menu:home":
        flow.pop(user_id, None)
        await query.edit_message_text(
            f"🎰 منوی کازینو\n\n{balance_text(user_id, username)}",
            reply_markup=main_menu_keyboard(),
        )
        return

    if data == "menu:bal":
        if db.claim_daily(user_id, username):
            extra = f"\n🎁 جایزه روزانه گرفتی: +{fmt(DAILY_BONUS)} سکه"
        else:
            extra = "\n🎁 جایزه روزانه امروز رو قبلاً گرفتی."
        await query.edit_message_text(
            balance_text(user_id, username) + extra, reply_markup=main_menu_keyboard()
        )
        return

    if data == "menu:again":
        game = (flow.get(user_id) or {}).get("game", "slot")
        await query.edit_message_text(
            f"{GAME_NAMES.get(game, '🎰 بازی')}\nمبلغ شرط رو انتخاب کن:",
            reply_markup=bet_keyboard(),
        )
        return

    if data.startswith("g:"):  # pick game
        game = data[2:]
        flow[user_id] = {"game": game, "bet": 0, "choice": ""}
        await query.edit_message_text(
            f"{GAME_NAMES.get(game, game)}\nمبلغ شرط رو انتخاب کن:\n🪙 موجودی: {fmt(db.get_balance(user_id))}",
            reply_markup=bet_keyboard(),
        )
        return

    if data.startswith("b:"):  # pick bet
        bet = int(data[2:])
        game = (flow.get(user_id) or {}).get("game", "slot")
        if not await start_bet(query, user_id, username, game, bet):
            return
        await dispatch_choice_step(query, user_id, game, bet)
        return

    if data == "r:num":  # roulette exact-number grid
        buttons = [InlineKeyboardButton(str(n), callback_data=f"rn:{n}") for n in range(37)]
        kb = InlineKeyboardMarkup([buttons[i:i + 6] for i in range(0, len(buttons), 6)])
        await query.edit_message_text("🎡 عدد برنده رو انتخاب کن (۳۶x):", reply_markup=kb)
        return

    if data.startswith(("d:", "c:", "r:", "rn:", "ct:", "bj:")):
        state = flow.get(user_id) or {}
        game, bet = state.get("game", ""), int(state.get("bet", 0))
        if game == "bj" or data.startswith("bj:"):
            await handle_blackjack_callback(query, user_id, data)
            return
        if bet <= 0:
            await query.edit_message_text("⚠️ اول بازی و مبلغ شرط رو انتخاب کن.", reply_markup=main_menu_keyboard())
            return
        title, detail, mult = resolve_choice(game, data, state)
        payout, balance = settle(user_id, bet, mult)
        await query.edit_message_text(
            result_text(title, detail, bet, payout, balance), reply_markup=back_keyboard()
        )
        return

    await query.edit_message_text("🏠 منوی اصلی", reply_markup=main_menu_keyboard())


def resolve_choice(game: str, data: str, state: dict) -> tuple[str, str, float]:
    if game == "dice":
        return play_dice(data[2:])
    if game == "coin":
        return play_coin("heads" if data == "c:h" else "tails")
    if game == "crash":
        target = int(data[3:]) / 10.0  # ct:15 -> 1.5x
        return play_crash(target)
    if game == "roulette":
        if data == "r:num":
            # handled by caller via number grid
            return play_roulette("red")
        choice = f"num:{data[3:]}" if data.startswith("rn:") else data[2:]
        return play_roulette(choice)
    if game == "slot":
        return play_slot()
    return play_slot()


async def dispatch_choice_step(query, user_id: int, game: str, bet: int) -> None:
    """After bet is debited: immediate games resolve now, others ask a choice."""
    if game == "slot":
        title, detail, mult = play_slot()
        payout, balance = settle(user_id, bet, mult)
        await query.edit_message_text(result_text(title, detail, bet, payout, balance), reply_markup=back_keyboard())
    elif game == "bj":
        await start_blackjack(query.message, user_id, bet)
    elif game == "dice":
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(str(i), callback_data=f"d:{i}") for i in range(1, 4)],
            [InlineKeyboardButton(str(i), callback_data=f"d:{i}") for i in range(4, 7)],
            [InlineKeyboardButton("بزرگ ۴-۶ (۲x)", callback_data="d:over"),
             InlineKeyboardButton("کوچک ۱-۳ (۲x)", callback_data="d:under")],
        ])
        await query.edit_message_text(f"🎲 شرط: {fmt(bet)}\nعدد تاس رو حدس بزن (دقیق = ۶x):", reply_markup=kb)
    elif game == "coin":
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("🦁 شیر (Heads)", callback_data="c:h"),
            InlineKeyboardButton("🌿 خط (Tails)", callback_data="c:t"),
        ]])
        await query.edit_message_text(f"🪙 شرط: {fmt(bet)}\nشیر یا خط؟ (۲x)", reply_markup=kb)
    elif game == "crash":
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("🚀 1.5x", callback_data="ct:15"),
            InlineKeyboardButton("🚀 2x", callback_data="ct:20"),
            InlineKeyboardButton("🚀 3x", callback_data="ct:30"),
        ], [
            InlineKeyboardButton("🚀 5x", callback_data="ct:50"),
            InlineKeyboardButton("🚀 10x", callback_data="ct:100"),
        ]])
        await query.edit_message_text(f"🚀 شرط: {fmt(bet)}\nهدف کرش رو انتخاب کن — قبل از کرش برداشت می‌کنی:", reply_markup=kb)
    elif game == "roulette":
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔴 قرمز ۲x", callback_data="r:red"),
             InlineKeyboardButton("⚫ سیاه ۲x", callback_data="r:black")],
            [InlineKeyboardButton("زوج ۲x", callback_data="r:even"),
             InlineKeyboardButton("فرد ۲x", callback_data="r:odd")],
            [InlineKeyboardButton("🎯 یه عدد دقیق ۳۶x", callback_data="r:num")],
        ])
        await query.edit_message_text(f"🎡 شرط: {fmt(bet)}\nروی چی شرط می‌بندی؟", reply_markup=kb)
    else:
        await query.edit_message_text("🏠 منوی اصلی", reply_markup=main_menu_keyboard())


async def handle_blackjack_callback(query, user_id: int, data: str) -> None:
    session = bj_sessions.get(user_id)
    if session is None:
        await query.edit_message_text("⚠️ دستی فعال نیست. با /blackjack 100 شروع کن.", reply_markup=main_menu_keyboard())
        return
    if data == "bj:h":
        session["player"].append(games.draw_card())
        total = games.hand_value([c[1] for c in session["player"]])
        if total >= 21:  # bust or auto-stand on 21
            await finish_blackjack(query.message, user_id)
        else:
            await query.edit_message_text(bj_hand_text(session), reply_markup=bj_keyboard())
    else:  # stand
        await finish_blackjack(query.message, user_id)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.exception("Update handler error", exc_info=context.error)


# ------------------------------------------------------------------ main

ACTIVATION_GUIDE = """
============================================================
 🎰 ربات کازینوی تلگرام آماده است — فقط توکن لازم داره!
============================================================
 توکنی تنظیم نشده (TELEGRAM_BOT_TOKEN خالیه)، پس ربات وصل نمی‌شه.

 فعال‌سازی در ۳ قدم:
 ۱) تلگرام → @BotFather → دستور /newbot → اسم و یوزرنیم (آخرش bot)
    توکنی که می‌ده رو کپی کن.
 ۲) فایل .env بساز (از روی .env.example):
        cp .env.example .env
    و توی .env بنویس:
        TELEGRAM_BOT_TOKEN=توکن_تو
    ⚠️ توکن رو توی گیت‌هاب یا چت عمومی نذار!
 ۳) اجرا:
        pip install -r requirements.txt
        python bot.py

 بعدش توی تلگرام رباتت رو باز کن و /start بزن. 🎰
============================================================
"""


def main() -> int:
    if not TOKEN:
        print(ACTIVATION_GUIDE)
        return 2

    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("balance", cmd_balance))
    app.add_handler(CommandHandler("daily", cmd_daily))
    app.add_handler(CommandHandler("top", cmd_top))
    app.add_handler(CommandHandler("slot", cmd_slot))
    app.add_handler(CommandHandler("dice", cmd_dice))
    app.add_handler(CommandHandler("coinflip", cmd_coinflip))
    app.add_handler(CommandHandler("roulette", cmd_roulette))
    app.add_handler(CommandHandler("crash", cmd_crash))
    app.add_handler(CommandHandler("blackjack", cmd_blackjack))
    app.add_handler(CommandHandler("admin_add", cmd_admin_add))
    app.add_handler(CallbackQueryHandler(handle_callbacks))
    app.add_error_handler(on_error)

    log.info("Casino bot starting (polling=%s)...", not WEBHOOK_URL)
    if WEBHOOK_URL:
        app.run_webhook(listen="0.0.0.0", port=PORT, url_path="telegram",
                        webhook_url=WEBHOOK_URL.rstrip("/") + "/telegram")
    else:
        app.run_polling(allowed_updates=Update.ALL_TYPES)
    return 0


if __name__ == "__main__":
    sys.exit(main())
