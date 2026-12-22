[README.md](https://github.com/user-attachments/files/36718142/README.md)
# Модерационный Discord-бот

## Возможности
- `/clear amount` — удалить от 1 до 100 сообщений.
- `/kick member reason` — исключить участника.
- `/ban member reason` — заблокировать участника.
- `/timeout member minutes reason` — ограничить общение (до 7 дней).
- `/warn member reason` — отправить предупреждение в личные сообщения.

## Установка
1. Установите Python 3.10 или новее.
2. В папке проекта выполните: `python -m pip install -r requirements.txt`
3. Скопируйте `.env.example` в `.env` и вставьте токен бота.
4. Запустите: `python bot.py`

Пригласите бота на сервер с нужными правами и включите Server Members Intent и Message Content Intent в Discord Developer Portal. Команды доступны после синхронизации; глобальные команды могут появиться не сразу. Для быстрой синхронизации укажите GUILD_ID сервера в `.env`.
Никому не отправляйте токен бота.
