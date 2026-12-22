import os
import re
import json
import sqlite3
import asyncio
import contextlib
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
GUILD_ID = os.getenv("GUILD_ID")
DB_PATH = os.getenv("DB_PATH", "moderation.sqlite3")

intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.voice_states = True

@contextlib.contextmanager
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS cases(
          id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL,
          user_id INTEGER NOT NULL, moderator_id INTEGER NOT NULL,
          action TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL,
          expires_at TEXT
        );
        CREATE TABLE IF NOT EXISTS notes(
          id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL,
          user_id INTEGER NOT NULL, moderator_id INTEGER NOT NULL,
          note TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS lockdown(
          guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
          send_messages INTEGER, PRIMARY KEY(guild_id, channel_id)
        );
        CREATE TABLE IF NOT EXISTS tempbans(
          guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
          expires_at TEXT NOT NULL, reason TEXT NOT NULL,
          PRIMARY KEY(guild_id, user_id)
        );
        """)

def now_iso():
    return datetime.now(timezone.utc).isoformat()

def add_case(guild_id, user_id, moderator_id, action, reason, expires_at=None):
    with db() as c:
        cur = c.execute(
            "INSERT INTO cases(guild_id,user_id,moderator_id,action,reason,created_at,expires_at) VALUES(?,?,?,?,?,?,?)",
            (guild_id, user_id, moderator_id, action, reason, now_iso(),
             expires_at.isoformat() if expires_at else None))
        return cur.lastrowid

def parse_duration(value: str) -> timedelta:
    """Accept 30s, 15m, 2h, 7d, 1w, or combined 1d2h."""
    matches = re.findall(r"(\d+)\s*([smhdw])", value.lower())
    if not matches or "".join(n+u for n,u in matches).replace(" ", "") != re.sub(r"\s+", "", value.lower()):
        raise ValueError("Формат времени: 30s, 15m, 2h, 7d или 1w.")
    seconds = sum(int(n) * {"s":1,"m":60,"h":3600,"d":86400,"w":604800}[u] for n,u in matches)
    if seconds <= 0:
        raise ValueError("Время должно быть больше нуля.")
    return timedelta(seconds=seconds)

def require_guild(interaction):
    if interaction.guild is None:
        raise app_commands.CheckFailure("Команда доступна только на сервере.")

async def finish(interaction, message, *, ephemeral=True):
    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=ephemeral)
    else:
        await interaction.response.send_message(message, ephemeral=ephemeral)

async def log_action(interaction, member, action, reason, expires=None):
    case_id = add_case(interaction.guild.id, member.id, interaction.user.id, action, reason, expires)
    return case_id

def hierarchy_ok(interaction, member):
    """Return whether both the bot and moderator may act on this member."""
    guild = interaction.guild
    if guild is None or member.guild.id != guild.id:
        return False
    if member.id in {guild.owner_id, interaction.user.id}:
        return False
    bot_member = guild.me
    if bot_member is None and bot.user is not None:
        bot_member = guild.get_member(bot.user.id)
    if bot_member is None:
        return False
    moderator_ok = interaction.user.id == guild.owner_id or member.top_role < interaction.user.top_role
    return moderator_ok and member.top_role < bot_member.top_role

class ModerationBot(commands.Bot):
    async def setup_hook(self):
        init_db()
        if GUILD_ID:
            guild = discord.Object(id=int(GUILD_ID))
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()
        if not expire_tempbans.is_running():
            expire_tempbans.start()

bot = ModerationBot(command_prefix="!", intents=intents)

@bot.tree.interaction_check
async def guild_only_interaction(interaction: discord.Interaction) -> bool:
    if interaction.guild is None:
        await finish(interaction, "Эти команды работают только на Discord-сервере.")
        return False
    return True

@bot.event
async def on_ready():
    print(f"Модерационный бот запущен: {bot.user} (ID: {bot.user.id})")

# ---- WARNINGS / CASES ----
@bot.tree.command(name="warn", description="Выдать официальное предупреждение")
@app_commands.checks.has_permissions(moderate_members=True)
async def warn(interaction: discord.Interaction, member: discord.Member, reason: str = "Причина не указана"):
    cid = await log_action(interaction, member, "WARN", reason)
    try:
        await member.send(f"Предупреждение на сервере **{interaction.guild.name}**. Причина: {reason} (кейс #{cid})")
        dm = " Личное уведомление отправлено."
    except discord.Forbidden:
        dm = " Личные сообщения закрыты."
    await finish(interaction, f"⚠️ {member.mention} получил предупреждение. Кейс #{cid}.{dm}", ephemeral=False)

@bot.tree.command(name="warnings", description="Посмотреть предупреждения участника")
@app_commands.checks.has_permissions(moderate_members=True)
async def warnings(interaction: discord.Interaction, member: discord.Member):
    with db() as c:
        rows = c.execute("SELECT id,reason,moderator_id,created_at FROM cases WHERE guild_id=? AND user_id=? AND action='WARN' ORDER BY id DESC",
                         (interaction.guild.id, member.id)).fetchall()
    if not rows: return await finish(interaction, "Предупреждений нет.")
    lines = [f"**#{r['id']}** — {r['reason']} (модератор <@{r['moderator_id']}>, {r['created_at'][:10]})" for r in rows]
    await finish(interaction, f"Предупреждения {member.mention}:\n" + "\n".join(lines))

@bot.tree.command(name="delwarn", description="Удалить конкретное предупреждение")
@app_commands.checks.has_permissions(moderate_members=True)
async def delwarn(interaction: discord.Interaction, member: discord.Member, warning_id: int):
    with db() as c:
        cur = c.execute("DELETE FROM cases WHERE id=? AND guild_id=? AND user_id=? AND action='WARN'",
                        (warning_id, interaction.guild.id, member.id))
    await finish(interaction, "Предупреждение удалено." if cur.rowcount else "Предупреждение не найдено.")

@bot.tree.command(name="clearwarns", description="Очистить предупреждения участника")
@app_commands.checks.has_permissions(moderate_members=True)
async def clearwarns(interaction: discord.Interaction, member: discord.Member):
    with db() as c:
        cur = c.execute("DELETE FROM cases WHERE guild_id=? AND user_id=? AND action='WARN'",
                        (interaction.guild.id, member.id))
    await finish(interaction, f"Удалено предупреждений: {cur.rowcount}.")

# ---- MEMBER PUNISHMENTS ----
@bot.tree.command(name="timeout", description="Выдать тайм-аут")
@app_commands.checks.has_permissions(moderate_members=True)
async def timeout_cmd(interaction: discord.Interaction, member: discord.Member, duration: str, reason: str = "Причина не указана"):
    try: delta = parse_duration(duration)
    except ValueError as e: return await finish(interaction, str(e))
    if delta > timedelta(days=28): return await finish(interaction, "Максимальный тайм-аут Discord — 28 дней.")
    if not hierarchy_ok(interaction, member): return await finish(interaction, "Нельзя наказать владельца или участника с равной/более высокой ролью.")
    until = datetime.now(timezone.utc) + delta
    await member.timeout(delta, reason=f"{interaction.user}: {reason}")
    cid = await log_action(interaction, member, "TIMEOUT", reason, until)
    await finish(interaction, f"⏳ {member.mention} получил тайм-аут на {duration}. Кейс #{cid}.", ephemeral=False)

@bot.tree.command(name="untimeout", description="Снять тайм-аут")
@app_commands.checks.has_permissions(moderate_members=True)
async def untimeout(interaction: discord.Interaction, member: discord.Member):
    if not hierarchy_ok(interaction, member): return await finish(interaction, "Недостаточно прав по иерархии ролей.")
    await member.timeout(None, reason=f"Снято {interaction.user}")
    cid = await log_action(interaction, member, "UNTIMEOUT", "Тайм-аут снят досрочно")
    await finish(interaction, f"Тайм-аут снят с {member.mention}. Кейс #{cid}.", ephemeral=False)

@bot.tree.command(name="mute", description="Выдать мут через встроенный тайм-аут Discord")
@app_commands.checks.has_permissions(moderate_members=True)
async def mute(interaction: discord.Interaction, member: discord.Member, duration: str, reason: str = "Причина не указана"):
    await timeout_cmd.callback(interaction, member, duration, reason)

@bot.tree.command(name="unmute", description="Снять мут/тайм-аут")
@app_commands.checks.has_permissions(moderate_members=True)
async def unmute(interaction: discord.Interaction, member: discord.Member):
    await untimeout.callback(interaction, member)

@bot.tree.command(name="kick", description="Исключить участника")
@app_commands.checks.has_permissions(kick_members=True)
async def kick(interaction: discord.Interaction, member: discord.Member, reason: str = "Причина не указана"):
    if not hierarchy_ok(interaction, member): return await finish(interaction, "Нельзя исключить участника с равной/более высокой ролью.")
    await member.kick(reason=f"{interaction.user}: {reason}")
    cid = await log_action(interaction, member, "KICK", reason)
    await finish(interaction, f"👢 {member} исключён. Кейс #{cid}. Причина: {reason}", ephemeral=False)

async def ban_member(interaction, member, reason, action, delete_seconds=0, expires=None):
    if not hierarchy_ok(interaction, member):
        return await finish(interaction, "Нельзя заблокировать владельца или участника с равной/более высокой ролью.")
    await interaction.guild.ban(member, reason=f"{interaction.user}: {reason}", delete_message_seconds=delete_seconds)
    cid = await log_action(interaction, member, action, reason, expires)
    if expires:
        with db() as c:
            c.execute("INSERT OR REPLACE INTO tempbans VALUES(?,?,?,?)",
                      (interaction.guild.id, member.id, expires.isoformat(), reason))
    return await finish(interaction, f"🔨 {member} заблокирован. Кейс #{cid}. Причина: {reason}", ephemeral=False)

@bot.tree.command(name="ban", description="Заблокировать участника навсегда или на срок")
@app_commands.checks.has_permissions(ban_members=True)
async def ban(interaction: discord.Interaction, member: discord.Member, duration: str = "", reason: str = "Причина не указана"):
    expires = None
    if duration:
        try: expires = datetime.now(timezone.utc) + parse_duration(duration)
        except ValueError as e: return await finish(interaction, str(e))
    return await ban_member(interaction, member, reason, "BAN", expires=expires)

@bot.tree.command(name="tempban", description="Выдать временный бан")
@app_commands.checks.has_permissions(ban_members=True)
async def tempban(interaction: discord.Interaction, member: discord.Member, duration: str, reason: str = "Причина не указана"):
    try: expires = datetime.now(timezone.utc) + parse_duration(duration)
    except ValueError as e: return await finish(interaction, str(e))
    return await ban_member(interaction, member, reason, "TEMPBAN", expires=expires)

@bot.tree.command(name="unban", description="Разбанить по ID пользователя")
@app_commands.checks.has_permissions(ban_members=True)
async def unban(interaction: discord.Interaction, user_id: str, reason: str = "Причина не указана"):
    try:
        uid = int(user_id)
        if uid <= 0:
            raise ValueError
    except ValueError:
        return await finish(interaction, "Укажи корректный числовой Discord ID.")
    try:
        await interaction.guild.unban(discord.Object(id=uid), reason=f"{interaction.user}: {reason}")
    except discord.NotFound:
        return await finish(interaction, "Этот пользователь не найден в списке банов.")
    with db() as c:
        c.execute("DELETE FROM tempbans WHERE guild_id=? AND user_id=?", (interaction.guild.id, uid))
    cid = add_case(interaction.guild.id, uid, interaction.user.id, "UNBAN", reason)
    await finish(interaction, f"Пользователь `{uid}` разбанен. Кейс #{cid}.", ephemeral=False)

@bot.tree.command(name="softban", description="Забанить и сразу разбанить, удалив недавние сообщения")
@app_commands.checks.has_permissions(ban_members=True)
async def softban(interaction: discord.Interaction, member: discord.Member, reason: str = "Причина не указана"):
    if not hierarchy_ok(interaction, member): return await finish(interaction, "Недостаточно прав по иерархии ролей.")
    uid, name = member.id, str(member)
    await interaction.guild.ban(member, reason=f"Softban: {reason}", delete_message_seconds=604800)
    await interaction.guild.unban(discord.Object(id=uid), reason=f"Softban завершён: {reason}")
    cid = add_case(interaction.guild.id, uid, interaction.user.id, "SOFTBAN", reason)
    await finish(interaction, f"Softban выполнен для {name}. Кейс #{cid}.", ephemeral=False)

@bot.tree.command(name="massban", description="Забанить несколько ID через пробел или запятую")
@app_commands.checks.has_permissions(ban_members=True)
async def massban(interaction: discord.Interaction, user_ids: str, reason: str = "Массовый бан"):
    ids = re.findall(r"\d{15,22}", user_ids)[:50]
    if not ids: return await finish(interaction, "Не нашёл Discord ID. Укажи ID через пробел или запятую.")
    await interaction.response.defer(ephemeral=True)
    ok, failed = [], []
    for raw in dict.fromkeys(ids):
        uid = int(raw)
        try:
            await interaction.guild.ban(discord.Object(id=uid), reason=f"{interaction.user}: {reason}")
            add_case(interaction.guild.id, uid, interaction.user.id, "MASSBAN", reason)
            ok.append(raw)
        except discord.HTTPException:
            failed.append(raw)
    await interaction.followup.send(f"Успешно: {len(ok)}\nОшибки: {', '.join(failed) if failed else 'нет'}", ephemeral=True)

@tasks.loop(minutes=1)
async def expire_tempbans():
    await bot.wait_until_ready()
    with db() as c:
        rows = c.execute("SELECT * FROM tempbans WHERE expires_at<=?", (now_iso(),)).fetchall()
    for row in rows:
        guild = bot.get_guild(row["guild_id"])
        if guild is None:
            continue
        try:
            await guild.unban(discord.Object(id=row["user_id"]), reason="Истёк срок временного бана")
        except discord.NotFound:
            pass  # Уже разбанен вручную.
        except discord.HTTPException as exc:
            print(f"Не удалось снять временный бан {row['user_id']}: {exc}")
            continue
        with db() as c:
            c.execute("DELETE FROM tempbans WHERE guild_id=? AND user_id=?", (row["guild_id"], row["user_id"]))

# ---- MESSAGE / CHANNEL MODERATION ----
@bot.tree.command(name="clear", description="Удалить последние сообщения (до 100)")
@app_commands.checks.has_permissions(manage_messages=True)
async def clear(interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100]):
    deleted = await interaction.channel.purge(limit=amount)
    await finish(interaction, f"Удалено сообщений: {len(deleted)}")

@bot.tree.command(name="purge", description="Удалить сообщения по фильтру")
@app_commands.describe(mode="all, user, bots, links или attachments", amount="Сколько сообщений проверить/удалить")
@app_commands.checks.has_permissions(manage_messages=True)
async def purge(interaction: discord.Interaction, mode: str, amount: app_commands.Range[int, 1, 1000], member: discord.Member = None):
    mode = mode.lower()
    if mode not in {"all","user","bots","links","attachments"}:
        return await finish(interaction, "Режим: all, user, bots, links, attachments.")
    if mode == "user" and member is None: return await finish(interaction, "Для режима user укажи участника.")
    await interaction.response.defer(ephemeral=True)
    def check(m):
        if mode == "user": return m.author.id == member.id
        if mode == "bots": return m.author.bot
        if mode == "links": return bool(re.search(r"https?://|discord\.gg/", m.content, re.I))
        if mode == "attachments": return bool(m.attachments or m.embeds)
        return True
    deleted = await interaction.channel.purge(limit=amount, check=check, bulk=True)
    await interaction.followup.send(f"Удалено сообщений: {len(deleted)}.", ephemeral=True)

@bot.tree.command(name="slowmode", description="Установить медленный режим в канале")
@app_commands.checks.has_permissions(manage_channels=True)
async def slowmode(interaction: discord.Interaction, seconds: app_commands.Range[int, 0, 21600]):
    await interaction.channel.edit(slowmode_delay=seconds, reason=f"Изменено {interaction.user}")
    await finish(interaction, f"Медленный режим: {seconds} сек.", ephemeral=False)

@bot.tree.command(name="lock", description="Закрыть текстовый канал для @everyone")
@app_commands.checks.has_permissions(manage_channels=True)
async def lock(interaction: discord.Interaction, channel: discord.TextChannel = None, reason: str = "Не указана"):
    channel = channel or interaction.channel
    ow = channel.overwrites_for(interaction.guild.default_role)
    ow.send_messages = False
    await channel.set_permissions(interaction.guild.default_role, overwrite=ow, reason=reason)
    await finish(interaction, f"🔒 {channel.mention} закрыт. {reason}", ephemeral=False)

@bot.tree.command(name="unlock", description="Открыть текстовый канал")
@app_commands.checks.has_permissions(manage_channels=True)
async def unlock(interaction: discord.Interaction, channel: discord.TextChannel = None):
    channel = channel or interaction.channel
    ow = channel.overwrites_for(interaction.guild.default_role)
    ow.send_messages = None
    await channel.set_permissions(interaction.guild.default_role, overwrite=ow, reason=f"Открыто {interaction.user}")
    await finish(interaction, f"🔓 {channel.mention} открыт.", ephemeral=False)

@bot.tree.command(name="lockdown", description="Закрыть все текстовые каналы сервера")
@app_commands.checks.has_permissions(administrator=True)
async def lockdown(interaction: discord.Interaction, reason: str = "Lockdown"):
    await interaction.response.defer(ephemeral=True)
    changed = 0
    with db() as c:
        for ch in interaction.guild.text_channels:
            ow = ch.overwrites_for(interaction.guild.default_role)
            if c.execute("SELECT 1 FROM lockdown WHERE guild_id=? AND channel_id=?", (interaction.guild.id,ch.id)).fetchone():
                continue
            c.execute("INSERT INTO lockdown VALUES(?,?,?)", (interaction.guild.id,ch.id,
                      None if ow.send_messages is None else int(ow.send_messages)))
            ow.send_messages = False
            try: await ch.set_permissions(interaction.guild.default_role, overwrite=ow, reason=reason); changed += 1
            except discord.HTTPException: pass
    await interaction.followup.send(f"Lockdown: закрыто каналов {changed}.", ephemeral=True)

@bot.tree.command(name="unlockdown", description="Снять глобальную блокировку")
@app_commands.checks.has_permissions(administrator=True)
async def unlockdown(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    with db() as c:
        rows = c.execute("SELECT * FROM lockdown WHERE guild_id=?", (interaction.guild.id,)).fetchall()
        restored = 0
        for row in rows:
            ch = interaction.guild.get_channel(row["channel_id"])
            if ch:
                ow = ch.overwrites_for(interaction.guild.default_role)
                ow.send_messages = None if row["send_messages"] is None else bool(row["send_messages"])
                try: await ch.set_permissions(interaction.guild.default_role, overwrite=ow, reason="Снятие lockdown"); restored += 1
                except discord.HTTPException: pass
        c.execute("DELETE FROM lockdown WHERE guild_id=?", (interaction.guild.id,))
    await interaction.followup.send(f"Lockdown снят. Восстановлено каналов: {restored}.", ephemeral=True)

@bot.tree.command(name="nuke", description="Пересоздать текущий текстовый канал")
@app_commands.checks.has_permissions(manage_channels=True)
async def nuke(interaction: discord.Interaction):
    ch = interaction.channel
    if not isinstance(ch, discord.TextChannel): return await finish(interaction, "Команда работает только в текстовом канале.")
    await interaction.response.defer(ephemeral=True)
    new = await ch.clone(reason=f"Nuke выполнен {interaction.user}")
    await new.edit(position=ch.position, category=ch.category, topic=ch.topic, slowmode_delay=ch.slowmode_delay,
                   nsfw=ch.nsfw)
    await ch.delete(reason=f"Nuke выполнен {interaction.user}")
    await new.send(f"💥 Канал пересоздан модератором {interaction.user.mention}.")
    await interaction.followup.send(f"Канал пересоздан: {new.mention}", ephemeral=True)

# ---- VOICE ----
async def voice_member(interaction, member):
    if member.voice is None or member.voice.channel is None:
        await finish(interaction, "Участник не находится в голосовом канале.")
        return False
    if not hierarchy_ok(interaction, member):
        await finish(interaction, "Недостаточно прав по иерархии ролей.")
        return False
    return True

@bot.tree.command(name="vc-mute", description="Выключить микрофон участнику на сервере")
@app_commands.checks.has_permissions(mute_members=True)
async def vc_mute(interaction: discord.Interaction, member: discord.Member):
    if await voice_member(interaction, member):
        await member.edit(mute=True, reason=f"Голосовой мут: {interaction.user}")
        await finish(interaction, f"Микрофон выключен: {member.mention}", ephemeral=False)

@bot.tree.command(name="vc-unmute", description="Включить микрофон участнику")
@app_commands.checks.has_permissions(mute_members=True)
async def vc_unmute(interaction: discord.Interaction, member: discord.Member):
    if await voice_member(interaction, member):
        await member.edit(mute=False, reason=f"Снят голосовой мут: {interaction.user}")
        await finish(interaction, f"Микрофон включён: {member.mention}", ephemeral=False)

@bot.tree.command(name="vc-deafen", description="Отключить участнику звук")
@app_commands.checks.has_permissions(deafen_members=True)
async def vc_deafen(interaction: discord.Interaction, member: discord.Member):
    if await voice_member(interaction, member):
        await member.edit(deafen=True, reason=f"Голосовой deaf: {interaction.user}")
        await finish(interaction, f"Звук отключён: {member.mention}", ephemeral=False)

@bot.tree.command(name="vc-undeafen", description="Вернуть участнику звук")
@app_commands.checks.has_permissions(deafen_members=True)
async def vc_undeafen(interaction: discord.Interaction, member: discord.Member):
    if await voice_member(interaction, member):
        await member.edit(deafen=False, reason=f"Снят deaf: {interaction.user}")
        await finish(interaction, f"Звук возвращён: {member.mention}", ephemeral=False)

@bot.tree.command(name="vc-kick", description="Отключить участника от голосового канала")
@app_commands.checks.has_permissions(move_members=True)
async def vc_kick(interaction: discord.Interaction, member: discord.Member):
    if await voice_member(interaction, member):
        await member.move_to(None, reason=f"Отключён {interaction.user}")
        await finish(interaction, f"{member.mention} отключён от голосового канала.", ephemeral=False)

@bot.tree.command(name="vc-move", description="Переместить участника в голосовой канал")
@app_commands.checks.has_permissions(move_members=True)
async def vc_move(interaction: discord.Interaction, member: discord.Member, channel: discord.VoiceChannel):
    if await voice_member(interaction, member):
        await member.move_to(channel, reason=f"Перемещён {interaction.user}")
        await finish(interaction, f"{member.mention} перемещён в {channel.mention}.", ephemeral=False)

@bot.tree.command(name="vc-moveall", description="Переместить всех участников между голосовыми каналами")
@app_commands.checks.has_permissions(move_members=True)
async def vc_moveall(interaction: discord.Interaction, source: discord.VoiceChannel, destination: discord.VoiceChannel):
    await interaction.response.defer(ephemeral=True)
    moved, failed = 0, 0
    for member in list(source.members):
        try: await member.move_to(destination, reason=f"Массовое перемещение {interaction.user}"); moved += 1
        except discord.HTTPException: failed += 1
    await interaction.followup.send(f"Перемещено: {moved}; ошибок: {failed}.", ephemeral=True)

# ---- CASES, NOTES, USER INFO ----
@bot.tree.command(name="case", description="Показать подробности кейса")
@app_commands.checks.has_permissions(moderate_members=True)
async def case_cmd(interaction: discord.Interaction, number: int):
    with db() as c: r = c.execute("SELECT * FROM cases WHERE id=? AND guild_id=?", (number,interaction.guild.id)).fetchone()
    if not r: return await finish(interaction, "Кейс не найден.")
    await finish(interaction, f"**Кейс #{r['id']} — {r['action']}**\nПользователь: <@{r['user_id']}> (`{r['user_id']}`)\nМодератор: <@{r['moderator_id']}>\nДата: {r['created_at']}\nПричина: {r['reason']}\nОкончание: {r['expires_at'] or '—'}")

@bot.tree.command(name="reason", description="Изменить причину кейса")
@app_commands.checks.has_permissions(moderate_members=True)
async def reason_cmd(interaction: discord.Interaction, case_id: int, new_reason: str):
    with db() as c: cur = c.execute("UPDATE cases SET reason=? WHERE id=? AND guild_id=?", (new_reason,case_id,interaction.guild.id))
    await finish(interaction, "Причина изменена." if cur.rowcount else "Кейс не найден.")

@bot.tree.command(name="delcase", description="Удалить запись о кейсе")
@app_commands.checks.has_permissions(administrator=True)
async def delcase(interaction: discord.Interaction, number: int):
    with db() as c: cur = c.execute("DELETE FROM cases WHERE id=? AND guild_id=?", (number,interaction.guild.id))
    await finish(interaction, "Кейс удалён." if cur.rowcount else "Кейс не найден.")

@bot.tree.command(name="note", description="Добавить скрытую заметку о пользователе")
@app_commands.checks.has_permissions(moderate_members=True)
async def note(interaction: discord.Interaction, member: discord.Member, text: str):
    with db() as c: c.execute("INSERT INTO notes(guild_id,user_id,moderator_id,note,created_at) VALUES(?,?,?,?,?)",
                              (interaction.guild.id,member.id,interaction.user.id,text,now_iso()))
    await finish(interaction, "Скрытая заметка сохранена.")

@bot.tree.command(name="notes", description="Прочитать заметки о пользователе")
@app_commands.checks.has_permissions(moderate_members=True)
async def notes(interaction: discord.Interaction, member: discord.Member):
    with db() as c: rows = c.execute("SELECT * FROM notes WHERE guild_id=? AND user_id=? ORDER BY id DESC",
                                     (interaction.guild.id,member.id)).fetchall()
    if not rows: return await finish(interaction, "Заметок нет.")
    await finish(interaction, "\n".join(f"#{r['id']} — {r['note']} ( <@{r['moderator_id']}>; {r['created_at'][:10]} )" for r in rows))

@bot.tree.command(name="modlogs", description="Полная история наказаний пользователя")
@app_commands.checks.has_permissions(moderate_members=True)
async def modlogs(interaction: discord.Interaction, member: discord.Member):
    with db() as c: rows = c.execute("SELECT * FROM cases WHERE guild_id=? AND user_id=? ORDER BY id DESC LIMIT 25",
                                     (interaction.guild.id,member.id)).fetchall()
    if not rows: return await finish(interaction, "История пуста.")
    lines = [f"#{r['id']} {r['action']} — {r['reason']} (модератор <@{r['moderator_id']}>, {r['created_at'][:10]})" for r in rows]
    await finish(interaction, "\n".join(lines))

async def show_userinfo(interaction, member):
    roles = ", ".join(r.mention for r in member.roles if r != interaction.guild.default_role) or "нет"
    created = discord.utils.format_dt(member.created_at, style="F")
    joined = discord.utils.format_dt(member.joined_at, style="F") if member.joined_at else "неизвестно"
    await finish(interaction, f"**{member}** (`{member.id}`)\nАккаунт создан: {created}\nВошёл на сервер: {joined}\nРоли: {roles}")

@bot.tree.command(name="userinfo", description="Информация об участнике")
@app_commands.checks.has_permissions(moderate_members=True)
async def userinfo(interaction: discord.Interaction, member: discord.Member):
    await show_userinfo(interaction, member)

@bot.tree.command(name="whois", description="Информация об участнике")
@app_commands.checks.has_permissions(moderate_members=True)
async def whois(interaction: discord.Interaction, member: discord.Member):
    await show_userinfo(interaction, member)

@bot.tree.command(name="role", description="Выдать или забрать роль")
@app_commands.checks.has_permissions(manage_roles=True)
@app_commands.choices(action=[app_commands.Choice(name="add",value="add"),app_commands.Choice(name="remove",value="remove")])
async def role(interaction: discord.Interaction, action: app_commands.Choice[str], member: discord.Member, role: discord.Role):
    bot_member = interaction.guild.me
    if bot_member is None or role >= bot_member.top_role:
        return await finish(interaction, "Роль бота должна быть выше выдаваемой роли.")
    if interaction.user.id != interaction.guild.owner_id and role >= interaction.user.top_role:
        return await finish(interaction, "Нельзя управлять ролью выше или равной вашей.")
    if member.id in {interaction.user.id, interaction.guild.owner_id}:
        return await finish(interaction, "Нельзя изменять роли этому участнику.")
    if role.is_default() or role.managed:
        return await finish(interaction, "Этой ролью нельзя управлять.")
    if action.value == "add" and role in member.roles:
        return await finish(interaction, "У участника уже есть эта роль.")
    if action.value == "remove" and role not in member.roles:
        return await finish(interaction, "У участника нет этой роли.")
    if action.value == "add":
        await member.add_roles(role, reason=f"Выдана {interaction.user}")
        msg = f"Роль {role.mention} выдана {member.mention}."
    else:
        await member.remove_roles(role, reason=f"Снята {interaction.user}")
        msg = f"Роль {role.mention} снята с {member.mention}."
    await finish(interaction, msg, ephemeral=False)

@bot.tree.command(name="nick", description="Изменить никнейм участника")
@app_commands.checks.has_permissions(manage_nicknames=True)
async def nick(interaction: discord.Interaction, member: discord.Member, new_nick: str):
    if not hierarchy_ok(interaction, member): return await finish(interaction, "Недостаточно прав по иерархии ролей.")
    await member.edit(nick=new_nick, reason=f"Ник изменён {interaction.user}")
    await finish(interaction, f"Никнейм {member.mention} изменён на **{new_nick}**.", ephemeral=False)

# ---- ERROR HANDLING ----
@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        msg = "У вас недостаточно прав для этой команды."
    elif isinstance(error, app_commands.BotMissingPermissions):
        msg = "Боту не хватает прав. Проверьте разрешения и положение его роли."
    elif isinstance(error, app_commands.CommandOnCooldown):
        msg = "Подождите перед повторным использованием команды."
    elif isinstance(error, app_commands.CheckFailure):
        msg = "Команда недоступна здесь или у вас недостаточно прав."
    else:
        msg = "Не удалось выполнить команду. Проверьте права бота, иерархию ролей и параметры."
        print(f"Ошибка команды: {repr(error)}")
    try: await finish(interaction, msg)
    except discord.HTTPException: pass

if not TOKEN:
    raise RuntimeError("Укажите DISCORD_TOKEN в файле .env")
bot.run(TOKEN)
