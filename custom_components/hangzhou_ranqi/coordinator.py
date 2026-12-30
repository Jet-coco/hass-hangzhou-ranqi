"""Data update coordinator for Hangzhou Ranqi."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    HangzhouRanqiAuthError,
    HangzhouRanqiClient,
    HangzhouRanqiDailyUsage,
    HangzhouRanqiError,
)
from .const import (
    CONF_ADDRESS,
    CONF_BACKFILL_DAYS,
    CONF_LOGGED_IN_USER,
    CONF_USER_NUMBER,
    DEFAULT_BACKFILL_DAYS,
    DEFAULT_REFRESH_DAYS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


class HangzhouRanqiDataUpdateCoordinator(DataUpdateCoordinator[HangzhouRanqiDailyUsage]):
    """Coordinator for Hangzhou Ranqi daily usage data."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=DEFAULT_SCAN_INTERVAL,
        )
        self._entry = entry
        self._backfill_days = int(entry.data.get(CONF_BACKFILL_DAYS, DEFAULT_BACKFILL_DAYS))
        self._backfill_done = False
        self.client = HangzhouRanqiClient(
            async_get_clientsession(hass),
            entry.data[CONF_USER_NUMBER],
            entry.data[CONF_ADDRESS],
            logged_in_user=entry.data.get(CONF_LOGGED_IN_USER),
        )

    async def _async_update_data(self) -> HangzhouRanqiDailyUsage:
        """Fetch data from the API and import daily aligned external statistics."""
        days = self._backfill_days if not self._backfill_done else DEFAULT_REFRESH_DAYS
        try:
            history = await self.client.async_get_usage_history(
                days=days,
                today=dt_util.now().date(),
            )
        except HangzhouRanqiAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except HangzhouRanqiError as err:
            raise UpdateFailed(str(err)) from err

        await self._async_import_statistics(history)
        self._backfill_done = True
        return history[-1]

    async def _async_import_statistics(
        self,
        history: list[HangzhouRanqiDailyUsage],
    ) -> None:
        """Import daily gas readings anchored to local 00:00 via external statistics."""
        if "recorder" not in self.hass.config.components:
            return

        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
        from homeassistant.components.recorder.statistics import (
            async_add_external_statistics,
            get_last_statistics,
            statistics_during_period,
        )

        object_id = str(self._entry.unique_id or self._entry.entry_id).lower()
        statistic_id = f"{DOMAIN}:{object_id}"
        local_tz = dt_util.get_default_time_zone()

        parsed: list[tuple[date, HangzhouRanqiDailyUsage]] = []
        for item in history:
            try:
                day = date.fromisoformat(item.use_time)
            except ValueError:
                _LOGGER.debug("Skipping row with invalid use_time: %s", item.use_time)
                continue
            parsed.append((day, item))

        if not parsed:
            return

        first_day, first_item = parsed[0]
        first_start = datetime(first_day.year, first_day.month, first_day.day, 0, 0, 0, tzinfo=local_tz)
        recorder = get_instance(self.hass)

        baseline: float | None = None
        add_anchor = False

        earlier = await recorder.async_add_executor_job(
            statistics_during_period,
            self.hass,
            datetime(2000, 1, 1, tzinfo=timezone.utc),
            first_start - timedelta(seconds=1),
            {statistic_id},
            "hour",
            None,
            {"state", "sum"},
        )
        earlier_rows = earlier.get(statistic_id, [])
        for row in reversed(earlier_rows):
            if row.get("state") is not None and row.get("sum") is not None:
                baseline = round(float(row["state"]) - float(row["sum"]), 6)
                break

        if baseline is None and self._backfill_done:
            last_stats = await recorder.async_add_executor_job(
                get_last_statistics,
                self.hass,
                1,
                statistic_id,
                True,
                {"state", "sum"},
            )
            last_rows = last_stats.get(statistic_id, [])
            if last_rows and last_rows[0].get("state") is not None and last_rows[0].get("sum") is not None:
                baseline = round(float(last_rows[0]["state"]) - float(last_rows[0]["sum"]), 6)

        if baseline is None:
            baseline = round(first_item.reading - first_item.usage, 6)
            add_anchor = True

        statistics: list[StatisticData] = []
        if add_anchor:
            anchor_start = first_start - timedelta(hours=1)
            statistics.append(StatisticData(start=anchor_start, state=baseline, sum=0.0))

        prev_reading: float | None = None
        prev_end_sum: float | None = None
        for day, item in parsed:
            day_start = datetime(day.year, day.month, day.day, 0, 0, 0, tzinfo=local_tz)
            day_end_sum = round(item.reading - baseline, 6)
            if prev_reading is None or prev_end_sum is None:
                day_start_reading = round(item.reading - item.usage, 6)
                day_start_sum = round(day_start_reading - baseline, 6)
            else:
                day_start_reading = prev_reading
                day_start_sum = prev_end_sum

            reading_delta = item.reading - day_start_reading
            sum_delta = day_end_sum - day_start_sum

            for hour in range(24):
                start = day_start + timedelta(hours=hour)
                if hour == 23:
                    hour_state = item.reading
                    hour_sum = day_end_sum
                else:
                    fraction = (hour + 1) / 24
                    hour_state = round(day_start_reading + reading_delta * fraction, 6)
                    hour_sum = round(day_start_sum + sum_delta * fraction, 6)
                statistics.append(
                    StatisticData(start=start, state=hour_state, sum=hour_sum)
                )

            prev_reading = item.reading
            prev_end_sum = day_end_sum

        metadata_kwargs: dict[str, Any] = {
            "has_mean": False,
            "has_sum": True,
            "name": f"{self._entry.title} 每日燃气统计",
            "source": DOMAIN,
            "statistic_id": statistic_id,
            "unit_of_measurement": UnitOfVolume.CUBIC_METERS,
        }
        annotations = getattr(StatisticMetaData, "__annotations__", {})
        if "mean_type" in annotations:
            from homeassistant.components.recorder.models import StatisticMeanType

            metadata_kwargs["mean_type"] = StatisticMeanType.NONE
        if "unit_class" in annotations:
            metadata_kwargs["unit_class"] = "volume"

        async_add_external_statistics(
            self.hass,
            StatisticMetaData(**metadata_kwargs),
            statistics,
        )
