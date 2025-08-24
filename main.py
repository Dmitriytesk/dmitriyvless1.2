import asyncio
import json
import sqlite3
import uuid
import subprocess
from datetime import datetime, timedelta
from typing import Optional, List, Tuple

from aiogram import Bot, Dispatcher, F
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
)

# === НАСТРОЙКИ ===
BOT_TOKEN = "7900977069:AAGGHgnf9GPFqQjCVyffs9uCw1Cu4oySXiI"
ADMIN_ID = 1991552751  # твой Telegram ID

# Xray
XRAY_CONFIG = "/usr/local/etc/xray/config.json"

# VLESS Reality параметры (твои)
SERVER_ADDR = "185.58.115.221"
PORT = 443
SNI = "www.cloudflare.com"
PUBLIC_KEY = "GNligj6Ji9XELMMgOQFN-3-IBdDWJShDmY_44CpIeX0"  # pbk
SHORT_ID = "345945fbd4038bf2"                           # sid
FLOW = "xtls-rprx-vision"
TRANSPORT = "tcp"  # type=tcp

# Тексты
SUPPORT_TEXT = "Поддержка: напиши сюда @your_support (замени на свой контакт)."
HOWTO_TEXT = (
    "Как подключиться:\n"
    "1) Установи клиент: v2rayNG (Android) / v2rayN (Windows) / Shadowrocket (iOS)\n"
    "2) Нажми «Создать конфиг» и вставь ссылку в приложение\n"
    "3) Включи подключение\n"
)

# === ИНИЦИАЛИЗАЦИЯ ===
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# === БАЗА ДАННЫХ ===
conn = sqlite3.connect("users.db")
cur = conn.cursor()

# users: approved = 0 (ожидает), 1 (одобрен), -1 (отклонён)
cur.execute("""
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    approved INTEGER NOT NULL DEFAULT 0
)
""")
cur.execute("""
CREATE TABLE IF NOT EXISTS configs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    uuid TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    is_trial INTEGER NOT NULL DEFAULT 0,
    created_by_admin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(user_id)
)
""")
conn.commit()

# === UI ===
def user_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🛠 Создать конфиг", callback_data="user_create")],
        [InlineKeyboardButton(text="🧪 Протестить VPN (3 дня)", callback_data="user_trial")],
        [InlineKeyboardButton(text="ℹ️ Как подключиться", callback_data="user_howto")],
        [InlineKeyboardButton(text="🆘 Поддержка", callback_data="user_support")]
    ])

def admin_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📜 Список подключений", callback_data="admin_list")],
        [InlineKeyboardButton(text="⏫ Продлить конфиг", callback_data="admin_extend")],
        [InlineKeyboardButton(text="🗑 Удалить конфиг", callback_data="admin_delete")],
        [InlineKeyboardButton(text="➕ Создать доп. конфиг", callback_data="admin_create_extra")]
    ])

def approval_kb(for_user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Одобрить", callback_data=f"approve_{for_user_id}")],
        [InlineKeyboardButton(text="❌ Отклонить", callback_data=f"decline_{for_user_id}")]
    ])

# === XRAY HELPERS ===
def get_reality_inbound(config: dict):
    for inbound in config.get("inbounds", []):
        if inbound.get("protocol") != "vless":
            continue
        st = inbound.get("streamSettings", {})
        if st.get("security") == "reality":
            return inbound
    return None

def xray_restart():
    # при желании провалидировать конфиг перед рестартом:
    # subprocess.run(["xray", "run", "-test", "-config", XRAY_CONFIG], check=False)
    subprocess.run(["systemctl", "restart", "xray"])

def add_uuid_to_xray(user_uuid: str):
    with open(XRAY_CONFIG, "r") as f:
        cfg = json.load(f)
    inbound = get_reality_inbound(cfg)
    if not inbound:
        raise RuntimeError("Reality inbound не найден в config.json")

    settings = inbound.setdefault("settings", {})
    clients = settings.setdefault("clients", [])
    for c in clients:
        if c.get("id") == user_uuid:
            break
    else:
        clients.append({"id": user_uuid, "flow": FLOW})

    with open(XRAY_CONFIG, "w") as f:
        json.dump(cfg, f, indent=2)
    xray_restart()

def remove_uuid_from_xray(user_uuid: str):
    with open(XRAY_CONFIG, "r") as f:
        cfg = json.load(f)
    inbound = get_reality_inbound(cfg)
    if not inbound:
        return
    clients = inbound.get("settings", {}).get("clients", [])
    inbound["settings"]["clients"] = [c for c in clients if c.get("id") != user_uuid]
    with open(XRAY_CONFIG, "w") as f:
        json.dump(cfg, f, indent=2)
    xray_restart()

def build_vless_link(user_uuid: str) -> str:
    return (
        f"vless://{user_uuid}@{SERVER_ADDR}:{PORT}"
        f"?encryption=none&flow={FLOW}&security=reality"
        f"&sni={SNI}&fp=chrome&pbk={PUBLIC_KEY}&sid={SHORT_ID}"
        f"&type={TRANSPORT}#VPN"
    )

# === DB HELPERS ===
def ensure_user_row(user_id: int):
    cur.execute("INSERT OR IGNORE INTO users(user_id) VALUES(?)", (user_id,))
    conn.commit()

def set_approved(user_id: int, approved: int):
    cur.execute("INSERT OR IGNORE INTO users(user_id, approved) VALUES(?, ?)", (user_id, approved))
    cur.execute("UPDATE users SET approved=? WHERE user_id=?", (approved, user_id))
    conn.commit()

def is_approved(user_id: int) -> int:
    cur.execute("SELECT approved FROM users WHERE user_id=?", (user_id,))
    row = cur.fetchone()
    if not row:
        return 0
    return int(row[0])

def get_user_configs(user_id: int) -> List[Tuple]:
    cur.execute("SELECT id, uuid, expires_at, is_trial, created_by_admin, created_at FROM configs WHERE user_id=? ORDER BY id", (user_id,))
    return cur.fetchall()

def get_active_user_configs(user_id: int) -> List[Tuple]:
    now = datetime.now().isoformat()
    cur.execute("""SELECT id, uuid, expires_at, is_trial, created_by_admin, created_at
                   FROM configs WHERE user_id=? AND expires_at > ?
                   ORDER BY id""", (user_id, now))
    return cur.fetchall()

def create_config_record(user_id: int, user_uuid: str, days: int, is_trial=False, created_by_admin=False):
    expires_at = (datetime.now() + timedelta(days=days)).isoformat()
    cur.execute("""INSERT INTO configs(user_id, uuid, expires_at, is_trial, created_by_admin, created_at)
                   VALUES(?, ?, ?, ?, ?, ?)""",
                (user_id, user_uuid, expires_at, 1 if is_trial else 0, 1 if created_by_admin else 0, datetime.now().isoformat()))
    conn.commit()

def delete_config_record(config_id: int) -> Optional[str]:
    cur.execute("SELECT uuid FROM configs WHERE id=?", (config_id,))
    row = cur.fetchone()
    if not row:
        return None
    uuid_val = row[0]
    cur.execute("DELETE FROM configs WHERE id=?", (config_id,))
    conn.commit()
    return uuid_val

def extend_config_record(config_id: int, add_days: int) -> Optional[str]:
    cur.execute("SELECT uuid, expires_at FROM configs WHERE id=?", (config_id,))
    row = cur.fetchone()
    if not row:
        return None
    uuid_val, expires_at = row
    base = datetime.fromisoformat(expires_at)
    new_exp = (base + timedelta(days=add_days)).isoformat()
    cur.execute("UPDATE configs SET expires_at=? WHERE id=?", (new_exp, config_id))
    conn.commit()
    return uuid_val

# === START / APPROVAL FLOW ===
@dp.message(F.text == "/start")
async def start_handler(message: Message):
    ensure_user_row(message.from_user.id)

    appr = is_approved(message.from_user.id)
    if appr == 1:
        # уже одобрен → показываем меню
        await message.answer("Выбери действие:", reply_markup=user_menu())
        return
    elif appr == -1:
        await message.answer("❌ Доступ отклонён админом.")
        return

    # Ожидает одобрения — отправляем запрос админу (если хочется, можно не спамить и отправлять один раз)
    uname = f"@{message.from_user.username}" if message.from_user.username else str(message.from_user.id)
    await bot.send_message(ADMIN_ID, f"🔔 Запрос на доступ от {uname}", reply_markup=approval_kb(message.from_user.id))
    await message.answer("⏳ Заявка отправлена админу, ожидай одобрения.")

@dp.callback_query(F.data.startswith("approve_"))
async def approve_user(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return
    user_id = int(cb.data.split("_")[1])
    set_approved(user_id, 1)
    await cb.message.edit_text(f"Пользователь {user_id} одобрен ✅")
    try:
        await bot.send_message(user_id, "✅ Тебе выдан доступ. Открой меню:", reply_markup=user_menu())
    except Exception:
        pass

@dp.callback_query(F.data.startswith("decline_"))
async def decline_user(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return
    user_id = int(cb.data.split("_")[1])
    set_approved(user_id, -1)
    await cb.message.edit_text(f"Пользователь {user_id} отклонён ❌")
    try:
        await bot.send_message(user_id, "❌ Админ отклонил заявку на доступ.")
    except Exception:
        pass

# ==== USER CALLBACKS (только для одобренных) ====
def require_approved(func):
    async def wrapper(cb: CallbackQuery, *args, **kwargs):
        if is_approved(cb.from_user.id) != 1:
            await cb.message.answer("Доступ ещё не одобрен. Подожди решения админа.")
            return
        return await func(cb, *args, **kwargs)
    return wrapper

@dp.callback_query(F.data == "user_support")
@require_approved
async def cb_user_support(cb: CallbackQuery):
    await cb.message.answer(SUPPORT_TEXT)

@dp.callback_query(F.data == "user_howto")
@require_approved
async def cb_user_howto(cb: CallbackQuery):
    await cb.message.answer(HOWTO_TEXT)

@dp.callback_query(F.data == "user_create")
@require_approved
async def cb_user_create(cb: CallbackQuery):
    uid = cb.from_user.id

    # обычный пользователь может иметь только 1 НЕ-триальный активный конфиг
    active = get_active_user_configs(uid)
    has_regular = any((row[3] == 0) for row in active)  # is_trial == 0
    if has_regular and uid != ADMIN_ID:
        await cb.message.answer("У тебя уже есть активный конфиг. Больше одного создавать нельзя.")
        return

    # создаём обычный конфиг (30 дней)
    user_uuid = str(uuid.uuid4())
    try:
        add_uuid_to_xray(user_uuid)
        create_config_record(uid, user_uuid, days=30, is_trial=False, created_by_admin=(uid == ADMIN_ID))
    except Exception as e:
        await cb.message.answer(f"Ошибка при создании: {e}")
        return

    link = build_vless_link(user_uuid)
    await cb.message.answer(f"✅ Конфиг создан на 30 дней.\nСсылка:\n<code>{link}</code>", parse_mode="HTML")

@dp.callback_query(F.data == "user_trial")
@require_approved
async def cb_user_trial(cb: CallbackQuery):
    uid = cb.from_user.id

    # Триал на 3 дня — только если НЕТ обычного активного конфига
    active = get_active_user_configs(uid)
    has_regular = any((row[3] == 0) for row in active)  # is_trial == 0
    if has_regular:
        await cb.message.answer("Триал недоступен: у тебя уже есть активный конфиг.")
        return

    # Проверим, нет ли уже активного триала
    has_active_trial = any((row[3] == 1) for row in active)  # is_trial == 1
    if has_active_trial:
        await cb.message.answer("У тебя уже есть активный тестовый доступ.")
        return

    # создаём триал на 3 дня
    user_uuid = str(uuid.uuid4())
    try:
        add_uuid_to_xray(user_uuid)
        create_config_record(uid, user_uuid, days=3, is_trial=True, created_by_admin=False)
    except Exception as e:
        await cb.message.answer(f"Ошибка при создании теста: {e}")
        return

    link = build_vless_link(user_uuid)
    await cb.message.answer(f"🧪 Тестовый доступ на 3 дня создан.\nСсылка:\n<code>{link}</code>", parse_mode="HTML")

# ==== ADMIN PANEL ====
@dp.message(F.text == "/admin")
async def admin_handler(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    await message.answer("Админ-панель:", reply_markup=admin_menu())

@dp.callback_query(F.data == "admin_list")
async def cb_admin_list(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return
    cur.execute("""SELECT c.id, c.user_id, c.uuid, c.expires_at, c.is_trial, c.created_by_admin
                   FROM configs c ORDER BY c.id DESC LIMIT 50""")
    rows = cur.fetchall()
    if not rows:
        await cb.message.answer("Пока подключений нет.")
        return
    lines = []
    now = datetime.now()
    for cid, user_id, uuid_val, exp, is_trial, cba in rows:
        status = "активен" if datetime.fromisoformat(exp) > now else "истёк"
        badge = "TRIAL" if is_trial else "REG"
        lines.append(f"#{cid} • uid:{user_id} • {badge} • до {exp} • {status}\n{uuid_val}")
    text = "\n\n".join(lines)
    await cb.message.answer(f"Последние подключения (max 50):\n\n{text}")

@dp.callback_query(F.data == "admin_extend")
async def cb_admin_extend(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return
    await cb.message.answer("Отправь в чат команду:\n<code>/extend CONFIG_ID DAYS</code>\nНапример: <code>/extend 12 30</code>", parse_mode="HTML")

@dp.message(F.text.regexp(r"^/extend\s+\d+\s+\d+$"))
async def cmd_extend(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    _, cid, days = message.text.strip().split()
    config_id = int(cid)
    add_days = int(days)
    try:
        uuid_val = extend_config_record(config_id, add_days)
        if not uuid_val:
            await message.answer("Не найден CONFIG_ID.")
            return
        # uuid не менялся — перезапуск xray не нужен
        await message.answer(f"Готово. Конфиг #{config_id} продлён на {add_days} дней.")
    except Exception as e:
        await message.answer(f"Ошибка продления: {e}")

@dp.callback_query(F.data == "admin_delete")
async def cb_admin_delete(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return
    await cb.message.answer("Отправь в чат команду:\n<code>/del CONFIG_ID</code>", parse_mode="HTML")

@dp.message(F.text.regexp(r"^/del\s+\d+$"))
async def cmd_delete(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    _, cid = message.text.strip().split()
    config_id = int(cid)
    try:
        uuid_val = delete_config_record(config_id)
        if not uuid_val:
            await message.answer("Не найден CONFIG_ID.")
            return
        remove_uuid_from_xray(uuid_val)
        await message.answer(f"Конфиг #{config_id} удалён и отключён.")
    except Exception as e:
        await message.answer(f"Ошибка удаления: {e}")

@dp.callback_query(F.data == "admin_create_extra")
async def cb_admin_create_extra(cb: CallbackQuery):
    if cb.from_user.id != ADMIN_ID:
        return
    await cb.message.answer("Отправь в чат команду:\n<code>/create_extra USER_ID DAYS</code>\nНапример: <code>/create_extra 123456789 30</code>", parse_mode="HTML")

@dp.message(F.text.regexp(r"^/create_extra\s+\d+\s+\d+$"))
async def cmd_create_extra(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    _, user_id_s, days_s = message.text.strip().split()
    tgt = int(user_id_s)
    days = int(days_s)
    # даже если пользователь ещё не одобрен, админ может создать доп. конфиг
    ensure_user_row(tgt)
    user_uuid = str(uuid.uuid4())
    try:
        add_uuid_to_xray(user_uuid)
        create_config_record(tgt, user_uuid, days=days, is_trial=False, created_by_admin=True)
    except Exception as e:
        await message.answer(f"Ошибка создания: {e}")
        return
    link = build_vless_link(user_uuid)
    await message.answer(f"Доп. конфиг создан для {tgt} на {days} дней.\n<code>{link}</code>", parse_mode="HTML")
    try:
        await bot.send_message(tgt, f"Админ создал для тебя доп. конфиг на {days} дней:\n<code>{link}</code>", parse_mode="HTML")
    except Exception:
        pass

# === CRON: автоотключение истёкших ===
async def check_expired_loop():
    while True:
        now = datetime.now()
        try:
            cur.execute("SELECT id, user_id, uuid, expires_at FROM configs")
            for cid, uid, uuid_val, exp in cur.fetchall():
                try:
                    if datetime.fromisoformat(exp) <= now:
                        remove_uuid_from_xray(uuid_val)
                        cur.execute("DELETE FROM configs WHERE id=?", (cid,))
                        conn.commit()
                        try:
                            await bot.send_message(uid, "⏳ Срок действия конфига истёк. Доступ закрыт.")
                        except Exception:
                            pass
                except Exception as e:
                    print("expire-check item error:", e)
        except Exception as e:
            print("expire-check cycle error:", e)

        await asyncio.sleep(3600)  # каждый час

# === MAIN ===
async def main():
    asyncio.create_task(check_expired_loop())
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())