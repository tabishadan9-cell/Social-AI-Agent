"""Account-scoped historical analytics and deterministic performance reports."""
from datetime import UTC, datetime, timedelta
import os
import re

import numpy as np
import pandas as pd
from uuid import UUID

import httpx
from sqlalchemy import Column, DateTime, JSON, String, Table, Uuid, select, text
from sqlalchemy.dialects.postgresql import insert

from app.database.workspace import workspaces
from app.integrations.analytics import COLLECTORS, followers, required_scope
from app.integrations.publishing import DeliveryError
from app.services.publishing import connections, deliveries, load_token
from app.services.scheduling import metadata

snapshots = Table(
    "app_analytics_snapshots", metadata,
    Column("user_id", Uuid, primary_key=True),
    Column("account_id", String(100), primary_key=True),
    Column("post_id", String(100), primary_key=True),
    Column("bucket", DateTime(timezone=True), primary_key=True),
    Column("collected_at", DateTime(timezone=True), nullable=False),
    Column("published_at", DateTime(timezone=True), nullable=False),
    Column("external_id", String(240), nullable=False),
    Column("platform", String(40), nullable=False),
    Column("raw", JSON, nullable=False),
    Column("metrics", JSON, nullable=False),
)
collection = Table(
    "app_analytics_collection", metadata,
    Column("user_id", Uuid, primary_key=True),
    Column("account_id", String(100), primary_key=True),
    Column("post_id", String(100), primary_key=True),
    Column("next_at", DateTime(timezone=True), nullable=False, index=True),
    Column("error", String(400)),
)
reports = Table(
    "app_analytics_reports", metadata,
    Column("user_id", Uuid, primary_key=True),
    Column("period", String(8), primary_key=True),
    Column("bucket", DateTime(timezone=True), primary_key=True),
    Column("payload", JSON, nullable=False),
)

ENGAGEMENT = ("reactions", "likes", "comments", "shares", "quotes")
PERIODS = {"daily": 1, "weekly": 7, "monthly": 30}


def count(value):
    return value if type(value) is int and 0 <= value <= 9_223_372_036_854_775_807 else None


def normalize(values):
    metrics = {key: count(value) for key, value in values.items()}
    included = [key for key in ENGAGEMENT if metrics.get(key) is not None]
    if "reactions" in included and "likes" in included:
        included.remove("likes")
    interactions = sum(metrics[key] for key in included) if included else None
    rates = {}
    for method in ("impressions", "reach"):
        denominator = metrics.get(method)
        rates[method] = round(100 * interactions / denominator, 4) if denominator and interactions is not None else None
    return {"counts": metrics, "engagements": interactions, "engagement_components": included, "rates": rates}


def cadence(hours):
    return max(1, min(168, hours))


def collect_one(engine, user, account_id, post_id, *, hours=24, transport=None):
    now = datetime.now(UTC)
    interval = cadence(hours)
    bucket = now.replace(minute=0, second=0, microsecond=0)
    with engine.begin() as db:
        lock_key = f"analytics:{user}:{account_id}"
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": lock_key}):
            return False
        identity = (collection.c.user_id == user, collection.c.account_id == account_id, collection.c.post_id == post_id)
        next_at = db.scalar(select(collection.c.next_at).where(*identity))
        provider_wait = db.scalar(select(collection.c.next_at).where(collection.c.user_id == user,
            collection.c.account_id == account_id, collection.c.error == "Provider rate limit.",
            collection.c.next_at > now).limit(1))
        if provider_wait or (next_at and next_at > now):
            return False
        published = db.execute(select(deliveries).where(deliveries.c.user_id == user,
            deliveries.c.account_id == account_id, deliveries.c.post_id == post_id,
            deliveries.c.status == "published")).mappings().one_or_none()
        state = db.scalar(select(workspaces.c.state).where(workspaces.c.user_id == user))
        credential = db.execute(select(connections).where(connections.c.user_id == user,
            connections.c.account_id == account_id).with_for_update()).mappings().one_or_none()
        if not published or not published["external_id"] or not published["published_at"] or not state or not credential:
            return False
        account = next((item for item in state["accounts"] if item["id"] == account_id
                        and item["enabled"] and item["platform"] == published["platform"]), None)
        if not account or not account["permissions"]["analytics"] or credential["platform"] != published["platform"]:
            return False
        platform = published["platform"]
        post = next((item for item in state["posts"] if item["id"] == post_id), None)
        if post and post.get("workflowId"):
            from app.services.automation import occurrence_config

            automation = occurrence_config(db, user, UUID(post["workflowId"]))
            if automation and not automation.analytics:
                db.execute(insert(collection).values(user_id=user, account_id=account_id, post_id=post_id,
                    next_at=now + timedelta(days=90), error=None).on_conflict_do_nothing())
                return False
        error = None
        delay = timedelta(hours=interval)
        try:
            token = load_token(db, credential)
            if required_scope(platform, token) not in token.get("scope", "").split():
                raise DeliveryError("The account needs analytics authorization.")
            with httpx.Client(timeout=12, transport=transport, follow_redirects=False) as client:
                options = {"recent": now - published["published_at"] < timedelta(days=30)} if platform == "X (Twitter)" else {}
                raw, values = COLLECTORS[platform](client, token, published["external_id"], **options)
                profile_snapshot = db.scalar(select(snapshots.c.bucket).where(snapshots.c.user_id == user,
                    snapshots.c.account_id == account_id, snapshots.c.bucket == bucket,
                    snapshots.c.metrics["counts"]["followers"].as_integer().is_not(None)).limit(1))
                if profile_snapshot is None:
                    try:
                        values["followers"] = count(followers(client, platform, token))
                    except DeliveryError:
                        values["followers"] = None
                sentiment = None
                if platform == "Instagram" and os.getenv("ANALYTICS_SENTIMENT_ENABLED") == "1":
                    try:
                        from app.services.analytics_sentiment import comment_sentiment

                        sentiment = comment_sentiment(client, token, published["external_id"])
                    except Exception:
                        pass
            metrics = {**normalize(values), "sentiment": sentiment}
            db.execute(insert(snapshots).values(
                user_id=user, account_id=account_id, post_id=post_id, bucket=bucket, collected_at=now,
                published_at=published["published_at"], external_id=published["external_id"],
                platform=platform, raw=raw, metrics=metrics,
            ).on_conflict_do_nothing())
        except DeliveryError as failure:
            error = str(failure)
            if failure.retry_after is not None:
                delay = timedelta(seconds=max(900, failure.retry_after))
        except (ValueError, KeyError, TypeError, AttributeError, httpx.HTTPError):
            error = "The provider returned analytics data that could not be read."
        db.execute(insert(collection).values(user_id=user, account_id=account_id, post_id=post_id,
            next_at=now + delay, error=error).on_conflict_do_update(
                index_elements=[collection.c.user_id, collection.c.account_id, collection.c.post_id],
                set_={"next_at": now + delay, "error": error}))
        return error is None


def report_data(rows, posts, *, now, days, zone="UTC"):
    from zoneinfo import ZoneInfo

    timezone = ZoneInfo(zone)
    latest = {}
    series = {}
    window_entries = {}
    followers_by_account = {}
    cutoff = now - timedelta(days=days)
    for row in rows:
        key = (row["post_id"], row["account_id"])
        if key not in latest or latest[key]["collected_at"] < row["collected_at"]:
            latest[key] = row
        values = row["metrics"]["counts"]
        stamp = row["collected_at"]
        if values.get("followers") is not None:
            followers_by_account.setdefault(row["account_id"], {})[stamp] = values["followers"]
        if stamp < cutoff:
            continue
        age = stamp - row["published_at"]
        if timedelta(hours=24) <= age < timedelta(hours=48):
            previous = window_entries.get(key)
            if previous is None or previous["collected_at"] > stamp:
                window_entries[key] = row
        day = stamp.astimezone(timezone).date().isoformat()
        day_key = (row["platform"], day, *key)
        if day_key not in series or series[day_key]["collected_at"] < stamp:
            series[day_key] = row

    def serialize(row):
        post = posts.get(row["post_id"]) or {}
        return {**{key: row[key] for key in ("post_id", "platform", "account_id", "external_id", "metrics")},
                "title": post.get("title", "Published post"),
                "automation_name": post.get("automation_name"),
                "format": "image" if (post.get("composer") or {}).get("media") else "text",
                "hashtags": list(dict.fromkeys(re.findall(r"(?<!\w)#[\w]+", post.get("body", ""))))[:10],
                "published_at": row["published_at"].isoformat(),
                "collected_at": row["collected_at"].isoformat()}

    selected = [serialize(row) for row in latest.values() if row["published_at"] >= cutoff]
    groups = {}
    for row in window_entries.values():
        entry = serialize(row)
        method = "impressions" if entry["metrics"]["rates"]["impressions"] is not None else "reach"
        rate = entry["metrics"]["rates"][method]
        if rate is None:
            continue
        group = (entry["platform"], tuple(entry["metrics"]["engagement_components"]), method)
        groups.setdefault(group, []).append(entry)
    cohorts = []
    scheduling = {}
    for (platform, components, method), group in groups.items():
        ordered = sorted(group, key=lambda entry: entry["metrics"]["rates"][method], reverse=True)
        data = pd.DataFrame([{"format": item["format"], "rate": item["metrics"]["rates"][method]}
                             for item in group])
        formats = [{"format": name, "sample": int(len(values)), "median_rate": float(np.median(values["rate"]))}
                   for name, values in data.groupby("format") if len(values) >= 3]
        hashtags = {}
        for item in group:
            for tag in item["hashtags"]:
                hashtags.setdefault(tag.casefold(), []).append(item["metrics"]["rates"][method])
        cohort_tags = [{"hashtag": tag, "sample": len(values), "median_rate": float(np.median(values))}
                       for tag, values in hashtags.items() if len(values) >= 3]
        cohorts.append({"formats": formats, "hashtags": cohort_tags, "platform": platform, "components": list(components), "method": method, "sample": len(group),
                        "median_rate": float(np.median(data["rate"])),
                        "highest": ordered[:min(3, max(1, len(group) // 2))],
                        "lowest": list(reversed(ordered[-min(3, len(group) // 2):])) if len(group) >= 5 else []})
        for entry in group:
            stamp = datetime.fromisoformat(entry["published_at"]).astimezone(timezone)
            hour = f"{stamp.hour:02d}:00"
            scheduling.setdefault((platform, components, method, stamp.weekday(), hour), []).append(entry["metrics"]["rates"][method])
    windows = [{"platform": platform, "weekday": weekday, "time": hour, "observations": len(values),
                "mean_engagement": round(sum(values) / len(values), 4)}
               for (platform, _, _, weekday, hour), values in sorted(scheduling.items(), key=lambda item: len(item[1])) if len(values) >= 3]
    windows = list({(item["platform"], item["weekday"], item["time"]):item for item in windows}.values())
    trends = [{"platform": platform, "day": day, "metrics": row["metrics"], "post_id": post_id,
               "account_id": account_id}
              for (platform, day, post_id, account_id), row in sorted(series.items())]
    changes = []
    for platform in sorted({item["platform"] for item in trends}):
        per_delivery = {}
        for item in trends:
            if item["platform"] == platform:
                per_delivery.setdefault((item["post_id"], item["account_id"]), []).append(item["metrics"]["counts"])
        for field in ("impressions", "reach", "likes", "reactions", "comments", "shares"):
            paired = [(observations[0].get(field), observations[-1].get(field))
                      for observations in per_delivery.values() if len(observations) >= 2]
            compatible = [(first, last) for first, last in paired if first is not None and last is not None]
            if compatible:
                total_start = sum(first for first, _ in compatible)
                delta = sum(last - first for first, last in compatible)
                changes.append({"platform": platform, "metric": field, "matched_deliveries": len(compatible),
                                "delta": delta, "percentage": round(100 * delta / total_start, 2) if total_start else None})
    follower_history =[{"account_id": account_id, "collected_at": stamp.isoformat(), "followers": value}
                        for account_id, stamps in followers_by_account.items() for stamp, value in sorted(stamps.items())
                        if stamp >= cutoff]
    return {"posts": selected, "cohorts": cohorts, "trends": trends, "publishing_windows": windows,
            "follower_history": follower_history, "changes": changes, "days": days, "timezone": zone,
            "comparison_window": "24–48 hours after publication"}


def get_report(engine, user: UUID, period="weekly"):
    from app.services.scheduling import preferences_for

    now = datetime.now(UTC)
    with engine.connect() as db:
        state = db.scalar(select(workspaces.c.state).where(workspaces.c.user_id == user)) or {"posts": []}
        rows = db.execute(select(snapshots).where(snapshots.c.user_id == user,
            snapshots.c.collected_at >= now - timedelta(days=45)).order_by(snapshots.c.collected_at.desc())
            .limit(10000)).mappings().all()
        from app.services.automation import occurrences

        run_ids = set()
        for post in state["posts"]:
            try:
                if post.get("workflowId"):
                    run_ids.add(UUID(post["workflowId"]))
            except ValueError:
                continue
        automation_names = {}
        if run_ids:
            automation_names = {str(run_id): entry.get("name") for run_id, entry in db.execute(
                select(occurrences.c.id, occurrences.c.config).where(occurrences.c.user_id == user,
                    occurrences.c.id.in_(run_ids)))}
        posts = {post["id"]: {**post, "automation_name": automation_names.get(post.get("workflowId"))}
                 for post in state["posts"]}
        payload = report_data(rows, posts,
                              now=now, days=PERIODS[period], zone=preferences_for(state)["timezone"])
        errors = db.execute(select(collection.c.account_id, collection.c.error).where(
            collection.c.user_id == user, collection.c.error.is_not(None)).distinct().limit(25)).mappings()
        payload["collection_errors"] = [dict(error) for error in errors]
    return payload
