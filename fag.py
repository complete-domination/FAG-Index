import os
import asyncio
import logging
from typing import Optional, Tuple

import aiohttp
import discord

# ---------- Config ----------
TOKEN = os.environ.get("TOKEN")
GUILD_ID_RAW = os.environ.get("GUILD_ID")  # optional; if unset, updates all guilds
INTERVAL_SECONDS = int(os.environ.get("INTERVAL_SECONDS", "120"))  # update cadence (sec)

if not TOKEN:
    raise SystemExit("Missing env var TOKEN")

GUILD_ID: Optional[int] = None
if GUILD_ID_RAW:
    cleaned = GUILD_ID_RAW.strip()
    if cleaned.isdigit():
        GUILD_ID = int(cleaned)
    else:
        print("Warning: GUILD_ID is not a pure integer; ignoring and updating all guilds.")

API_URL = "https://api.alternative.me/fng/?limit=2&format=json"  # current + previous

# ---------- Logging ----------
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("fgi-bot")

# ---------- Discord client ----------
intents = discord.Intents.default()
intents.guilds = True
intents.members = True  # enable "Server Members Intent" in Dev Portal
client = discord.Client(intents=intents)

_http_session: Optional[aiohttp.ClientSession] = None
update_task: Optional[asyncio.Task] = None


# ---------- Data fetch ----------
async def fetch_fgi(session: aiohttp.ClientSession) -> Tuple[int, int, str]:
    """
    Get current Fear & Greed Index, yesterday's, and the current classification label.
    Returns: (current_value, delta_points_vs_yesterday, label)
    """
    timeout = aiohttp.ClientTimeout(total=12)
    headers = {"User-Agent": "Mozilla/5.0"}
    async with session.get(API_URL, headers=headers, timeout=timeout) as r:
        if r.status != 200:
            txt = (await r.text())[:200]
            raise RuntimeError(f"FGI HTTP {r.status} body={txt!r}")
        data = await r.json()
        arr = data.get("data", [])
        if len(arr) == 0:
            raise RuntimeError("FGI response missing data")
        cur = arr[0]
        cur_val = int(cur.get("value", 0))
        label = str(cur.get("value_classification", ""))
        # If we have a previous value, compute delta, else 0
        prev_val = int(arr[1]["value"]) if len(arr) > 1 and "value" in arr[1] else cur_val
        delta = cur_val - prev_val
        return cur_val, delta, label


async def get_self_member(guild: discord.Guild) -> Optional[discord.Member]:
    me = getattr(guild, "me", None)
    if isinstance(me, discord.Member):
        return me
    m = guild.get_member(client.user.id)
    if isinstance(m, discord.Member):
        return m
    try:
        return await guild.fetch_member(client.user.id)
    except discord.HTTPException as e:
        log.warning(f"[{guild.name}] fetch_member failed: {e}")
        return None


async def update_guild(guild: discord.Guild):
    me = await get_self_member(guild)
    if not me:
        log.info(f"[{guild.name}] Could not obtain bot Member; skipping.")
        return

    perms = me.guild_permissions
    can_edit_nick = perms.change_nickname or perms.manage_nicknames

    try:
        assert _http_session is not None, "HTTP session not initialized"
        cur, delta, label = await fetch_fgi(_http_session)
    except Exception as e:
        log.error(f"[{guild.name}] FGI fetch failed: {e}")
        try:
            await client.change_presence(activity=discord.Game(name="FGI error"))
        except Exception:
            pass
        return

    emoji = "🟢" if delta >= 0 else "🔴"

    # Nickname: "72 🟢" (no extra text)
    nickname = f"{cur} {emoji}"
    if len(nickname) > 32:
        nickname = nickname[:32]

    if can_edit_nick:
        try:
            await me.edit(nick=nickname, reason="Auto Crypto FGI update (alternative.me)")
        except discord.Forbidden:
            log.info(f"[{guild.name}] Forbidden by role hierarchy; cannot change nickname.")
        except discord.HTTPException as e:
            log.warning(f"[{guild.name}] HTTP error updating nick: {e}")
    else:
        log.info(f"[{guild.name}] Missing permission: Change Nickname/Manage Nicknames.")

    # Presence: "FGI 24h +5 (Greed)"
    try:
        await client.change_presence(activity=discord.Game(name=f"FGI 24h {delta:+d} ({label})"))
    except Exception as e:
        log.debug(f"[{guild.name}] Could not set presence: {e}")

    log.info(f"[{guild.name}] FGI → Nick: {nickname if can_edit_nick else '(unchanged)'} | 24h {delta:+d} ({label})")


# ---------- Loop ----------
async def updater_loop():
    await client.wait_until_ready()
    log.info(f"Updater loop started. Target: {'all guilds' if not GUILD_ID else GUILD_ID}")

    # one shared HTTP session
    global _http_session
    if _http_session is None or _http_session.closed:
        _http_session = aiohttp.ClientSession()

    while not client.is_closed():
        try:
            if GUILD_ID:
                g = client.get_guild(GUILD_ID)
                targets = [g] if g else []
                if not g:
                    log.info("Configured GUILD_ID not found yet. Is the bot in that server?")
            else:
                targets = list(client.guilds)

            if not targets:
                log.info("No guilds to update yet.")
            else:
                await asyncio.gather(*(update_guild(g) for g in targets))

        except Exception as e:
            log.error(f"Updater loop error: {e}")

        await asyncio.sleep(INTERVAL_SECONDS)


@client.event
async def on_ready():
    global update_task
    log.info(f"Logged in as {client.user} in {len(client.guilds)} guild(s).")
    if update_task is None or update_task.done():
        update_task = asyncio.create_task(updater_loop())


if __name__ == "__main__":
    client.run(TOKEN)
