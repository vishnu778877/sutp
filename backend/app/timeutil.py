"""Business-time helpers: 'today' for the people using the app, not for UTC."""
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from .config import get_settings


def business_tz() -> ZoneInfo:
    return ZoneInfo(get_settings().business_timezone)


def business_today() -> date:
    return datetime.now(business_tz()).date()


def business_date(moment: datetime) -> date:
    """The calendar date of `moment` where the business is (naive datetimes are taken as UTC)."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(business_tz()).date()
