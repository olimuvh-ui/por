# -*- coding: utf-8 -*-
"""
🧠 BILIMDON DUEL BOT
Tabiiy fanlar bo'yicha bilim sinovi bot - aiogram 3.x + SQLite

Muallif: Claude & Gemini (AI hamkorligida mukammallashtirildi)
"""

import asyncio
import logging
import os
import random
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from typing import Optional

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode, ChatType
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from dotenv import load_dotenv
from aiogram.types import (
    Message,
    CallbackQuery,
    PollAnswer,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.exceptions import TelegramBadRequest

# ==========================================================================
# SOZLAMALAR
# ==========================================================================
load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")  # .env faylingizdan o'qiydi

# Ma'lumotlar bazasi yo'lini to'g'ri o'qish (agar .env bo'lmasa, default "duel_bot.db" oladi)
DB_PATH = os.getenv("DB_PATH", "duel_bot.db")

# Bot administratorlarining Telegram ID raqamlari (savol qo'shish huquqi uchun)
ADMIN_IDS = [123456789]  # <-- o'zingizning Telegram ID'ingizni shu yerga yozing

# Duel rejimidagi minimal va maksimal ishtirokchilar soni
MIN_DUEL_PLAYERS = 2  # Test qilish oson bo'lishi uchun 2 qilib qo'yildi (asli: 4)
MAX_DUEL_PLAYERS = 10

# Bitta savolga ajratilgan vaqt (sekundlarda)
QUESTION_TIME = 20
SOLO_QUESTIONS_COUNT = 8
DUEL_QUESTIONS_COUNT = 8

# Ball tizimi
CORRECT_POINTS = 10
SPEED_BONUS_MAX = 5  # eng tez javob bergan uchun qo'shimcha ball

SUBJECTS = {
    "physics": "🔬 Fizika",
    "chemistry": "🧪 Kimyo",
    "biology": "🧬 Biologiya",
    "astronomy": "🌌 Astronomiya",
    "geography": "🌍 Geografiya",
    "math": "🔢 Matematika",
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger(__name__)

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)


# ==========================================================================
# FSM HOLATLARI
# ==========================================================================

class SoloQuiz(StatesGroup):
    running = State()


class AddQuestion(StatesGroup):
    waiting_subject = State()
    waiting_question = State()
    waiting_options = State()
    waiting_correct = State()


# ==========================================================================
# XOTIRADAGI (RUNTIME) HOLATLAR
# ==========================================================================

# poll_id -> {"event": asyncio.Event, "correct": int, "expected": set, "answers": dict, "start_time": float}
pending_polls: dict[str, dict] = {}

# duel_id -> duel ma'lumotlari (lobby va o'yin holati)
active_duels: dict[int, dict] = {}
_duel_id_counter = 1000


def _next_duel_id() -> int:
    global _duel_id_counter
    _duel_id_counter += 1
    return _duel_id_counter


# ==========================================================================
# 1. MA'LUMOTLAR BAZASI QATLAMI (SQLite)
# ==========================================================================

def get_db() -> sqlite3.Connection:
    """SQLite ulanishini qaytaradi."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Barcha jadvallarni yaratadi."""
    with closing(get_db()) as conn, conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subject TEXT NOT NULL,
                question TEXT NOT NULL,
                option_a TEXT NOT NULL,
                option_b TEXT NOT NULL,
                option_c TEXT NOT NULL,
                option_d TEXT NOT NULL,
                correct_index INTEGER NOT NULL,
                difficulty INTEGER DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS solo_records (
                user_id INTEGER NOT NULL,
                subject TEXT NOT NULL,
                best_correct INTEGER DEFAULT 0,
                best_time REAL DEFAULT 999999,
                total_games INTEGER DEFAULT 0,
                updated_at TEXT,
                PRIMARY KEY (user_id, subject)
            );

            CREATE TABLE IF NOT EXISTS ratings (
                user_id INTEGER NOT NULL,
                subject TEXT NOT NULL,
                points INTEGER DEFAULT 0,
                wins INTEGER DEFAULT 0,
                games INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, subject)
            );

            CREATE TABLE IF NOT EXISTS duel_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subject TEXT,
                chat_id INTEGER,
                winner_id INTEGER,
                participants_count INTEGER,
                created_at TEXT
            );
            """
        )
    seed_questions()


def add_user(user_id: int, username: Optional[str], full_name: str) -> None:
    """Foydalanuvchini bazaga qo'shadi."""
    with closing(get_db()) as conn, conn:
        conn.execute(
            """INSERT INTO users (user_id, username, full_name, created_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET username=excluded.username, full_name=excluded.full_name""",
            (user_id, username, full_name, datetime.now().isoformat()),
        )


def get_user(user_id: int) -> Optional[sqlite3.Row]:
    with closing(get_db()) as conn:
        return conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()


def add_question_to_db(subject: str, question: str, a: str, b: str, c: str, d: str, correct_index: int,
                       difficulty: int = 1) -> None:
    with closing(get_db()) as conn, conn:
        conn.execute(
            """INSERT INTO questions (subject, question, option_a, option_b, option_c, option_d, correct_index, difficulty)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (subject, question, a, b, c, d, correct_index, difficulty),
        )


def get_random_questions(subject: str, count: int) -> list[sqlite3.Row]:
    with closing(get_db()) as conn:
        rows = conn.execute("SELECT * FROM questions WHERE subject=?", (subject,)).fetchall()
    my_list = list(rows)
    random.shuffle(my_list)
    return my_list[:count]


def get_solo_record(user_id: int, subject: str) -> Optional[sqlite3.Row]:
    with closing(get_db()) as conn:
        return conn.execute(
            "SELECT * FROM solo_records WHERE user_id=? AND subject=?", (user_id, subject)
        ).fetchone()


def update_solo_record(user_id: int, subject: str, correct: int, total_time: float) -> bool:
    record = get_solo_record(user_id, subject)
    is_new_record = False
    with closing(get_db()) as conn, conn:
        if record is None:
            conn.execute(
                """INSERT INTO solo_records (user_id, subject, best_correct, best_time, total_games, updated_at)
                   VALUES (?, ?, ?, ?, 1, ?)""",
                (user_id, subject, correct, total_time, datetime.now().isoformat()),
            )
            is_new_record = True
        else:
            better = (correct > record["best_correct"]) or (
                    correct == record["best_correct"] and total_time < record["best_time"]
            )
            conn.execute(
                "UPDATE solo_records SET total_games = total_games + 1 WHERE user_id=? AND subject=?",
                (user_id, subject),
            )
            if better:
                conn.execute(
                    """UPDATE solo_records SET best_correct=?, best_time=?, updated_at=?
                       WHERE user_id=? AND subject=?""",
                    (correct, total_time, datetime.now().isoformat(), user_id, subject),
                )
                is_new_record = True
    return is_new_record


def update_rating(user_id: int, subject: str, points_delta: int, is_win: bool) -> None:
    with closing(get_db()) as conn, conn:
        conn.execute(
            """INSERT INTO ratings (user_id, subject, points, wins, games)
               VALUES (?, ?, ?, ?, 1)
               ON CONFLICT(user_id, subject) DO UPDATE SET
                    points = points + excluded.points,
                    wins = wins + ?,
                    games = games + 1""",
            (user_id, subject, points_delta, 1 if is_win else 0, 1 if is_win else 0),
        )


def get_leaderboard(subject: Optional[str], limit: int = 10) -> list[sqlite3.Row]:
    with closing(get_db()) as conn:
        if subject and subject != "all":
            return conn.execute(
                """SELECT r.user_id, u.full_name, SUM(r.points) as total_points, SUM(r.wins) as wins
                   FROM ratings r JOIN users u ON u.user_id = r.user_id
                   WHERE r.subject=?
                   GROUP BY r.user_id ORDER BY total_points DESC LIMIT ?""",
                (subject, limit),
            ).fetchall()
        return conn.execute(
            """SELECT r.user_id, u.full_name, SUM(r.points) as total_points, SUM(r.wins) as wins
               FROM ratings r JOIN users u ON u.user_id = r.user_id
               GROUP BY r.user_id ORDER BY total_points DESC LIMIT ?""",
            (limit,),
        ).fetchall()


def get_global_stats(user_id: int) -> dict:
    with closing(get_db()) as conn:
        records = conn.execute("SELECT * FROM solo_records WHERE user_id=?", (user_id,)).fetchall()
        ratings = conn.execute("SELECT * FROM ratings WHERE user_id=?", (user_id,)).fetchall()
    total_points = sum(r["points"] for r in ratings)
    total_wins = sum(r["wins"] for r in ratings)
    total_games = sum(r["games"] for r in ratings)
    return {
        "records": records,
        "total_points": total_points,
        "total_wins": total_wins,
        "total_games": total_games,
    }


def log_duel_history(subject: str, chat_id: int, winner_id: Optional[int], participants_count: int) -> None:
    with closing(get_db()) as conn, conn:
        conn.execute(
            """INSERT INTO duel_history (subject, chat_id, winner_id, participants_count, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (subject, chat_id, winner_id, participants_count, datetime.now().isoformat()),
        )


def seed_questions() -> None:
    """Bazani boshlang'ich savollar bilan to'ldiradi (faqat bo'sh bo'lsa)."""
    with closing(get_db()) as conn:
        count = conn.execute("SELECT COUNT(*) c FROM questions").fetchone()["c"]
    if count > 0:
        return

    bank = [
        # ---------------- FIZIKA ----------------
        ("physics", "Yorug'lik tezligi vakuumda taxminan necha km/s?", "150 000", "300 000", "450 000", "600 000", 1),
        ("physics", "Nyutonning birinchi qonuni nima haqida?", "Inersiya", "Gravitatsiya", "Elektr toki", "Issiqlik",
         0),
        ("physics", "Suvning qaynash harorati (normal bosimda)?", "90°C", "100°C", "110°C", "120°C", 1),
        ("physics", "Kuch birligi qanday nomlanadi?", "Joul", "Vatt", "Nyuton", "Paskal", 2),
        ("physics", "Atomning markazida nima joylashgan?", "Elektron", "Neytron", "Yadro", "Proton bulut", 2),
        ("physics", "Ovoz tezligi havoda taxminan necha m/s?", "150", "343", "500", "1000", 1),
        ("physics", "Elektr toki birligi?", "Volt", "Amper", "Om", "Vatt", 1),
        ("physics", "Erkin tushish tezlanishi (g) qancha?", "8.9 m/s²", "9.8 m/s²", "10.5 m/s²", "11.2 m/s²", 1),
        ("physics", "Qaysi zarracha manfiy zaryadga ega?", "Proton", "Neytron", "Elektron", "Foton", 2),
        ("physics", "Energiya saqlanish qonunini kim kashf etgan deb hisoblanadi?", "Eynshteyn", "Nyuton", "Joul",
         "Lomonosov", 3),

        # ---------------- KIMYO ----------------
        ("chemistry", "Suvning kimyoviy formulasi?", "CO2", "H2O", "O2", "NaCl", 1),
        ("chemistry", "Davriy jadvalni kim yaratgan?", "Nyuton", "Mendeleyev", "Eynshteyn", "Darvin", 1),
        ("chemistry", "Oltinning kimyoviy belgisi?", "Ag", "Au", "Fe", "Pb", 1),
        ("chemistry", "Eng yengil kimyoviy element?", "Geliy", "Vodorod", "Kislorod", "Azot", 1),
        ("chemistry", "Osh tuzining formulasi?", "NaCl", "KCl", "CaCl2", "NaOH", 0),
        ("chemistry", "pH shkalasi nimani o'lchaydi?", "Haroratni", "Kislotalilikni", "Bosimni", "Zichlikni", 1),
        ("chemistry", "Havoda eng ko'p qaysi gaz bor?", "Kislorod", "Vodorod", "Azot", "Karbonat angidrid", 2),
        ("chemistry", "Olmos qaysi elementdan tashkil topgan?", "Kremniy", "Uglerod", "Temir", "Oltingugurt", 1),
        ("chemistry", "Kislota va asos reaksiyasi natijasida nima hosil bo'ladi?", "Gaz", "Tuz va suv", "Metall",
         "Kislorod", 1),
        ("chemistry", "Qaysi metall suyuq holatda bo'ladi (xona haroratida)?", "Temir", "Simob", "Kumush", "Mis", 1),

        # ---------------- BIOLOGIYA ----------------
        ("biology", "Inson tanasidagi eng katta organ qaysi?", "Yurak", "Jigar", "Teri", "Miya", 2),
        ("biology", "Fotosintez qayerda sodir bo'ladi?", "Ildizda", "Xloroplastda", "Mitoxondriyada", "Yadroda", 1),
        ("biology", "DNK necha xil azot asosidan iborat?", "2", "3", "4", "5", 2),
        ("biology", "Insonda nechta xromosoma bor?", "44", "46", "48", "50", 1),
        ("biology", "Qon tanasida kislorodni nima tashiydi?", "Leykotsit", "Trombotsit", "Eritrotsit", "Plazma", 2),
        ("biology", "Qaysi organ qonni pompalaydi?", "O'pka", "Yurak", "Buyrak", "Jigar", 1),
        ("biology", "Fotosintez natijasida qaysi gaz ajraladi?", "Karbonat angidrid", "Azot", "Kislorod", "Vodorod", 2),
        ("biology", "Eng katta hujayra organoidi qaysi?", "Yadro", "Vakuola", "Mitoxondriya", "Ribosoma", 0),
        ("biology", "Odam nafas olganda qaysi gazni ko'proq chiqaradi?", "Kislorod", "Azot", "Karbonat angidrid",
         "Vodorod", 2),
        ("biology", "Qaysi jonzot sovuq qonli hisoblanadi?", "Mushuk", "Kaptar", "Kaltakesak", "Sichqon", 2),

        # ---------------- ASTRONOMIYA ----------------
        ("astronomy", "Quyosh sistemasidagi eng katta sayyora?", "Yer", "Yupiter", "Saturn", "Mars", 1),
        ("astronomy", "Yerga eng yaqin yulduz qaysi?", "Sirius", "Quyosh", "Proksima Kentavri", "Vega", 1),
        ("astronomy", "Oy Yer atrofida bir marta aylanishi necha kun?", "7 kun", "14 kun", "27-28 kun", "60 kun", 2),
        ("astronomy", "Quyosh sistemasida nechta sayyora bor?", "7", "8", "9", "10", 1),
        ("astronomy", "Eng issiq sayyora qaysi?", "Merkuriy", "Venera", "Mars", "Yupiter", 1),
        ("astronomy", "Galaktikamiz nima deb ataladi?", "Andromeda", "Somon Yo'li", "Triangulum", "Sombrero", 1),
        ("astronomy", "Qaysi sayyora 'Qizil sayyora' deb ataladi?", "Venera", "Mars", "Yupiter", "Saturn", 1),
        ("astronomy", "Quyosh asosan qaysi gazdan iborat?", "Kislorod", "Vodorod", "Azot", "Geliy", 1),
        ("astronomy", "Birinchi kosmonavt kim bo'lgan?", "Neil Armstrong", "Yuriy Gagarin", "Buzz Aldrin",
         "Valentina Tereshkova", 1),
        ("astronomy", "Sun'iy yo'ldosh so'zi nimani anglatadi?", "Sayyora", "Yulduz", "Orbitadagi ob'ekt", "Kometalar",
         2),

        # ---------------- GEOGRAFIYA ----------------
        ("geography", "Dunyodagi eng uzun daryo qaysi?", "Amazonka", "Nil", "Yangtszi", "Missisipi", 1),
        ("geography", "Eng katta okean qaysi?", "Atlantika", "Hind okeani", "Tinch okeani", "Shimoliy Muz okeani", 2),
        ("geography", "O'zbekiston poytaxti?", "Samarqand", "Buxoro", "Toshkent", "Andijon", 2),
        ("geography", "Dunyodagi eng baland tog' cho'qqisi?", "K2", "Everest", "Kilimanjaro", "Elbrus", 1),
        ("geography", "Eng katta materik qaysi?", "Afrika", "Yevrosiyo", "Shimoliy Amerika", "Antarktida", 1),
        ("geography", "Sahroi Kabir qaysi qit'ada joylashgan?", "Osiyo", "Avstraliya", "Afrika", "Janubiy Amerika", 2),
        ("geography", "Dunyodagi eng chuqur ko'l?", "Viktoriya", "Baykal", "Kaspiy", "Superior", 1),
        ("geography", "Eng kichik qit'a qaysi?", "Yevropa", "Avstraliya", "Antarktida", "Janubiy Amerika", 1),
        ("geography", "Amazonka o'rmoni qaysi qit'ada?", "Afrika", "Osiyo", "Janubiy Amerika", "Avstraliya", 2),
        ("geography", "Dunyodagi aholisi eng ko'p davlat?", "Hindiston", "AQSH", "Xitoy", "Indoneziya", 0),

        # ---------------- MATEMATIKA ----------------
        ("math", "π (pi) sonining taxminiy qiymati?", "3.14", "2.71", "1.61", "4.13", 0),
        ("math", "To'g'ri to'rtburchakning burchaklari yig'indisi?", "180°", "360°", "270°", "90°", 1),
        ("math", "5! (5 faktorial) ga teng?", "20", "60", "120", "24", 2),
        ("math", "Pifagor teoremasi qaysi shaklga tegishli?", "Aylana", "To'g'ri burchakli uchburchak", "Kvadrat",
         "Romb", 1),
        ("math", "Eng kichik tub son qaysi?", "0", "1", "2", "3", 2),
        ("math", "Kvadratning barcha tomonlari...", "Har xil", "Teng", "Ikkitasi teng", "Aniqlanmagan", 1),
        ("math", "10 ning 3-darajasi nechaga teng?", "100", "1000", "300", "30", 1),
        ("math", "Aylananing diametri radiusdan necha marta katta?", "1", "2", "3", "4", 1),
        ("math", "Nol juft son hisoblanadimi?", "Ha", "Yo'q", "Ba'zan", "Aniqlanmagan", 0),
        ("math", "1 dan 10 gacha sonlar yig'indisi?", "45", "50", "55", "60", 2),
    ]

    with closing(get_db()) as conn, conn:
        conn.executemany(
            """INSERT INTO questions (subject, question, option_a, option_b, option_c, option_d, correct_index)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            bank,
        )
    logger.info(f"Savollar bazasi to'ldirildi: {len(bank)} ta savol")


# ==========================================================================
# 2. KLAVIATURALAR
# ==========================================================================

def main_menu_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text="🎯 Solo rejim", callback_data="menu:solo")
    kb.button(text="⚔️ Duel rejimi", callback_data="menu:duel")
    kb.button(text="🏆 Reyting", callback_data="menu:rating")
    kb.button(text="📊 Statistikam", callback_data="menu:stats")
    kb.button(text="ℹ️ Yordam", callback_data="menu:help")
    kb.adjust(2, 2, 1)
    return kb.as_markup()


def subjects_kb(prefix: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for key, name in SUBJECTS.items():
        kb.button(text=name, callback_data=f"{prefix}:subject:{key}")
    if prefix == "rating":
        kb.button(text="🌍 Umumiy reyting", callback_data="rating:subject:all")
    kb.button(text="⬅️ Orqaga", callback_data="menu:back")
    kb.adjust(2)
    return kb.as_markup()


def duel_players_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for n in (2, 4, 5, 6, 8, 10):
        kb.button(text=f"👥 {n} kishi", callback_data=f"duel:players:{n}")
    kb.button(text="⬅️ Orqaga", callback_data="menu:duel")
    kb.adjust(3, 2, 1)
    return kb.as_markup()


def duel_lobby_kb(duel_id: int, joined: int, max_players: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=f"✅ Qo'shilish ({joined}/{max_players})", callback_data=f"duel:join:{duel_id}")
    kb.button(text="🚀 Boshlash", callback_data=f"duel:start:{duel_id}")
    kb.button(text="❌ Bekor qilish", callback_data=f"duel:cancel:{duel_id}")
    kb.adjust(1, 2)
    return kb.as_markup()


# ==========================================================================
# 3. UMUMIY YORDAMCHI FUNKSIYALAR
# ==========================================================================

def user_display_name(full_name: str, user_id: int) -> str:
    return full_name or f"User{user_id}"


async def run_poll_question(
        chat_id: int,
        question_row: sqlite3.Row,
        expected_users: set[int],
        open_period: int = QUESTION_TIME,
) -> dict[int, tuple[int, float]]:
    options = [question_row["option_a"], question_row["option_b"], question_row["option_c"], question_row["option_d"]]
    correct_index = question_row["correct_index"]

    msg = await bot.send_poll(
        chat_id=chat_id,
        question=f"❓ {question_row['question']}",
        options=options,
        type="quiz",
        correct_option_id=correct_index,
        is_anonymous=False,
        open_period=open_period,
    )
    poll_id = msg.poll.id

    event = asyncio.Event()
    pending_polls[poll_id] = {
        "event": event,
        "correct": correct_index,
        "expected": set(expected_users),
        "answers": {},
        "start_time": time.monotonic(),
    }

    try:
        await asyncio.wait_for(event.wait(), timeout=open_period + 1.5)
    except asyncio.TimeoutError:
        pass

    data = pending_polls.pop(poll_id, {"answers": {}})

    try:
        await bot.stop_poll(chat_id, msg.message_id)
    except TelegramBadRequest:
        pass

    return data["answers"]


def calc_points(is_correct: bool, elapsed: float, open_period: int) -> int:
    if not is_correct:
        return 0
    speed_ratio = max(0.0, 1.0 - (elapsed / open_period))
    bonus = round(SPEED_BONUS_MAX * speed_ratio)
    return CORRECT_POINTS + bonus


@dp.poll_answer()
async def handle_poll_answer(poll_answer: PollAnswer) -> None:
    poll_id = poll_answer.poll_id
    if poll_id not in pending_polls:
        return

    poll_data = pending_polls[poll_id]
    user_id = poll_answer.user.id

    if user_id not in poll_data["expected"]:
        return

    selected_option = poll_answer.option_ids[0] if poll_answer.option_ids else -1
    elapsed = time.monotonic() - poll_data["start_time"]

    poll_data["answers"][user_id] = (selected_option, elapsed)

    # Agar barcha ishtirokchilar javob bergan bo'lsa, kutishni to'xtatamiz
    answered_users = set(poll_data["answers"].keys())
    if poll_data["expected"].issubset(answered_users):
        poll_data["event"].set()


# ==========================================================================
# 4. HANDLERLAR: START / MENU / REYTING
# ==========================================================================

@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    add_user(message.from_user.id, message.from_user.username, message.from_user.full_name)
    text = (
        "🧠 <b>BILIMDON DUEL BOT</b>ga xush kelibsiz!\n\n"
        "Bu botda siz tabiiy fanlar bo'yicha bilimingizni sinab ko'rishingiz mumkin:\n\n"
        "🎯 <b>Solo rejim</b> — shaxsiy rekordlaringizni yangilang\n"
        "⚔️ <b>Duel rejimi</b> — guruhda do'stlaringiz bilan bellashing\n"
        "🏆 <b>Reyting</b> — eng zo'rlar ro'yxatini ko'ring\n\n"
        "Quyidagi menyudan tanlang 👇"
    )
    await message.answer(text, reply_markup=main_menu_kb())


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await show_help(message.chat.id)


async def show_help(chat_id: int) -> None:
    text = (
        "ℹ️ <b>Bot haqida qo'llanma</b>\n\n"
        "🎯 <b>Solo rejim</b>\n"
        f"Xohlagan faningizni tanlang va {SOLO_QUESTIONS_COUNT} ta savolga javob bering. "
        "Yaxshi natijalar shaxsiy rekordingizga yoziladi!\n\n"
        "⚔️ <b>Duel rejimi</b>\n"
        "Guruhda minimal ishtirokchilar yig'ilib bellashadi. "
        "Eng tez va to'g'ri javob bergan ishtirokchi g'olib deb e'lon qilinadi.\n\n"
        "🏆 <b>Reyting</b> — TOP-10 peshqadamlar ro'yxati.\n"
        "📊 <b>Statistika</b> — profilingiz haqida batafsil ma'lumot.\n"
    )
    await bot.send_message(chat_id, text, reply_markup=main_menu_kb())


@router.callback_query(F.data == "menu:help")
async def cb_help(callback: CallbackQuery) -> None:
    await callback.answer()
    await show_help(callback.message.chat.id)


@router.callback_query(F.data == "menu:back")
async def cb_back(callback: CallbackQuery) -> None:
    await callback.answer()
    try:
        await callback.message.edit_text(
            "🧠 <b>Bosh menyu</b>\n\nQuyidagilardan birini tanlang:", reply_markup=main_menu_kb()
        )
    except TelegramBadRequest:
        await callback.message.answer("🧠 <b>Bosh menyu</b>", reply_markup=main_menu_kb())


@router.callback_query(F.data == "menu:rating")
async def cb_rating_menu(callback: CallbackQuery) -> None:
    await callback.answer()
    await callback.message.edit_text(
        "🏆 <b>Reyting bo'limi</b>\n\nQaysi fan bo'yicha peshqadamlarni ko'rmoqchisiz?",
        reply_markup=subjects_kb("rating"),
    )


@router.callback_query(F.data.startswith("rating:subject:"))
async def cb_show_rating(callback: CallbackQuery) -> None:
    await callback.answer()
    subject = callback.data.split(":")[2]

    if subject == "all":
        title = "🌍 Umumiy Reyting (Top 10)"
    else:
        title = f"🏆 {SUBJECTS[subject]} Reytingi (Top 10)"

    leaderboard = get_leaderboard(subject)
    if not leaderboard:
        text = f"{title}\n\n<i>Hozircha ma'lumotlar yo'q. Birinchi bo'lib o'yinni boshlang!</i>"
    else:
        text = f"<b>{title}</b>\n\n"
        for idx, row in enumerate(leaderboard, start=1):
            text += f"{idx}. {row['full_name']} — <b>{row['total_points']} ball</b> ({row['wins']} g'alaba)\n"

    kb = InlineKeyboardBuilder()
    kb.button(text="⬅️ Orqaga", callback_data="menu:rating")
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


@router.callback_query(F.data == "menu:stats")
async def cb_stats(callback: CallbackQuery) -> None:
    await callback.answer()
    user_id = callback.from_user.id
    stats = get_global_stats(user_id)

    text = (
        f"📊 <b>Sizning statistikangiz</b>\n\n"
        f"💰 Umumiy ballaringiz: <b>{stats['total_points']}</b>\n"
        f"⚔️ Duel o'yinlar: <b>{stats['total_games']} marta</b>\n"
        f"🥇 G'alabalar: <b>{stats['total_wins']} marta</b>\n\n"
        f"<b>🎯 Solo Rekordlaringiz:</b>\n"
    )

    if not stats["records"]:
        text += "<i>Solo o'yinlarda hali qatnashmagansiz.</i>"
    else:
        for rec in stats["records"]:
            sub_name = SUBJECTS.get(rec["subject"], rec["subject"])
            text += f"• {sub_name}: <b>{rec['best_correct']}/{SOLO_QUESTIONS_COUNT}</b> (Vaqt: {rec['best_time']}s)\n"

    kb = InlineKeyboardBuilder()
    kb.button(text="⬅️ Orqaga", callback_data="menu:back")
    await callback.message.edit_text(text, reply_markup=kb.as_markup())


# ==========================================================================
# 5. SOLO REJIM
# ==========================================================================

@router.callback_query(F.data == "menu:solo")
async def cb_solo_menu(callback: CallbackQuery) -> None:
    await callback.answer()
    await callback.message.edit_text(
        "🎯 <b>Solo rejim</b>\n\nQaysi fandan bilimingizni sinaysiz?",
        reply_markup=subjects_kb("solo"),
    )


@router.callback_query(F.data.startswith("solo:subject:"))
async def cb_solo_start(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    subject = callback.data.split(":")[2]
    subject_name = SUBJECTS[subject]

    if callback.message.chat.type != ChatType.PRIVATE:
        await callback.answer("⚠️ Solo rejim faqat botning shaxsiy chatida ishlaydi!", show_alert=True)
        return

    questions = get_random_questions(subject, SOLO_QUESTIONS_COUNT)
    if len(questions) < 3:
        await callback.message.edit_text(
            f"😔 {subject_name} fani bo'yicha hozircha yetarli savol yo'q.",
            reply_markup=subjects_kb("solo"),
        )
        return

    await callback.message.edit_text(f"🎯 <b>{subject_name}</b> boshlanmoqda...\nTuring! 3️⃣ 2️⃣ 1️⃣")
    await asyncio.sleep(2)

    user_id = callback.from_user.id
    correct_count = 0
    start_time = time.monotonic()

    for i, q in enumerate(questions, start=1):
        await bot.send_message(callback.message.chat.id, f"<b>Savol {i}/{len(questions)}</b>")
        answers = await run_poll_question(callback.message.chat.id, q, {user_id})
        if user_id in answers and answers[user_id][0] == q["correct_index"]:
            correct_count += 1

    total_time = round(time.monotonic() - start_time, 1)
    is_new_record = update_solo_record(user_id, subject, correct_count, total_time)
    record = get_solo_record(user_id, subject)

    result_text = (
        f"🏁 <b>Natija: {subject_name}</b>\n\n"
        f"✅ To'g'ri javoblar: <b>{correct_count}/{len(questions)}</b>\n"
        f"⏱ Sarflangan vaqt: <b>{total_time} soniya</b>\n\n"
    )
    if is_new_record:
        result_text += "🎉 <b>YANGI SHAXSIY REKORD!</b> Tabriklaymiz!\n"
    else:
        result_text += f"📌 Sizning eng yaxshi rekordingiz: {record['best_correct']}/{len(questions)} ({record['best_time']} sek)\n"

    await bot.send_message(callback.message.chat.id, result_text, reply_markup=main_menu_kb())


# ==========================================================================
# 6. DUEL REJIMI
# ==========================================================================

@router.callback_query(F.data == "menu:duel")
async def cb_duel_menu(callback: CallbackQuery) -> None:
    await callback.answer()
    if callback.message.chat.type == ChatType.PRIVATE:
        await callback.message.edit_text(
            "⚠️ <b>Duel rejimi faqat guruh chatlarida ishlaydi!</b>\n\n"
            "Botni guruhga qo'shing va u yerda /duel buyrug'ini yozing.",
            reply_markup=main_menu_kb(),
        )
        return
    await callback.message.edit_text(
        "⚔️ <b>Duel rejimi</b>\n\nQaysi fandan duel o'tkazamiz?",
        reply_markup=subjects_kb("duel"),
    )


@router.message(Command("duel"))
async def cmd_duel(message: Message) -> None:
    if message.chat.type == ChatType.PRIVATE:
        await message.answer("⚠️ Duel rejimi faqat guruh chatlarida ishlaydi!")
        return
    add_user(message.from_user.id, message.from_user.username, message.from_user.full_name)
    await message.answer("⚔️ <b>Duel rejimi</b>\n\nQaysi fandan duel o'tkazamiz?", reply_markup=subjects_kb("duel"))


@router.callback_query(F.data.startswith("duel:subject:"))
async def cb_duel_subject(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    subject = callback.data.split(":")[2]
    await state.update_data(duel_subject=subject)
    await callback.message.edit_text(
        f"⚔️ Fan: <b>{SUBJECTS[subject]}</b>\n\nNechta ishtirokchi bilan o'ynaymiz?",
        reply_markup=duel_players_kb(),
    )


@router.callback_query(F.data.startswith("duel:players:"))
async def cb_duel_players(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    max_players = int(callback.data.split(":")[2])
    data = await state.get_data()
    subject = data.get("duel_subject")
    if not subject:
        await callback.answer("Xatolik: qaytadan urinib ko'ring.", show_alert=True)
        return

    add_user(callback.from_user.id, callback.from_user.username, callback.from_user.full_name)

    duel_id = _next_duel_id()
    active_duels[duel_id] = {
        "chat_id": callback.message.chat.id,
        "subject": subject,
        "max_players": max_players,
        "min_players": MIN_DUEL_PLAYERS,
        "creator_id": callback.from_user.id,
        "participants": {callback.from_user.id: user_display_name(callback.from_user.full_name, callback.from_user.id)},
        "status": "lobby",
        "lobby_message_id": None,
    }
    await state.clear()

    text = (
        f"⚔️ <b>YANGI DUEL BOSHLANDI!</b>\n\n"
        f"📚 Fan: <b>{SUBJECTS[subject]}</b>\n"
        f"👥 Kerakli ishtirokchilar: <b>{MIN_DUEL_PLAYERS}-{max_players}</b>\n\n"
        f"Ishtirokchilar:\n1. {active_duels[duel_id]['participants'][callback.from_user.id]}\n\n"
        f"Qo'shilish uchun '✅ Qo'shilish' tugmasini bosing!"
    )
    msg = await callback.message.edit_text(text, reply_markup=duel_lobby_kb(duel_id, 1, max_players))
    active_duels[duel_id]["lobby_message_id"] = msg.message_id


@router.callback_query(F.data.startswith("duel:join:"))
async def cb_duel_join(callback: CallbackQuery) -> None:
    duel_id = int(callback.data.split(":")[2])
    duel = active_duels.get(duel_id)
    if not duel or duel["status"] != "lobby":
        await callback.answer("Bu duel endi faol emas.", show_alert=True)
        return

    user_id = callback.from_user.id
    if user_id in duel["participants"]:
        await callback.answer("Siz allaqachon qo'shilgansiz! ✅", show_alert=True)
        return
    if len(duel["participants"]) >= duel["max_players"]:
        await callback.answer("Hamma joylar band! 🚫", show_alert=True)
        return

    add_user(user_id, callback.from_user.username, callback.from_user.full_name)
    duel["participants"][user_id] = user_display_name(callback.from_user.full_name, user_id)
    await callback.answer("Siz duelga qo'shildingiz! ✅")

    names_list = "\n".join(f"{i + 1}. {n}" for i, n in enumerate(duel["participants"].values()))
    text = (
            f"⚔️ <b>DUEL LOBBISI</b>\n\n"
            f"📚 Fan: <b>{SUBJECTS[duel['subject']]}</b>\n"
            f"👥 Ishtirokchilar ({len(duel['participants'])}/{duel['max_players']}):\n{names_list}\n\n"
            + (
                "🚀 Boshlash uchun tayyor! Yaratuvchi 'Boshlash' tugmasini bosishi mumkin."
                if len(duel["participants"]) >= duel["min_players"]
                else f"Kamida {duel['min_players']} kishi kerak. Kutamiz..."
            )
    )
    try:
        await callback.message.edit_text(
            text, reply_markup=duel_lobby_kb(duel_id, len(duel["participants"]), duel["max_players"])
        )
    except TelegramBadRequest:
        pass


@router.callback_query(F.data.startswith("duel:cancel:"))
async def cb_duel_cancel(callback: CallbackQuery) -> None:
    duel_id = int(callback.data.split(":")[2])
    duel = active_duels.get(duel_id)
    if not duel:
        await callback.answer()
        return

    if callback.from_user.id != duel["creator_id"]:
        await callback.answer("Faqat duel tashkilotchisi bekor qilishi mumkin! ❌", show_alert=True)
        return

    duel["status"] = "cancelled"
    active_duels.pop(duel_id, None)
    await callback.message.edit_text("❌ <b>Duel bekor qilindi.</b>")


@router.callback_query(F.data.startswith("duel:start:"))
async def cb_duel_start(callback: CallbackQuery) -> None:
    duel_id = int(callback.data.split(":")[2])
    duel = active_duels.get(duel_id)
    if not duel or duel["status"] != "lobby":
        await callback.answer()
        return

    if callback.from_user.id != duel["creator_id"]:
        await callback.answer("Faqat duel tashkilotchisi o'yinni boshlay oladi! ❌", show_alert=True)
        return

    if len(duel["participants"]) < duel["min_players"]:
        await callback.answer(f"Ishtirokchilar yetarli emas! (Kamida {duel['min_players']} kishi kerak)",
                              show_alert=True)
        return

    duel["status"] = "playing"
    subject = duel["subject"]
    questions = get_random_questions(subject, DUEL_QUESTIONS_COUNT)

    if len(questions) < DUEL_QUESTIONS_COUNT:
        await callback.message.edit_text("Xatolik: Bazada yetarli savollar yo'q!")
        active_duels.pop(duel_id)
        return

    await callback.message.edit_text("🚀 <b>Duel boshlanmoqda! Tayyorlaning...</b>")
    await asyncio.sleep(3)

    scores = {uid: 0 for uid in duel["participants"].keys()}
    expected_set = set(duel["participants"].keys())

    for idx, q in enumerate(questions, start=1):
        try:
            await bot.send_message(duel["chat_id"], f"<b>⚔️ Savol {idx}/{DUEL_QUESTIONS_COUNT}</b>")
        except TelegramBadRequest:
            pass

        answers = await run_poll_question(duel["chat_id"], q, expected_set, QUESTION_TIME)

        for uid, (selected_option, elapsed) in answers.items():
            is_correct = (selected_option == q["correct_index"])
            pts = calc_points(is_correct, elapsed, QUESTION_TIME)
            scores[uid] += pts

    # G'olibni aniqlash
    winner_id = max(scores, key=scores.get) if scores else None
    winner_score = scores[winner_id] if winner_id else 0

    # Duel tarixini bazaga yozish
    log_duel_history(subject, duel["chat_id"], winner_id, len(duel["participants"]))

    # Reyting ballarini tarqatish
    for uid, s_points in scores.items():
        is_winner = (uid == winner_id)
        update_rating(uid, subject, s_points, is_winner)

    # Natijalar matnini tuzish
    result_text = f"🏁 <b>DUEL YAKUNLANDI! ({SUBJECTS[subject]})</b>\n\n"
    for uid, name in duel["participants"].items():
        crown = "👑" if uid == winner_id else "👤"
        result_text += f"{crown} {name} — <b>{scores[uid]} ball</b>\n"

    await bot.send_message(duel["chat_id"], result_text)
    active_duels.pop(duel_id, None)


# ==========================================================================
# 7. ADMIN PANEL (Yangi savollar qo'shish)
# ==========================================================================

@router.message(Command("add"), F.from_user.id.in_(ADMIN_IDS))
async def cmd_add_question(message: Message, state: FSMContext) -> None:
    kb = InlineKeyboardBuilder()
    for key, name in SUBJECTS.items():
        kb.button(text=name, callback_data=f"add:subject:{key}")
    kb.adjust(2)
    await message.answer("Qaysi fanga savol qo'shmoqchisiz?", reply_markup=kb.as_markup())
    await state.set_state(AddQuestion.waiting_subject)


@router.callback_query(F.data.startswith("add:subject:"), AddQuestion.waiting_subject)
async def cb_add_subject(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    subject = callback.data.split(":")[2]
    await state.update_data(subject=subject)
    await callback.message.edit_text("Savol matnini kiriting:")
    await state.set_state(AddQuestion.waiting_question)


@router.message(AddQuestion.waiting_question)
async def process_add_question(message: Message, state: FSMContext) -> None:
    await state.update_data(question=message.text)
    await message.answer(
        "4 ta javob variantini vergul bilan ajratib yuboring (Masalan: VariantA, VariantB, VariantC, VariantD):"
    )
    await state.set_state(AddQuestion.waiting_options)


@router.message(AddQuestion.waiting_options)
async def process_add_options(message: Message, state: FSMContext) -> None:
    options = [opt.strip() for opt in message.text.split(",")]
    if len(options) != 4:
        await message.answer("Iltimos, roppa-rosa 4 ta variantni vergul bilan ajratib yuboring!")
        return
    await state.update_data(options=options)
    await message.answer("To'g'ri javob indeksini yuboring (0-A, 1-B, 2-C, 3-D):")
    await state.set_state(AddQuestion.waiting_correct)


@router.message(AddQuestion.waiting_correct)
async def process_add_correct(message: Message, state: FSMContext) -> None:
    try:
        correct_idx = int(message.text.strip())
        if correct_idx not in (0, 1, 2, 3):
            raise ValueError()
    except ValueError:
        await message.answer("Indeks faqat 0, 1, 2 yoki 3 bo'lishi kerak!")
        return

    data = await state.get_data()
    options = data["options"]

    add_question_to_db(
        subject=data["subject"],
        question=data["question"],
        a=options[0],
        b=options[1],
        c=options[2],
        d=options[3],
        correct_index=correct_idx,
    )

    await message.answer("✅ Savol muvaffaqiyatli qo'shildi!")
    await state.clear()


# ==========================================================================
# ASOSIY ISHGA TUSHIRISH
# ==========================================================================

async def main() -> None:
    init_db()
    logger.info("Bot muvaffaqiyatli ishga tushdi...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot to'xtatildi!")