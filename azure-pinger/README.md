# Пінгер на Azure Functions

GitHub не запускає `schedule` у цьому репозиторії, тому раз на 5 хв воркфлоу `check.yml` запускає
Azure Function через `workflow_dispatch`. Уся логіка лишається в `check.py`; функція — лише будильник.

Повторних сповіщень не буде: `concurrency: loe-watch` не пускає два запуски одночасно, а `state.json`
відсікає вже надіслане. Розклад у воркфлоу лишається як запасний.

## Ліміти (Flex Consumption, безкоштовний грант на підписку щомісяця)

- 250 000 запусків — пінгер робить ~8 640 (12/год × 24 × 30)
- 100 000 GB-s — пінгер ~4 300 (512 МБ × ~1 с × 8 640)

Окремо оплачується storage account, який вимагає Flex: копійки на місяць.
Не вмикайте **Always Ready** — на нього грант не діє.

## 1. Токен GitHub

GitHub → Settings → Developer settings → Fine-grained tokens → Generate:

- Repository access: **Only select repositories** → `loe-2-1-notifier`
- Permissions → Repository → **Actions: Read and write** (більше нічого)
- Expiration: запишіть дату — коли токен спливе, функція почне падати з 401

## 2. Розгортання (Azure CLI + Functions Core Tools)

```bash
az login
az group create -n loe-pinger -l westeurope
az storage account create -n <унікальне_імя_storage> -g loe-pinger -l westeurope --sku Standard_LRS
az functionapp create -g loe-pinger -n <унікальне_імя_app> \
  --storage-account <унікальне_імя_storage> \
  --flexconsumption-location westeurope \
  --runtime python --runtime-version 3.12 --instance-memory 512
```

Токен додайте в порталі (Function App → Settings → Environment variables → `GITHUB_TOKEN`),
щоб він не лишився в історії shell. Потім:

```bash
cd azure-pinger
func azure functionapp publish <унікальне_імя_app>
```

## 3. Перевірка

Через 5–10 хв у GitHub → Actions мають з'явитися запуски з подією `workflow_dispatch`.
У Azure: Function App → `ping_github` → Invocations; помилка `GitHub відповів 401` означає
прострочений або невірний токен, `404` — у токена немає доступу до репозиторію.
