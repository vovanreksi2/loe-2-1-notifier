#!/usr/bin/env python3
"""Стежить за графіком погодинних відключень Львівобленерго для групи 2.1.

Шле повідомлення в Telegram лише тоді, коли реально змінилися години для 2.1.
Перепублікації графіка без зміни 2.1 (а їх 4-13 на добу) ігноруються.
"""

import argparse
import hashlib
import hmac
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from html import unescape
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


for _stream in (sys.stdout, sys.stderr):  # консоль Windows інакше падає на кирилиці
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


def kyiv_tz():
    """На Ubuntu-раннері працює одразу; на Windows потрібен `pip install tzdata`."""
    for key in ("Europe/Kyiv", "Europe/Kiev"):
        try:
            return ZoneInfo(key)
        except ZoneInfoNotFoundError:
            continue
    raise SystemExit("немає бази часових зон — виконайте: pip install tzdata")


API = "https://api.loe.lviv.ua/api"
SITE = "https://poweron.loe.lviv.ua/"
GROUP = "2.1"
DEFAULT_IDS = {"today": 238, "tomorrow": 256}
KYIV = kyiv_tz()
QUIET_START, QUIET_END = 23, 7
SLEEP_START, SLEEP_END = 1, 6  # у ці години сайт не опитуємо взагалі: вночі сповіщення не потрібні
KEEP_DATES = 5
UA = "loe-2-1-notifier"

RE_DATE = re.compile(r"Графік\s+погодинних\s+відключень\s+на\s+(\d{2}\.\d{2}\.\d{4})")
RE_ASOF = re.compile(r"Інформація\s+станом\s+на\s+(\d{2}:\d{2}\s+\d{2}\.\d{2}\.\d{4})")
RE_GROUP = re.compile(r"Група\s+" + re.escape(GROUP) + r"\.([^\n]*)")
RE_IVAL = re.compile(r"з\s+(\d{2}:\d{2})\s+до\s+(\d{2}:\d{2})")
RE_HAS_POWER = re.compile(r"Електроенергія\s+є")


class ParseError(Exception):
    pass


class FetchError(RuntimeError):
    """Сайт LOE не віддав дані. status — HTTP-код, якщо він був."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


BLOCK_CODES = (403, 429, 451)  # схоже на бан: шлемо попередження одразу
OUTAGE_ALERT_MIN = 30  # інші збої (таймаути, 5xx) — лише якщо тривають довше


# --------------------------------------------------------------------------- net


def fetch_json(url, retries=3):
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        # OSError покриває URLError/HTTPError/обриви з'єднання, HTTPException — IncompleteRead
        except (OSError, http.client.HTTPException, json.JSONDecodeError) as exc:
            last = exc
            if getattr(exc, "code", None) in BLOCK_CODES:
                break  # на бан повтори лише погіршують справу
            if attempt < retries - 1:
                time.sleep(2**attempt)
    raise FetchError("не вдалося отримати {}: {}".format(url, last), getattr(last, "code", None))


def menu_members(data):
    if isinstance(data, dict) and "hydra:member" in data:
        return data["hydra:member"]
    return data


def discover_items():
    """Запасний шлях: знайти пункти Today/Tomorrow у важкому ендпоінті (4+ МБ)."""
    for menu in menu_members(fetch_json(API + "/menus?type=photo-grafic")):
        if menu.get("type") != "photo-grafic":
            continue
        found = {}
        for item in menu.get("menuItems") or []:
            slot = (item.get("name") or "").strip().lower()
            if slot in DEFAULT_IDS:
                found[slot] = item
        if found:
            return found
    raise RuntimeError("у menus?type=photo-grafic немає пунктів Today/Tomorrow")


def load_items(state):
    """Тягне обидва слоти за збереженими ID, із самовідновленням при розбіжності."""
    ids = dict(DEFAULT_IDS)
    ids.update(state.get("item_ids") or {})
    items, healthy = {}, True
    for slot, item_id in ids.items():
        try:
            item = fetch_json("{}/menu_items/{}".format(API, item_id))
        except FetchError as exc:
            if exc.status in BLOCK_CODES:
                raise  # заблоковано — важкий ендпоінт теж не віддасть, а 4 МБ даремно
            healthy = False
            break
        if (item.get("name") or "").strip().lower() != slot:
            healthy = False
            break
        items[slot] = item
    if not healthy:
        log("ID пунктів меню не збігаються — шукаю через повний список")
        items = discover_items()
    state["item_ids"] = {slot: item["id"] for slot, item in items.items()}
    return items


# ------------------------------------------------------------------------ parsing


def html_to_text(html):
    text = unescape(re.sub(r"<[^>]+>", "\n", html or ""))
    text = text.replace(" ", " ")
    text = re.sub(r"[ \t]+", " ", text)
    return "\n".join(line.strip() for line in text.split("\n") if line.strip())


def parse_schedule(raw_html):
    """-> {"date", "asof", "intervals"} або None, якщо даних ще немає."""
    text = html_to_text(raw_html)
    if not text:
        return None
    m_date = RE_DATE.search(text)
    m_group = RE_GROUP.search(text)
    if not m_date:
        raise ParseError("не знайдено дату графіка")
    if not m_group:
        raise ParseError("не знайдено рядок групи " + GROUP)
    body = m_group.group(1)
    if RE_HAS_POWER.search(body):
        intervals = []
    else:
        intervals = [list(pair) for pair in RE_IVAL.findall(body)]
        if not intervals:
            raise ParseError("незрозумілий рядок групи {}: {!r}".format(GROUP, body.strip()))
    m_asof = RE_ASOF.search(text)
    return {
        "date": m_date.group(1),
        "asof": re.sub(r"\s+", " ", m_asof.group(1)) if m_asof else "",
        "intervals": intervals,
    }


def date_key(dmy):
    day, month, year = dmy.split(".")
    return year, month, day


# -------------------------------------------------------------------------- state


def blank_state():
    return {
        "schedules": {},
        "pending": [],
        "item_ids": dict(DEFAULT_IDS),
        "heartbeat": "",
        "parse_alert": False,
        "fetch_fail": None,  # {"since", "error", "alerted"}, поки сайт недоступний
    }


def log(message):
    """Azure Function підміняє на logging.info — print там до журналу не доходить."""
    print(message)


def state_from_json(text, origin="стан"):
    state = blank_state()
    try:
        stored = json.loads(text or "{}")
        if isinstance(stored, dict):
            state.update(stored)
    except json.JSONDecodeError:
        log("{} пошкоджений — починаю з чистого стану".format(origin))
    return state


def state_to_json(state):
    return json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def load_state(path):
    return state_from_json(path.read_text(encoding="utf-8") if path.exists() else "", str(path))


def save_state(path, state):
    path.write_text(state_to_json(state), encoding="utf-8")


def parse_slots(items):
    """-> ({дата -> графік}, [помилки]). Ключ — дата із заголовка, а не слот."""
    found, errors = {}, []
    for slot in ("today", "tomorrow"):
        item = items.get(slot)
        if item is None:
            continue
        try:
            result = parse_schedule(item.get("rawHtml") or "")
        except ParseError as exc:
            errors.append("{}: {}".format(slot, exc))
            continue
        if result is not None:
            found.setdefault(result["date"], result)
    return found, errors


def status_report(state, items, now):
    """Текст для --status: що зараз на сайті, що в стані, чи розходяться. Нічого не змінює."""
    found, errors = parse_slots(items)
    lines = ["Час (Київ): {:%d.%m.%Y %H:%M}{}".format(now, " — тиха ніч" if now.hour >= QUIET_START or now.hour < QUIET_END else "")]
    lines.append("\nНа сайті зараз (група {}):".format(GROUP))
    for slot in ("today", "tomorrow"):
        item = items.get(slot) or {}
        lines.append("  {:<8} id={:<4} {}".format(slot, item.get("id", "?"), "порожньо" if not (item.get("rawHtml") or "").strip() else ""))
    for date in sorted(found, key=date_key):
        lines.append("  {} (станом на {}): {}".format(date, found[date]["asof"] or "?", fmt_intervals(found[date]["intervals"])))
    for err in errors:
        lines.append("  ПОМИЛКА ПАРСИНГУ {}".format(err))
    lines.append("\nЗбережений стан:")
    for date in sorted(state["schedules"], key=date_key):
        saved = state["schedules"][date]
        mark = ""
        if date in found and found[date]["intervals"] != saved.get("intervals"):
            mark = "   <- відрізняється від сайту, буде подія"
        lines.append("  {}: {}{}".format(date, fmt_intervals(saved.get("intervals")), mark))
    for date in sorted(set(found) - set(state["schedules"]), key=date_key):
        lines.append("  {}: —   <- ще не збережено, буде подія new".format(date))
    pending = state.get("pending") or []
    lines.append("\nheartbeat: {}   parse_alert: {}   відкладених подій: {}".format(
        state.get("heartbeat"), state.get("parse_alert"), len(pending)))
    lines.append("item_ids: {}".format(state.get("item_ids")))
    events = detect_events(state, found)
    text = compose(events, pending, now)
    lines.append("\nПовідомлення, яке пішло б зараз:\n" + (text if text else "(нічого — змін немає)"))
    return "\n".join(lines)


# ---------------------------------------------------------------------- detection


def detect_events(state, found):
    """found: {дата -> розпарсений графік}. Стан не мутує."""
    events = []
    for date in sorted(found, key=date_key):
        current = found[date]
        previous = state["schedules"].get(date)
        if previous is None:
            kind, before = "new", None
        elif previous.get("intervals") != current["intervals"]:
            kind = "restored" if not current["intervals"] else "changed"
            before = previous.get("intervals")
        else:
            continue  # ті самі години — перепублікацію ігноруємо
        events.append(
            {
                "kind": kind,
                "date": date,
                "before": before,
                "after": current["intervals"],
                "asof": current["asof"],
            }
        )
    return events


# ------------------------------------------------------------------------ messages


def plural(n, one, few, many):
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def fmt_intervals(intervals):
    if intervals is None:
        return "—"
    if not intervals:
        return "відключень немає"
    return ", ".join("{}–{}".format(start, end) for start, end in intervals)


def to_minutes(hhmm):
    hours, minutes = hhmm.split(":")
    return int(hours) * 60 + int(minutes)  # "24:00" -> 1440, так і має бути


def total_minutes(intervals):
    return sum(to_minutes(end) - to_minutes(start) for start, end in intervals or [])


def fmt_duration(minutes):
    hours, rest = divmod(minutes, 60)
    if not rest:
        return "{} год".format(hours)
    if not hours:
        return "{} хв".format(rest)
    return "{} год {} хв".format(hours, rest)


def rel_day(date, now):
    if date == now.strftime("%d.%m.%Y"):
        return "сьогодні"
    if date == (now + timedelta(days=1)).strftime("%d.%m.%Y"):
        return "завтра"
    return ""


def span(ival):
    return "{}–{}".format(*ival)


def overlaps(a, b):
    return to_minutes(a[0]) < to_minutes(b[1]) and to_minutes(b[0]) < to_minutes(a[1])


def diff_lines(before, after):
    """Рядки інтервалів: 🔴 без змін або новий графік, 🔄 змінений/новий інтервал, 🟢 скасований."""
    before, after = before or [], after or []
    removed = [ival for ival in before if ival not in after]
    consumed = []
    rows = []  # (початок у хвилинах, рядок)
    for ival in after:
        mark = "🔴" if ival in before else "🔄"
        consumed.extend(old for old in removed if overlaps(old, ival))
        rows.append((to_minutes(ival[0]), "{} <b>{}</b>".format(mark, span(ival))))
    for ival in removed:
        if ival not in consumed:
            rows.append((to_minutes(ival[0]), "🟢 <s>{}</s>".format(span(ival))))
    return [row for _, row in sorted(rows, key=lambda r: r[0])]


def event_block(event, now):
    """Заголовок СЬОГОДНІ / ЗАВТРА, далі кожне відключення окремим рядком."""
    kind, before, after = event["kind"], event.get("before"), event["after"]
    rel = rel_day(event["date"], now)
    head = "<b>{}</b>".format(rel.upper() if rel else event["date"])
    if not after:
        return "{}\n\n🟢 Світло буде весь день".format(head)
    lines = diff_lines(before, after) if kind == "changed" else ["🔴 <b>{}</b>".format(span(i)) for i in after]
    return "{}\n\n{}".format(head, "\n".join(lines))


def merge_events(events):
    """Кілька подій на одну дату (нічний дайджест) -> одна: що було до і що стало зараз."""
    merged = {}
    for event in events:
        if event["date"] in merged:
            first = merged[event["date"]]
            event = dict(event, before=first["before"], kind=first["kind"] if first["kind"] == "new" else event["kind"])
        merged[event["date"]] = event
    result = []
    for date in sorted(merged, key=date_key):
        event = merged[date]
        if event["kind"] != "new":
            if event["before"] == event["after"]:
                continue  # за ніч змінилося й повернулося назад — повідомляти нема про що
            event = dict(event, kind="restored" if not event["after"] else "changed")
        result.append(event)
    return result


def compose(events, pending, now):
    """-> текст повідомлення або None, якщо після злиття подій лишилося нічого."""
    shown = merge_events(pending + events)
    if not shown:
        return None
    parts = []
    if pending:
        parts.append("🌙 <i>Поки була нічна тиша:</i>")
    parts.extend(event_block(event, now) for event in shown)
    return "\n\n".join(parts)


def current_schedule(state, now):
    """Графік на сьогодні й завтра зі стану — те, що бот востаннє бачив на сайті (оновлюється кожні 5 хв)."""
    schedules = state.get("schedules") or {}
    result = {"group": GROUP}
    for key, day in (("today", now), ("tomorrow", now + timedelta(days=1))):
        date = day.strftime("%d.%m.%Y")
        saved = schedules.get(date)
        result[key] = {
            "date": date,
            "published": saved is not None,
            "intervals": saved.get("intervals") if saved else None,
            "asof": saved.get("asof") if saved else None,
        }
    return result


def status_text(state, now):
    """Відповідь на /status: сьогодні й завтра в тому ж вигляді, що й сповіщення."""
    sched = current_schedule(state, now)
    parts = []
    for key in ("today", "tomorrow"):
        day = sched[key]
        if day["published"]:
            parts.append(event_block({"kind": "new", "date": day["date"], "before": None, "after": day["intervals"]}, now))
        else:
            parts.append("<b>{}</b>\n\nГрафіка ще немає".format(rel_day(day["date"], now).upper()))
    return "\n\n".join(parts)


def webhook_secret(token):
    """secret_token для setWebhook, виведений із токена бота: окремий секрет зберігати не треба.

    Підробити запит може лише той, хто знає токен, а з ним і так можна керувати ботом.
    HMAC-SHA256 у hex — 64 символи 0-9a-f, Telegram такі приймає.
    """
    return hmac.new(token.encode("utf-8"), b"loe-2-1-notifier telegram webhook", hashlib.sha256).hexdigest()


def subscribers_from_json(text, owner):
    """Підписники з blob: {"chats": ["123", ...]}. Поки файлу немає — підписаний лише основний чат."""
    data = None
    try:
        data = json.loads(text) if text else None
    except json.JSONDecodeError:
        log("список підписників пошкоджений — лишаю тільки основний чат")
    if not isinstance(data, dict) or not isinstance(data.get("chats"), list):
        return [str(owner)] if owner else []
    return [str(chat) for chat in data["chats"]]


def subscribers_to_json(chats):
    return json.dumps({"chats": chats}, indent=2) + "\n"


HELP = "/status — графік зараз, /stop — відписатися."


def handle_update(update, subscribers, state, now):
    """Оновлення від Telegram (webhook) -> (chat_id, текст відповіді, новий список підписників або None).

    Бот відкритий для всіх: /start підписує чат, /stop відписує, /status показує графік будь-кому.
    Невідомий текст -> (chat_id, None, None): мовчимо.
    """
    message = (update or {}).get("message") or {}
    chat = (message.get("chat") or {}).get("id")
    words = (message.get("text") or "").split()
    command = words[0].split("@")[0].lower() if words else ""
    if chat is None or command not in ("/start", "/stop", "/status"):
        return None, None, None
    chat = str(chat)
    if command == "/status":
        return chat, status_text(state, now), None
    if command == "/start":
        if chat in subscribers:
            return chat, "Ви вже підписані.\n" + HELP + "\n\n" + status_text(state, now), None
        text = "✅ Підписку оформлено: надсилатиму зміни графіка відключень для групи {}.\n{}\n\n{}".format(
            GROUP, HELP, status_text(state, now)
        )
        return chat, text, subscribers + [chat]
    if chat not in subscribers:
        return chat, "Ви не підписані. /start — підписатися.", None
    return chat, "Підписку скасовано. /start — підписатися знову.", [c for c in subscribers if c != chat]


def send_many(text, token, chats, silent=False):
    """Розсилка підписникам -> (доставлено, вибули). Вибули ті, хто заблокував бота чи видалив чат.

    Решта помилок лише журналюються, щоб один збійний чат не повторював розсилку всім іншим;
    виняток — лише якщо не доставлено нікому (схоже, лежить сам Telegram).
    """
    delivered, gone, errors = [], [], []
    for chat in chats:
        try:
            send_telegram(text, token, chat, silent=silent)
            delivered.append(chat)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            if exc.code == 403 or (exc.code == 400 and "chat not found" in detail):
                gone.append(chat)
                log("чат {} більше недоступний ({}), прибираю з підписників".format(chat, exc.code))
            else:
                errors.append("{}: HTTP {} {}".format(chat, exc.code, detail[:200]))
        except (OSError, RuntimeError) as exc:
            errors.append("{}: {}".format(chat, exc))
    for error in errors:
        log("не вдалося надіслати {}".format(error))
    if errors and not delivered:
        raise RuntimeError("розсилка не вдалася: {}".format("; ".join(errors)))
    return delivered, gone


def send_telegram(text, token, chat_id, silent=False):
    payload = json.dumps(
        {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "disable_notification": silent,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.telegram.org/bot{}/sendMessage".format(token),
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": UA},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    if not body.get("ok"):
        raise RuntimeError("Telegram відмовив: {}".format(body))


# ----------------------------------------------------------------------- selftest


def selftest():
    """Перевіряє парсер на всьому архіві публікацій."""
    menu = next(m for m in menu_members(fetch_json(API + "/menus?type=photo-grafic")) if m.get("type") == "photo-grafic")
    archive = next(i for i in menu["menuItems"] if (i.get("name") or "").strip().lower() == "arhiv")
    entries = archive.get("children") or []

    parsed, empty, failed, by_date = 0, 0, [], {}
    for entry in entries:
        try:
            result = parse_schedule(entry.get("rawHtml") or "")
        except ParseError as exc:
            failed.append((entry.get("name"), str(exc)))
            continue
        if result is None:
            empty += 1
            continue
        parsed += 1
        by_date.setdefault(result["date"], []).append(result["intervals"])

    print("записів в архіві: {}".format(len(entries)))
    print("розпарсено: {} | порожніх (даних не було): {} | помилок: {}".format(parsed, empty, len(failed)))
    for name, why in failed[:10]:
        print("  ПОМИЛКА {}: {}".format(name, why))

    print("\nдата         публікацій  станів 2.1")
    for date in sorted(by_date, key=date_key)[-8:]:
        uniq = []
        for intervals in by_date[date]:
            if not uniq or uniq[-1] != intervals:
                uniq.append(intervals)
        print(
            "{}   {:>7}      {}   {}".format(
                date, len(by_date[date]), len(uniq), " → ".join(fmt_intervals(i) for i in uniq)
            )
        )
    return 1 if failed else 0


# --------------------------------------------------------------------------- main


def is_quiet(now):
    return now.hour >= QUIET_START or now.hour < QUIET_END


def fetch_failed(state, now, exc):
    """Сайт не віддав дані: запам'ятати і повернути попередження, якщо час його слати (один раз)."""
    fail = state.get("fetch_fail") or {"since": now.isoformat(timespec="minutes"), "alerted": False}
    fail["error"] = str(exc)[:300]
    state["fetch_fail"] = fail
    log("сайт недоступний: {}".format(exc))
    if fail["alerted"]:
        return None
    minutes = int((now - datetime.fromisoformat(fail["since"])).total_seconds() // 60)
    blocked = getattr(exc, "status", None) in BLOCK_CODES
    if not blocked and minutes < OUTAGE_ALERT_MIN:
        return None  # разовий збій — не шумимо
    fail["alerted"] = True
    if blocked:
        reason = "Сайт LOE відмовляє в доступі (HTTP {}) — схоже, бота заблокували.".format(exc.status)
    else:
        reason = "Сайт LOE не відповідає вже {}.".format(fmt_duration(minutes))
    return "🚫 <b>Не можу отримати графік</b>\n{}\n\nПоки це триває, сповіщень про зміни не буде. Перевіряйте вручну:\n{}".format(
        reason, SITE
    )


def fetch_ok(state):
    """Дані знову йдуть: скинути збій і повернути «відновилося», якщо про збій попереджали."""
    fail = state.get("fetch_fail")
    state["fetch_fail"] = None
    if fail and fail.get("alerted"):
        return "✅ <b>Доступ до сайту LOE відновився</b>\nСповіщення про зміни знову працюють."
    return None


def fetch_items(state, now):
    """-> (items або None, службове повідомлення або None). FetchError не пропускає назовні."""
    try:
        items = load_items(state)
    except FetchError as exc:
        return None, fetch_failed(state, now, exc)
    return items, fetch_ok(state)


def is_asleep(now):
    return SLEEP_START <= now.hour < SLEEP_END


def run_parts(state, now):
    """Повний прохід: -> (службове повідомлення для власника, текст про графік для підписників). Стан оновлює на місці."""
    if is_asleep(now):
        log("{:%H:%M} — нічна пауза {:02d}:00–{:02d}:00, сайт не опитую".format(now, SLEEP_START, SLEEP_END))
        return None, None
    items, notice = fetch_items(state, now)
    alert, text = step_parts(state, items, now) if items is not None else (None, None)
    return "\n\n".join(part for part in (notice, alert) if part) or None, text


def run_once(state, now):
    """Як run_parts(), але одним текстом (CLI шле все в один чат)."""
    return "\n\n".join(part for part in run_parts(state, now) if part) or None


def step_parts(state, items, now):
    """Один прохід над уже завантаженими пунктами: оновлює state, -> (службове попередження, текст про графік).

    Спільне для CLI (стан у файлі) і Azure Function (стан у blob). Нічого не шле і не зберігає.
    """
    quiet = is_quiet(now)
    found, parse_errors = parse_slots(items)

    events = detect_events(state, found)

    # записуємо лише коли години змінилися, щоб перепублікації не плодили комітів
    for event in events:
        state["schedules"][event["date"]] = {"intervals": event["after"], "asof": event["asof"]}
    for date in sorted(state["schedules"], key=date_key)[:-KEEP_DATES]:
        del state["schedules"][date]

    # контроль формату: попереджаємо один раз, поки не полагодиться
    alert = None
    if parse_errors:
        if not state.get("parse_alert"):
            alert = "⚠️ <b>Не вдалося прочитати графік</b>\n{}\n\nМожливо, LOE змінив формат. Перевірте вручну:\n{}".format(
                "\n".join(parse_errors), SITE
            )
            state["parse_alert"] = True
    elif found:
        state["parse_alert"] = False

    pending = list(state.get("pending") or [])
    text = None
    if quiet:
        state["pending"] = pending + events
        if events:
            log(
                "тиха ніч ({:%H:%M}) — {} {} відкладено до {:02d}:00".format(
                    now, len(events), plural(len(events), "подію", "події", "подій"), QUIET_END
                )
            )
    else:
        if events or pending:
            text = compose(events, pending, now)
        state["pending"] = []


    heartbeat = now.strftime("%d.%m.%Y")
    if state.get("heartbeat") != heartbeat:
        state["heartbeat"] = heartbeat  # ~1 запис на добу: у --status видно, що бот живий

    for event in events:
        log(
            "ПОДІЯ {} {}: {} -> {}".format(
                event["kind"], event["date"], fmt_intervals(event["before"]), fmt_intervals(event["after"])
            )
        )
    if not events and not parse_errors:
        current = ", ".join(
            "{}: {}".format(date, fmt_intervals(state["schedules"][date].get("intervals")))
            for date in sorted(state["schedules"], key=date_key)
        )
        log("змін для групи {} немає ({})".format(GROUP, current or "стан порожній"))

    return alert, text


def step(state, items, now):
    """Як step_parts(), але одним текстом: попередження, потім графік."""
    return "\n\n".join(part for part in step_parts(state, items, now) if part) or None


def main():
    ap = argparse.ArgumentParser(description="Нотифікації про зміну графіка відключень для групи 2.1")
    ap.add_argument("--dry-run", action="store_true", help="нічого не слати і не записувати стан")
    ap.add_argument("--now", metavar="HH:MM", help="підмінити локальний час (тест тихої ночі)")
    ap.add_argument("--status", action="store_true", help="показати поточний стан і що на сайті (нічого не слати й не писати)")
    ap.add_argument("--selftest", action="store_true", help="прогнати парсер по архіву і вийти")
    ap.add_argument("--state", default=str(Path(__file__).with_name("state.json")))
    args = ap.parse_args()

    if args.selftest:
        return selftest()

    now = datetime.now(KYIV)
    if args.now:
        hour, minute = (int(part) for part in args.now.split(":"))
        now = now.replace(hour=hour, minute=minute)

    state_path = Path(args.state)
    state = load_state(state_path)
    snapshot = json.dumps(state, ensure_ascii=False, sort_keys=True)

    if args.status:
        print(status_report(state, load_items(state), now))
        return 0

    text = run_once(state, now)

    if text and args.dry_run:
        print("\n--- DRY RUN, повідомлення не надіслано ---")
        print(text)
    elif text:
        token = os.environ.get("TELEGRAM_BOT_TOKEN")
        chat_id = os.environ.get("TELEGRAM_CHAT_ID")
        if not token or not chat_id:
            print("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID не задані", file=sys.stderr)
            return 1
        send_telegram(text, token, chat_id, silent=is_quiet(now))
        print("надіслано в Telegram ({} символів)".format(len(text)))

    if args.dry_run:
        print("DRY RUN: стан не збережено")
    elif json.dumps(state, ensure_ascii=False, sort_keys=True) != snapshot:
        save_state(state_path, state)
        print("стан оновлено: {}".format(state_path))

    return 0


if __name__ == "__main__":
    sys.exit(main())
