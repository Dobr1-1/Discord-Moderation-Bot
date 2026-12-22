import os
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
GUILD_ID = os.getenv("GUILD_ID")

intents = discord.Intents.default()
intents.members = True
intents.message_content = True

class ModerationBot(commands.Bot):
    async def setup_hook(self):
        if GUILD_ID:
            guild = discord.Object(id=int(GUILD_ID))
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()

bot = ModerationBot(command_prefix="!", intents=intents)

@bot.event
async def on_ready():
    print(f"Модерационный бот запущен: {bot.user}")

@bot.tree.command(name="clear", description="Удалить сообщения из канала")
@app_commands.describe(amount="Количество сообщений (от 1 до 100)")
@app_commands.checks.has_permissions(manage_messages=True)
async def clear(interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100]):
    deleted = await interaction.channel.purge(limit=amount)
    await interaction.response.send_message(f"Удалено сообщений: {len(deleted)}", ephemeral=True)

@bot.tree.command(name="kick", description="Исключить участника с сервера")
@app_commands.checks.has_permissions(kick_members=True)
async def kick(interaction: discord.Interaction, member: discord.Member, reason: str = "Причина не указана"):
    if member == interaction.user:
        return await interaction.response.send_message("Нельзя исключить самого себя.", ephemeral=True)
    await member.kick(reason=f"{interaction.user}: {reason}")
    await interaction.response.send_message(f"Участник {member.mention} исключён. Причина: {reason}")

@bot.tree.command(name="ban", description="Заблокировать участника")
@app_commands.checks.has_permissions(ban_members=True)
async def ban(interaction: discord.Interaction, member: discord.Member, reason: str = "Причина не указана"):
    if member == interaction.user:
        return await interaction.response.send_message("Нельзя заблокировать самого себя.", ephemeral=True)
    await member.ban(reason=f"{interaction.user}: {reason}")
    await interaction.response.send_message(f"Участник {member} заблокирован. Причина: {reason}")

@bot.tree.command(name="timeout", description="Выдать тайм-аут участнику")
@app_commands.checks.has_permissions(moderate_members=True)
@app_commands.describe(minutes="Длительность в минутах, от 1 до 10080")
async def timeout(interaction: discord.Interaction, member: discord.Member,
                  minutes: app_commands.Range[int, 1, 10080], reason: str = "Причина не указана"):
    from datetime import timedelta
    await member.timeout(timedelta(minutes=minutes), reason=f"{interaction.user}: {reason}")
    await interaction.response.send_message(
        f"{member.mention} получил тайм-аут на {minutes} мин. Причина: {reason}"
    )

@bot.tree.command(name="warn", description="Выдать предупреждение участнику")
@app_commands.checks.has_permissions(moderate_members=True)
async def warn(interaction: discord.Interaction, member: discord.Member, reason: str = "Причина не указана"):
    try:
        await member.send(f"Вы получили предупреждение на сервере **{interaction.guild.name}**. Причина: {reason}")
        dm = " Уведомление отправлено в личные сообщения."
    except discord.Forbidden:
        dm = " Не удалось отправить личное сообщение."
    await interaction.response.send_message(f"{member.mention} предупреждён. Причина: {reason}.{dm}")

@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        msg = "У вас недостаточно прав для этой команды."
    elif isinstance(error, app_commands.CommandOnCooldown):
        msg = "Подождите перед повторным использованием команды."
    else:
        msg = "Не удалось выполнить команду. Проверьте права бота и иерархию ролей."
        print(f"Ошибка команды: {error}")
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)

if not TOKEN:
    raise RuntimeError("Укажите DISCORD_TOKEN в файле .env")
bot.run(TOKEN)
