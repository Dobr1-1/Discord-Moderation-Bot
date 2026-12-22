# Discord Moderation Bot

Расширенный модерационный бот на `discord.py`.

## Установка (Windows)
1. Установите Python 3.10 или новее.
2. Откройте эту папку в PowerShell.
3. Выполните: `py -m pip install -r requirements.txt`
4. Скопируйте `.env.example` в файл `.env` и вставьте токен в `DISCORD_TOKEN`.
5. Запустите: `py bot.py`

## Discord Developer Portal
В разделе **Bot → Privileged Gateway Intents** включите **Server Members Intent** и **Message Content Intent**. Для голосовых команд включите права бота Mute Members, Deafen Members, Move Members.
Выдайте боту необходимые серверные разрешения: Moderate Members, Kick Members, Ban Members, Manage Messages, Manage Channels, Manage Roles, Manage Nicknames, View Channels, Read Message History, Send Messages. Поставьте роль бота выше ролей, которыми он должен управлять.

## Команды
**Наказания:** `/warn`, `/warnings`, `/delwarn`, `/clearwarns`, `/timeout`, `/untimeout`, `/mute`, `/unmute`, `/kick`, `/ban`, `/unban`, `/softban`, `/tempban`, `/massban`.
Время: `30s`, `15m`, `2h`, `7d`, `1w`, также сочетания `1d2h`. Временный `/ban` принимает необязательное поле `duration`; без него бан постоянный. `/tempban` всегда временный.

**Сообщения/каналы:** `/clear`, `/purge` (mode: all/user/bots/links/attachments), `/slowmode`, `/lock`, `/unlock`, `/lockdown`, `/unlockdown`, `/nuke`.
`/purge` принимает до 1000 сообщений для проверки, но Discord может ограничивать массовое удаление сообщений старше 14 дней. `/nuke` удаляет старый канал и его историю, создавая копию; используйте осторожно.

**Голос:** `/vc-mute`, `/vc-unmute`, `/vc-deafen`, `/vc-undeafen`, `/vc-kick`, `/vc-move`, `/vc-moveall`.

**Кейсы/участники:** `/case`, `/reason`, `/delcase`, `/note`, `/notes`, `/modlogs`, `/userinfo`, `/whois`, `/role` (action add/remove), `/nick`.

## Хранение данных
Предупреждения, кейсы, заметки, временные баны и состояние lockdown хранятся в SQLite (`moderation.sqlite3`). Не удаляйте этот файл, если хотите сохранить историю. Для постоянного хостинга регулярно делайте резервные копии базы.

## Важные ограничения
- Команды появляются в Discord после синхронизации; иногда глобальная синхронизация занимает время. Для быстрой синхронизации можно задать `GUILD_ID` в `.env`.
- Бот не может применять наказания к владельцу сервера или участникам с ролью выше/равной роли бота.
- Тайм-аут Discord ограничен 28 днями.
- `massban` принимает максимум 50 ID за один вызов.
- Команды проверяют разрешения пользователя; отдельно должны быть выданы нужные права самому боту.
