# Standard Library Imports
import asyncio
import logging
import os
import sys
import time
import traceback
import signal

# need python 3.10 for match instruction
assert (
    sys.version_info.major == 3 and sys.version_info.minor >= 10
), f"need python 3.10.x or up. got {sys.version.split(' ')[0] }"

# Community Library Imports
import discord

assert discord.__version__.startswith(
    "2."
), f"Discord.py wrong version, got {discord.__version__}, expected 2.x"
import nest_asyncio
from discord.ext import commands
import aiohttp.client_exceptions

# Custom Library Imports
import settings
from src.layers import business as bl
import src.layers.business.bl_wrapper as bl_wrapper_module
from src.layers.ui.discord_commands import setup as setup_discord_commands

# from src.layers.ui.server.web_manager import WebManager
from src.extra_logging import (
    DiscordLoggingHandler,
    CustomFormatter,
    DiscordDebugFilter,
    DiscordResumeFilter,
    ExternalFilter,
    DiscordRateLimitFilter,
)
from src.layers.storage.models import database
from src.layers.business.extra_functions import interaction_reply

nest_asyncio.apply()


def setup_logger():
    log = logging.getLogger()
    log.propagate = False
    log.setLevel(logging.DEBUG)
    log_folder = os.path.dirname(settings.LOG_FILE_PATH)
    if not os.path.isdir(log_folder):
        os.makedirs(log_folder)

    formatter = CustomFormatter(
        "%(asctime)s %(levelname).1s %(module)-16s| %(message)s",
        datefmt="%Y/%m/%d %H:%M:%S",
    )
    formatter_no_date = CustomFormatter(
        "%(levelname).1s|%(module)-16s| %(message)s",
    )
    sh = logging.StreamHandler()
    sh.addFilter(DiscordDebugFilter())
    sh.addFilter(DiscordResumeFilter())
    dh = DiscordLoggingHandler(webhook=settings.LOGGING_WEBHOOK)
    dh.addFilter(ExternalFilter(logging.INFO, logging.WARNING))
    dh.addFilter(DiscordRateLimitFilter())
    if settings.CONFIG_LOADED == "dev":
        sh.setFormatter(formatter)
    else:
        sh.setFormatter(formatter_no_date)  # syslog already prepend date
        sh.addFilter(ExternalFilter(logging.INFO))
    dh.setFormatter(formatter)
    log.addHandler(sh)
    log.addHandler(dh)
    fh = None
    if os.environ.get("LPD_OFFICER_MONITOR_DOCKER"):
        fh = logging.handlers.RotatingFileHandler(
            settings.LOG_FILE_PATH,
            encoding="utf-8",
            maxBytes=50 * 1024 * 1024,
            backupCount=20,
        )
    else:
        fh = logging.handlers.WatchedFileHandler(
            settings.LOG_FILE_PATH,
            encoding="utf-8",
        )
    fh.setFormatter(formatter)
    fh.addFilter(DiscordDebugFilter())
    fh.addFilter(DiscordResumeFilter())
    fh.addFilter(ExternalFilter(logging.DEBUG))
    log.addHandler(fh)

    return log


async def start_webmanager(bot, log):
    return
    log.debug(f"Starting WebManager...")
    web_manager = await WebManager.configure(
        bot,
        host=settings.WEB_MANAGER_HOST,
        port=settings.WEB_MANAGER_PORT,
        id=settings.CLIENT_ID,
        secret=settings.CLIENT_SECRET,
        token=settings.DISCORD_TOKEN,
        callback=settings.CALLBACK_URL,
        certfile=settings.CERTFILE,
        keyfile=settings.KEYFILE,
        _run_insecure=False,
    )
    await web_manager.start()


async def tree_on_error(
    interaction: discord.Interaction, error: discord.app_commands.AppCommandError
):
    log = logging.getLogger("lpd-officer-monitor")
    if isinstance(error, discord.app_commands.CheckFailure):
        ##check interaction for responce type
        for check in interaction.command.checks:
            try:
                r: bool = await discord.utils.maybe_coroutine(check, interaction)
            except BaseException as err:
                log.exception(
                    f"tree_error chk `{interaction.command.name}` u={interaction.user.id} c={interaction.channel_id}\n{err}"
                )
                if settings.CONFIG_LOADED == "dev":
                    await interaction_reply(
                        interaction,
                        f"🛠️dev :red_circle:check failed!!! {err}",
                        ephemeral=True,
                    )
                else:
                    await interaction_reply(
                        interaction,
                        f":red_circle: Unauthrorized Command or wrong channel",
                        ephemeral=True,
                    )
                return
            if not r:
                if settings.CONFIG_LOADED == "dev":
                    await interaction_reply(
                        interaction,
                        f"🛠️dev :red_circle:check denied: {check.__qualname__}",
                        ephemeral=True,
                    )
                else:
                    await interaction_reply(
                        interaction,
                        f":red_circle: Unauthrorized Command or wrong channel",
                        ephemeral=True,
                    )
                if settings.LOG_PERMISSION_DENIED_ENABLE:
                    log.log(
                        settings.LOG_PERMISSION_DENIED_LEVEL,
                        f"perm chk deny u={interaction.user.id} c={interaction.channel_id} {check.__qualname__}",
                    )
                return
    if isinstance(error, discord.app_commands.CommandInvokeError):
        log.error(str(error.original))
        traceback.print_exception(
            type(error.original), error.original, error.original.__traceback__
        )
    else:
        log.error(
            f"cmd tree unk err `{interaction.command.name}` u={interaction.user.id} c={interaction.channel_id}\n{error}"
        )

    await interaction_reply(
        interaction, f":red_circle: Internal error :red_circle:", ephemeral=True
    )


async def tree_interaction_check(interaction: discord.Interaction):
    if interaction.command and interaction.command.extras.get("no_defer"):
        # it breaks modals so we sometimes need to disable it
        pass
    else:
        # VM production is slow sometimes
        # always reply with "loading"
        await interaction.response.defer(ephemeral=False, thinking=True)
    return True  # accept all interaction


def main():
    ##############################
    ### Setup Global Variables ###
    ##############################

    loop = asyncio.get_event_loop()
    nest_asyncio.apply()

    intents = discord.Intents.default()
    intents.members = True  # Privileged,approved in production
    intents.presences = False
    intents.voice_states = True
    intents.messages = True
    intents.message_content = (
        settings.DISCORDAPI_INTENT_PRIVILIGED_CONTENTMSG
    )  # Privileged,not approved in production

    bot = commands.Bot(
        command_prefix=(
            settings.BOT_PREFIX
            if settings.DISCORDAPI_INTENT_PRIVILIGED_CONTENTMSG
            else commands.when_mentioned
        ),
        intents=intents,
    )
    bot.remove_command("help")

    bot.has_been_started = False
    bot.everything_ready = False

    bot.tree.on_error = tree_on_error
    bot.tree.interaction_check = tree_interaction_check

    #####################
    ### Setup logging ###
    #####################

    start = time.time()
    try:
        log = setup_logger()
    except aiohttp.client_exceptions.ClientConnectorError as ex:
        tries = 4
        while tries > 0:
            if (time.time() - start) < 4:
                loop.run_until_complete(asyncio.sleep(4 * (4 - tries)))
            start = time.time()
            try:
                log = setup_logger()
            except aiohttp.client_exceptions.ClientConnectorError as ex:
                tries -= 1
                logging.error(
                    f"{type(ex)} : {ex}\nError connecting to Discord, remaining tries: {tries}"
                )
                log = None
            except BaseException as ex:
                logging.exception("setup logging while first attempt recovery")
                sys.exit(1)
            else:
                break
        if not log:
            sys.exit(1)
    except BaseException as ex:
        if type(ex).__module__.startswith("aiohttp"):
            logging.error(f"setup logging, {type(ex)}:{ex}")
        else:
            logging.exception("setup logging")
        sys.exit(1)

    ##################################
    ### Start the different layers ###
    ##################################

    # Database
    # Make sure the database is started when we start everything else
    if not database.is_connected:
        tries = 4
        while tries > 0:
            try:
                loop.run_until_complete(database.connect())
            except Exception as ex:
                log.error(
                    f"{type(ex)} : {ex}\nError connecting to database, remaining tries: {tries}"
                )
                # time.sleep(2)
                loop.run_until_complete(asyncio.sleep(4 * (4 - tries)))
                tries -= 1
            else:
                break
        if not database.is_connected:
            log.error("Failed to connect to database, shutting down")
            loop.run_until_complete(asyncio.sleep(2))
            # this gives enough time for webhook to run and log to discord
            loop.call_soon_threadsafe(loop.stop)
            sys.exit(1)

    # UI Layers
    bl_wrapper = bl_wrapper_module.create(bot)
    loop.run_until_complete(setup_discord_commands(bot, bl_wrapper))
    loop.create_task(start_webmanager(bot, log))

    ############################
    ### Global events/checks ###
    ############################

    @bot.check
    def dms_not_supported(ctx):
        if ctx.guild is None:
            log.debug(f"{ctx.author} tried to DM me in {ctx.channel}")
            raise commands.NoPrivateMessage(
                "This bot does not support direct messages. Please use a server channel instead."
            )
        else:
            return True

    @bot.event
    async def on_ready():
        log.debug(f"{'Logged in as':<18}: {bot.user.name}")
        log.debug(f"{'Loaded settings':<18}: {settings.CONFIG_LOADED}")

        bot.guild = bot.get_guild(settings.SERVER_ID)
        if bot.guild:
            log.debug(f"{'Server name':<18}: {bot.guild.name}")
            log.debug(f"{'Server ID':<18}: {bot.guild.id}")
        else:
            if settings.CLIENT_ID == 0:
                log.error("CLIENT_ID not defined, cannot generate invite link")
            else:
                invite_url = discord.utils.oauth_url(
                    settings.CLIENT_ID,
                    permissions=discord.Permissions(
                        permissions=settings.DISCORD_PERMISSION
                    ),
                )
                log.warning(f"bot invite url {invite_url}")
            await bot.cogs["Programming"].bl_wrapper.p.clean_shutdown(
                location="internal",
                shutdown_by="server lookup",
                exit_code=69,  # EX_UNAVAILABLE
            )

        if bot.has_been_started:
            await bot.cogs["Programming"].bl_wrapper.p.clean_shutdown(
                location="internal", shutdown_by="automatic recovery"
            )

        # This should be the last line in this function
        bot.has_been_started = True

    @bot.event
    async def on_message(message: discord.Message) -> None:
        # Only process commands that are in a command channel
        if message.channel.id in settings.ALLOWED_COMMAND_CHANNELS:
            if not bot.intents.message_content and len(message.content) == 0:
                if settings.CONFIG_LOADED == "dev":
                    log.debug("text command won't work")
                # msg = await message.fetch() #doesn't work
                return
            # process will discard bot messages
            await bot.process_commands(message)

    @bot.event
    async def on_command_error(ctx: discord.ext.commands.Context, exception):
        exception_string = str(exception).replace(
            "raised an exception", "encountered a problem"
        )

        if isinstance(exception, discord.ext.commands.errors.CheckFailure):
            if isinstance(exception, discord.ext.commands.CheckAnyFailure):
                if settings.CONFIG_LOADED == "dev":
                    ctx.send(f"🛠️dev check any denied", ephemeral=True)
                else:
                    await ctx.send(
                        ":red_circle: Unauthrorized Command or wrong channel"
                    )
                if settings.LOG_PERMISSION_DENIED_ENABLE:
                    log.log(
                        settings.LOG_PERMISSION_DENIED_LEVEL,
                        f"perm chkany deny u={ctx.author.id} c={ctx.channel.id} {ctx.command.name}",
                    )
                return
            for chk in ctx.command.checks:
                try:
                    r = await discord.utils.maybe_coroutine(chk, ctx)
                except (commands.CheckFailure, commands.CheckAnyFailure) as e:
                    r = False
                except:
                    import traceback

                    print("".join(traceback.format_exc()))
                    r = False
                if not r:
                    if settings.CONFIG_LOADED == "dev":
                        await ctx.send(
                            f"🛠️dev check deny: {getattr(chk,'__qualname__')}",
                            ephemeral=True,
                        )
                    else:
                        await ctx.send(
                            ":red_circle: Unauthrorized Command or wrong channel"
                        )
                    if settings.LOG_PERMISSION_DENIED_ENABLE:
                        log.log(
                            settings.LOG_PERMISSION_DENIED_LEVEL,
                            f"perm chkany deny u={ctx.author.id} c={ctx.channel.id} {ctx.command.name}",
                        )
                    return
            if settings.CONFIG_LOADED == "dev":
                await ctx.send(f"🛠️dev check failed: unknown", ephemeral=True)
            else:
                await ctx.send(":red_circle: Unauthrorized Command or wrong channel")
            log.error(
                f"u={ctx.author.id} `{ctx.invoked_with}` unknown CheckFailure {exception_string}"
            )
            return

        if isinstance(exception, discord.ext.commands.errors.CommandNotFound):
            await ctx.send(":red_circle: Command not found")
            log.debug(
                f"cmd404 u={ctx.author.id} c={ctx.channel.id} i={ctx.invoked_with} {exception_string}"
            )
            return

        try:
            if settings.CONFIG_LOADED == "dev":
                await ctx.send("🛠️dev :red_circle: Error " + exception_string)
            else:
                await ctx.send(":red_circle: Internal error :red_circle:")
        except discord.Forbidden:
            bot.get_channel(settings.ERROR_LOG_CHANNEL).send(
                f"**{ctx.author}**, I'm not allowed to send messages in {ctx.channel}**"
            )
            pass

        # Skip logging the exception if the user just messed up the input to a command
        if exception_string.find("encountered a problem") != -1:
            log.log(logging.ERROR, exception_string, exc_info=exception)
        else:
            if (
                isinstance(exception, discord.ext.commands.errors.CommandNotFound)
                or not ctx.command
                or not ctx.command.name
            ):
                log.error(
                    f"cmdErr u={ctx.author.id} c={ctx.channel.id} i={ctx.invoked_with} {exception_string}"
                )
            else:
                log.error(
                    f"cmdErr u={ctx.author.id} c={ctx.channel.id} n={ctx.command.name} {exception_string}"
                )

    @bot.event
    async def on_error(event, *args, **kwargs):
        log.exception(f'Error encountered in event "{event}"')
        # TODO: maybe shutdown on `pymysql.err.OperationalError: (2003, "Can't connect to MySQL server`
        # no idea if the same exception can happen for other reason,

    #####################
    ### Start the bot ###
    #####################

    async def runner():
        try:
            await bot.start(settings.DISCORD_TOKEN)
        finally:
            if not bot.is_closed():
                await bot.close()

    def raise_graceful_exit(sig, *args):
        log.info(f"EXIT signal {sig}")
        raise KeyboardInterrupt()

    signal.signal(signal.SIGINT, raise_graceful_exit)
    signal.signal(signal.SIGTERM, raise_graceful_exit)
    if hasattr(signal, "SIGHUP"):  # only in linux
        signal.signal(signal.SIGHUP, raise_graceful_exit)

    future = asyncio.ensure_future(runner(), loop=loop)
    try:
        # Make sure we don't silently drop errors
        loop.run_until_complete(future)
    except KeyboardInterrupt:
        loop.run_until_complete(
            bot.cogs["Programming"].bl_wrapper.p.clean_shutdown()
        )  # this is ugly or it's a global var ...
