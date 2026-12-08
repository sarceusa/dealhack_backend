"""Launch calendar (LST-07). LocalCalendar uses the database; the no_double_booking constraint is the lock.

Brand rules live in Organization.calendar_rules: {"timezone": "America/New_York", "holidays": ["2026-12-25", ...]}.
Blasts go out on business days that are not brand holidays; "today" is the brand's date in its time zone.
A launch has one main slot (is_extra=False) and may add extra blast dates (is_extra=True).

A GoogleSheetsCalendar adapter plugs in here once the client shares the sheet and a service account.
"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import Slot

DEFAULT_TIMEZONE = 'America/New_York'


class SlotTaken(Exception):
    def __init__(self, message, suggestion=None):
        super().__init__(message)
        self.suggestion = suggestion


def rules(organization):
    return (organization.calendar_rules or {}) if organization else {}


def brand_timezone(organization):
    name = rules(organization).get('timezone') or DEFAULT_TIMEZONE
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(DEFAULT_TIMEZONE)


def brand_today(organization):
    return datetime.now(brand_timezone(organization)).date() if organization else timezone.localdate()


def holidays(organization):
    found = set()
    for value in rules(organization).get('holidays') or []:
        try:
            found.add(date.fromisoformat(str(value)))
        except ValueError:
            continue
    return found


def is_blast_day(organization, day):
    return day.weekday() < 5 and day not in holidays(organization)


def next_business_day(day, organization=None):
    day += timedelta(days=1)
    while not is_blast_day(organization, day):
        day += timedelta(days=1)
    return day


def primary_slot(launch):
    return launch.slots.exclude(status=Slot.Status.RELEASED).filter(is_extra=False).first() if launch else None


class LocalCalendar:
    LOOKAHEAD_DAYS = 60

    def is_free(self, organization, day, period):
        return not Slot.objects.filter(organization=organization, slot_date=day, period=period).exclude(
            status=Slot.Status.RELEASED).exists()

    def suggest(self, organization, day, period):
        """First free slot after day: same period first, then the other period of that day."""
        other = 'am' if period == 'pm' else 'pm'
        candidate = day if is_blast_day(organization, day) else next_business_day(day, organization)
        for _ in range(self.LOOKAHEAD_DAYS):
            if candidate != day and self.is_free(organization, candidate, period):
                return candidate, period
            if self.is_free(organization, candidate, other):
                return candidate, other
            candidate = next_business_day(candidate, organization)
        return None

    def next_free(self, organization, after=None):
        """The earliest free blast slot from the brand's next business day (today's slots are too late to plan)."""
        start = next_business_day(after or brand_today(organization), organization)
        for _ in range(self.LOOKAHEAD_DAYS):
            for period in ('am', 'pm'):
                if self.is_free(organization, start, period):
                    return start, period
            start = next_business_day(start, organization)
        return None

    def _create(self, organization, launch, day, period, extra, release=None):
        try:
            with transaction.atomic():
                if release:
                    release.status = Slot.Status.RELEASED
                    release.save(update_fields=['status', 'updated_at'])
                return Slot.objects.create(organization=organization, slot_date=day, period=period, launch=launch,
                                           status=Slot.Status.RESERVED, is_extra=extra)
        except IntegrityError:
            suggestion = self.suggest(organization, day, period)
            hint = f' The next free slot is {suggestion[1].upper()} on {suggestion[0]:%a %b %d, %Y}.' if suggestion else ''
            raise SlotTaken(f'The {period.upper()} email blast on {day:%a %b %d, %Y} is already booked.{hint}', suggestion)

    def reserve(self, organization, launch, day, period):
        """Reserve (day, period) as the launch's main slot, releasing its previous main slot. Raises SlotTaken."""
        current = primary_slot(launch)
        if current and current.slot_date == day and current.period == period:
            return current
        return self._create(organization, launch, day, period, extra=False, release=current)

    def reserve_extra(self, organization, launch, day, period):
        """Reserve an additional blast date for the launch. Raises SlotTaken."""
        return self._create(organization, launch, day, period, extra=True)


def calendar_for(organization):
    return LocalCalendar()
