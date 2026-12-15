"""Пінгер для GitHub Actions: раз на 5 хв запускає воркфлоу check.yml через workflow_dispatch.

Потрібен, бо GitHub не запускає `schedule` у цьому репозиторії. Сам графік тут не перевіряється —
уся логіка лишається в check.py на GitHub, тут лише «будильник».

Налаштування застосунку (App settings):
  GITHUB_TOKEN  — fine-grained токен лише на цей репозиторій, право Actions: Read and write
  GITHUB_REPO   — необов'язково, за замовчуванням vovanreksi2/loe-2-1-notifier
"""

import json
import logging
import os
import urllib.error
import urllib.request

import azure.functions as func

app = func.FunctionApp()

WORKFLOW = "check.yml"


@app.timer_trigger(schedule="0 */5 * * * *", arg_name="timer", run_on_startup=False, use_monitor=False)
def ping_github(timer: func.TimerRequest) -> None:
    repo = os.environ.get("GITHUB_REPO", "vovanreksi2/loe-2-1-notifier")
    token = os.environ["GITHUB_TOKEN"]
    req = urllib.request.Request(
        "https://api.github.com/repos/{}/actions/workflows/{}/dispatches".format(repo, WORKFLOW),
        data=json.dumps({"ref": "main"}).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "loe-2-1-pinger",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            logging.info("workflow_dispatch: HTTP %s", resp.status)  # 204 — успіх
    except urllib.error.HTTPError as exc:
        # 401 — токен прострочений/невірний, 404 — немає доступу до репо або воркфлоу
        body = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError("GitHub відповів {}: {}".format(exc.code, body)) from exc
