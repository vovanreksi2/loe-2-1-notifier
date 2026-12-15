"""Azure Function: кожні 5 хв перевіряє графік 2.1 і шле зміни в Telegram.

Уся логіка — у check.py (той самий код, що й для локального CLI). Тут лише обв'язка Azure:
таймер, стан у blob-сховищі і секрети з налаштувань застосунку.

App settings:
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID — як і раніше
  AzureWebJobsStorage — Azure створює сам; у ньому ж лежить стан loe-state/state.json

Таймерні функції в Azure виконуються в одному екземплярі (blob-лок), тож два запуски
не прочитають старий стан одночасно — це заміна `concurrency` з GitHub Actions.
"""

import logging
import os
from datetime import datetime

import azure.functions as func

import check

check.log = logging.info  # print до журналу Azure не доходить

app = func.FunctionApp()

STATE_BLOB = "loe-state/state.json"


@app.timer_trigger(schedule="0 */5 * * * *", arg_name="timer", run_on_startup=False)
@app.blob_input(arg_name="state_in", path=STATE_BLOB, connection="AzureWebJobsStorage", data_type="string")
@app.blob_output(arg_name="state_out", path=STATE_BLOB, connection="AzureWebJobsStorage", data_type="string")
def watch(timer: func.TimerRequest, state_in: str, state_out: func.Out[str]) -> None:
    state = check.state_from_json(state_in or "", STATE_BLOB)  # None, поки blob не створено
    before = check.state_to_json(state)

    items = check.load_items(state)  # мережевий збій -> виняток -> запуск червоний у Invocations
    text = check.step(state, items, datetime.now(check.KYIV))

    if text:
        # спершу шлемо, потім пишемо стан: якщо Telegram упав, наступний запуск спробує ще раз
        check.send_telegram(text, os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"])
        logging.info("надіслано в Telegram (%d символів)", len(text))

    after = check.state_to_json(state)
    if after != before:
        state_out.set(after)
        logging.info("стан оновлено")
