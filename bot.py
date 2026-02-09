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

def parse_dt(s: str) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None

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

def sec(a, b) -> int:
    if not a or not b:
        return 0
    return int((b - a).total_seconds())

# ================== CSV ==================

CSV_HEADER = [
    "user_id",
    "dungeon",
    "opened_at",
    "final_at",
    "loot_at",
    "loot",
    "open_to_final_sec",
    "open_after_rr_sec",
    "final_after_rr_sec",  # NEW
]

def ensure_csv():
    # если файла нет — создаём новый с актуальной схемой
    if not os.path.exists(CSV_PATH):
        with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(CSV_HEADER)
        return

    # если файл есть — проверяем схему, при необходимости мигрируем
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        try:
            header = next(reader)
        except StopIteration:
            header = []
        rows = list(reader)

    if header == CSV_HEADER:
        return

    # если в хедере уже есть новый столбец — просто выравниваем хедер (на всякий)
    if "final_after_rr_sec" in header:
        idx_map = {name: i for i, name in enumerate(header)}
        new_rows = []
        for r in rows:
            rr = [""] * len(CSV_HEADER)
            for i, name in enumerate(CSV_HEADER):
                old_i = idx_map.get(name)
                if old_i is not None and old_i < len(r):
                    rr[i] = r[old_i]
            new_rows.append(rr)

        with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(CSV_HEADER)
            w.writerows(new_rows)
        return

    # миграция со старой схемы (без final_after_rr_sec)
    # ожидаем, что как минимум первые 8 колонок совпадут по смыслу
    new_rows = []
    for r in rows:
        rr = (r + [""] * 8)[:8]  # гарантируем 8 полей

        opened_s = rr[2] if len(rr) > 2 else ""
        final_s = rr[3] if len(rr) > 3 else ""

        opened_dt = parse_dt(opened_s)
        final_dt = parse_dt(final_s)

        if opened_dt and final_dt:
            rr_restart = nearest_restart(opened_dt)
            final_after_rr = str(sec(rr_restart, final_dt))
        else:
            final_after_rr = "0"

        new_rows.append(rr + [final_after_rr])

    with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(CSV_HEADER)
        w.writerows(new_rows)

def write_row(uid: int, st: "Run"):
    ensure_csv()

    rr = nearest_restart(st.opened_at) if st.opened_at else None
    final_after_rr = sec(rr, st.final_at) if rr and st.final_at else 0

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
            final_after_rr,  # NEW
        ])

# === ДОБАВЛЕНО: очистка логов по /clear_log (ничего другого не трогаем) ===

def clear_logs_file():
    """Полная очистка runs.csv без поломки схемы: оставляем только заголовок."""
    ensure_csv()  # гарантирует CSV_HEADER и миграции
    with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow(CSV_HEADER)

async def clear_log(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id

    # чтобы чат был чистым — удалим сообщение /clear_log (если есть)
    if update.message:
        try:
            await update.message.delete()
        except Exception:
            pass

    clear_logs_file()

    # перерисуем меню (не ломая стейт)
    uid = update.effective_user.id
    st = STATE.setdefault(uid, Run())
    await ui_render(context, chat_id, "🗑️ Логи очищены", main_kb(st))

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
        return "🟢 Куда идём?"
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

    ensure_csv()  # миграция/нормализация

    with open(CSV_PATH, encoding="utf-8") as f:
        rows = list(csv.reader(f))[1:]

    lines = ["📊 Последние 10 заходов:"]
    for r in rows[-10:]:
        def safe_int(idx: int) -> int:
            try:
                return int(r[idx])
            except Exception:
                return 0

        after_rr_open = hms(safe_int(7))   # RR->open
        inside = hms(safe_int(6))          # open->final

        # RR->final (NEW). Если вдруг строка старая — считаем на лету
        if len(r) >= 9:
            rr_to_final = hms(safe_int(8))
        else:
            opened_dt = parse_dt(r[2]) if len(r) > 2 else None
            final_dt = parse_dt(r[3]) if len(r) > 3 else None
            if opened_dt and final_dt:
                rr_to_final = hms(sec(nearest_restart(opened_dt), final_dt))
            else:
                rr_to_final = "00:00:00"

        lines.append(
            f"{r[1]} | {r[5]} | ⏱RR→откр {after_rr_open} | 🏁RR→финал {rr_to_final} | ⏳в данже {inside}"
        )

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
    app.add_handler(CommandHandler("clear_log", clear_log))  # <-- ДОБАВЛЕНО
    app.add_handler(CallbackQueryHandler(callbacks))
    app.run_polling()

if __name__ == "__main__":
    main()
