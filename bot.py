"""
Do it! — Kids Habit Tracker Telegram Bot
Два режима: Родитель и Ребёнок
"""

import logging
import sqlite3
import os
from datetime import datetime, date
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ConversationHandler, ContextTypes, filters
)

# ─── Настройка ───────────────────────────────────────────────────────────────
BOT_TOKEN = os.getenv("BOT_TOKEN", "8772595868:AAEO6DhUqwzfOZrH37mG_lbv2zm3g5P8Rzk")
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ─── Состояния ConversationHandler ────────────────────────────────────────────
(
    CHOOSING_ROLE,
    PARENT_MENU, CHILD_MENU,
    ENTER_CHILD_NAME, ENTER_TASK_NAME, ENTER_TASK_REWARD,
    ENTER_LINK_CODE,
    CONFIRM_TASK_DONE,
) = range(8)

# ─── База данных ──────────────────────────────────────────────────────────────
DB_PATH = "habit_bot.db"

def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.executescript("""
        CREATE TABLE IF NOT EXISTS parents (
            user_id     INTEGER PRIMARY KEY,
            username    TEXT,
            link_code   TEXT UNIQUE
        );

        CREATE TABLE IF NOT EXISTS children (
            user_id     INTEGER PRIMARY KEY,
            username    TEXT,
            name        TEXT,
            parent_id   INTEGER,
            stars       INTEGER DEFAULT 0,
            FOREIGN KEY (parent_id) REFERENCES parents(user_id)
        );

        CREATE TABLE IF NOT EXISTS tasks (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            parent_id   INTEGER,
            child_id    INTEGER,           -- NULL = для всех детей этого родителя
            title       TEXT NOT NULL,
            reward      INTEGER DEFAULT 1,  -- кол-во звёзд
            created_at  TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (parent_id) REFERENCES parents(user_id)
        );

        CREATE TABLE IF NOT EXISTS completions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id     INTEGER,
            child_id    INTEGER,
            done_date   TEXT,
            approved    INTEGER DEFAULT 0,  -- 0=ожидает, 1=одобрено, 2=отклонено
            FOREIGN KEY (task_id) REFERENCES tasks(id),
            FOREIGN KEY (child_id) REFERENCES children(user_id)
        );
    """)
    conn.commit()
    conn.close()

def get_db():
    return sqlite3.connect(DB_PATH)

# ─── Хелперы ──────────────────────────────────────────────────────────────────
import random, string

def gen_code(n=6):
    return "".join(random.choices(string.ascii_uppercase + string.digits, k=n))

def is_parent(user_id):
    with get_db() as db:
        row = db.execute("SELECT 1 FROM parents WHERE user_id=?", (user_id,)).fetchone()
    return bool(row)

def is_child(user_id):
    with get_db() as db:
        row = db.execute("SELECT 1 FROM children WHERE user_id=?", (user_id,)).fetchone()
    return bool(row)

def get_parent(user_id):
    with get_db() as db:
        return db.execute("SELECT * FROM parents WHERE user_id=?", (user_id,)).fetchone()

def get_child(user_id):
    with get_db() as db:
        return db.execute("SELECT * FROM children WHERE user_id=?", (user_id,)).fetchone()

def get_children_of(parent_id):
    with get_db() as db:
        return db.execute("SELECT * FROM children WHERE parent_id=?", (parent_id,)).fetchall()

def get_tasks_for_child(child_id, parent_id):
    with get_db() as db:
        return db.execute("""
            SELECT t.* FROM tasks t
            WHERE t.parent_id=?
              AND (t.child_id IS NULL OR t.child_id=?)
        """, (parent_id, child_id)).fetchall()

def already_done_today(task_id, child_id):
    today = date.today().isoformat()
    with get_db() as db:
        row = db.execute("""
            SELECT 1 FROM completions
            WHERE task_id=? AND child_id=? AND done_date=?
        """, (task_id, child_id, today)).fetchone()
    return bool(row)

# ─── /start ───────────────────────────────────────────────────────────────────
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if is_parent(user_id):
        return await parent_menu(update, ctx)
    if is_child(user_id):
        return await child_menu(update, ctx)

    kb = [
        [InlineKeyboardButton("👨‍👩‍👧 Я родитель", callback_data="role_parent")],
        [InlineKeyboardButton("🧒 Я ребёнок", callback_data="role_child")],
    ]
    await update.message.reply_text(
        "👋 Привет! Это *Do it!* — трекер задач для детей.\n\n"
        "Кто ты?",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(kb)
    )
    return CHOOSING_ROLE

# ─── Выбор роли ───────────────────────────────────────────────────────────────
async def choose_role(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    user_id = q.from_user.id
    username = q.from_user.username or q.from_user.first_name

    if q.data == "role_parent":
        code = gen_code()
        with get_db() as db:
            db.execute(
                "INSERT OR IGNORE INTO parents (user_id, username, link_code) VALUES (?,?,?)",
                (user_id, username, code)
            )
        await q.edit_message_text(
            f"✅ Ты зарегистрирован как *родитель*!\n\n"
            f"Твой код для подключения ребёнка: `{code}`\n"
            f"_(дай его ребёнку, чтобы он мог подключиться)_",
            parse_mode="Markdown"
        )
        return await parent_menu_msg(q.message, ctx, user_id)

    elif q.data == "role_child":
        await q.edit_message_text(
            "Введи *код родителя*, который он тебе дал:",
            parse_mode="Markdown"
        )
        ctx.user_data["pending_child_id"] = user_id
        ctx.user_data["pending_child_username"] = username
        return ENTER_LINK_CODE

# ─── Ребёнок вводит код ───────────────────────────────────────────────────────
async def enter_link_code(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    code = update.message.text.strip().upper()
    with get_db() as db:
        parent = db.execute("SELECT * FROM parents WHERE link_code=?", (code,)).fetchone()

    if not parent:
        await update.message.reply_text("❌ Код не найден. Попробуй ещё раз:")
        return ENTER_LINK_CODE

    ctx.user_data["child_parent_id"] = parent[0]
    await update.message.reply_text("Отлично! Как тебя зовут? ✏️")
    return ENTER_CHILD_NAME

async def enter_child_name(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.strip()
    user_id = update.effective_user.id
    username = ctx.user_data.get("pending_child_username", update.effective_user.username or name)
    parent_id = ctx.user_data["child_parent_id"]

    with get_db() as db:
        db.execute(
            "INSERT OR IGNORE INTO children (user_id, username, name, parent_id) VALUES (?,?,?,?)",
            (user_id, username, name, parent_id)
        )

    await update.message.reply_text(f"🎉 Привет, *{name}*! Ты подключён к родителю.", parse_mode="Markdown")
    return await child_menu(update, ctx)

# ─── Меню родителя ────────────────────────────────────────────────────────────
async def parent_menu(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    return await parent_menu_msg(update.message, ctx, user_id)

async def parent_menu_msg(message, ctx, user_id):
    children = get_children_of(user_id)
    parent = get_parent(user_id)
    code = parent[2] if parent else "—"

    text = f"👨‍👩‍👧 *Меню родителя*\n\nКод подключения: `{code}`\n"
    if children:
        text += f"Детей подключено: {len(children)}\n"
        for ch in children:
            text += f"  • {ch[2]} — ⭐ {ch[4]}\n"
    else:
        text += "_Нет подключённых детей_\n"

    kb = [
        [InlineKeyboardButton("➕ Добавить задачу", callback_data="add_task")],
        [InlineKeyboardButton("📋 Мои задачи", callback_data="list_tasks")],
        [InlineKeyboardButton("✅ Одобрить выполнения", callback_data="approvals")],
        [InlineKeyboardButton("🏆 Рейтинг детей", callback_data="leaderboard")],
    ]
    await message.reply_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
    return PARENT_MENU

# ─── Добавить задачу ──────────────────────────────────────────────────────────
async def add_task_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()

    user_id = q.from_user.id
    children = get_children_of(user_id)

    kb = [[InlineKeyboardButton("👥 Для всех детей", callback_data="task_child_all")]]
    for ch in children:
        kb.append([InlineKeyboardButton(f"👤 {ch[2]}", callback_data=f"task_child_{ch[0]}")])

    await q.edit_message_text("Для кого задача?", reply_markup=InlineKeyboardMarkup(kb))
    return ENTER_TASK_NAME

async def task_child_selected(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data  # task_child_all или task_child_<id>

    if data == "task_child_all":
        ctx.user_data["task_child_id"] = None
    else:
        ctx.user_data["task_child_id"] = int(data.split("_")[-1])

    await q.edit_message_text("Напиши название задачи (например: *Убрать комнату*) 📝", parse_mode="Markdown")
    return ENTER_TASK_NAME

async def enter_task_name(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["task_title"] = update.message.text.strip()
    await update.message.reply_text("Сколько ⭐ звёзд за выполнение? (введи число от 1 до 10)")
    return ENTER_TASK_REWARD

async def enter_task_reward(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    try:
        reward = int(update.message.text.strip())
        reward = max(1, min(10, reward))
    except ValueError:
        await update.message.reply_text("Введи число от 1 до 10:")
        return ENTER_TASK_REWARD

    user_id = update.effective_user.id
    title = ctx.user_data["task_title"]
    child_id = ctx.user_data.get("task_child_id")

    with get_db() as db:
        db.execute(
            "INSERT INTO tasks (parent_id, child_id, title, reward) VALUES (?,?,?,?)",
            (user_id, child_id, title, reward)
        )

    target = f"ребёнку #{child_id}" if child_id else "всем детям"
    await update.message.reply_text(
        f"✅ Задача *{title}* ({reward}⭐) добавлена {target}!",
        parse_mode="Markdown"
    )
    return await parent_menu(update, ctx)

# ─── Список задач родителя ────────────────────────────────────────────────────
async def list_tasks(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    user_id = q.from_user.id

    with get_db() as db:
        tasks = db.execute("SELECT * FROM tasks WHERE parent_id=?", (user_id,)).fetchall()

    if not tasks:
        await q.edit_message_text("📋 Задач пока нет. Добавь первую!")
        return PARENT_MENU

    text = "📋 *Твои задачи:*\n\n"
    kb = []
    for t in tasks:
        child_info = f"→ #{t[2]}" if t[2] else "→ все"
        text += f"• *{t[3]}* {child_info} — {t[4]}⭐\n"
        kb.append([InlineKeyboardButton(f"🗑 Удалить «{t[3]}»", callback_data=f"del_task_{t[0]}")])

    kb.append([InlineKeyboardButton("◀️ Назад", callback_data="back_parent")])
    await q.edit_message_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
    return PARENT_MENU

async def delete_task(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    task_id = int(q.data.split("_")[-1])

    with get_db() as db:
        db.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        db.execute("DELETE FROM completions WHERE task_id=?", (task_id,))

    await q.edit_message_text("🗑 Задача удалена!")
    return await parent_menu_msg(q.message, ctx, q.from_user.id)

# ─── Одобрение выполнений ─────────────────────────────────────────────────────
async def show_approvals(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    user_id = q.from_user.id

    with get_db() as db:
        pending = db.execute("""
            SELECT c.id, t.title, ch.name, t.reward, ch.user_id
            FROM completions c
            JOIN tasks t ON t.id = c.task_id
            JOIN children ch ON ch.user_id = c.child_id
            WHERE t.parent_id=? AND c.approved=0
        """, (user_id,)).fetchall()

    if not pending:
        await q.edit_message_text("✅ Нет ожидающих одобрения!", reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("◀️ Назад", callback_data="back_parent")]]
        ))
        return PARENT_MENU

    text = "⏳ *Ожидают одобрения:*\n\n"
    kb = []
    for row in pending:
        comp_id, task_title, child_name, reward, child_uid = row
        text += f"• {child_name} выполнил(а) *{task_title}* (+{reward}⭐)\n"
        kb.append([
            InlineKeyboardButton(f"✅ {child_name} - {task_title}", callback_data=f"approve_{comp_id}_{child_uid}_{reward}"),
            InlineKeyboardButton("❌", callback_data=f"reject_{comp_id}"),
        ])

    kb.append([InlineKeyboardButton("◀️ Назад", callback_data="back_parent")])
    await q.edit_message_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
    return PARENT_MENU

async def approve_task(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    _, comp_id, child_uid, reward = q.data.split("_")
    comp_id, child_uid, reward = int(comp_id), int(child_uid), int(reward)

    with get_db() as db:
        db.execute("UPDATE completions SET approved=1 WHERE id=?", (comp_id,))
        db.execute("UPDATE children SET stars=stars+? WHERE user_id=?", (reward, child_uid))

    # Уведомить ребёнка
    try:
        await ctx.bot.send_message(child_uid, f"🎉 Родитель одобрил твоё выполнение! +{reward}⭐")
    except Exception:
        pass

    await q.answer("✅ Одобрено!")
    return await show_approvals(update, ctx)

async def reject_task(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    comp_id = int(q.data.split("_")[-1])

    with get_db() as db:
        db.execute("UPDATE completions SET approved=2 WHERE id=?", (comp_id,))

    await q.answer("❌ Отклонено")
    return await show_approvals(update, ctx)

# ─── Рейтинг ──────────────────────────────────────────────────────────────────
async def leaderboard(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    user_id = q.from_user.id
    children = get_children_of(user_id)
    children_sorted = sorted(children, key=lambda x: x[4], reverse=True)

    medals = ["🥇", "🥈", "🥉"]
    text = "🏆 *Рейтинг детей:*\n\n"
    for i, ch in enumerate(children_sorted):
        medal = medals[i] if i < 3 else "▪️"
        text += f"{medal} {ch[2]} — {ch[4]}⭐\n"

    await q.edit_message_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(
        [[InlineKeyboardButton("◀️ Назад", callback_data="back_parent")]]
    ))
    return PARENT_MENU

# ─── Меню ребёнка ─────────────────────────────────────────────────────────────
async def child_menu(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    child = get_child(user_id)
    if not child:
        await update.message.reply_text("Ты не зарегистрирован. Нажми /start")
        return

    tasks = get_tasks_for_child(user_id, child[3])
    today = date.today().isoformat()

    # считаем выполненные сегодня
    with get_db() as db:
        done_today = db.execute("""
            SELECT task_id FROM completions
            WHERE child_id=? AND done_date=?
        """, (user_id, today)).fetchall()

    done_ids = {r[0] for r in done_today}

    text = (
        f"🧒 Привет, *{child[2]}*!\n"
        f"⭐ Твои звёзды: *{child[4]}*\n\n"
        f"📋 *Задачи на сегодня:*\n"
    )
    kb = []
    for t in tasks:
        if t[0] in done_ids:
            text += f"  ✅ ~{t[3]}~\n"
        else:
            text += f"  ◻️ {t[3]} (+{t[4]}⭐)\n"
            kb.append([InlineKeyboardButton(f"✔️ Выполнил: {t[3]}", callback_data=f"done_{t[0]}")])

    if not tasks:
        text += "_Задач пока нет. Спроси у родителя!_\n"

    kb.append([InlineKeyboardButton("🏆 Мои звёзды", callback_data="my_stars")])
    await update.message.reply_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
    return CHILD_MENU

async def child_menu_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Перезапуск меню ребёнка из callback"""
    q = update.callback_query
    await q.answer()
    child = get_child(q.from_user.id)
    if not child:
        return

    tasks = get_tasks_for_child(q.from_user.id, child[3])
    today = date.today().isoformat()

    with get_db() as db:
        done_today = db.execute("""
            SELECT task_id FROM completions WHERE child_id=? AND done_date=?
        """, (q.from_user.id, today)).fetchall()

    done_ids = {r[0] for r in done_today}

    text = (
        f"🧒 Привет, *{child[2]}*!\n"
        f"⭐ Твои звёзды: *{child[4]}*\n\n"
        f"📋 *Задачи на сегодня:*\n"
    )
    kb = []
    for t in tasks:
        if t[0] in done_ids:
            text += f"  ✅ {t[3]}\n"
        else:
            text += f"  ◻️ {t[3]} (+{t[4]}⭐)\n"
            kb.append([InlineKeyboardButton(f"✔️ Выполнил: {t[3]}", callback_data=f"done_{t[0]}")])

    kb.append([InlineKeyboardButton("🏆 Мои звёзды", callback_data="my_stars")])
    await q.edit_message_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(kb))
    return CHILD_MENU

# ─── Ребёнок отмечает задачу ──────────────────────────────────────────────────
async def mark_done(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    task_id = int(q.data.split("_")[1])
    child_id = q.from_user.id
    today = date.today().isoformat()

    if already_done_today(task_id, child_id):
        await q.answer("Ты уже отмечал(а) эту задачу сегодня!", show_alert=True)
        return CHILD_MENU

    with get_db() as db:
        db.execute(
            "INSERT INTO completions (task_id, child_id, done_date) VALUES (?,?,?)",
            (task_id, child_id, today)
        )
        # Уведомить родителя
        child = db.execute("SELECT * FROM children WHERE user_id=?", (child_id,)).fetchone()
        task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        parent_id = child[3]

    try:
        await ctx.bot.send_message(
            parent_id,
            f"🔔 *{child[2]}* выполнил(а) задачу *{task[3]}*!\n"
            f"Зайди в меню → «Одобрить выполнения»",
            parse_mode="Markdown"
        )
    except Exception:
        pass

    await q.answer("📨 Отправлено родителю на проверку!", show_alert=True)
    return await child_menu_callback(update, ctx)

# ─── Мои звёзды ───────────────────────────────────────────────────────────────
async def my_stars(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    child = get_child(q.from_user.id)

    with get_db() as db:
        total_done = db.execute(
            "SELECT COUNT(*) FROM completions WHERE child_id=? AND approved=1",
            (q.from_user.id,)
        ).fetchone()[0]

    text = (
        f"⭐ *Твои звёзды: {child[4]}*\n\n"
        f"✅ Всего выполнено задач: {total_done}\n\n"
        f"Продолжай в том же духе, {child[2]}! 💪"
    )
    await q.edit_message_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(
        [[InlineKeyboardButton("◀️ Назад", callback_data="back_child")]]
    ))
    return CHILD_MENU

# ─── Навигация назад ─────────────────────────────────────────────────────────
async def back_parent(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    return await parent_menu_msg(q.message, ctx, q.from_user.id)

# ─── Сборка приложения ────────────────────────────────────────────────────────
def main():
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()

    conv = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            CHOOSING_ROLE: [CallbackQueryHandler(choose_role, pattern="^role_")],
            ENTER_LINK_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, enter_link_code)],
            ENTER_CHILD_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, enter_child_name)],

            PARENT_MENU: [
                CallbackQueryHandler(add_task_start, pattern="^add_task$"),
                CallbackQueryHandler(list_tasks, pattern="^list_tasks$"),
                CallbackQueryHandler(show_approvals, pattern="^approvals$"),
                CallbackQueryHandler(leaderboard, pattern="^leaderboard$"),
                CallbackQueryHandler(delete_task, pattern="^del_task_"),
                CallbackQueryHandler(approve_task, pattern="^approve_"),
                CallbackQueryHandler(reject_task, pattern="^reject_"),
                CallbackQueryHandler(back_parent, pattern="^back_parent$"),
            ],

            ENTER_TASK_NAME: [
                CallbackQueryHandler(task_child_selected, pattern="^task_child_"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, enter_task_name),
            ],
            ENTER_TASK_REWARD: [MessageHandler(filters.TEXT & ~filters.COMMAND, enter_task_reward)],

            CHILD_MENU: [
                CallbackQueryHandler(mark_done, pattern="^done_"),
                CallbackQueryHandler(my_stars, pattern="^my_stars$"),
                CallbackQueryHandler(child_menu_callback, pattern="^back_child$"),
            ],
        },
        fallbacks=[CommandHandler("start", start)],
        allow_reentry=True,
    )

    app.add_handler(conv)
    print("🤖 Бот запущен!")
    app.run_polling()

if __name__ == "__main__":
    main()
