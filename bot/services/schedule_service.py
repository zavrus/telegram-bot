from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta, timezone
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.config import Settings
from bot.database import Database
from bot.i18n import t
from bot.services.topics_service import ServiceTopicsManager
from bot.utils import escape_html

if TYPE_CHECKING:
    from bot.catalog import Catalog
    from bot.services.backup_service import BackupService
    from bot.services.novaposhta_service import NovaPoshtaClient
    from bot.services.order_service import OrderService


def parse_clock_time(spec: str, default: time = time(3, 0)) -> time:
    try:
        hh, mm = (int(x) for x in spec.strip().split(":"))
        return time(hh, mm)
    except (ValueError, AttributeError):
        return default

logger = logging.getLogger(__name__)


def parse_work_hours(spec: str) -> tuple[time, time]:
    """Parse '09:00-19:00' into (time(9, 0), time(19, 0))."""
    parts = spec.strip().split("-")
    if len(parts) != 2:
        return time(9, 0), time(19, 0)
    try:
        sh, sm = (int(x) for x in parts[0].strip().split(":"))
        eh, em = (int(x) for x in parts[1].strip().split(":"))
        return time(sh, sm), time(eh, em)
    except ValueError:
        return time(9, 0), time(19, 0)


def parse_work_days(spec: str) -> frozenset[int]:
    """
    Parse ISO weekday spec (1=Monday .. 7=Sunday), e.g. '1-5' or '1,2,3,4,5,6'.
    """
    result: set[int] = set()
    for chunk in spec.split(","):
        item = chunk.strip()
        if not item:
            continue
        if "-" in item:
            bounds = item.split("-", 1)
            try:
                start_d, end_d = int(bounds[0].strip()), int(bounds[1].strip())
                for d in range(start_d, end_d + 1):
                    if 1 <= d <= 7:
                        result.add(d)
            except ValueError:
                continue
        else:
            try:
                d = int(item)
                if 1 <= d <= 7:
                    result.add(d)
            except ValueError:
                continue
    return frozenset(result) if result else frozenset({1, 2, 3, 4, 5})


class WorkSchedule:
    """Working hours & working-minute calculator in the configured timezone."""

    def __init__(self, work_hours: str, work_days: str, tz_name: str) -> None:
        self.start_time, self.end_time = parse_work_hours(work_hours)
        self.work_days = parse_work_days(work_days)
        self.tz = ZoneInfo(tz_name)

    @property
    def start_time_display(self) -> str:
        return f"{self.start_time.hour}:{self.start_time.minute:02d}"

    def is_working_time(self, dt_utc: datetime | None = None) -> bool:
        now_utc = dt_utc or datetime.now(timezone.utc)
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        local = now_utc.astimezone(self.tz)
        if local.isoweekday() not in self.work_days:
            return False
        local_t = local.time().replace(tzinfo=None)
        return self.start_time <= local_t < self.end_time

    def working_minutes_between(self, start_utc: datetime, end_utc: datetime) -> int:
        """Compute total elapsed working minutes between two UTC timestamps."""
        if start_utc.tzinfo is None:
            start_utc = start_utc.replace(tzinfo=timezone.utc)
        if end_utc.tzinfo is None:
            end_utc = end_utc.replace(tzinfo=timezone.utc)
        if end_utc <= start_utc:
            return 0

        local_start = start_utc.astimezone(self.tz)
        local_end = end_utc.astimezone(self.tz)

        total_seconds = 0.0
        cur_date = local_start.date()
        end_date = local_end.date()

        while cur_date <= end_date:
            if cur_date.isoweekday() in self.work_days:
                win_start = datetime.combine(cur_date, self.start_time, tzinfo=self.tz)
                win_end = datetime.combine(cur_date, self.end_time, tzinfo=self.tz)
                seg_start = max(local_start, win_start)
                seg_end = min(local_end, win_end)
                if seg_end > seg_start:
                    total_seconds += (seg_end - seg_start).total_seconds()
            cur_date += timedelta(days=1)

        return int(total_seconds // 60)


class ScheduleService:
    """
    Handles off-hours auto-replies (max once per 6 hours per user) and
    in-process background SLA reminders to 🔔 Нові during working hours.
    """

    def __init__(
        self,
        db: Database,
        settings: Settings,
        topics_service: ServiceTopicsManager,
        *,
        np_client: NovaPoshtaClient | None = None,
        order_service: OrderService | None = None,
        backup_service: BackupService | None = None,
        catalog: Catalog | None = None,
        offhours_cooldown_hours: int = 6,
        sla_check_interval_seconds: int = 60,
    ) -> None:
        self.db = db
        self.settings = settings
        self.topics_service = topics_service
        self.np_client = np_client
        self.order_service = order_service
        self.backup_service = backup_service
        self.catalog = catalog
        self.schedule = WorkSchedule(
            work_hours=settings.work_hours,
            work_days=settings.work_days,
            tz_name=settings.timezone,
        )
        self._backup_time = parse_clock_time(settings.backup_time, default=time(3, 0))
        self._offhours_cooldown = timedelta(hours=offhours_cooldown_hours)
        self._sla_interval = sla_check_interval_seconds
        self._np_interval = timedelta(hours=max(1, settings.np_tracking_interval_hours))
        self._task: asyncio.Task[None] | None = None

    def is_working_time(self, now_utc: datetime | None = None) -> bool:
        return self.schedule.is_working_time(now_utc)

    async def should_send_offhours_reply(
        self,
        user_id: int,
        *,
        now_utc: datetime | None = None,
    ) -> bool:
        now = now_utc or datetime.now(timezone.utc)
        if self.schedule.is_working_time(now):
            return False

        profile = await self.db.get_user(user_id)
        if profile is None or not profile.last_offhours_reply_at:
            return True

        try:
            last = datetime.fromisoformat(profile.last_offhours_reply_at)
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
        except ValueError:
            return True

        return (now - last) >= self._offhours_cooldown

    async def maybe_send_offhours_reply(
        self,
        bot: Bot,
        user_id: int,
        *,
        now_utc: datetime | None = None,
    ) -> bool:
        now = now_utc or datetime.now(timezone.utc)
        if not await self.should_send_offhours_reply(user_id, now_utc=now):
            return False

        try:
            await bot.send_message(
                chat_id=user_id,
                text=t("offhours.reply", start_time=self.schedule.start_time_display),
            )
            await self.db.update_last_offhours_reply(user_id, ts_iso=now.isoformat(timespec="seconds"))
            return True
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not send off-hours reply to user %s: %s", user_id, exc)
            return False

    async def check_sla_once(
        self,
        bot: Bot,
        *,
        now_utc: datetime | None = None,
    ) -> int:
        """
        Check all unanswered new tickets during working hours and send ONE SLA reminder
        per ticket into 🔔 Нові once elapsed working time reaches SLA_MINUTES.
        Returns number of reminders sent.
        """
        now = now_utc or datetime.now(timezone.utc)
        if self.settings.sla_minutes <= 0 or not self.schedule.is_working_time(now):
            return 0

        pending = await self.db.get_tickets_pending_sla()
        notified = 0
        for ticket in pending:
            if not ticket.last_user_message_at:
                continue
            try:
                started = datetime.fromisoformat(ticket.last_user_message_at)
            except ValueError:
                continue

            elapsed_min = self.schedule.working_minutes_between(started, now)
            if elapsed_min >= self.settings.sla_minutes:
                await self.topics_service.notify_sla(
                    bot,
                    ticket=ticket,
                    minutes=elapsed_min,
                )
                await self.db.mark_ticket_sla_notified(ticket.user_id)
                notified += 1

        return notified

    async def check_novaposhta_tracking_once(
        self,
        bot: Bot,
        *,
        now_utc: datetime | None = None,
        force: bool = False,
    ) -> int:
        """
        Poll Nova Poshta TTN statuses at most once every `np_tracking_interval_hours` (default 3h).
        Automatically transitions delivered orders to 'delivered'.
        Returns count of orders auto-marked as delivered.
        """
        if (
            self.settings.region != "ua"
            or self.np_client is None
            or self.order_service is None
            or not self.np_client.is_configured
        ):
            return 0

        now = now_utc or datetime.now(timezone.utc)
        if not force:
            last_str = await self.db.get_setting("last_np_tracking_at")
            if last_str:
                try:
                    last_dt = datetime.fromisoformat(last_str)
                    if last_dt.tzinfo is None:
                        last_dt = last_dt.replace(tzinfo=timezone.utc)
                    if (now - last_dt) < self._np_interval:
                        return 0
                except ValueError:
                    pass

        await self.db.set_setting("last_np_tracking_at", now.isoformat(timespec="seconds"))

        shipped = await self.db.list_shipped_orders_with_ttn()
        if not shipped:
            return 0

        ttns = [o.ttn for o in shipped if o.ttn]
        statuses = await self.np_client.track_documents(ttns)
        delivered_count = 0

        for order in shipped:
            if not order.ttn:
                continue
            st = statuses.get(order.ttn)
            if st and st.is_delivered:
                ok, _, _ = await self.order_service.transition_order_status(
                    bot,
                    order.id,
                    target_status="delivered",
                    admin_id=None,
                )
                if ok:
                    delivered_count += 1
                    logger.info(
                        "Order %s (TTN %s) auto-marked delivered via Nova Poshta API (code=%s)",
                        order.id,
                        order.ttn,
                        st.status_code,
                    )

        return delivered_count

    async def check_daily_backup_once(
        self,
        bot: Bot,
        *,
        now_utc: datetime | None = None,
        force: bool = False,
    ) -> bool:
        """
        Trigger daily compressed SQLite backup at `settings.backup_time` (default 03:00 Europe/Kyiv)
        at most once per calendar day.
        """
        if self.backup_service is None or not self.settings.backup_enabled:
            return False

        now = now_utc or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        local = now.astimezone(self.schedule.tz)
        today_str = local.date().isoformat()

        if not force:
            if local.time().replace(tzinfo=None) < self._backup_time:
                return False
            last_date = await self.db.get_setting("last_backup_date")
            if last_date == today_str:
                return False

        result = await self.backup_service.run_backup(bot, now_utc=now)
        if result is not None:
            await self.db.set_setting("last_backup_date", today_str)
            return True
        return False

    async def check_case_followups_once(
        self,
        bot: Bot,
        *,
        now_utc: datetime | None = None,
    ) -> int:
        """
        Ask clients for before/after result photos N days after order delivery
        (default CASE_FOLLOWUP_DAYS=21). Runs at most once per delivered order.
        """
        if not self.settings.cases_enabled or self.settings.case_followup_days <= 0:
            return 0

        now = now_utc or datetime.now(timezone.utc)
        due_orders = await self.db.list_orders_due_for_case(
            days=self.settings.case_followup_days,
            now_utc=now,
        )
        sent_count = 0
        for order in due_orders:
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=t("cases.btn_send_case"),
                            callback_data=f"case:start:{order.id}",
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            text=t("cases.btn_decline"),
                            callback_data=f"case:decline:{order.id}",
                        )
                    ],
                ]
            )
            try:
                await bot.send_message(
                    chat_id=order.user_id,
                    text=t(
                        "cases.followup_prompt",
                        days=self.settings.case_followup_days,
                        product=escape_html(order.product),
                        order_id=escape_html(order.id),
                    ),
                    reply_markup=kb,
                )
                await self.db.mark_order_case_requested(
                    order.id, ts_iso=now.isoformat(timespec="seconds")
                )
                sent_count += 1
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "Could not send case follow-up to user %s for order %s: %s",
                    order.user_id,
                    order.id,
                    exc,
                )
                await self.db.mark_order_case_requested(
                    order.id, ts_iso=now.isoformat(timespec="seconds")
                )
        return sent_count

    async def check_reorder_reminders_once(
        self,
        bot: Bot,
        *,
        now_utc: datetime | None = None,
    ) -> int:
        """
        Send repeat-order reminders based on each product's `cycle_days` in config/catalog.yaml.
        Skips clients who already reordered the same product after delivery.
        """
        if not self.settings.reorder_reminders_enabled or self.catalog is None:
            return 0

        now = now_utc or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        candidates = await self.db.list_orders_pending_reorder_reminder()
        sent_count = 0
        for order in candidates:
            if not order.delivered_at:
                continue
            cycle_days = self.catalog.get_cycle_days(order.product, brand=order.brand)
            if not cycle_days or cycle_days <= 0:
                continue
            try:
                delivered_dt = datetime.fromisoformat(order.delivered_at)
                if delivered_dt.tzinfo is None:
                    delivered_dt = delivered_dt.replace(tzinfo=timezone.utc)
            except ValueError:
                continue

            if (now - delivered_dt) < timedelta(days=cycle_days):
                continue

            already_reordered = await self.db.has_newer_order_for_product(
                user_id=order.user_id,
                product=order.product,
                since_iso=order.delivered_at,
                exclude_order_id=order.id,
            )
            if already_reordered:
                await self.db.mark_order_reorder_reminded(
                    order.id, ts_iso=now.isoformat(timespec="seconds")
                )
                continue

            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=t("reorder.btn_repeat"),
                            callback_data=f"ordw:repeat:{order.id}",
                        )
                    ]
                ]
            )
            try:
                await bot.send_message(
                    chat_id=order.user_id,
                    text=t(
                        "reorder.reminder",
                        days=cycle_days,
                        product=escape_html(order.product),
                    ),
                    reply_markup=kb,
                )
                sent_count += 1
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "Could not send reorder reminder to user %s for %s: %s",
                    order.user_id,
                    order.id,
                    exc,
                )
            await self.db.mark_order_reorder_reminded(
                order.id, ts_iso=now.isoformat(timespec="seconds")
            )

        return sent_count

    async def _loop(self, bot: Bot) -> None:
        while True:
            try:
                await asyncio.sleep(self._sla_interval)
                await self.check_sla_once(bot)
                await self.check_novaposhta_tracking_once(bot)
                await self.check_daily_backup_once(bot)
                await self.check_case_followups_once(bot)
                await self.check_reorder_reminders_once(bot)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                logger.exception("Error in background scheduler: %s", exc)
                await self.topics_service.report_error(
                    bot,
                    source="ScheduleService",
                    error_text=str(exc),
                )

    def start(self, bot: Bot) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(bot), name="sla-scheduler")
            logger.info(
                "Started in-process SLA scheduler (work_hours=%s, work_days=%s, tz=%s, sla=%dm)",
                self.settings.work_hours,
                self.settings.work_days,
                self.settings.timezone,
                self.settings.sla_minutes,
            )

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
