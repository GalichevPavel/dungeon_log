import csv
import os
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

# ================== НАСТРОЙКИ ==================

TOKEN = "8299501150:AAEMz4DIxWa2lfH0KmwihyLwpDQMZ7eWETw"
CSV_PATH = "runs.csv"

RESTART_HOURS = [0, 3, 6, 9, 12, 15, 18, 21]
LOOT_OPTIONS_ORDER = ["Медуза", "DMR", "Мусор"]

# ================== УТИЛИТЫ ==================

def now() -> datetime:
    return datetime.now()

def fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")

def hms(sec: int) -> str:
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    return f"{h:02}:{m:02}:{s:02}"

def nearest_restart(dt: datetime) -> datetime:
    day = dt.date()
    points = [datetime.combine(day, time(h, 0)) for h in RESTART_HOURS]
    prev = max((p for p in points if p <= dt), default=None)
    if prev is None:
        prev = datetime.combine(day - timedelta(days=1), time(21, 0))
    return prev

def sec(a, b):
    if not a or not b:
        return 0
    return int((b - a).total_seconds())

# ================== CSV ==================

def ensure_csv():
    if not os.path.exists(CSV_PATH):
        with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow([
                "user_id",
                "dungeon",
                "opened_at",
                "final_at",
                "loot_at",
                "loot",
                "open_to_final_sec",
                "open_after_rr_sec",
            ])

def write_row(uid: int, st: "Run"):
    ensure_csv()
    with open(CSV_PATH, "a", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow([
            uid,
            st.dungeon,
            fmt(st.opened_at),
            fmt(st.final_at),
            fmt(st.loot_at),
            st.loot,
            sec(st.opened_at, st.final_at),
            sec(nearest_restart(st.opened_at), st.opened_at),
        ])

# ================== СОСТОЯНИЕ ==================

@dataclass
class Run:
    dungeon: str | None = None
    opened_at: datetime | None = None
    final_at: datetime | None = None
    loot_at: datetime | None = None
    loot: str | None = None
    loot_counts: dict[str, int] = field(default_factory=dict)

STATE: dict[int, Run] = {}

# ================== UI: один экран ==================

UI_MSG_ID = "ui_msg_id"

def btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, callback_data=data)

async def ui_render(context: ContextTypes.DEFAULT_TYPE, chat_id: int, text: str, kb: InlineKeyboardMarkup | None):
    """Всегда пытаемся редактировать одно сообщение. Если нельзя — создаём новое и запоминаем его."""
    mid = context.user_data.get(UI_MSG_ID)
    if mid is None:
        m = await context.bot.send_message(chat_id=chat_id, text=text, reply_markup=kb)
        context.user_data[UI_MSG_ID] = m.message_id
        return

    try:
        await context.bot.edit_message_text(chat_id=chat_id, message_id=mid, text=text, reply_markup=kb)
    except BadRequest as e:
        s = str(e).lower()
        if "message is not modified" in s:
            return
        # если редактировать нельзя — отправим новое, старое попробуем удалить
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=mid)
        except Exception:
            pass
        m = await context.bot.send_message(chat_id=chat_id, text=text, reply_markup=kb)
        context.user_data[UI_MSG_ID] = m.message_id

# ================== КЛАВЫ ==================

def center_label(st: Run | None) -> str:
    if not st or not st.dungeon:
        return "🟢 Новый забег"
    if not st.opened_at:
        return "🔓 Открыл Данж"
    if not st.final_at:
        return "🏁 Зашел в финал"
    return "🎁 Чё вытащил?"

def main_kb(st: Run | None) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [btn(center_label(st), "act:center")],
        [btn("🧹 Сброс", "act:reset"), btn("📊 Сводка", "act:summary")],
    ])

def dungeon_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [btn("Скалик", "d:Скалик")],
        [btn("Ад", "d:Ад")],
        [btn("Проект 141", "d:Проект 141")],
        [btn("⬅️ Назад", "act:home")],
    ])

def loot_kb(st: Run) -> InlineKeyboardMarkup:
    def mark(c: int) -> str:
        return "" if c == 0 else "✅ " if c == 1 else "✅✅ "

    rows = []
    for o in LOOT_OPTIONS_ORDER:
        rows.append([btn(f"{mark(st.loot_counts.get(o, 0))}{o}", f"lt:{o}")])

    ok_txt = "✅ ОК" if sum(st.loot_counts.values()) == 2 else "ОК (нужно 2)"
    rows.append([btn(ok_txt, "loot_ok")])
    rows.append([btn("⬅️ Назад", "act:home")])
    return InlineKeyboardMarkup(rows)

# ================== ТЕКСТЫ ЭКРАНОВ ==================

def screen_text_main(st: Run | None) -> str:
    # Просто “Меню” как раньше
    return "Меню"

def screen_text_open(st: Run) -> str:
    after_rr = sec(nearest_restart(st.opened_at), st.opened_at)
    return f"🔓 Открыл\n⏱ После RR: {hms(after_rr)}\n⏳ В данже: 00:00:00"

def screen_text_final(st: Run) -> str:
    after_rr = sec(nearest_restart(st.final_at), st.final_at)
    inside = sec(st.opened_at, st.final_at)
    return f"🏁 Финал\n⏱ После RR: {hms(after_rr)}\n⏳ В данже: {hms(inside)}"

def screen_text_summary() -> str:
    if not os.path.exists(CSV_PATH):
        return "Сводка пуста"

    with open(CSV_PATH, encoding="utf-8") as f:
        rows = list(csv.reader(f))[1:]

    lines = ["📊 Последние 10 заходов:"]
    for r in rows[-10:]:
        # r[7] open_after_rr_sec, r[6] open_to_final_sec
        try:
            after_rr = hms(int(r[7]))
        except Exception:
            after_rr = "00:00:00"
        try:
            inside = hms(int(r[6]))
        except Exception:
            inside = "00:00:00"
        lines.append(f"{r[1]} | {r[5]} | ⏱ {after_rr} | ⏳ {inside}")

    return "\n".join(lines)

# ================== ХЕНДЛЕРЫ ==================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    STATE.setdefault(uid, Run())
    chat_id = update.effective_chat.id

    # чтобы чат был чистым — удалим /start сообщение (если есть)
    if update.message:
        try:
            await update.message.delete()
        except Exception:
            pass

    await ui_render(context, chat_id, screen_text_main(STATE[uid]), main_kb(STATE[uid]))

async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    chat_id = q.message.chat_id
    data = q.data

    st = STATE.setdefault(uid, Run())

    if data == "act:home":
        await ui_render(context, chat_id, screen_text_main(st), main_kb(st))
        return

    if data == "act:reset":
        STATE[uid] = Run()
        st = STATE[uid]
        await ui_render(context, chat_id, "Сбросил", main_kb(st))
        return

    if data == "act:summary":
        await ui_render(context, chat_id, screen_text_summary(), main_kb(st))
        return

    if data == "act:center":
        # Центральная кнопка по флоу:
        # Новый забег -> выбор данжа (inline)
        # Открыл -> логируем open + показываем тайминги
        # Финал -> логируем final (если open нет — ставим тоже) + тайминги
        # Лут -> выбор лута (inline)
        if not st.dungeon:
            await ui_render(context, chat_id, "Выбери данж:", dungeon_kb())
            return

        if not st.opened_at:
            st.opened_at = now()
            await ui_render(context, chat_id, screen_text_open(st), main_kb(st))
            return

        if not st.final_at:
            t = now()
            if not st.opened_at:
                st.opened_at = t
            st.final_at = t
            await ui_render(context, chat_id, screen_text_final(st), main_kb(st))
            return

        # Лут
        await ui_render(context, chat_id, "Выбери лут:", loot_kb(st))
        return

    if data.startswith("d:"):
        st.dungeon = data[2:]
        await ui_render(context, chat_id, f"Данж: {st.dungeon}", main_kb(st))
        return

    if data.startswith("lt:"):
        opt = data[3:]
        cur = st.loot_counts.get(opt, 0)
        nxt = (cur + 1) % 3  # 0->1->2->0
        counts = dict(st.loot_counts)

        if nxt == 0:
            counts.pop(opt, None)
        else:
            # держим сумму <= 2, выкидываем другие варианты по кругу
            while sum(counts.values()) - cur + nxt > 2:
                for k in list(counts.keys()):
                    if k != opt:
                        counts.pop(k)
                        break
            counts[opt] = nxt

        st.loot_counts = counts
        await ui_render(context, chat_id, "Выбери лут:", loot_kb(st))
        return

    if data == "loot_ok":
        if sum(st.loot_counts.values()) != 2:
            await ui_render(context, chat_id, "Выбери лут:", loot_kb(st))
            return

        st.loot = " + ".join(
            f"X2 {k}" if v == 2 else k
            for k, v in st.loot_counts.items()
        )
        st.loot_at = now()
        write_row(uid, st)

        # сбрасываем состояние
        STATE[uid] = Run()
        await ui_render(context, chat_id, "Записал", main_kb(STATE[uid]))
        return

# ================== ЗАПУСК ==================

def main():
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(callbacks))
    app.run_polling()

if __name__ == "__main__":
    main()
