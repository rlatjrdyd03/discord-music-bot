import json
import math
import os
from dotenv import load_dotenv

load_dotenv()

import discord
from discord import app_commands
from discord.ext import commands

from database import Database
from music_info import detect_platform, extract_urls, get_music_info

TOKEN = os.getenv("DISCORD_TOKEN", "")
MUSIC_CHANNEL_ID = int(os.getenv("MUSIC_CHANNEL_ID", "0"))

intents = discord.Intents.default()
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)
db = Database()

COLORS = {"YouTube": 0xFF0000, "Spotify": 0x1DB954, "SoundCloud": 0xFF5500}
ICONS = {"YouTube": "🔴", "Spotify": "🟢", "SoundCloud": "🟠"}


# ── 헬퍼 ──────────────────────────────────────────────────────────────────────

def song_embed(song: dict, index: int | None = None) -> discord.Embed:
    tags = json.loads(song["tags"]) if song.get("tags") else []
    color = COLORS.get(song.get("platform", ""), 0x7289DA)
    icon = ICONS.get(song.get("platform", ""), "🎵")

    title = f"{icon} {song.get('title') or 'Unknown'}"
    if index is not None:
        title = f"#{index}  {title}"

    embed = discord.Embed(title=title, url=song["url"], color=color)

    if song.get("artist"):
        embed.add_field(name="아티스트", value=song["artist"], inline=True)
    genre = song.get("genre") or ""
    if genre and genre != "Unknown":
        embed.add_field(name="장르", value=genre, inline=True)
    if song.get("platform"):
        embed.add_field(name="플랫폼", value=song["platform"], inline=True)
    if tags:
        embed.add_field(name="태그", value="  •  ".join(tags[:5]), inline=False)

    embed.set_footer(text=f"ID: {song['id']}  |  추가: {song['added_by']}  |  {song['added_at'][:10]}")
    if song.get("thumbnail"):
        embed.set_thumbnail(url=song["thumbnail"])
    return embed


# ── 이벤트 ────────────────────────────────────────────────────────────────────

@bot.event
async def on_ready():
    print(f"✅ {bot.user} 봇 온라인!")
    synced = await bot.tree.sync()
    print(f"   슬래시 커맨드 {len(synced)}개 동기화 완료")


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    # 지정된 채널만 감지 (0이면 전체)
    if MUSIC_CHANNEL_ID and message.channel.id != MUSIC_CHANNEL_ID:
        await bot.process_commands(message)
        return

    music_urls = [u for u in extract_urls(message.content) if detect_platform(u)]
    for url in music_urls:
        if db.is_duplicate(url):
            await message.reply("⚠️ 이미 저장된 링크예요!", delete_after=6, mention_author=False)
            continue

        async with message.channel.typing():
            info = await get_music_info(url, db=db)

        if not info:
            continue

        added = db.add_song(
            url=url,
            title=info.get("title"),
            artist=info.get("artist"),
            genre=info.get("genre"),
            thumbnail=info.get("thumbnail"),
            platform=info.get("platform"),
            user_id=message.author.id,
            user_name=message.author.display_name,
            tags=info.get("tags", []),
            bpm=info.get("bpm"),
        )
        if not added:
            continue

        icon = ICONS.get(info.get("platform", ""), "🎵")
        embed = discord.Embed(
            title=f"✅ 저장됨  {icon} {info.get('title', 'Unknown')}",
            url=url,
            color=COLORS.get(info.get("platform", ""), 0x7289DA),
        )
        if info.get("artist"):
            embed.add_field(name="아티스트", value=info["artist"], inline=True)
        genre = info.get("genre", "")
        if genre and genre != "Unknown":
            embed.add_field(name="장르", value=genre, inline=True)
        tags = info.get("tags", [])
        if tags:
            embed.add_field(name="태그", value="  •  ".join(tags[:5]), inline=False)
        if info.get("thumbnail"):
            embed.set_thumbnail(url=info["thumbnail"])
        embed.set_footer(text=f"{info.get('platform')}  |  추가: {message.author.display_name}")
        await message.reply(embed=embed, mention_author=False)

    await bot.process_commands(message)


# ── 슬래시 커맨드 ─────────────────────────────────────────────────────────────

@bot.tree.command(name="list", description="저장된 음악 목록 보기")
@app_commands.describe(page="페이지 번호", platform="플랫폼 필터 (YouTube / Spotify / SoundCloud)")
async def cmd_list(interaction: discord.Interaction, page: int = 1, platform: str = ""):
    pf = platform.strip() or None
    total = db.count(pf)
    if total == 0:
        await interaction.response.send_message("저장된 음악이 없어요!", ephemeral=True)
        return

    per_page = 5
    max_page = math.ceil(total / per_page)
    page = max(1, min(page, max_page))
    songs = db.get_songs(limit=per_page, offset=(page - 1) * per_page, platform=pf)

    embeds = [song_embed(s, index=(page - 1) * per_page + i + 1) for i, s in enumerate(songs)]
    header = f"**🎵 음악 목록**"
    if pf:
        header += f"  ({pf})"
    header += f"  —  페이지 {page}/{max_page}  (총 {total}개)"
    await interaction.response.send_message(content=header, embeds=embeds)


@bot.tree.command(name="search", description="제목 / 아티스트 / 장르 / 태그로 음악 검색")
@app_commands.describe(query="검색어")
async def cmd_search(interaction: discord.Interaction, query: str):
    songs = db.search(query)
    if not songs:
        await interaction.response.send_message(f"`{query}` 검색 결과가 없어요!", ephemeral=True)
        return
    embeds = [song_embed(s, index=i + 1) for i, s in enumerate(songs[:5])]
    await interaction.response.send_message(
        content=f"**🔍 \"{query}\" 검색 결과**  ({len(songs)}개, 상위 5개 표시)",
        embeds=embeds,
    )


@bot.tree.command(name="random", description="랜덤 음악 추천")
async def cmd_random(interaction: discord.Interaction):
    song = db.random()
    if not song:
        await interaction.response.send_message("저장된 음악이 없어요!", ephemeral=True)
        return
    embed = song_embed(song)
    embed.title = f"🎲 랜덤 추천  {embed.title}"
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="delete", description="내가 추가한 음악 삭제")
@app_commands.describe(song_id="/list 에서 확인한 음악 ID")
async def cmd_delete(interaction: discord.Interaction, song_id: int):
    ok = db.delete(song_id, interaction.user.id)
    if ok:
        await interaction.response.send_message(f"✅ ID {song_id} 음악을 삭제했어요!", ephemeral=True)
    else:
        await interaction.response.send_message(
            f"❌ 삭제 실패!  ID `{song_id}` 가 없거나 본인이 추가한 음악이 아니에요.",
            ephemeral=True,
        )


@bot.tree.command(name="clear", description="내가 추가한 음악 전체 삭제 / 전체 초기화 (관리자)")
@app_commands.describe(target="my: 내 음악만 삭제 / all: 전체 삭제 (관리자 전용)")
async def cmd_clear(interaction: discord.Interaction, target: str = "my"):
    if target == "all":
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("❌ 전체 초기화는 관리자만 가능해요!", ephemeral=True)
            return
        count = db.clear_all()
        await interaction.response.send_message(f"🗑️ 전체 음악 {count}개를 삭제했어요!", ephemeral=True)
    else:
        count = db.clear_user(interaction.user.id)
        if count > 0:
            await interaction.response.send_message(f"🗑️ 내가 추가한 음악 {count}개를 삭제했어요!", ephemeral=True)
        else:
            await interaction.response.send_message("삭제할 음악이 없어요!", ephemeral=True)


@bot.tree.command(name="stats", description="음악 통계 보기")
async def cmd_stats(interaction: discord.Interaction):
    s = db.stats()
    embed = discord.Embed(title="📊 음악 통계", color=0x7289DA)
    embed.add_field(name="총 저장된 음악", value=f"{s['total']}개", inline=False)

    if s["genres"]:
        lines = "\n".join(f"{i+1}. {g}  ({n}개)" for i, (g, n) in enumerate(s["genres"]))
        embed.add_field(name="인기 장르 TOP 5", value=lines, inline=True)

    if s["platforms"]:
        lines = "\n".join(f"{p}:  {n}개" for p, n in s["platforms"])
        embed.add_field(name="플랫폼별", value=lines, inline=True)

    if s["top_users"]:
        lines = "\n".join(f"{i+1}. {u}  ({n}개)" for i, (u, n) in enumerate(s["top_users"]))
        embed.add_field(name="많이 추가한 유저 TOP 5", value=lines, inline=False)

    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="top", description="최근 추가된 음악 보기")
@app_commands.describe(platform="플랫폼 필터 (YouTube / Spotify / SoundCloud)")
async def cmd_top(interaction: discord.Interaction, platform: str = ""):
    pf = platform.strip() or None
    songs = db.get_songs(limit=5, offset=0, platform=pf)
    if not songs:
        await interaction.response.send_message("저장된 음악이 없어요!", ephemeral=True)
        return
    embeds = [song_embed(s, index=i + 1) for i, s in enumerate(songs)]
    header = "**🏆 최근 추가된 음악 TOP 5**"
    if pf:
        header += f"  ({pf})"
    await interaction.response.send_message(content=header, embeds=embeds)


if __name__ == "__main__":
    if not TOKEN:
        print("❌ .env 파일에 DISCORD_TOKEN 을 설정해주세요!")
    else:
        bot.run(TOKEN)
