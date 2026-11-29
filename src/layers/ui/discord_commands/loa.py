# Settings import
import settings

# Standard
import logging
from datetime import datetime, date, timedelta, timezone
from typing import Optional

# Community
import discord
from discord.ext import commands
from discord import app_commands as app_cmd

# Custom
import src.layers.business.checks as checks
from src.layers.business.bl_wrapper import BusinessLayerWrapper
from src.layers.business.extra_functions import (
    interaction_reply,
    msgbox_confirm,
    parse_iso_date,
)
from src.layers.storage import models

log = logging.getLogger("lpd-officer-monitor")

LOA_DATE_FORMAT = "%Y-%m-%d"


async def build_loa_embed(
    date_start: date,
    date_end: date,
    reason: str,
    owner: discord.abc.Snowflake | None,
    description: str | None,
    color=discord.Color.light_grey,
) -> discord.Embed:
    if owner:
        try:
            officer = await models.Officer.objects.get(id=owner)
        except:
            log.exception("officer isn't real created an LOA???")
            raise
        embed = discord.Embed(
            title=f"<@{owner}>",
            description=description,
            color=color,
        )
        embed.add_field(
            name="Vrchat name",
            value=f"`{officer.vrchat_name}`",
        )
    else:
        embed = discord.Embed(
            title="Leave of Absence",
            description=description,
            color=color,
        )
    embed.add_field(
        name="Start date", value=date_start.strftime(LOA_DATE_FORMAT), inline=True
    )
    embed.add_field(
        name="End date", value=date_end.strftime(LOA_DATE_FORMAT), inline=True
    )
    if reason:
        embed.add_field(name="Reason", value=reason[:1024], inline=False)
    return embed


class LoaForm(discord.ui.Modal, title="Leave of Absence request"):
    description = discord.ui.Label(
        text="You do not have any valid LOA.\nFill this form if you want to create one"
    )
    start_date = discord.ui.TextInput(
        label="Start date (YYYY-MM-DD)",
        placeholder=datetime.now(timezone.utc).isoformat().split("T")[0],
        max_length=10,
    )
    end_date = discord.ui.TextInput(
        label="End date (YYYY-MM-DD)",
        placeholder=(datetime.now(timezone.utc) + timedelta(weeks=6))
        .isoformat()
        .split("T")[0],
        max_length=10,
    )
    reason = discord.ui.TextInput(
        label="Reason",
        placeholder="Provide a general explaination without any personnal details",
        style=discord.TextStyle.paragraph,
        max_length=500,
    )

    def __init__(self, cog: "LeaveOfAbsence"):
        super().__init__()
        self.cog = cog

    async def parse_date(
        self,
        interaction: discord.Interaction,
        text: str,
        context: str,
    ) -> date | None:
        try:
            date = parse_iso_date(text)
        except ValueError as e:
            await interaction_reply(
                interaction,
                f":red_circle: Invalid {context}, please use the ISO format YYYY-MM-DD (example: 2025-07-21).\nError: {e}",
                ephemeral=True,
            )
            return
        return date

    async def on_submit(self, interaction: discord.Interaction):
        date_start = await self.parse_date(
            interaction, self.start_date.value.strip(), "start date"
        )
        date_end = await self.parse_date(
            interaction, self.end_date.value.strip(), "end date"
        )
        if not date_start or not date_end:
            return

        duration = (date_end - date_start).days
        today = date.today()
        if duration < settings.LOA_MIN_DAYS:
            await interaction_reply(
                interaction,
                ":red_circle: Leaves of Absence minimum is 3. You do not need to create one.",
                ephemeral=True,
            )
            return
        if duration > settings.LOA_MAX_DAYS:
            await interaction_reply(
                interaction,
                ":red_circle: Leaves of Absence are limited to 12 weeks. For longer times, please contact a White Shirt.",
                ephemeral=True,
            )
            return
        if date_end < today:
            await interaction_reply(
                interaction,
                ":red_circle: The leave of absence you supplied has already expired.",
                ephemeral=True,
            )
            return

        await self.cog.bl_wrapper.loa_bl.save_loa(
            interaction.user.id,
            date_start,
            date_end,
            interaction.id,
            interaction.channel_id,
            self.reason.value.strip(),
        )
        await interaction_reply(
            interaction,
            embed=await build_loa_embed(
                date_start,
                date_end,
                self.reason.value.strip(),
                description=":white_check_mark: Your leave of absence has been registered.",
            ),
            ephemeral=True,
        )


class LoaDisplayView(discord.ui.View):
    def __init__(self, cog: "LeaveOfAbsence", user_id: int, timeout: float = 180):
        super().__init__(timeout=timeout)
        self.cog = cog
        self.user_id = user_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "This is not your leave of absence menu.", ephemeral=True
            )
            return False
        return True

    @discord.ui.button(label="Remove LOA", style=discord.ButtonStyle.danger)
    async def remove(self, interaction: discord.Interaction, button: discord.ui.Button):
        entry = await self.cog.get_active_loa(self.user_id)
        if entry is None:
            await interaction.response.edit_message(
                content="You don't have an ongoing leave of absence anymore.",
                embed=None,
                view=None,
            )
            return

        confirmed = await msgbox_confirm(
            interaction,
            f"Remove your leave of absence ({entry.start.strftime(LOA_DATE_FORMAT)} - {entry.end.strftime(LOA_DATE_FORMAT)})?\n"
            "You do not need to delete your LOA to patrol.\nPatrolled time during LOA counts as normal.",
            ephemeral=True,
        )
        if confirmed is not True:
            return

        # TODO remove from DB using business
        await interaction.edit_original_response(
            content="Your leave of absence has been removed.",
            embed=None,
            view=None,
        )


class LeaveOfAbsence(commands.Cog):
    def __init__(self, bot):
        self.bl_wrapper: BusinessLayerWrapper = bot.bl_wrapper
        self.bot = bot
        self.color = discord.Color.red()

    @checks.is_general_bot_channel(True)
    @checks.is_officer(True)
    @app_cmd.command(
        name="loa",
        description="Manage your Leave of Absence",
        extras={"no_defer": True},  # it breaks the modal
    )
    @app_cmd.guilds(discord.Object(id=settings.SERVER_ID))
    @app_cmd.default_permissions(administrator=True)
    async def loa(self, interac: discord.Interaction):
        entry = await self.bl_wrapper.loa_bl.get_active_loa(interac.user.id)
        if entry is not None:
            embed = await build_loa_embed(entry.start, entry.end, "*Private*")
            await interaction_reply(
                interac,
                embed=embed,
                view=LoaDisplayView(self, interac.user.id),
                ephemeral=True,
            )
            return

        await interac.response.send_modal(LoaForm(self))


async def setup(bot):
    await bot.add_cog(LeaveOfAbsence(bot))
