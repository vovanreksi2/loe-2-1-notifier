"""Azure Functions: кожні 5 хв перевіряє графік 2.1 і шле зміни в Telegram; GET /api/schedule віддає графік,
POST /api/telegram — webhook бота: /start, /stop, /status для будь-кого.

Уся логіка — у check.py (той самий код, що й для локального CLI). Тут лише обв'язка Azure:
таймер, стан у blob-сховищі і секрети з налаштувань застосунку.

App settings:
  TELEGRAM_BOT_TOKEN — токен бота
  TELEGRAM_CHAT_ID — основний чат (власник): службові попередження і перший підписник
  CHECK_SCHEDULE — NCRONTAB з секундами, напр. "0 */5 * * * *" (задає infra/main.bicep)
  AzureWebJobsStorage — Azure створює сам; у ньому ж лежать стан loe-state/state.json
    і підписники loe-state/subscribers.json

Таймерні функції в Azure виконуються в одному екземплярі (blob-лок), тож два запуски
не прочитають старий стан одночасно — це заміна `concurrency` з GitHub Actions.
"""

import hmac
import json
import logging
import os
from datetime import datetime

import azure.functions as func

import check

check.log = logging.info  # print до журналу Azure не доходить

app = func.FunctionApp()

STATE_BLOB = "loe-state/state.json"
# окремо від стану: його пише таймер, а підписників — webhook; спільний blob вони б перезаписували один одному
SUBS_BLOB = "loe-state/subscribers.json"


@app.timer_trigger(schedule="%CHECK_SCHEDULE%", arg_name="timer", run_on_startup=False)
@app.blob_input(arg_name="state_in", path=STATE_BLOB, connection="AzureWebJobsStorage", data_type="string")
@app.blob_output(arg_name="state_out", path=STATE_BLOB, connection="AzureWebJobsStorage", data_type="string")
@app.blob_input(arg_name="subs_in", path=SUBS_BLOB, connection="AzureWebJobsStorage", data_type="string")
@app.blob_output(arg_name="subs_out", path=SUBS_BLOB, connection="AzureWebJobsStorage", data_type="string")
def watch(
    timer: func.TimerRequest, state_in: str, state_out: func.Out[str], subs_in: str, subs_out: func.Out[str]
) -> None:
    state = check.state_from_json(state_in or "", STATE_BLOB)  # None, поки blob не створено
    before = check.state_to_json(state)

    now = datetime.now(check.KYIV)
    # недоступність сайту не кидає виняток: інакше output binding не запише лічильник збою
    notice, text = check.run_parts(state, now)
    token, owner = os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"]
    silent = check.is_quiet(now)

    # спершу шлемо, потім пишемо стан: якщо Telegram упав, наступний запуск спробує ще раз
    if notice:
        check.send_telegram(notice, token, owner, silent=silent)  # службове — лише власнику
        logging.info("службове повідомлення надіслано")
    if text:
        chats = check.subscribers_from_json(subs_in or "", owner)
        delivered, gone = check.send_many(text, token, chats, silent=silent)
        logging.info("розіслано %d із %d підписників", len(delivered), len(chats))
        if gone:
            subs_out.set(check.subscribers_to_json([chat for chat in chats if chat not in gone]))

    after = check.state_to_json(state)
    if after != before:
        state_out.set(after)
        logging.info("стан оновлено")


@app.route(route="schedule", methods=["GET"], auth_level=func.AuthLevel.FUNCTION)
@app.blob_input(arg_name="state_in", path=STATE_BLOB, connection="AzureWebJobsStorage", data_type="string")
def schedule(req: func.HttpRequest, state_in: str) -> func.HttpResponse:
    """Графік на сьогодні й завтра у JSON. Потрібен ключ функції: ?code=... або заголовок x-functions-key."""
    state = check.state_from_json(state_in or "", STATE_BLOB)
    body = check.current_schedule(state, datetime.now(check.KYIV))
    return func.HttpResponse(json.dumps(body, ensure_ascii=False), mimetype="application/json", charset="utf-8")


@app.route(route="telegram", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
@app.blob_input(arg_name="state_in", path=STATE_BLOB, connection="AzureWebJobsStorage", data_type="string")
@app.blob_input(arg_name="subs_in", path=SUBS_BLOB, connection="AzureWebJobsStorage", data_type="string")
@app.blob_output(arg_name="subs_out", path=SUBS_BLOB, connection="AzureWebJobsStorage", data_type="string")
def telegram(req: func.HttpRequest, state_in: str, subs_in: str, subs_out: func.Out[str]) -> func.HttpResponse:
    """Webhook Telegram. Справжність перевіряє заголовок X-Telegram-Bot-Api-Secret-Token, а не ключ функції."""
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    got = req.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(got, check.webhook_secret(token)):
        return func.HttpResponse(status_code=403)
    try:
        update = req.get_json()
    except ValueError:
        return func.HttpResponse(status_code=200)  # не JSON — Telegram не треба просити повторити

    state = check.state_from_json(state_in or "", STATE_BLOB)
    subscribers = check.subscribers_from_json(subs_in or "", os.environ["TELEGRAM_CHAT_ID"])
    chat, reply, new_subscribers = check.handle_update(update, subscribers, state, datetime.now(check.KYIV))
    if new_subscribers is not None:
        # output binding пишеться лише після успішного виходу: якщо відповідь не пішла, Telegram повторить
        subs_out.set(check.subscribers_to_json(new_subscribers))
        logging.info("підписників: %d", len(new_subscribers))
    if reply:
        check.send_telegram(reply, token, chat)
    return func.HttpResponse(status_code=200)
