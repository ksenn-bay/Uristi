# Uristi

Бэкенд для регистрации, подтверждения почты и входа на сайт Uristi.
Сейчас доступна проверка запуска Flask через `GET /api/health`.

## Запуск для разработки

Из корня репозитория с Python 3.12:

```bash
python -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m flask --app uristi run
```

В другом терминале:

```bash
curl --fail http://127.0.0.1:5000/api/health
```

Ожидаемый ответ — HTTP 200 и `{"status":"ok"}`.

## Работа в GitHub

`main` — общая ветка проекта. Для каждой задачи создаём ветку от актуальной
`main`, коммитим изменения и открываем pull request в `main`. Например, ветка
`feat/registration` может включать маршрут Flask, миграцию PostgreSQL и тесты.
Код приложения хранится в `uristi/`. Миграции и тесты получат свои каталоги,
когда появится код, которому они нужны.
