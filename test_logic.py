#!/usr/bin/env python3
"""Тести логіки виявлення змін. Мережа не потрібна: python test_logic.py"""

from datetime import datetime

import check

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=check.KYIV)


def html(date, line, asof="11:50"):
    return (
        "<div><p><b>Графік погодинних відключень на {d}</b></p>\n"
        "<p><b>Інформація станом на {a} {d}</b></p>\n"
        "<p>Група 1.1. Електроенергії немає з 09:30 до 12:00.</p>\n"
        "<p>Група 2.1. {line}</p>\n"
        "<p>Група 2.2. Електроенергія є.</p>\n</div>"
    ).format(d=date, a=asof, line=line)


def state(schedules=None, pending=None):
    base = check.blank_state()
    base["schedules"] = schedules or {}
    base["pending"] = pending or []
    return base


failures = []


def check_that(name, got, want):
    if got == want:
        print("  ok   {}".format(name))
    else:
        print("  FAIL {}\n       отримано: {!r}\n       очікувано: {!r}".format(name, got, want))
        failures.append(name)


print("парсинг")
check_that(
    "кілька інтервалів",
    check.parse_schedule(html("15.12.2026", "Електроенергії немає з 16:00 до 19:00, з 23:00 до 24:00.")),
    {"date": "15.12.2026", "asof": "11:50 15.12.2026", "intervals": [["16:00", "19:00"], ["23:00", "24:00"]]},
)
check_that(
    "світло є -> порожній список",
    check.parse_schedule(html("15.12.2026", "Електроенергія є."))["intervals"],
    [],
)
check_that("порожній rawHtml -> None", check.parse_schedule(""), None)
check_that(
    "п'ять інтервалів",
    len(
        check.parse_schedule(
            html(
                "15.12.2026",
                "Електроенергії немає з 01:00 до 04:30, з 08:00 до 09:00, з 11:00 до 11:30, "
                "з 15:00 до 18:30, з 22:00 до 24:00.",
            )
        )["intervals"]
    ),
    5,
)
for broken, why in [
    ("<p>Група 2.1. Щось новеньке.</p>", "незрозумілий рядок"),
    ("<p><b>Графік погодинних відключень на 15.12.2026</b></p><p>Група 9.9. Електроенергія є.</p>", "немає 2.1"),
]:
    try:
        check.parse_schedule(broken)
        check_that("ParseError: " + why, "без винятку", "ParseError")
    except check.ParseError:
        check_that("ParseError: " + why, "ParseError", "ParseError")

print("\nвиявлення змін")
today = check.parse_schedule(html("15.12.2026", "Електроенергії немає з 16:00 до 19:00."))
check_that(
    "новий графік -> new",
    [(e["kind"], e["date"]) for e in check.detect_events(state(), {today["date"]: today})],
    [("new", "15.12.2026")],
)
check_that(
    "ті самі години, новіший asof -> тиша",
    check.detect_events(
        state({"15.12.2026": {"intervals": [["16:00", "19:00"]], "asof": "05:05 15.12.2026"}}),
        {today["date"]: today},
    ),
    [],
)
check_that(
    "інші години -> changed",
    [e["kind"] for e in check.detect_events(
        state({"15.12.2026": {"intervals": [["09:00", "12:00"]], "asof": "05:05 15.12.2026"}}),
        {today["date"]: today},
    )],
    ["changed"],
)
restored = check.parse_schedule(html("15.12.2026", "Електроенергія є."))
check_that(
    "відключення зникли -> restored",
    [e["kind"] for e in check.detect_events(
        state({"15.12.2026": {"intervals": [["16:00", "19:00"]], "asof": "05:05 15.12.2026"}}),
        {restored["date"]: restored},
    )],
    ["restored"],
)

print("\nперехід через північ (головний сценарій дублювання)")
tomorrow = check.parse_schedule(html("16.12.2026", "Електроенергії немає з 08:00 до 11:00."))
seen = state()
first = check.detect_events(seen, {tomorrow["date"]: tomorrow})
check_that("увечері: графік на завтра -> new", [e["kind"] for e in first], ["new"])
for event in first:  # застосовуємо так само, як main()
    seen["schedules"][event["date"]] = {"intervals": event["after"], "asof": event["asof"]}
check_that(
    "наступного дня той самий графік уже в слоті Today -> тиша",
    check.detect_events(seen, {tomorrow["date"]: tomorrow}),
    [],
)

print("\nпідписи днів")
check_that("сьогодні", check.rel_day("15.12.2026", NOW), "сьогодні")
check_that("завтра", check.rel_day("16.12.2026", NOW), "завтра")
check_that("інша дата", check.rel_day("18.12.2026", NOW), "")
check_that(
    "завтра через межу місяця",
    check.rel_day("01.01.2027", datetime(2026, 12, 31, 20, 0, tzinfo=check.KYIV)),
    "завтра",
)

print("\nвідмінювання")
check_that("1 раз", check.plural(1, "раз", "рази", "разів"), "раз")
check_that("2 рази", check.plural(2, "раз", "рази", "разів"), "рази")
check_that("5 разів", check.plural(5, "раз", "рази", "разів"), "разів")
check_that("11 разів", check.plural(11, "раз", "рази", "разів"), "разів")

print("\nскладання повідомлень")
digest = check.compose(
    [],
    [
        {"kind": "changed", "date": "15.12.2026", "before": [["09:00", "12:00"]], "after": [["16:00", "19:00"]], "asof": "05:05 15.12.2026"},
        {"kind": "restored", "date": "15.12.2026", "before": [["16:00", "19:00"]], "after": [], "asof": "06:06 15.12.2026"},
    ],
    NOW,
)
check_that("дайджест зливає події однієї дати", digest.count("<b>СЬОГОДНІ</b>"), 1)
check_that("дайджест: усе скасовано -> світло весь день", "<b>СЬОГОДНІ</b>\n\n🟢 Світло буде весь день" in digest, True)
check_that("без asof і посилання на сайт", "станом на" in digest or "poweron" in digest, False)
single = check.compose([{"kind": "new", "date": "16.12.2026", "before": None, "after": [["08:00", "11:00"], ["14:30", "18:00"]], "asof": "20:08 15.12.2026"}], [], NOW)
check_that("новий графік: лише ЗАВТРА і рядки 🔴", single, "<b>ЗАВТРА</b>\n\n🔴 <b>08:00–11:00</b>\n🔴 <b>14:30–18:00</b>")
changed = check.compose([{"kind": "changed", "date": "15.12.2026", "before": [["08:00", "10:30"], ["14:30", "18:00"]], "after": [["08:00", "10:00"], ["14:30", "18:00"]], "asof": "09:38 15.12.2026"}], [], NOW)
check_that("змінений графік: 🔄 біля зміненого, 🔴 біля решти", changed, "<b>СЬОГОДНІ</b>\n\n🔄 <b>08:00–10:00</b>\n🔴 <b>14:30–18:00</b>")
light = check.compose([{"kind": "new", "date": "16.12.2026", "before": None, "after": [], "asof": "19:31 15.12.2026"}], [], NOW)
check_that("світло весь день", light, "<b>ЗАВТРА</b>\n\n🟢 Світло буде весь день")
other = check.compose([{"kind": "new", "date": "18.12.2026", "before": None, "after": [["08:00", "11:00"]], "asof": "x"}], [], NOW)
check_that("не сьогодні й не завтра -> дата в заголовку", other.startswith("<b>18.12.2026</b>"), True)
check_that(
    "за ніч змінилося і повернулося -> нічого",
    check.compose([], [
        {"kind": "changed", "date": "15.12.2026", "before": [["09:00", "12:00"]], "after": [["16:00", "19:00"]], "asof": "01:00 15.12.2026"},
        {"kind": "changed", "date": "15.12.2026", "before": [["16:00", "19:00"]], "after": [["09:00", "12:00"]], "asof": "02:00 15.12.2026"},
    ], NOW),
    None,
)

print("\nпозначки змін")
check_that(
    "без змін / подовжено / нове / скасовано",
    check.diff_lines(
        [["09:00", "12:00"], ["16:00", "19:00"], ["23:00", "24:00"]],
        [["06:00", "07:00"], ["16:00", "20:30"], ["23:00", "24:00"]],
    ),
    [
        "🔄 <b>06:00–07:00</b>",
        "🟢 <s>09:00–12:00</s>",
        "🔄 <b>16:00–20:30</b>",
        "🔴 <b>23:00–24:00</b>",
    ],
)
check_that("24:00 = 1440 хв", check.total_minutes([["23:00", "24:00"]]), 60)
check_that("тривалість з хвилинами", check.fmt_duration(330), "5 год 30 хв")
check_that("лише хвилини", check.fmt_duration(30), "30 хв")
check_that("сортування дат", check.date_key("01.01.2027") > check.date_key("31.12.2026"), True)

print("\nграфік для HTTP")
sched = check.current_schedule(state({"15.12.2026": {"intervals": [["16:00", "19:00"]], "asof": "11:50 15.12.2026"}}), NOW)
check_that("сьогодні зі стану", sched["today"], {"date": "15.12.2026", "published": True, "intervals": [["16:00", "19:00"]], "asof": "11:50 15.12.2026"})
check_that("завтра ще не опубліковано", sched["tomorrow"], {"date": "16.12.2026", "published": False, "intervals": None, "asof": None})
check_that("група", sched["group"], "2.1")

print("\nкоманда /status")
st_status = state({"15.12.2026": {"intervals": [["08:00", "10:00"], ["14:30", "18:00"]], "asof": "x"}})
check_that("сьогодні є, завтра ще немає", check.status_text(st_status, NOW),
           "<b>СЬОГОДНІ</b>\n\n🔴 <b>08:00–10:00</b>\n🔴 <b>14:30–18:00</b>\n\n<b>ЗАВТРА</b>\n\nГрафіка ще немає")
check_that("світло весь день у /status",
           check.status_text(state({"15.12.2026": {"intervals": [], "asof": "x"}, "16.12.2026": {"intervals": [], "asof": "y"}}), NOW),
           "<b>СЬОГОДНІ</b>\n\n🟢 Світло буде весь день\n\n<b>ЗАВТРА</b>\n\n🟢 Світло буде весь день")
def update_from(text, chat=42):
    return {"update_id": 1, "message": {"text": text, "chat": {"id": chat}}}
subs = ["42"]
chat, reply, new = check.handle_update(update_from("/status", chat=7), subs, st_status, NOW)
check_that("/status будь-кому", (chat, reply.startswith("<b>СЬОГОДНІ</b>"), new), ("7", True, None))
chat, reply, new = check.handle_update(update_from("/start@svitlo21_bot", chat=7), subs, st_status, NOW)
check_that("/start підписує і одразу показує графік", (chat, "Підписку оформлено" in reply, "<b>СЬОГОДНІ</b>" in reply, new), ("7", True, True, ["42", "7"]))
check_that("/start повторно -> без змін", check.handle_update(update_from("/start"), subs, st_status, NOW)[2], None)
chat, reply, new = check.handle_update(update_from("/stop"), subs, st_status, NOW)
check_that("/stop відписує", (chat, "скасовано" in reply, new), ("42", True, []))
check_that("/stop без підписки -> без змін", check.handle_update(update_from("/stop", chat=7), subs, st_status, NOW)[2], None)
check_that("інший текст -> мовчимо", check.handle_update(update_from("привіт"), subs, st_status, NOW), (None, None, None))
check_that("оновлення без повідомлення -> мовчимо", check.handle_update({"update_id": 2}, subs, st_status, NOW), (None, None, None))

print("\nпідписники")
check_that("немає файлу -> лише основний чат", check.subscribers_from_json("", "42"), ["42"])
check_that("пошкоджений файл -> лише основний чат", check.subscribers_from_json("{oops", "42"), ["42"])
check_that("туди й назад", check.subscribers_from_json(check.subscribers_to_json(["42", "7"]), "42"), ["42", "7"])
check_that("основний чат відписався -> не повертаємо", check.subscribers_from_json(check.subscribers_to_json(["7"]), "42"), ["7"])

import io, urllib.error
real_send = check.send_telegram
sent = []
def fake_send(text, token, chat_id, silent=False):
    if chat_id == "blocked":
        raise urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b'{"description":"bot was blocked by the user"}'))
    if chat_id == "flaky":
        raise urllib.error.HTTPError("u", 500, "err", {}, io.BytesIO(b"oops"))
    if chat_id == "missing":
        raise urllib.error.HTTPError("u", 400, "Bad", {}, io.BytesIO(b'{"description":"Bad Request: chat not found"}'))
    sent.append(chat_id)
check.send_telegram = fake_send
check_that("розсилка: заблокував і видалений чат вибувають, збій не зупиняє інших",
           check.send_many("t", "x", ["42", "blocked", "flaky", "missing", "7"]), (["42", "7"], ["blocked", "missing"]))
try:
    check.send_many("t", "x", ["flaky"])
    nobody = False
except RuntimeError:
    nobody = True
check_that("не доставлено нікому -> виняток (повторимо наступного разу)", nobody, True)
check.send_telegram = real_send

secret = check.webhook_secret("123:abc")
check_that("секрет webhook стабільний і з токена", (secret == check.webhook_secret("123:abc"), secret == check.webhook_secret("123:abd")), (True, False))
check_that("секрет webhook у допустимих для Telegram символах", (len(secret), set(secret) <= set("0123456789abcdef")), (64, True))

print("\nstatus_report")
live = {"today": {"id": 238, "rawHtml": html("15.12.2026", "Електроенергії немає з 16:00 до 20:30.")}, "tomorrow": {"id": 256, "rawHtml": ""}}
report = check.status_report(state({"15.12.2026": {"intervals": [["16:00", "19:00"]], "asof": "x"}}), live, NOW)
check_that("status показує розбіжність із сайтом", "відрізняється від сайту" in report, True)
check_that("status показує порожній слот", "порожньо" in report, True)
quiet_report = check.status_report(state({"15.12.2026": {"intervals": [["16:00", "20:30"]], "asof": "x"}}), live, NOW)
check_that("status без змін -> повідомлення немає", "(нічого — змін немає)" in quiet_report, True)

print("\nнедоступність сайту")
from datetime import timedelta
banned = check.FetchError("403", status=403)
st = state()
alert = check.fetch_failed(st, NOW, banned)
check_that("бан (403) -> попередження одразу", "заблокували" in (alert or ""), True)
check_that("бан повторно -> тиша", check.fetch_failed(st, NOW + timedelta(minutes=5), banned), None)
check_that("сайт ожив -> «відновився»", "відновився" in (check.fetch_ok(st) or ""), True)
check_that("після відновлення збій скинуто", st["fetch_fail"], None)
check_that("успіх без збою -> тиша", check.fetch_ok(state()), None)

timeout = check.FetchError("timed out")
st = state()
check_that("таймаут -> спершу тиша", check.fetch_failed(st, NOW, timeout), None)
check_that("таймаут 10 хв -> ще тиша", check.fetch_failed(st, NOW + timedelta(minutes=10), timeout), None)
late = check.fetch_failed(st, NOW + timedelta(minutes=35), timeout)
check_that("таймаут 35 хв -> попередження", "не відповідає вже 35 хв" in (late or ""), True)
check_that("разовий збій без попередження -> «відновився» не шлемо", check.fetch_ok(state()), None)

real_load = check.load_items
def broken(_state):
    raise check.FetchError("403", status=403)
check.load_items = broken
st = state()
check_that("run_once при бані -> лише попередження", "заблокували" in (check.run_once(st, NOW) or ""), True)
st = state()
st["fetch_fail"] = None
notice, text = check.run_parts(st, NOW)
check_that("run_parts: попередження окремо від графіка (лише власнику)", ("заблокували" in (notice or ""), text), (True, None))
check.load_items = real_load

print("\nнічна пауза 01:00–06:00")
check.load_items = broken  # якби сайт опитувався, тут був би виняток/попередження
for hhmm, want in [("00:59", False), ("01:00", True), ("05:59", True), ("06:00", False)]:
    h, m = map(int, hhmm.split(":"))
    check_that("{} пауза={}".format(hhmm, want), check.is_asleep(NOW.replace(hour=h, minute=m)), want)
st = state()
check_that("о 03:00 сайт не опитується і стан не змінюється",
           (check.run_once(st, NOW.replace(hour=3)), st == state()), (None, True))
check.load_items = real_load

print("\n{}".format("УСЕ ЗЕЛЕНЕ" if not failures else "ПРОВАЛЕНО: {}".format(failures)))
raise SystemExit(1 if failures else 0)
