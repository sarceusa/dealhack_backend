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
    """No blast slot could be reserved: nothing is free within the look-ahead."""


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
    ATTEMPTS = 5  # a slot taken between the free check and the insert is retried at the next free one

    def is_free(self, organization, day, period, ignore=None):
        rows = Slot.objects.filter(organization=organization, slot_date=day, period=period).exclude(
            status=Slot.Status.RELEASED)
        if ignore is not None:
            rows = rows.exclude(id=ignore.id)
        return not rows.exists()

    def suggest(self, organization, day, period, ignore=None):
        """First free slot after (day, period): the other period of that day, then the next business days (same
        period first). `ignore` is a slot about to be released, so it counts as free. This morning is never offered
        for a booked afternoon today: it may already have passed."""
        other = 'am' if period == 'pm' else 'pm'
        today = brand_today(organization)
        candidate = day if is_blast_day(organization, day) else next_business_day(day, organization)
        for _ in range(self.LOOKAHEAD_DAYS):
            if candidate != day and self.is_free(organization, candidate, period, ignore):
                return candidate, period
            if not (candidate <= today and other == 'am') and self.is_free(organization, candidate, other, ignore):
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
        """Reserve (day, period). When it is already booked, the next free slot (the other period of that day first,
        then the next business days) is reserved instead and `slot.moved_from` holds the (day, period) asked for (5-11).
        SlotTaken only when nothing is free within the look-ahead. The no_double_booking constraint is the lock."""
        asked = (day, period)
        for _ in range(self.ATTEMPTS):
            if release is not None and (release.slot_date, release.period) == (day, period):
                slot = release  # the next free slot is the one this launch already holds
                break
            try:
                with transaction.atomic():
                    if release is not None:
                        Slot.objects.filter(id=release.id).update(status=Slot.Status.RELEASED, updated_at=timezone.now())
                    slot = Slot.objects.create(organization=organization, slot_date=day, period=period, launch=launch,
                                               status=Slot.Status.RESERVED, is_extra=extra)
                break
            except IntegrityError:
                found = self.suggest(organization, day, period, ignore=release)
                if found is None:
                    raise SlotTaken(f'The {asked[1].upper()} email blast on {asked[0]:%a %b %d, %Y} is already booked, '
                                    f'and no blast slot is free in the {self.LOOKAHEAD_DAYS} business days after it.')
                day, period = found
        else:
            raise SlotTaken('The calendar changed while reserving; try again.')
        slot.moved_from = asked if (slot.slot_date, slot.period) != asked else None
        return slot

    def reserve(self, organization, launch, day, period):
        """Reserve (day, period) as the launch's main slot, releasing its previous main slot; a booked slot moves to the
        next free one (see _create)."""
        current = primary_slot(launch)
        if current and current.slot_date == day and current.period == period:
            current.moved_from = None
            return current
        return self._create(organization, launch, day, period, extra=False, release=current)

    def reserve_extra(self, organization, launch, day, period):
        """Reserve an additional blast date for the launch; a booked slot moves to the next free one."""
        return self._create(organization, launch, day, period, extra=True)


def calendar_for(organization):
    return LocalCalendar()
