"""Azure Functions: кожні 5 хв перевіряє графік 2.1 і шле зміни в Telegram; GET /api/schedule віддає графік,
POST /api/telegram — webhook бота для команди /status.

Уся логіка — у check.py (той самий код, що й для локального CLI). Тут лише обв'язка Azure:
таймер, стан у blob-сховищі і секрети з налаштувань застосунку.

App settings:
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID — як і раніше
  TELEGRAM_WEBHOOK_SECRET — секрет webhook (setWebhook secret_token); порожній — /status вимкнено
  CHECK_SCHEDULE — NCRONTAB з секундами, напр. "0 */5 * * * *" (задає infra/main.bicep)
  AzureWebJobsStorage — Azure створює сам; у ньому ж лежить стан loe-state/state.json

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


@app.timer_trigger(schedule="%CHECK_SCHEDULE%", arg_name="timer", run_on_startup=False)
@app.blob_input(arg_name="state_in", path=STATE_BLOB, connection="AzureWebJobsStorage", data_type="string")
@app.blob_output(arg_name="state_out", path=STATE_BLOB, connection="AzureWebJobsStorage", data_type="string")
def watch(timer: func.TimerRequest, state_in: str, state_out: func.Out[str]) -> None:
    state = check.state_from_json(state_in or "", STATE_BLOB)  # None, поки blob не створено
    before = check.state_to_json(state)

    now = datetime.now(check.KYIV)
    # недоступність сайту не кидає виняток: інакше output binding не запише лічильник збою
    text = check.run_once(state, now)

    if text:
        # спершу шлемо, потім пишемо стан: якщо Telegram упав, наступний запуск спробує ще раз
        check.send_telegram(
            text, os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"], silent=check.is_quiet(now)
        )
        logging.info("надіслано в Telegram (%d символів)", len(text))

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
def telegram(req: func.HttpRequest, state_in: str) -> func.HttpResponse:
    """Webhook Telegram. Справжність перевіряє заголовок X-Telegram-Bot-Api-Secret-Token, а не ключ функції."""
    secret = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
    got = req.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not secret or not hmac.compare_digest(got, secret):
        return func.HttpResponse(status_code=403)
    try:
        update = req.get_json()
    except ValueError:
        return func.HttpResponse(status_code=200)  # не JSON — Telegram не треба просити повторити

    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    state = check.state_from_json(state_in or "", STATE_BLOB)
    text = check.handle_update(update, chat_id, state, datetime.now(check.KYIV))
    if text:
        # виняток тут -> 500 -> Telegram повторить доставку
        check.send_telegram(text, os.environ["TELEGRAM_BOT_TOKEN"], chat_id)
        logging.info("відповідь на /status надіслано")
    return func.HttpResponse(status_code=200)
