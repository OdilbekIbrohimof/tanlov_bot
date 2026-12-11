"""Telegram kanal tanlov boti (aiogram 3.x)."""

import asyncio
import json
import logging
import os
import random
import re
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatMemberStatus, ChatType, ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    ChatMemberUpdated,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
    MessageOriginChannel,
)
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {int(x) for x in re.findall(r"\d+", os.getenv("ADMIN_IDS", ""))}
DATA_FILE = Path(__file__).with_name("bot_data.json")
TZ = timezone(timedelta(hours=5))  # Toshkent vaqti
MAX_WINNERS = 50
MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}
# Oldindan tanlanganlar bo'limi uchun nomlar. Hammasi tanlov tasodifiy emasligini bildiradi.
SPECIAL_LABELS = {
    "tashkilotchi": "Tashkilotchi tanlovi",
    "hakamlar": "",
    "faol": "Eng faol a’zo (tashkilotchi tanlovi)",
}

log = logging.getLogger("tanlov-bot")
rng = random.SystemRandom()
draw_lock = asyncio.Lock()


# ---------------------------------------------------------------- Saqlash
def load_data() -> dict:
    data = {
        "channel": None,
        "participants": {},
        "special": [],
        "settings": {"title": "🏆 G‘OLIBLAR ANIQLANDI!", "auto_post": False},
        "last_result": None,
    }
    if DATA_FILE.exists():
        try:
            data.update(json.loads(DATA_FILE.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            backup = DATA_FILE.with_suffix(".broken.json")
            DATA_FILE.replace(backup)
            log.error("Baza buzilgan, nusxasi saqlandi: %s", backup)
    return data


DB = load_data()


def save_data() -> None:
    tmp = DATA_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(DB, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(DATA_FILE)


def add_participant(user_id: int | None = None, username: str | None = None,
                    name: str | None = None, save: bool = True) -> bool:
    """Qo'shadi yoki yangilaydi. Yangi ishtirokchi bo'lsa True qaytaradi."""
    username = (username or "").lstrip("@") or None
    if not user_id and not username:
        return False

    # Bir odam ID va username bilan ikki marta tushib qolmasligi uchun
    old_keys = [
        key for key, p in DB["participants"].items()
        if (user_id and p.get("id") == user_id)
        or (username and (p.get("username") or "").lower() == username.lower()
            and (not user_id or not p.get("id")))
    ]
    merged: dict = {}
    for key in old_keys:
        merged.update({k: v for k, v in DB["participants"].pop(key).items() if v})

    new = {"id": user_id, "username": username, "name": name}
    merged.update({k: v for k, v in new.items() if v})
    key = f"id:{merged['id']}" if merged.get("id") else f"u:{merged['username'].lower()}"
    DB["participants"][key] = merged
    if save:
        save_data()
    return not old_keys


def remove_participant(user_id: int) -> None:
    if DB["participants"].pop(f"id:{user_id}", None):
        save_data()


# ---------------------------------------------------------------- Matnni tahlil qilish
USERNAME_RE = re.compile(
    r"^(?:@|(?:https?://)?t\.me/)([A-Za-z][A-Za-z0-9_]{3,31})/?(?:\s*\|\s*(.+))?$"
)
ID_RE = re.compile(r"^(.+?)\s*\((\d{5,15})\)$")


def parse_line(line: str) -> dict | None:
    line = line.strip().rstrip(",;")
    if m := USERNAME_RE.match(line):
        return {"id": None, "username": m[1], "name": (m[2] or "").strip() or None}
    if m := ID_RE.match(line):
        return {"id": int(m[2]), "username": None, "name": m[1].strip()}
    return None


def link(p: dict) -> str:
    username = p.get("username")
    name = escape((p.get("name") or username or "Foydalanuvchi")[:64])
    if username:
        return f'<a href="https://t.me/{escape(username)}">{name}</a> (@{escape(username)})'
    return f'<a href="tg://user?id={int(p["id"])}">{name}</a>'


def nick(p: dict) -> str:
    if p.get("username"):
        return "@" + escape(p["username"])
    return escape((p.get("name") or "Ishtirokchi")[:32])


# ---------------------------------------------------------------- Klaviaturalar
def kb(*rows: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows
    ])


def main_menu() -> InlineKeyboardMarkup:
    return kb(
        [("🎲 Tanlovni boshlash", "draw")],
        [("📢 Kanalni ulash / tekshirish", "channel")],
        [("📣 Qatnashish postini yuborish", "announce")],
        [("👥 Ishtirokchilar bazasi", "base")],
        [("⚙️ Sozlamalar", "settings"), ("📊 Holat", "status")],
    )


BACK = kb([("🏠 Menyu", "menu")])


class Form(StatesGroup):
    channel = State()
    upload = State()
    count = State()
    title = State()


# ---------------------------------------------------------------- Routerlar
admin = Router()
admin.message.filter(F.chat.type == ChatType.PRIVATE, F.from_user.id.in_(ADMIN_IDS))
admin.callback_query.filter(F.from_user.id.in_(ADMIN_IDS))
public = Router()


async def show(call: CallbackQuery, text: str, markup: InlineKeyboardMarkup = BACK) -> None:
    try:
        await call.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            await call.message.answer(text, reply_markup=markup)
    await call.answer()


@admin.message(CommandStart())
@admin.message(Command("menu", "cancel"))
async def admin_start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("🎛 <b>Boshqaruv menyusi</b>", reply_markup=main_menu())


@admin.callback_query(F.data == "menu")
async def cb_menu(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await show(call, "🎛 <b>Boshqaruv menyusi</b>", main_menu())


# ---------- Kanalni ulash
@admin.callback_query(F.data == "channel")
async def cb_channel(call: CallbackQuery, state: FSMContext):
    await state.set_state(Form.channel)
    current = DB["channel"]
    head = f"Hozirgi kanal: <b>{escape(current['title'])}</b>\n\n" if current else ""
    await show(call, head + "Avval botni kanalga <b>administrator</b> qiling, so‘ng "
               "kanal manzilini (@kanal_nomi) yuboring yoki kanaldan bitta postni forward qiling.")


@admin.message(Form.channel)
async def set_channel(message: Message, state: FSMContext, bot: Bot):
    target = None
    if isinstance(message.forward_origin, MessageOriginChannel):
        target = message.forward_origin.chat.id
    elif message.text:
        text = message.text.strip()
        m = re.match(r"^(?:@|(?:https?://)?t\.me/)([A-Za-z0-9_]{4,32})/?$", text)
        if m:
            target = "@" + m[1]
        elif re.match(r"^-100\d+$", text):
            target = int(text)
    if target is None:
        await message.answer("❗ @kanal_nomi, t.me havolasi yoki kanaldan forward yuboring.",
                             reply_markup=BACK)
        return

    try:
        chat = await bot.get_chat(target)
        if chat.type != ChatType.CHANNEL:
            await message.answer("❗ Bu kanal emas.", reply_markup=BACK)
            return
        me = await bot.get_chat_member(chat.id, bot.id)
        if me.status != ChatMemberStatus.ADMINISTRATOR:
            raise PermissionError
        count = await bot.get_chat_member_count(chat.id)
        admins = await bot.get_chat_administrators(chat.id)
    except (TelegramAPIError, PermissionError):
        await message.answer("⚠️ Kanalni belgilang va botni admin qiling:\n"
                             "Kanal → Administratorlar → Administrator qo‘shish → bot.\n"
                             "Keyin manzilni qayta yuboring.", reply_markup=BACK)
        return

    if DB["channel"] and DB["channel"]["id"] != chat.id:
        DB["participants"].clear()  # eski kanal bazasi aralashmasin
        DB["special"].clear()
        DB["last_result"] = None
    DB["channel"] = {"id": chat.id, "title": chat.title, "username": chat.username}
    for member in admins:
        u = member.user
        if not u.is_bot:
            add_participant(u.id, u.username, u.full_name, save=False)
    save_data()
    await state.clear()
    await message.answer(
        f"✅ <b>{escape(chat.title)}</b> ulandi.\n👥 Obunachilar: {count}\n"
        f"🗂 Bazada: {len(DB['participants'])}", reply_markup=main_menu())


# ---------- Qatnashish posti
@admin.callback_query(F.data == "announce")
async def cb_announce(call: CallbackQuery, bot: Bot):
    channel = DB["channel"]
    if not channel:
        await call.answer("Avval kanalni ulang.", show_alert=True)
        return
    try:
        await bot.send_message(
            channel["id"],
            "🎁 <b>TANLOV BOSHLANDI!</b>\n\nQatnashish uchun quyidagi tugmani bosing.",
            reply_markup=kb([("✅ Qatnashaman", "join")]))
    except TelegramAPIError as e:
        log.warning("Qatnashish posti yuborilmadi: %s", e)
        await call.answer("⚠️ Yuborilmadi. Botning post qilish huquqini tekshiring.",
                          show_alert=True)
        return
    await call.answer("✅ Post kanalga yuborildi.", show_alert=True)


# ---------- Ishtirokchilar bazasi
def base_menu() -> InlineKeyboardMarkup:
    return kb(
        [("👀 Dastlabki 15 ta", "base_view")],
        [("📥 Ro‘yxat yuklash", "base_upload")],
        [("🗑 Tozalash", "base_clear")],
        [("🏠 Menyu", "menu")],
    )


@admin.callback_query(F.data == "base")
async def cb_base(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await show(call, f"👥 Bazada <b>{len(DB['participants'])}</b> ta ishtirokchi.", base_menu())


@admin.callback_query(F.data == "base_view")
async def cb_base_view(call: CallbackQuery):
    people = list(DB["participants"].values())[:15]
    text = "\n".join(f"{i}. {link(p)}" for i, p in enumerate(people, 1)) or "Baza bo‘sh."
    await show(call, text, base_menu())


@admin.callback_query(F.data == "base_upload")
async def cb_base_upload(call: CallbackQuery, state: FSMContext):
    await state.set_state(Form.upload)
    await show(call, "Ro‘yxatni yuboring, har qatorda bittadan:\n\n<code>@username\n"
               "@username | Ism Familiya\nIsm (123456789)</code>\n\n"
               "Bir nechta xabar yuborish mumkin. Tugatgach, Menyuni bosing.")


@admin.message(Form.upload, F.text)
async def upload(message: Message):
    added = updated = bad = 0
    for line in message.text.splitlines():
        if not line.strip():
            continue
        p = parse_line(line)
        if not p:
            bad += 1
        elif add_participant(p["id"], p["username"], p["name"], save=False):
            added += 1
        else:
            updated += 1
    save_data()
    await message.answer(f"✅ Qo‘shildi: {added}\n♻️ Mavjud edi: {updated}\n"
                         f"❌ Noto‘g‘ri qator: {bad}\n🗂 Jami: {len(DB['participants'])}",
                         reply_markup=BACK)


@admin.callback_query(F.data == "base_clear")
async def cb_clear_ask(call: CallbackQuery):
    await show(call, "⚠️ Butun baza o‘chirilsinmi?",
               kb([("✅ Ha, tozalash", "base_clear_yes"), ("❌ Yo‘q", "base")]))


@admin.callback_query(F.data == "base_clear_yes")
async def cb_clear(call: CallbackQuery):
    DB["participants"].clear()
    save_data()
    await show(call, "🗑 Baza tozalandi.", base_menu())


# ---------- Maxsus (ochiq e'lon qilinadigan) taqdirlanganlar
@admin.message(Command("maxsus", "maxsus2007"))
async def special(message: Message, command: CommandObject):
    args = (command.args or "").strip()
    if args.lower() == "clear":
        DB["special"] = []
        save_data()
        await message.answer("🧹 Maxsus ro‘yxat tozalandi.")
        return
    if args:
        parts = args.split(",") if ("," in args or "|" in args) else args.split()
        parsed = [parse_line(x) for x in parts]
        if not all(parsed):
            await message.answer("❗ Format: <code>/maxsus @user1 | Jasur, @user2 | Madina</code>")
            return
        known = {(p.get("username") or "").lower() for p in DB["special"]}
        for p in parsed:
            if (p["username"] or "").lower() not in known or not p["username"]:
                DB["special"].append(p)
                known.add((p["username"] or "").lower())
        DB["special"] = DB["special"][:20]
        save_data()
    listing = "\n".join(f"• {link(p)}" for p in DB["special"]) or "Bo‘sh."
    await message.answer("⭐ <b>Maxsus taqdirlanganlar</b> (natijada alohida va ochiq "
                         f"ko‘rsatiladi):\n{listing}")


# ---------- Sozlamalar va holat
def special_label() -> str:
    return SPECIAL_LABELS.get(DB["settings"].get("special_label"), SPECIAL_LABELS["tashkilotchi"])


def settings_view() -> tuple[str, InlineKeyboardMarkup]:
    s = DB["settings"]
    mode = "yoqilgan ✅" if s["auto_post"] else "o‘chirilgan ❌"
    return (f"⚙️ <b>Sozlamalar</b>\n\nSarlavha: {escape(s['title'])}\nAvto-post: {mode}\n"
            f"Maxsus bo‘lim nomi: {special_label()}",
            kb([("✏️ Sarlavhani o‘zgartirish", "set_title")],
               [("🔁 Avto-postni almashtirish", "toggle_post")],
               [("⭐ Maxsus bo‘lim nomi", "label_menu")],
               [("🏠 Menyu", "menu")]))


@admin.callback_query(F.data == "settings")
async def cb_settings(call: CallbackQuery):
    await show(call, *settings_view())


@admin.callback_query(F.data == "toggle_post")
async def cb_toggle(call: CallbackQuery):
    DB["settings"]["auto_post"] = not DB["settings"]["auto_post"]
    save_data()
    await show(call, *settings_view())


@admin.callback_query(F.data == "label_menu")
async def cb_label_menu(call: CallbackQuery):
    rows = [[(name, f"label:{key}")] for key, name in SPECIAL_LABELS.items()]
    await show(call, "Maxsus bo‘lim qanday nomlansin?", kb(*rows, [("🏠 Menyu", "menu")]))


@admin.callback_query(F.data.startswith("label:"))
async def cb_label(call: CallbackQuery):
    DB["settings"]["special_label"] = call.data.split(":", 1)[1]
    save_data()
    await show(call, *settings_view())


@admin.callback_query(F.data == "set_title")
async def cb_title(call: CallbackQuery, state: FSMContext):
    await state.set_state(Form.title)
    await show(call, "Yangi sarlavhani yuboring (100 belgigacha).")


@admin.message(Form.title, F.text)
async def set_title(message: Message, state: FSMContext):
    DB["settings"]["title"] = message.text.strip()[:100]
    save_data()
    await state.clear()
    text, markup = settings_view()
    await message.answer(text, reply_markup=markup)


@admin.callback_query(F.data == "status")
async def cb_status(call: CallbackQuery, bot: Bot):
    ch = DB["channel"]
    info = "Kanal ulanmagan."
    if ch:
        try:
            subs = await bot.get_chat_member_count(ch["id"])
        except TelegramAPIError:
            subs = "aniqlab bo‘lmadi"
        info = (f"📢 {escape(ch['title'])}\n🆔 <code>{ch['id']}</code>\n"
                f"👥 Obunachilar: {subs}")
    await show(call, f"📊 <b>Holat</b>\n\n{info}\n🗂 Bazada: {len(DB['participants'])}")


# ---------------------------------------------------------------- Tanlov
@admin.callback_query(F.data == "draw")
async def cb_draw(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await show(call, "Nechta g‘olib tanlanadi?", kb(
        [(str(n), f"win:{n}") for n in (1, 2, 3, 5, 10)],
        [("✍️ Boshqa son", "win_custom")],
        [("🏠 Menyu", "menu")],
    ))


@admin.callback_query(F.data == "win_custom")
async def cb_custom(call: CallbackQuery, state: FSMContext):
    await state.set_state(Form.count)
    await show(call, f"1 dan {MAX_WINNERS} gacha son yuboring.")


@admin.message(Form.count, F.text)
async def custom_count(message: Message, state: FSMContext):
    text = message.text.strip()
    if not text.isdecimal() or not 1 <= int(text) <= MAX_WINNERS:
        await message.answer(f"❗ 1 dan {MAX_WINNERS} gacha son yuboring.", reply_markup=BACK)
        return
    await state.clear()
    msg = await message.answer("⏳ Tayyorlanmoqda...")
    await run_draw(msg, int(text), list(DB["special"]))


@admin.callback_query(F.data.startswith("win:"))
async def cb_win(call: CallbackQuery):
    await call.answer()
    await run_draw(call.message, int(call.data.split(":")[1]), list(DB["special"]))


@admin.callback_query(F.data == "reroll")
async def cb_reroll(call: CallbackQuery):
    last = DB["last_result"]
    if not last:
        await call.answer("Avvalgi natija topilmadi.", show_alert=True)
        return
    await call.answer()
    # Oldingi natija xabari saqlanib qolsin, yangisi alohida xabarda chiqadi
    msg = await call.message.answer("🔄 Qayta tanlanmoqda...")
    await run_draw(msg, last["count"], last["special"], attempt=last["attempt"] + 1)


async def safe_edit(message: Message, text: str,
                    markup: InlineKeyboardMarkup | None = None) -> None:
    for _ in range(3):
        try:
            await message.edit_text(text, reply_markup=markup)
            return
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e):
                log.warning("Xabarni yangilab bo'lmadi: %s", e)
            return
        except TelegramAPIError as e:
            log.warning("Telegram xatosi: %s", e)
            await asyncio.sleep(1)


def place(i: int) -> str:
    return MEDALS.get(i, "🏅")


async def run_draw(message: Message, count: int, special_list: list[dict],
                   attempt: int = 1) -> None:
    channel = DB["channel"]
    if not channel:
        await safe_edit(message, "⚠️ Avval kanalni ulang.", BACK)
        return
    if draw_lock.locked():
        await message.answer("⏳ Boshqa tanlov ketmoqda, biroz kuting.")
        return

    async with draw_lock:
        # Avval tashkilotchi tanlaganlar o'rin oladi, ortib qolganlari navbatda qoladi
        leftover = special_list[count:]
        special_list = special_list[:count]
        need = count - len(special_list)  # tasodifiy tanlanadigan o'rinlar

        taken_ids = {p["id"] for p in special_list if p.get("id")}
        taken_names = {p["username"].lower() for p in special_list if p.get("username")}
        pool = [
            p for p in DB["participants"].values()
            if p.get("id") not in taken_ids
            and (p.get("username") or "").lower() not in taken_names
        ]
        if not pool and not special_list:
            await safe_edit(message, "⚠️ Baza bo‘sh.", BACK)
            return

        total = len(pool)
        winners = rng.sample(pool, min(need, total))
        head = f"📢 <b>{escape(channel['title'])}</b>\n👥 Ishtirokchilar: {total}\n"

        # 1-bosqich
        await safe_edit(message, f"{head}🎯 G‘oliblar soni: {len(special_list) + len(winners)}\n\n"
                                 + ("🔍 Baza tekshirilmoqda..." if winners
                                    else "⭐ Tashkilotchi tanlovi e’lon qilinmoqda..."))
        await asyncio.sleep(1.5)

        # 2-bosqich
        for step, emoji in enumerate(("🎰", "🎲", "⚡", "✨", "🔥") if winners else (), 1):
            bar = "▓" * step + "░" * (5 - step)
            sample = "\n".join(f"➤ {nick(p)}" for p in rng.sample(pool, min(3, total)))
            await safe_edit(message, f"{head}\n{emoji} <b>Baraban aylanmoqda...</b>\n"
                                     f"[{bar}] {step * 20}%\n\n{sample}")
            await asyncio.sleep(0.8)

        # 3-bosqich (ko'p g'olib bo'lsa vaqt cho'zilib ketmasligi uchun tezlashadi)
        if len(winners) > 1:
            lines: list[str] = []
            delay = 1.2 if len(winners) <= 10 else 0.8
            for i, p in enumerate(winners, len(special_list) + 1):
                if i == len(special_list) + len(winners):
                    await safe_edit(message, head + "\n" + "\n".join(lines[-15:])
                                    + "\n\n🥁 Oxirgi o‘rin aniqlanmoqda...")
                    await asyncio.sleep(2)
                lines.append(f"{place(i)} {i}-o‘rin: {nick(p)}")
                await safe_edit(message, head + "\n" + "\n".join(lines[-15:]))
                await asyncio.sleep(delay)

        # 4-bosqich
        DB["last_result"] = {"count": count, "special": special_list, "attempt": attempt,
                             "text": build_card(channel, total, winners, special_list, attempt)}
        DB["special"] = leftover
        save_data()
        card = DB["last_result"]["text"]

        await safe_edit(message, card, kb(
            [("📢 Natijani kanalga yuborish", "publish")],
            [("🔄 Qayta tanlash", "reroll"), ("🏠 Menyu", "menu_new")],
        ))

        if DB["settings"]["auto_post"]:
            ok = await publish(message.bot, card)
            await message.answer("✅ Kanalga yuborildi." if ok else
                                 "⚠️ Kanalga yuborilmadi. Botning post qilish huquqini tekshiring.")


def build_card(channel: dict, total: int, winners: list[dict],
               special_list: list[dict], attempt: int) -> str:
    lines = [
        f"<b>{escape(DB['settings']['title'])}</b>",
        "",
        f"📢 {escape(channel['title'])}",
        f"👥 Ishtirokchilar: {total}",
        f"🗓 {datetime.now(TZ):%d.%m.%Y %H:%M}",
    ]
    if attempt > 1:
        lines.append(f"🔄 Qayta tanlov: {attempt}-urinish")
    note = "" if special_list else " (tasodifiy tanlov)"
    lines += ["", f"🎉 <b>G‘OLIBLAR SHULAR:</b>{note}"]
    # Avval tashkilotchi tanlaganlar (belgisi bilan), keyin tasodifiy g'oliblar
    lines += [f"{place(i)} {i}. {link(p)} — ⭐ {special_label()}"
              for i, p in enumerate(special_list, 1)]
    lines += [f"{place(i)} {i}. {link(p)}"
              for i, p in enumerate(winners, len(special_list) + 1)]
    if special_list and winners:
        lines += ["", "🎲 Belgisiz g‘oliblar tasodifiy tanlangan."]
    return "\n".join(lines)


async def publish(bot: Bot, text: str) -> bool:
    try:
        await bot.send_message(DB["channel"]["id"], text,
                               link_preview_options=LinkPreviewOptions(is_disabled=True))
        return True
    except (TelegramAPIError, TypeError) as e:
        log.warning("Kanalga yuborilmadi: %s", e)
        return False


@admin.callback_query(F.data == "publish")
async def cb_publish(call: CallbackQuery, bot: Bot):
    # Aynan shu xabardagi natija yuboriladi
    ok = await publish(bot, call.message.html_text)
    await call.answer("✅ Yuborildi" if ok else "⚠️ Yuborilmadi. Bot huquqlarini tekshiring.",
                      show_alert=True)


@admin.callback_query(F.data == "menu_new")
async def cb_menu_new(call: CallbackQuery):
    await call.answer()
    await call.message.answer("🎛 <b>Boshqaruv menyusi</b>", reply_markup=main_menu())


# ---------------------------------------------------------------- Oddiy foydalanuvchilar va kanal
@public.message(CommandStart(), F.chat.type == ChatType.PRIVATE)
async def user_start(message: Message):
    u = message.from_user
    add_participant(u.id, u.username, u.full_name)
    await message.answer("✅ Siz tanlov ishtirokchilari ro‘yxatiga qo‘shildingiz. Omad!")


@public.callback_query(F.data == "join")
async def cb_join(call: CallbackQuery, bot: Bot):
    channel = DB["channel"]
    if not channel or not call.message or call.message.chat.id != channel["id"]:
        await call.answer("Bu tanlov faol emas.", show_alert=True)
        return
    u = call.from_user
    try:
        member = await bot.get_chat_member(channel["id"], u.id)
    except TelegramAPIError:
        await call.answer("Tekshirib bo‘lmadi, birozdan so‘ng qayta bosing.", show_alert=True)
        return
    if member.status in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED):
        await call.answer("Avval kanalga obuna bo‘ling.", show_alert=True)
        return
    new = add_participant(u.id, u.username, u.full_name)
    await call.answer("✅ Siz ro‘yxatga qo‘shildingiz. Omad!" if new
                      else "Siz allaqachon ro‘yxatdasiz.", show_alert=True)


@public.chat_member()
async def member_changed(event: ChatMemberUpdated):
    channel = DB["channel"]
    if not channel or event.chat.id != channel["id"]:
        return
    u = event.new_chat_member.user
    if u.is_bot:
        return
    status = event.new_chat_member.status
    if status in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED):
        remove_participant(u.id)
    elif u.id not in ADMIN_IDS:
        add_participant(u.id, u.username, u.full_name)


@public.channel_post()
async def channel_post(message: Message):
    # Telegram odatda post muallifini bermaydi; bersa, bazaga qo'shamiz
    channel = DB["channel"]
    u = message.from_user
    if channel and message.chat.id == channel["id"] and u and not u.is_bot:
        add_participant(u.id, u.username, u.full_name)


# ---------------------------------------------------------------- Ishga tushirish
async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not BOT_TOKEN:
        raise SystemExit(".env faylida BOT_TOKEN yo'q")
    if not ADMIN_IDS:
        raise SystemExit(".env faylida ADMIN_IDS yo'q")

    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(
        parse_mode=ParseMode.HTML, link_preview_is_disabled=True))
    dp = Dispatcher()
    dp.include_routers(admin, public)
    await bot.delete_webhook()
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())