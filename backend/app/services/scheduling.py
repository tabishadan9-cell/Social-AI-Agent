"""Calendar planning and durable scheduling records."""
from calendar import monthrange
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Column, DateTime, JSON, MetaData, String, Table, Uuid, insert, select, update

metadata = MetaData()
entries = Table(
    "app_schedule_entries", metadata,
    Column("user_id", Uuid, primary_key=True),
    Column("post_id", String(100), primary_key=True),
    Column("account_id", String(100), primary_key=True),
    Column("platform", String(40), nullable=False),
    Column("due_at", DateTime(timezone=True), nullable=False, index=True),
    Column("timezone", String(100), nullable=False),
    Column("status", String(24), nullable=False),
    Column("method", String(24), nullable=False),
)
activity = Table(
    "app_schedule_activity", metadata,
    Column("user_id", Uuid, index=True, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("event", String(24), nullable=False),
    Column("details", JSON, nullable=False),
)


def local_time(value: str, timezone: str) -> datetime:
    zone = ZoneInfo(timezone)
    wall = datetime.fromisoformat(value)
    if wall.tzinfo:
        return wall.astimezone(UTC)
    first = wall.replace(tzinfo=zone, fold=0).astimezone(UTC)
    second = wall.replace(tzinfo=zone, fold=1).astimezone(UTC)
    if first != second:
        raise ValueError("Choose an unambiguous local time outside the clock change.")
    return first


def targets(post: dict, state: dict) -> list[dict]:
    platforms = post.get("selectedPlatforms") or [post["platform"]]
    accounts = []
    for platform in dict.fromkeys(platforms):
        matching = [account for account in state["accounts"] if
                    account["platform"] == platform and account["enabled"]
                    and account["permissions"]["schedule"] and account["permissions"]["post"]]
        if not matching:
            raise ValueError(f"Enable a {platform} profile with post and scheduling permissions.")
        accounts.append(matching[0])
    return accounts


def approved(post: dict) -> bool:
    return post.get("approval") == "Approved" and (
        not post.get("workflowId") or post.get("reviewPassed") is True
    )


def slot_rows(state: dict, exclude: str = "") -> list[tuple[str, datetime]]:
    rows = []
    default_zone = preferences_for(state)["timezone"]
    for post in state["posts"]:
        if post["id"] == exclude or post["status"] != "Scheduled":
            continue
        when = local_time(post["date"], post.get("timezone") or default_zone)
        try:
            rows.extend((account["id"], when) for account in targets(post, state))
        except ValueError:
            # An unavailable profile is checked again before dispatch.
            continue
    return rows


def available(when, accounts, occupied, preferences, zone):
    local_day = when.astimezone(zone).date()
    monday = local_day - timedelta(days=local_day.weekday())
    for account in accounts:
        booked = [value for account_id, value in occupied if account_id == account["id"]]
        if when in booked:
            return False
        days = [value.astimezone(zone).date() for value in booked]
        if days.count(local_day) >= preferences["dailyLimit"]:
            return False
        if sum(monday <= day < monday + timedelta(days=7) for day in days) >= preferences["weeklyLimit"]:
            return False
    return True


def preferences_for(state):
    defaults = {"timezone": "Asia/Karachi", "days": [0, 1, 2, 3, 4],
                "times": ["17:00", "19:00"], "dailyLimit": 2, "weeklyLimit": 5}
    return {**defaults, **(state.get("schedulingPreferences") or {})}


def choose_slot(state, accounts, occupied, *, now=None, preferred=None):
    preferences = preferences_for(state)
    zone = ZoneInfo(preferences["timezone"])
    now = now or datetime.now(UTC)
    today = now.astimezone(zone).date()
    if preferred:
        local = preferred.astimezone(zone)
        if (preferred > now and today <= local.date() < today + timedelta(days=60)
                and local.weekday() in preferences["days"] and local.strftime("%H:%M") in preferences["times"]
                and available(preferred, accounts, occupied, preferences, zone)):
            return preferred
    for offset in range(60):
        day = today + timedelta(days=offset)
        if day.weekday() not in preferences["days"]:
            continue
        for hour in sorted(set(preferences["times"])):
            try:
                when = local_time(f"{day}T{hour}", zone.key)
            except ValueError:
                continue
            if when > now and available(when, accounts, occupied, preferences, zone):
                return when
    raise ValueError("No available publishing slot in the next 60 days.")


def next_occurrence(value: datetime, cadence: str) -> datetime:
    if cadence == "monthly":
        year, month_index = divmod(value.year * 12 + value.month, 12)
        month = month_index + 1
        return value.replace(year=year, month=month, day=min(value.day, monthrange(year, month)[1]))
    return value + timedelta(days=7 if cadence == "weekly" else 1)


def propose(state: dict, post_ids: list[str], cadence: str | None = None, *, preferred=()) -> list[dict]:
    by_id = {post["id"]: post for post in state["posts"]}
    occupied = slot_rows(state)
    zone = ZoneInfo(preferences_for(state)["timezone"])
    result = []
    earliest = None
    for index, post_id in enumerate(dict.fromkeys(post_ids)):
        post = by_id.get(post_id)
        if not post or post["status"] != "Draft" or not approved(post):
            raise ValueError("Automatic scheduling requires approved drafts.")
        accounts = targets(post, state)
        when = choose_slot(state, accounts, occupied, now=earliest, preferred=preferred[index] if index < len(preferred) else None)
        if cadence:
            next_time = next_occurrence(when.astimezone(zone), cadence)
            earliest = next_time.replace(hour=0, minute=0, second=0).astimezone(UTC) - timedelta(microseconds=1)
        occupied.extend((account["id"], when) for account in accounts)
        result.append({"post_id": post_id, "title": post["title"], "scheduled_at": when.isoformat(),
                       "local_time": when.astimezone(zone).isoformat(timespec="minutes")[:16], "timezone": zone.key,
                       "accounts": [{"account_id": account["id"], "platform": account["platform"]} for account in accounts],
                       "method": "automatic", "status": "proposed"})
    return result


def reconcile(connection, user, previous, state, *, method="manual"):
    """Synchronize calendar edits and durable jobs in the locked workspace transaction."""
    prior = {post["id"]: post for post in previous["posts"]}
    current = {post["id"]: post for post in state["posts"]}
    timestamp = datetime.now(UTC)
    preferences = preferences_for(state)
    for post_id in prior.keys() | current.keys():
        old, post = prior.get(post_id), current.get(post_id)
        if old == post:
            continue
        existing = connection.execute(select(entries).where(
            entries.c.user_id == user, entries.c.post_id == post_id)).mappings().all()
        desired = {}
        if post and post["status"] == "Scheduled":
            zone = post.get("timezone") or preferences["timezone"]
            when = local_time(post["date"], zone)
            accounts = targets(post, state)
            if not available(when, accounts, slot_rows(state, post_id), preferences, ZoneInfo(preferences["timezone"])):
                alternative = choose_slot(state, accounts, slot_rows(state, post_id))
                suggestion = alternative.astimezone(ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M %Z")
                raise ValueError(f"This time conflicts with another post or a posting limit. Try {suggestion}.")
            desired = {account["id"]: dict(platform=account["platform"], timezone=zone, due_at=when,
                                          status="scheduled", method=method) for account in accounts}
        for row in existing:
            account_id = row["account_id"]
            where = (entries.c.user_id == user, entries.c.post_id == post_id, entries.c.account_id == account_id)
            values = desired.pop(account_id, None)
            if values and row["due_at"] == values["due_at"] and row["status"] in {"scheduled", "awaiting_publisher"}:
                continue
            if row["status"] in {"publishing", "published", "uncertain"}:
                raise ValueError("A dispatched post cannot be rescheduled or cancelled.")
            if values or row["status"] != "cancelled":
                updated = values or {"status": "cancelled"}
                connection.execute(update(entries).where(*where).values(**updated))
                connection.execute(insert(activity).values(user_id=user, created_at=timestamp,
                    event="rescheduled" if values else "cancelled", details={"post_id": post_id, "account_id": account_id}))
        for account_id, values in desired.items():
            connection.execute(insert(entries).values(user_id=user, post_id=post_id, account_id=account_id, **values))
            connection.execute(insert(activity).values(user_id=user, created_at=timestamp,
                event="scheduled", details={"post_id": post_id, "account_id": account_id, "due_at": values["due_at"].isoformat()}))
