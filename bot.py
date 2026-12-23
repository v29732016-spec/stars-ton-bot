import asyncio
import os
import logging
from datetime import datetime
import aiosqlite
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    Message, CallbackQuery,
    InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton,
)

# ================== НАСТРОЙКИ ==================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "8412730946"))
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "derrapo").lower().lstrip("@")
CRYPTO_PAY_TOKEN = os.getenv("CRYPTO_PAY_TOKEN", "").strip()
CRYPTO_PAY_API = "https://pay.crypt.bot/api"
DB_PATH = "stars_shop.db"

CARD_NUMBER = "9112 3801 7343 0747"
CARD_RAW = "9112380173430747"

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

MENU_BUY = "⭐ Купить звёзды"
MENU_ORDERS = "📦 Мои заказы"
MENU_SUPPORT = "📞 Поддержка"
MENU_ADMIN = "⚙️ Админка"


def is_admin(user) -> bool:
    if user.id == ADMIN_ID:
        return True
    if user.username and user.username.lower() == ADMIN_USERNAME:
        return True
    return False


def fmt_ton(v: float) -> str:
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return s if s else "0"


def fmt_byn(v: float) -> str:
    return f"{v:.2f}"


# ================== БАЗА ==================
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS packages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                stars INTEGER NOT NULL,
                price_ton REAL NOT NULL,
                price_byn REAL DEFAULT 0
            )
        """)
        try:
            await db.execute("ALTER TABLE packages ADD COLUMN price_byn REAL DEFAULT 0")
        except Exception:
            pass

        await db.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                invoice_id TEXT,
                user_id INTEGER,
                tg_username TEXT,
                package_id INTEGER,
                stars INTEGER,
                price_ton REAL DEFAULT 0,
                price_byn REAL DEFAULT 0,
                method TEXT DEFAULT 'TON',
                status TEXT DEFAULT 'оплачен',
                created_at TEXT
            )
        """)
        for col_sql in [
            "ALTER TABLE orders ADD COLUMN price_byn REAL DEFAULT 0",
            "ALTER TABLE orders ADD COLUMN method TEXT DEFAULT 'TON'",
        ]:
            try:
                await db.execute(col_sql)
            except Exception:
                pass

        await db.execute("""
            CREATE TABLE IF NOT EXISTS pending (
                invoice_id TEXT PRIMARY KEY,
                user_id INTEGER,
                package_id INTEGER,
                stars INTEGER,
                price_ton REAL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS pending_byn (
                user_id INTEGER PRIMARY KEY,
                package_id INTEGER,
                stars INTEGER,
                price_byn REAL
            )
        """)
        await db.commit()

        cur = await db.execute("SELECT COUNT(*) FROM packages")
        cnt = (await cur.fetchone())[0]
        if cnt == 0:
            await db.executemany(
                "INSERT INTO packages (stars, price_ton, price_byn) VALUES (?, ?, ?)",
                [
                    (50, 1.0, 2.60),
                    (100, 2.0, 5.00),
                    (250, 5.0, 13.00),
                    (500, 10.0, 26.00),
                    (1000, 20.0, 52.00),
                ]
            )
            await db.commit()
        else:
            # обновим BYN-цены, если они были 0
            cur = await db.execute("SELECT id, stars, price_byn FROM packages")
            rows = await cur.fetchall()
            default_byn = {50: 2.60, 100: 5.00, 250: 13.00, 500: 26.00, 1000: 52.00}
            for pid, stars, pbyn in rows:
                if not pbyn or pbyn == 0:
                    pbyn_new = default_byn.get(stars, round(stars * 0.052, 2))
                    await db.execute("UPDATE packages SET price_byn=? WHERE id=?", (pbyn_new, pid))
            await db.commit()


async def get_packages():
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT id, stars, price_ton, price_byn FROM packages ORDER BY stars")
        return await cur.fetchall()


async def get_package(pid: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT id, stars, price_ton, price_byn FROM packages WHERE id=?", (pid,))
        return await cur.fetchone()


async def add_package(stars: int, price_ton: float, price_byn: float):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO packages (stars, price_ton, price_byn) VALUES (?, ?, ?)",
            (stars, price_ton, price_byn)
        )
        await db.commit()


async def delete_package(pid: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM packages WHERE id=?", (pid,))
        await db.commit()


async def set_package_price(pid: int, price_ton: float):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE packages SET price_ton=? WHERE id=?", (price_ton, pid))
        await db.commit()


async def set_package_byn(pid: int, price_byn: float):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE packages SET price_byn=? WHERE id=?", (price_byn, pid))
        await db.commit()


async def create_order(
    invoice_id: str,
    user_id: int,
    username: str,
    package_id: int,
    stars: int,
    price_ton: float,
    price_byn: float,
    method: str,
    status: str
):
    async with aiosqlite.connect(DB_PATH) as db:
        if invoice_id:
            cur = await db.execute("SELECT id FROM orders WHERE invoice_id=?", (invoice_id,))
            if await cur.fetchone():
                return None
        cur = await db.execute(
            "INSERT INTO orders (invoice_id, user_id, tg_username, package_id, stars, price_ton, price_byn, method, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (invoice_id or "", user_id, username, package_id, stars, price_ton, price_byn, method, status,
             datetime.now().strftime("%d.%m.%Y %H:%M"))
        )
        order_id = cur.lastrowid
        await db.commit()
        return order_id


async def get_order(oid: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id, invoice_id, user_id, tg_username, package_id, stars, price_ton, price_byn, method, status, created_at "
            "FROM orders WHERE id=?", (oid,)
        )
        return await cur.fetchone()


async def set_order_status(oid: int, status: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE orders SET status=? WHERE id=?", (status, oid))
        await db.commit()


async def get_orders(limit: int = 20):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id, user_id, tg_username, stars, price_ton, price_byn, method, status, created_at "
            "FROM orders ORDER BY id DESC LIMIT ?", (limit,)
        )
        return await cur.fetchall()


async def get_user_orders(user_id: int, limit: int = 10):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id, stars, price_ton, price_byn, method, status, created_at FROM orders "
            "WHERE user_id=? ORDER BY id DESC LIMIT ?", (user_id, limit)
        )
        return await cur.fetchall()


# ================== CRYPTO PAY ==================
async def create_invoice(amount_ton: float, description: str):
    if not CRYPTO_PAY_TOKEN:
        logging.error("CRYPTO_PAY_TOKEN is empty")
        return None, None
    headers = {"Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN}
    payload = {
        "currency_type": "crypto",
        "asset": "TON",
        "amount": str(amount_ton),
        "description": description,
        "expires_in": 3600,
    }
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(f"{CRYPTO_PAY_API}/createInvoice", json=payload, headers=headers) as resp:
                text = await resp.text()
                data = await resp.json()
                if data.get("ok"):
                    res = data["result"]
                    return str(res["invoice_id"]), res["pay_url"]
                logging.error(f"CryptoPay createInvoice error: {text}")
                return None, None
    except Exception as e:
        logging.error(f"CryptoPay exception: {e}")
        return None, None


async def check_invoice(invoice_id: str) -> bool:
    if not CRYPTO_PAY_TOKEN:
        return False
    headers = {"Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN}
    params = {"invoice_ids": str(invoice_id)}
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"{CRYPTO_PAY_API}/getInvoices", params=params, headers=headers) as resp:
                data = await resp.json()
                if data.get("ok") and data["result"].get("items"):
                    return data["result"]["items"][0].get("status") == "paid"
                return False
    except Exception as e:
        logging.error(f"CryptoPay check exception: {e}")
        return False


# ================== КЛАВИАТУРЫ ==================
def main_menu(user_id: int, username: str = ""):
    kb = [
        [KeyboardButton(text=MENU_BUY), KeyboardButton(text=MENU_ORDERS)],
        [KeyboardButton(text=MENU_SUPPORT)],
    ]
    if user_id == ADMIN_ID or (username and username.lower() == ADMIN_USERNAME):
        kb.append([KeyboardButton(text=MENU_ADMIN)])
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)


def back_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️ В меню", callback_data="menu")]
    ])


# ================== СТАРТ / МЕНЮ ==================
@dp.message(Command("start"))
async def start(message: Message):
    await message.answer(
        "👋 <b>Магазин Telegram Stars</b>\n\n"
        "Оплата: <b>TON</b> или <b>BYN (карта)</b>\n\n"
        "Выбери действие в меню ниже 👇",
        reply_markup=main_menu(message.from_user.id, message.from_user.username or ""),
        parse_mode="HTML"
    )


@dp.callback_query(F.data == "menu")
async def menu_cb(call: CallbackQuery):
    await call.answer()
    try:
        await call.message.edit_text(
            "👋 <b>Главное меню</b>",
            reply_markup=back_menu(),
            parse_mode="HTML"
        )
    except Exception:
        pass


# ================== ВИТРИНА ==================
@dp.message(F.text == MENU_BUY)
async def buy_stars_msg(message: Message):
    packages = await get_packages()
    if not packages:
        await message.answer("😔 Пакеты звёзд пока не настроены.")
        return

    kb = []
    for pid, stars, price_ton, price_byn in packages:
        kb.append([InlineKeyboardButton(
            text=f"⭐ {stars} звёзд — {fmt_ton(price_ton)} TON / {fmt_byn(price_byn)} BYN",
            callback_data=f"pkg:{pid}"
        )])
    kb.append([InlineKeyboardButton(text="◀️ В меню", callback_data="menu")])

    await message.answer(
        "⭐ <b>Выбери пакет звёзд:</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="HTML"
    )


@dp.callback_query(F.data.startswith("pkg:"))
async def pkg_cb(call: CallbackQuery):
    pid = int(call.data.split(":")[1])
    row = await get_package(pid)
    if not row:
        await call.answer("Пакет не найден", show_alert=True)
        return
    _, stars, price_ton, price_byn = row

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"💎 Оплатить TON ({fmt_ton(price_ton)} TON)", callback_data=f"pay_ton:{pid}")],
        [InlineKeyboardButton(text=f"💳 Оплатить BYN ({fmt_byn(price_byn)} BYN)", callback_data=f"pay_byn:{pid}")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data="menu")],
    ])
    await call.message.edit_text(
        f"⭐ <b>{stars} звёзд</b>\n\n"
        f"💎 TON: <b>{fmt_ton(price_ton)} TON</b>\n"
        f"💳 BYN: <b>{fmt_byn(price_byn)} BYN</b>\n\n"
        f"Выбери способ оплаты:",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await call.answer()


# ================== ОПЛАТА TON ==================
@dp.callback_query(F.data.startswith("pay_ton:"))
async def pay_ton_cb(call: CallbackQuery):
    pid = int(call.data.split(":")[1])
    row = await get_package(pid)
    if not row:
        await call.answer("Пакет не найден", show_alert=True)
        return
    _, stars, price_ton, price_byn = row

    if not CRYPTO_PAY_TOKEN:
        await call.answer("Оплата TON не настроена (нет токена)", show_alert=True)
        return

    await call.answer("Создаю счёт...")
    invoice_id, pay_url = await create_invoice(price_ton, f"Покупка {stars} Telegram Stars")
    if not invoice_id or not pay_url:
        await call.message.edit_text(
            "❌ Не удалось создать счёт TON. Попробуй позже или оплати картой (BYN).",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=f"💳 Оплатить BYN ({fmt_byn(price_byn)} BYN)", callback_data=f"pay_byn:{pid}")],
                [InlineKeyboardButton(text="◀️ Назад", callback_data="menu")],
            ])
        )
        return

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO pending (invoice_id, user_id, package_id, stars, price_ton) "
            "VALUES (?, ?, ?, ?, ?)",
            (invoice_id, call.from_user.id, pid, stars, price_ton)
        )
        await db.commit()

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"💎 Оплатить {fmt_ton(price_ton)} TON", url=pay_url)],
        [InlineKeyboardButton(text="🔄 Проверить оплату", callback_data=f"check:{invoice_id}")],
        [InlineKeyboardButton(text="◀️ Назад", callback_data="menu")],
    ])
    await call.message.edit_text(
        f"⭐ <b>{stars} звёзд</b>\n"
        f"💰 Цена: <b>{fmt_ton(price_ton)} TON</b>\n\n"
        f"1. Нажми «💎 Оплатить»\n"
        f"2. Вернись и нажми «🔄 Проверить оплату»",
        reply_markup=kb,
        parse_mode="HTML"
    )


@dp.callback_query(F.data.startswith("check:"))
async def check_cb(call: CallbackQuery):
    invoice_id = call.data.split(":")[1]

    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT user_id, package_id, stars, price_ton FROM pending WHERE invoice_id=?",
            (invoice_id,)
        )
        row = await cur.fetchone()

    if not row:
        await call.answer("Счёт уже обработан или не найден", show_alert=True)
        return

    user_id, package_id, stars, price_ton = row
    if user_id != call.from_user.id:
        await call.answer("Это чужой счёт", show_alert=True)
        return

    await call.answer("Проверяю оплату...")
    paid = await check_invoice(invoice_id)
    if not paid:
        await call.answer("⏳ Оплата ещё не поступила. Подожди 10–20 сек и нажми снова.", show_alert=True)
        return

    order_id = await create_order(
        invoice_id, user_id, call.from_user.username or "",
        package_id, stars, price_ton, 0, "TON", "оплачен"
    )
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM pending WHERE invoice_id=?", (invoice_id,))
        await db.commit()

    if not order_id:
        await call.message.edit_text("Заказ уже создан ранее.", reply_markup=back_menu())
        return

    await call.message.edit_text(
        f"✅ <b>Оплата TON получена!</b>\n\n"
        f"Заявка <b>#{order_id}</b>: {stars} звёзд за {fmt_ton(price_ton)} TON.\n"
        f"Ожидай, админ отправит звёзды в ближайшее время.",
        reply_markup=back_menu(),
        parse_mode="HTML"
    )

    if ADMIN_ID:
        await bot.send_message(
            ADMIN_ID,
            f"💰 <b>Новая оплата TON!</b>\n\n"
            f"🧾 Заявка #{order_id}\n"
            f"👤 @{call.from_user.username or 'нет'} ({user_id})\n"
            f"⭐ {stars} звёзд\n"
            f"💎 {fmt_ton(price_ton)} TON\n\n"
            f"Отправь звёзды вручную и подтверди:\n<code>/confirm {order_id}</code>",
            parse_mode="HTML"
        )


# ================== ОПЛАТА BYN (КАРТА) ==================
@dp.callback_query(F.data.startswith("pay_byn:"))
async def pay_byn_cb(call: CallbackQuery):
    pid = int(call.data.split(":")[1])
    row = await get_package(pid)
    if not row:
        await call.answer("Пакет не найден", show_alert=True)
        return
    _, stars, price_ton, price_byn = row

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO pending_byn (user_id, package_id, stars, price_byn) "
            "VALUES (?, ?, ?, ?)",
            (call.from_user.id, pid, stars, price_byn)
        )
        await db.commit()

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отменить", callback_data="byn_cancel")],
    ])
    await call.message.edit_text(
        f"💳 <b>Оплата BYN за {stars} звёзд</b>\n\n"
        f"Сумма: <b>{fmt_byn(price_byn)} BYN</b>\n"
        f"Карта: <code>{CARD_NUMBER}</code>\n\n"
        f"1. Переведи <b>{fmt_byn(price_byn)} BYN</b> на карту выше.\n"
        f"2. Сделай скрин чека и отправь его сюда в чат.\n\n"
        f"После отправки скрина админ проверит и выдаст звёзды.",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await call.answer()


@dp.callback_query(F.data == "byn_cancel")
async def byn_cancel_cb(call: CallbackQuery):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM pending_byn WHERE user_id=?", (call.from_user.id,))
        await db.commit()
    await call.answer("Отменено")
    try:
        await call.message.edit_text("❌ Оплата BYN отменена.", reply_markup=back_menu())
    except Exception:
        await call.message.answer("❌ Оплата BYN отменена.", reply_markup=back_menu())


@dp.message(F.photo | F.document)
async def handle_byn_screenshot(message: Message):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT package_id, stars, price_byn FROM pending_byn WHERE user_id=?",
            (message.from_user.id,)
        )
        row = await cur.fetchone()

    if not row:
        await message.answer("Сейчас нет активной заявки на оплату BYN. Нажми «⭐ Купить звёзды».")
        return

    package_id, stars, price_byn = row
    order_id = await create_order(
        "", message.from_user.id, message.from_user.username or "",
        package_id, stars, 0, price_byn, "BYN", "на проверке"
    )
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM pending_byn WHERE user_id=?", (message.from_user.id,))
        await db.commit()

    if not order_id:
        await message.answer("⚠️ Не удалось создать заявку, попробуй ещё раз.")
        return

    await message.answer(
        f"✅ <b>Скрин получен!</b>\n\n"
        f"Заявка <b>#{order_id}</b>: {stars} звёзд за {fmt_byn(price_byn)} BYN.\n"
        f"Статус: на проверке. Ожидай подтверждения — звёзды отправит админ.",
        reply_markup=back_menu(),
        parse_mode="HTML"
    )

    if ADMIN_ID:
        caption = (
            f"💳 <b>Оплата BYN (скрин чека)!</b>\n\n"
            f"🧾 Заявка #{order_id}\n"
            f"👤 @{message.from_user.username or 'нет'} ({message.from_user.id})\n"
            f"⭐ {stars} звёзд\n"
            f"💵 {fmt_byn(price_byn)} BYN на карту {CARD_NUMBER}\n\n"
            f"Проверь чек и подтверди:\n<code>/confirm {order_id}</code>\n"
            f"Или отклони: <code>/reject {order_id}</code>"
        )
        try:
            if message.photo:
                await bot.send_photo(ADMIN_ID, message.photo[-1].file_id, caption=caption, parse_mode="HTML")
            elif message.document:
                await bot.send_document(ADMIN_ID, message.document.file_id, caption=caption, parse_mode="HTML")
        except Exception as e:
            logging.error(f"Ошибка пересылки скрина админу: {e}")
            await bot.send_message(ADMIN_ID, caption, parse_mode="HTML")


# ================== МОИ ЗАКАЗЫ ==================
@dp.message(F.text == MENU_ORDERS)
async def my_orders_msg(message: Message):
    rows = await get_user_orders(message.from_user.id)
    if not rows:
        await message.answer(
            "📦 Заказов пока нет.",
            reply_markup=main_menu(message.from_user.id, message.from_user.username or "")
        )
        return

    text = "📦 <b>Твои заказы:</b>\n\n"
    for oid, stars, price_ton, price_byn, method, status, created in rows:
        price_str = f"{fmt_ton(price_ton)} TON" if method == "TON" else f"{fmt_byn(price_byn)} BYN"
        text += f"#{oid} — {stars}⭐ за {price_str} ({method}) | {status} | {created}\n"
    await message.answer(text, parse_mode="HTML")


# ================== ПОДДЕРЖКА ==================
@dp.message(F.text == MENU_SUPPORT)
async def support_msg(message: Message):
    await message.answer(
        "📞 Поддержка: @derrapo",
        reply_markup=main_menu(message.from_user.id, message.from_user.username or "")
    )


# ================== АДМИНКА ==================
@dp.message(F.text == MENU_ADMIN)
async def admin_menu_msg(message: Message):
    if not is_admin(message.from_user):
        return
    await message.answer(
        "⚙️ <b>Админ-панель</b>\n\n"
        "📥 Добавить пакет:\n"
        "<code>/addpkg 50 | 1.0 | 2.60</code> (звёзды | TON | BYN)\n\n"
        "📋 Список пакетов: <code>/listpkg</code>\n"
        "🗑 Удалить: <code>/delpkg ID</code>\n"
        "💲 Цена TON: <code>/setprice ID 1.0</code>\n"
        "💳 Цена BYN: <code>/setbyn ID 2.60</code>\n"
        "🧾 Заявки: <code>/orders</code>\n"
        "✅ Подтвердить: <code>/confirm ID</code>\n"
        "❌ Отклонить: <code>/reject ID</code>",
        parse_mode="HTML"
    )


@dp.message(F.from_user.username == ADMIN_USERNAME, Command("addpkg"))
@dp.message(F.from_user.id == ADMIN_ID, Command("addpkg"))
async def admin_addpkg(message: Message):
    try:
        text = message.text[len("/addpkg "):]
        parts = [p.strip() for p in text.split("|")]
        if len(parts) < 2:
            raise ValueError("формат: /addpkg 50 | 1.0 | 2.60")
        stars = int(parts[0])
        price_ton = float(parts[1].replace(",", "."))
        price_byn = float(parts[2].replace(",", ".")) if len(parts) > 2 else round(stars * 0.052, 2)
        await add_package(stars, price_ton, price_byn)
        await message.answer(
            f"✅ Добавлен пакет: {stars}⭐ за {fmt_ton(price_ton)} TON / {fmt_byn(price_byn)} BYN"
        )
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: <code>/addpkg 50 | 1.0 | 2.60</code>", parse_mode="HTML")


@dp.message(F.from_user.username == ADMIN_USERNAME, Command("listpkg"))
@dp.message(F.from_user.id == ADMIN_ID, Command("listpkg"))
async def admin_listpkg(message: Message):
    packages = await get_packages()
    if not packages:
        await message.answer("📦 Пакетов нет.")
        return
    text = "📋 <b>Пакеты звёзд:</b>\n\n"
    for pid, stars, price_ton, price_byn in packages:
        text += f"ID {pid}: {stars}⭐ — {fmt_ton(price_ton)} TON / {fmt_byn(price_byn)} BYN\n"
    await message.answer(text, parse_mode="HTML")


@dp.message(F.from_user.username == ADMIN_USERNAME, Command("delpkg"))
@dp.message(F.from_user.id == ADMIN_ID, Command("delpkg"))
async def admin_delpkg(message: Message):
    try:
        _, pid_s = message.text.split()
        await delete_package(int(pid_s))
        await message.answer(f"🗑 Пакет ID {pid_s} удалён.")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /delpkg ID")


@dp.message(F.from_user.username == ADMIN_USERNAME, Command("setprice"))
@dp.message(F.from_user.id == ADMIN_ID, Command("setprice"))
async def admin_setprice(message: Message):
    try:
        _, pid_s, price_s = message.text.split()
        await set_package_price(int(pid_s), float(price_s.replace(",", ".")))
        await message.answer(f"✅ Цена TON пакета ID {pid_s} обновлена.")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /setprice ID 1.0")


@dp.message(F.from_user.username == ADMIN_USERNAME, Command("setbyn"))
@dp.message(F.from_user.id == ADMIN_ID, Command("setbyn"))
async def admin_setbyn(message: Message):
    try:
        _, pid_s, price_s = message.text.split()
        await set_package_byn(int(pid_s), float(price_s.replace(",", ".")))
        await message.answer(f"✅ Цена BYN пакета ID {pid_s} обновлена.")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /setbyn ID 2.60")


@dp.message(F.from_user.username == ADMIN_USERNAME, Command("orders"))
@dp.message(F.from_user.id == ADMIN_ID, Command("orders"))
async def admin_orders(message: Message):
    rows = await get_orders(20)
    if not rows:
        await message.answer("🧾 Заявок пока нет.")
        return
    text = "🧾 <b>Последние заявки:</b>\n\n"
    for oid, uid, username, stars, price_ton, price_byn, method, status, created in rows:
        price_str = f"{fmt_ton(price_ton)} TON" if method == "TON" else f"{fmt_byn(price_byn)} BYN"
        text += (
            f"#{oid} | @{username or 'нет'} ({uid}) | {stars}⭐ | "
            f"{price_str} ({method}) | {status} | {created}\n"
        )
    await message.answer(text, parse_mode="HTML")


@dp.message(F.from_user.username == ADMIN_USERNAME, Command("confirm"))
@dp.message(F.from_user.id == ADMIN_ID, Command("confirm"))
async def admin_confirm(message: Message):
    try:
        _, oid_s = message.text.split()
        oid = int(oid_s)
        row = await get_order(oid)
        if not row:
            await message.answer("❌ Заявка не найдена.")
            return
        _, invoice_id, user_id, username, package_id, stars, price_ton, price_byn, method, status, created = row
        if status not in ("оплачен", "на проверке"):
            await message.answer(f"⚠️ Заявка #{oid} уже в статусе «{status}».")
            return
        await set_order_status(oid, "выдан")
        await bot.send_message(
            user_id,
            f"✅ <b>Звёзды отправлены!</b>\n\n"
            f"Заявка #{oid}: {stars} звёзд.\nСпасибо за покупку!",
            parse_mode="HTML"
        )
        await message.answer(f"✅ Заявка #{oid} подтверждена, звёзды отправлены.")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /confirm ID")


@dp.message(F.from_user.username == ADMIN_USERNAME, Command("reject"))
@dp.message(F.from_user.id == ADMIN_ID, Command("reject"))
async def admin_reject(message: Message):
    try:
        _, oid_s = message.text.split()
        oid = int(oid_s)
        row = await get_order(oid)
        if not row:
            await message.answer("❌ Заявка не найдена.")
            return
        _, invoice_id, user_id, username, package_id, stars, price_ton, price_byn, method, status, created = row
        if status not in ("оплачен", "на проверке"):
            await message.answer(f"⚠️ Заявка #{oid} уже в статусе «{status}».")
            return
        await set_order_status(oid, "отклонён")
        await bot.send_message(
            user_id,
            f"❌ Заявка #{oid} отклонена. Свяжись с поддержкой @derrapo.",
            parse_mode="HTML"
        )
        await message.answer(f"❌ Заявка #{oid} отклонена.")
    except Exception as e:
        await message.answer(f"❌ Ошибка: {e}\nФормат: /reject ID")


# ================== ВЕБ-СЕРВЕР ДЛЯ RENDER ==================
async def web_server():
    async def health(request):
        return web.Response(text="Bot is running")
    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()


async def main():
    await init_db()
    print("Бот запущен...", flush=True)
    print(f"ADMIN_ID: {ADMIN_ID}, ADMIN_USERNAME: @{ADMIN_USERNAME}", flush=True)
    print(f"CRYPTO_PAY_TOKEN set: {bool(CRYPTO_PAY_TOKEN)}", flush=True)
    asyncio.create_task(web_server())
    await dp.start_polling(bot)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
