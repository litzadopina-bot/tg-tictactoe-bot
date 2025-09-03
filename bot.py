"""
Telegram Tic-Tac-Toe Bot with Matchmaking, Bot Fallback, Ranking, Top-10, Coins & Skins
Library: python-telegram-bot v20+
Storage: SQLite (local file ttt.db)
Run: set env var BOT_TOKEN and run: python bot.py
"""
import asyncio
import json
import logging
import os
import random
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from typing import List, Optional, Tuple

from telegram import (
    Update,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton,
    BotCommand,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("ttt-bot")

DB_PATH = os.getenv("DB_PATH", "ttt.db")

# --- Skins config ---
DEFAULT_SKINS = {
    "x": "❌",
    "o": "⭕",
    "empty": "▫️",
    "board": "⬜️",
}

SKIN_STORE = {
    # item_key: (price_coins, label, emoji)
    # X skins
    "x_red": (30, "X Красный", "❌"),
    "x_blue": (30, "X Синий", "✖️"),
    "x_fire": (60, "X Огонь", "🔥"),
    # O skins
    "o_red": (30, "O Красный", "⭕"),
    "o_green": (30, "O Зелёный", "🟢"),
    "o_star": (60, "O Звезда", "⭐"),
    # Board skins
    "b_white": (20, "Поле Белое", "⬜️"),
    "b_black": (20, "Поле Чёрное", "⬛️"),
    "b_dots": (40, "Поле Точки", "▫️"),
}

# --- Matchmaking queues in-memory (by board size) ---
QUEUES = {3: [], 6: [], 8: []}

# --- Data models ---
@dataclass
class Game:
    id: int
    px: int  # user_id (internal) for X
    po: int  # user_id (internal) for O (0 means BOT)
    size: int
    win_len: int
    board: List[str]  # values: "X","O","" (empty)
    turn: str  # "X" or "O"
    status: str  # ACTIVE, X_WIN, O_WIN, DRAW
    chat_id: int
    msg_id: int


# --- DB helpers ---

def db_connect():
    return sqlite3.connect(DB_PATH)


def init_db():
    with closing(db_connect()) as con, con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tg_id INTEGER UNIQUE,
                username TEXT,
                rating INTEGER DEFAULT 1000,
                coins INTEGER DEFAULT 0,
                skin_x TEXT DEFAULT 'x',
                skin_o TEXT DEFAULT 'o',
                skin_board TEXT DEFAULT 'board'
            );

            CREATE TABLE IF NOT EXISTS games (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                px INTEGER NOT NULL,
                po INTEGER NOT NULL,
                size INTEGER NOT NULL,
                win_len INTEGER NOT NULL,
                board TEXT NOT NULL,
                turn TEXT NOT NULL,
                status TEXT NOT NULL,
                chat_id INTEGER NOT NULL,
                msg_id INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS inventory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                item_key TEXT NOT NULL,
                UNIQUE(user_id, item_key)
            );
            """
        )


def get_or_create_user(tg_id: int, username: Optional[str]) -> int:
    with closing(db_connect()) as con, con:
        cur = con.execute("SELECT id FROM users WHERE tg_id=?", (tg_id,))
        row = cur.fetchone()
        if row:
            return row[0]
        con.execute(
            "INSERT INTO users (tg_id, username) VALUES (?, ?)",
            (tg_id, username or ""),
        )
        return con.execute("SELECT id FROM users WHERE tg_id=?", (tg_id,)).fetchone()[0]


def get_user(user_id: int):
    with closing(db_connect()) as con:
        return con.execute(
            "SELECT id, tg_id, username, rating, coins, skin_x, skin_o, skin_board FROM users WHERE id=?",
            (user_id,),
        ).fetchone()


def get_user_by_tg(tg_id: int):
    with closing(db_connect()) as con:
        return con.execute(
            "SELECT id, tg_id, username, rating, coins, skin_x, skin_o, skin_board FROM users WHERE tg_id=?",
            (tg_id,),
        ).fetchone()


def update_user_rating_and_coins(user_id: int, d_rating: int, d_coins: int):
    with closing(db_connect()) as con, con:
        con.execute(
            "UPDATE users SET rating = rating + ?, coins = coins + ? WHERE id=?",
            (d_rating, d_coins, user_id),
        )


def set_user_skin(user_id: int, slot: str, item_key: str):
    col = {
        "x": "skin_x",
        "o": "skin_o",
        "board": "skin_board",
    }[slot]
    with closing(db_connect()) as con, con:
        con.execute(f"UPDATE users SET {col}=? WHERE id=?", (item_key, user_id))


def add_inventory(user_id: int, item_key: str):
    with closing(db_connect()) as con, con:
        con.execute(
            "INSERT OR IGNORE INTO inventory (user_id, item_key) VALUES (?, ?)",
            (user_id, item_key),
        )


def has_item(user_id: int, item_key: str) -> bool:
    with closing(db_connect()) as con:
        row = con.execute(
            "SELECT 1 FROM inventory WHERE user_id=? AND item_key=?",
            (user_id, item_key),
        ).fetchone()
        return bool(row)


def top10():
    with closing(db_connect()) as con:
        return con.execute(
            "SELECT username, rating FROM users ORDER BY rating DESC, id ASC LIMIT 10"
        ).fetchall()


# --- Game logic ---

def win_length_for_size(size: int) -> int:
    return {3: 3, 6: 4, 8: 5}[size]


def new_game(px: int, po: int, size: int, chat_id: int, msg_id: int) -> int:
    win_len = win_length_for_size(size)
    board = [""] * (size * size)
    turn = "X"
    with closing(db_connect()) as con, con:
        cur = con.execute(
            "INSERT INTO games (px, po, size, win_len, board, turn, status, chat_id, msg_id) VALUES (?,?,?,?,?,?,?, ?, ?)",
            (px, po, size, win_len, json.dumps(board), turn, "ACTIVE", chat_id, msg_id),
        )
        return cur.lastrowid


def load_game(game_id: int) -> Optional[Game]:
    with closing(db_connect()) as con:
        row = con.execute(
            "SELECT id, px, po, size, win_len, board, turn, status, chat_id, msg_id FROM games WHERE id=?",
            (game_id,),
        ).fetchone()
    if not row:
        return None
    return Game(
        id=row[0],
        px=row[1],
        po=row[2],
        size=row[3],
        win_len=row[4],
        board=json.loads(row[5]),
        turn=row[6],
        status=row[7],
        chat_id=row[8],
        msg_id=row[9],
    )


def save_game(g: Game):
    with closing(db_connect()) as con, con:
        con.execute(
            "UPDATE games SET board=?, turn=?, status=?, chat_id=?, msg_id=? WHERE id=?",
            (json.dumps(g.board), g.turn, g.status, g.chat_id, g.msg_id, g.id),
        )


def check_winner(board: List[str], size: int, win_len: int) -> Optional[str]:
    lines = []
    # rows
    for r in range(size):
        lines.append([r * size + c for c in range(size)])
    # cols
    for c in range(size):
        lines.append([r * size + c for r in range(size)])
    # diags (many) — scan all possible start points
    # diag down-right
    for r in range(size):
        for c in range(size):
            seq = []
            rr, cc = r, c
            while rr < size and cc < size:
                seq.append(rr * size + cc)
                rr += 1
                cc += 1
            if len(seq) >= win_len:
                lines.append(seq)
    # diag up-right
    for r in range(size):
        for c in range(size):
            seq = []
            rr, cc = r, c
            while rr >= 0 and cc < size:
                seq.append(rr * size + cc)
                rr -= 1
                cc += 1
            if len(seq) >= win_len:
                lines.append(seq)

    def has_run(player: str, seq: List[int]) -> bool:
        # check any contiguous run of length win_len within seq
        current = 0
        for idx in seq:
            if board[idx] == player:
                current += 1
                if current >= win_len:
                    return True
            else:
                current = 0
        return False

    for player in ("X", "O"):
        for seq in lines:
            if has_run(player, seq):
                return player
    if all(cell in ("X", "O") for cell in board):
        return "DRAW"
    return None


# --- UI helpers ---

def user_skins(user_row) -> Tuple[str, str, str]:
    _, _, _, _, _, skin_x, skin_o, skin_board = user_row
    x = DEFAULT_SKINS["x"] if skin_x == "x" else SKIN_STORE.get(skin_x, (0, "", DEFAULT_SKINS["x"]))[2]
    o = DEFAULT_SKINS["o"] if skin_o == "o" else SKIN_STORE.get(skin_o, (0, "", DEFAULT_SKINS["o"]))[2]
    b = DEFAULT_SKINS["board"] if skin_board == "board" else SKIN_STORE.get(skin_board, (0, "", DEFAULT_SKINS["board"]))[2]
    return x, o, b


def render_board(g: Game) -> Tuple[str, InlineKeyboardMarkup]:
    ux = get_user(g.px)
    uo = get_user(g.po) if g.po != 0 else None
    x_skin, o_skin, b_skin = user_skins(ux)
    if uo:
        # If opponent has custom skins, override respective marks for their symbol
        ox, oo, ob = user_skins(uo)
        o_skin = oo
        b_skin = ob  # use opponent board skin? optional; keep current
    size = g.size
    def cell_emoji(v: str) -> str:
        if v == "X":
            return x_skin
        if v == "O":
            return o_skin
        return b_skin

    rows = []
    for r in range(size):
        row_text = "".join(cell_emoji(g.board[r * size + c]) for c in range(size))
        rows.append(row_text)
    header = f"\nРазмер: {g.size}x{g.size}  | Победа: {g.win_len} в ряд\nХод: {g.turn}"
    text = "\n".join(rows) + header

    # keyboard
    ikb_rows = []
    for r in range(size):
        buttons = []
        for c in range(size):
            idx = r * size + c
            label = cell_emoji(g.board[idx])
            buttons.append(InlineKeyboardButton(label, callback_data=f"mv:{g.id}:{idx}"))
        ikb_rows.append(buttons)
    ikb_rows.append([InlineKeyboardButton("⏹ Сдаться", callback_data=f"resign:{g.id}")])
    return text, InlineKeyboardMarkup(ikb_rows)


def size_picker_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("3×3", callback_data="size:3"), InlineKeyboardButton("6×6", callback_data="size:6"), InlineKeyboardButton("8×8", callback_data="size:8")]
    ])


# --- Bot logic ---
async def ensure_user(update: Update) -> int:
    u = update.effective_user
    uid = get_or_create_user(u.id, u.username)
    return uid


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = await ensure_user(update)
    kb = ReplyKeyboardMarkup(
        [[KeyboardButton("🎮 Играть"), KeyboardButton("🏆 ТОП 10")], [KeyboardButton("🛍 Магазин"), KeyboardButton("👤 Профиль")]],
        resize_keyboard=True,
    )
    await update.message.reply_text(
        "Привет! Это крестики-нолики 3×3, 6×6, 8×8 с рейтингом и скинами. Нажми \"Играть\" или /play",
        reply_markup=kb,
    )

    # set bot menu commands
    try:
        await context.bot.set_my_commands(
            [
                BotCommand("play", "Играть"),
                BotCommand("top", "ТОП 10 игроков"),
                BotCommand("shop", "Магазин скинов"),
                BotCommand("profile", "Профиль"),
            ]
        )
    except Exception as e:
        logger.warning(f"set_my_commands failed: {e}")


async def cmd_play_entry(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message:
        await ensure_user(update)
        await update.message.reply_text("Выбери размер поля:", reply_markup=size_picker_kb())


async def on_text_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip().lower()
    if "играть" in text:
        return await cmd_play_entry(update, context)
    if "топ" in text:
        return await cmd_top(update, context)
    if "магазин" in text:
        return await cmd_shop(update, context)
    if "профиль" in text:
        return await cmd_profile(update, context)


async def cmd_top(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = top10()
    if not rows:
        await update.message.reply_text("Пока нет игроков в рейтинге.")
        return
    lines = ["🏆 ТОП 10 по рейтингу:"]
    for i, (username, rating) in enumerate(rows, start=1):
        name = f"@{username}" if username else "игрок"
        lines.append(f"{i}. {name} — {rating}")
    await update.message.reply_text("\n".join(lines))


async def cmd_profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = await ensure_user(update)
    user = get_user(uid)
    _, tg_id, username, rating, coins, sx, so, sb = user
    await update.message.reply_text(
        f"👤 Профиль\n@{username or 'игрок'}\nРейтинг: {rating}\nМонеты: {coins}\nСкин X: {sx}\nСкин O: {so}\nСкин поля: {sb}"
    )


async def cmd_shop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = await ensure_user(update)
    lines = ["🛍 Магазин скинов (покупка навсегда)\nКупить: /buy <код>\nВыбрать как активный: /use <x|o|board> <код>", "\nДоступно:"]
    for key, (price, label, emoji) in SKIN_STORE.items():
        lines.append(f"{key} — {label} {emoji} — {price} мон.")
    await update.message.reply_text("\n".join(lines))


async def cmd_buy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = await ensure_user(update)
    args = context.args
    if not args:
        await update.message.reply_text("Использование: /buy <код_скина>")
        return
    key = args[0]
    if key not in SKIN_STORE:
        await update.message.reply_text("Нет такого скина.")
        return
    price, label, emoji = SKIN_STORE[key]
    user = get_user(uid)
    if has_item(uid, key):
        await update.message.reply_text("У тебя уже есть этот скин. Используй /use чтобы активировать.")
        return
    # check coins
    with closing(db_connect()) as con:
        coins = con.execute("SELECT coins FROM users WHERE id=?", (uid,)).fetchone()[0]
    if coins < price:
        await update.message.reply_text(f"Не хватает монет. Нужно {price}, у тебя {coins}.")
        return
    with closing(db_connect()) as con, con:
        con.execute("UPDATE users SET coins = coins - ? WHERE id=?", (price, uid))
    add_inventory(uid, key)
    await update.message.reply_text(f"Куплено: {label} {emoji}. Активируй командой /use <x|o|board> {key}")


async def cmd_use(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = await ensure_user(update)
    args = context.args
    if len(args) != 2 or args[0] not in ("x", "o", "board"):
        await update.message.reply_text("Использование: /use <x|o|board> <код_скина>")
        return
    slot, key = args
    if key not in SKIN_STORE:
        await update.message.reply_text("Нет такого скина.")
        return
    if not has_item(uid, key):
        await update.message.reply_text("Сначала купи этот скин в /shop.")
        return
    set_user_skin(uid, slot, key)
    await update.message.reply_text(f"Активирован скин для {slot}: {key}")


# --- Callback handlers ---
async def on_size_pick(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    size = int(q.data.split(":")[1])
    uid = get_or_create_user(q.from_user.id, q.from_user.username)
    # matchmaking: if someone is in queue -> pair; else -> vs bot
    queue = QUEUES[size]
    if queue and queue[0] != uid:
        opp = queue.pop(0)
        # create game message
        msg = await q.message.reply_text("Матч найден! Создаю игру…")
        # first player X, second O
        game_id = new_game(px=uid, po=opp, size=size, chat_id=msg.chat_id, msg_id=msg.message_id)
        g = load_game(game_id)
        text, kb = render_board(g)
        await msg.edit_text(text, reply_markup=kb)
    else:
        # enqueue and instant bot fallback
        if uid not in queue:
            queue.append(uid)
        msg = await q.message.reply_text("Противник не найден. Игра против бота.")
        game_id = new_game(px=uid, po=0, size=size, chat_id=msg.chat_id, msg_id=msg.message_id)
        g = load_game(game_id)
        text, kb = render_board(g)
        await msg.edit_text(text, reply_markup=kb)


async def apply_move_if_legal(g: Game, player_symbol: str, idx: int) -> bool:
    if g.status != "ACTIVE":
        return False
    if g.turn != player_symbol:
        return False
    if g.board[idx] in ("X", "O"):
        return False
    g.board[idx] = player_symbol
    g.turn = "O" if g.turn == "X" else "X"
    return True


async def on_move(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    _, gid, idx = q.data.split(":")
    gid = int(gid)
    idx = int(idx)
    g = load_game(gid)
    if not g:
        return

    user_row = get_user_by_tg(q.from_user.id)
    if not user_row:
        return
    user_id = user_row[0]

    # Determine player's symbol
    if user_id == g.px:
        sym = "X"
    elif user_id == g.po:
        sym = "O"
    else:
        # Not a participant
        return

    changed = await apply_move_if_legal(g, sym, idx)
    if not changed:
        return

    # Check result after player's move
    res = check_winner(g.board, g.size, g.win_len)
    if res:
        await finalize_game_and_update(g, res, context)
        return

    # Bot move if needed
    if g.po == 0 and g.turn == "O":
        await asyncio.sleep(0.2)
        empty = [i for i, v in enumerate(g.board) if v == ""]
        if empty:
            bot_idx = random.choice(empty)
            await apply_move_if_legal(g, "O", bot_idx)

    # Check result again
    res = check_winner(g.board, g.size, g.win_len)
    if res:
        await finalize_game_and_update(g, res, context)
        return

    # Save and refresh board
    save_game(g)
    text, kb = render_board(g)
    try:
        await context.bot.edit_message_text(chat_id=g.chat_id, message_id=g.msg_id, text=text, reply_markup=kb)
    except Exception as e:
        logger.warning(f"edit_message_text failed: {e}")


async def on_resign(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    gid = int(q.data.split(":")[1])
    g = load_game(gid)
    if not g or g.status != "ACTIVE":
        return
    user_row = get_user_by_tg(q.from_user.id)
    if not user_row:
        return
    user_id = user_row[0]
    if user_id == g.px:
        result = "O"
    elif user_id == g.po:
        result = "X"
    else:
        return
    await finalize_game_and_update(g, result, context)


async def finalize_game_and_update(g: Game, result: str, context: ContextTypes.DEFAULT_TYPE):
    # result: "X", "O", or "DRAW"
    if result == "DRAW":
        g.status = "DRAW"
        save_game(g)
        text, kb = render_board(g)
        text += "\nИтог: Ничья."
        await context.bot.edit_message_text(chat_id=g.chat_id, message_id=g.msg_id, text=text)
        return

    g.status = f"{result}_WIN"
    save_game(g)

    # rating update: simple +/-20 vs human, +/-10 vs bot
    k = 10 if (g.po == 0 or g.px == 0) else 20
    win_user = g.px if result == "X" else g.po
    lose_user = g.po if result == "X" else g.px

    if win_user != 0:
        update_user_rating_and_coins(win_user, +k, +10)  # 10 coins per win
    if lose_user != 0:
        update_user_rating_and_coins(lose_user, -k, 0)

    text, _ = render_board(g)
    win_text = "X" if result == "X" else "O"
    extra = " (+10 монет)" if (win_user != 0) else ""
    final_text = text + f"\nИтог: Победа {win_text}!{extra}"
    await context.bot.edit_message_text(chat_id=g.chat_id, message_id=g.msg_id, text=final_text)


# --- Callback router ---
async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    data = update.callback_query.data
    if data.startswith("size:"):
        return await on_size_pick(update, context)
    if data.startswith("mv:"):
        return await on_move(update, context)
    if data.startswith("resign:"):
        return await on_resign(update, context)


# --- Main ---
async def main():
    init_db()
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise RuntimeError("Set BOT_TOKEN env var with your Telegram bot token")

    app: Application = ApplicationBuilder().token(token).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("play", cmd_play_entry))
    app.add_handler(CommandHandler("top", cmd_top))
    app.add_handler(CommandHandler("shop", cmd_shop))
    app.add_handler(CommandHandler("buy", cmd_buy))
    app.add_handler(CommandHandler("use", cmd_use))
    app.add_handler(CommandHandler("profile", cmd_profile))

    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & (~filters.COMMAND), on_text_buttons))

    logger.info("Bot is running…")
    await app.run_polling(close_loop=False)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped")
