from datetime import UTC, datetime, timedelta
import os
from uuid import UUID, uuid4

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import insert, select, update

from app.database import workspace
from app.database.research import research_engine
from app.main import create_app
from app.services import analytics, publishing
from app.services.analytics_sentiment import comment_sentiment


def test_normalization_preserves_unavailable_and_zero():
    data = analytics.normalize({"reactions": 3, "likes": 2, "comments": 0, "shares": None,
                                "reach": 0, "impressions": 100, "clicks": -1})
    assert data["engagements"] == 3
    assert data["engagement_components"] == ["reactions", "comments"]
    assert data["counts"]["shares"] is None and data["counts"]["comments"] == 0
    assert data["counts"]["clicks"] is None
    assert data["rates"] == {"impressions": 3.0, "reach": None}
    assert analytics.normalize({"impressions": 100})["engagements"] is None


def test_comparison_groups_age_and_metric_components():
    now = datetime.now(UTC)
    common = {"account_id": "one", "platform": "Instagram", "external_id": "id", "collected_at": now}
    rows = [{**common, "post_id": str(index), "published_at": now-timedelta(hours=30),
             "metrics": analytics.normalize({"likes": index, "impressions": 100})} for index in range(1, 6)]
    rows.append({**common, "post_id": "too-new", "published_at": now-timedelta(hours=2),
                 "metrics": analytics.normalize({"likes": 300, "impressions": 100})})
    rows.append({**common, "post_id": "different", "published_at": now-timedelta(hours=30),
                 "metrics": analytics.normalize({"likes": 50, "comments": 7, "impressions": 100})})
    report = analytics.report_data(rows, {}, now=now, days=7)
    cohort = next(item for item in report["cohorts"] if item["sample"] == 5)
    assert cohort["highest"][0]["post_id"] == "5"
    assert cohort["lowest"][0]["post_id"] == "1"
    assert cohort["median_rate"] == 3


def test_sentiment_redacts_comments_and_stores_only_counts():
    class Model:
        def invoke(self, messages):
            assert "someone@example.test" not in str(messages)
            assert "@someone" not in str(messages)
            return {"values": ["positive", "neutral"]}

    response = httpx.MockTransport(lambda request: httpx.Response(200, json={"data": [
        {"text": "Excellent @someone"}, {"text": "See someone@example.test"}]}))
    with httpx.Client(transport=response) as client:
        token = {"access_token": "test", "account": "123", "scope": "instagram_business_manage_comments"}
        assert comment_sentiment(client, token, "1", Model()) == {"positive": 1, "neutral": 1, "negative": 0}
        token["scope"] = ""
        assert comment_sentiment(client, token, "1", Model()) is None


def test_analytics_collection_reporting_and_rate_limit(monkeypatch):
    url = os.getenv("APP_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set APP_TEST_DATABASE_URL to an isolated PostgreSQL database")
    monkeypatch.setenv("PUBLISHING_ENCRYPTION_KEY", Fernet.generate_key().decode())
    engine = research_engine(url)
    with TestClient(create_app(database_url=url)) as client:
        registration = client.post("/api/v1/auth/register", json={"email": f"{uuid4()}@example.test",
            "firstName": "Analytics", "lastName": "Test", "password": "temporary-analytics-test"})
        assert registration.status_code == 201
        user = UUID(registration.json()["account"]["id"])
        now = datetime.now(UTC)
        local = {"id": "test", "platform": "X (Twitter)", "enabled": True, "permissions": {"analytics": True}}
        post = {"id": "published", "title": "Measured post", "status": "Published"}
        with engine.begin() as conn:
            state = {**workspace.initial_state(), "accounts": [local], "posts": [post]}
            conn.execute(update(workspace.workspaces).where(workspace.workspaces.c.user_id == user).values(state=state))
            conn.execute(insert(publishing.deliveries).values(user_id=user, post_id="published", account_id="test",
                platform="X (Twitter)", attempts=1, updated_at=now, published_at=now-timedelta(hours=30),
                external_id="123", status="published"))
            publishing.store_connection(conn, user, "test", "X (Twitter)",
                                         {"account": "5", "access_token": "test", "scope": "tweet.read"})
        requests = []
        def respond(req):
            requests.append(req.url.path)
            data = {"public_metrics": {"followers_count": 11}} if "/users/" in req.url.path else {
                "public_metrics": {"like_count": 4, "impression_count": 50}}
            return httpx.Response(200, json={"data": data})

        transport = httpx.MockTransport(respond)
        assert analytics.collect_one(engine, user, "test", "published", transport=transport)
        assert not analytics.collect_one(engine, user, "test", "published", transport=transport)
        assert requests == ["/2/tweets/123", "/2/users/5"]
        report = client.get("/api/v1/analytics/reports/weekly").json()
        assert report["posts"][0]["metrics"]["rates"]["impressions"] == 8
        assert report["follower_history"][0]["followers"] == 11
        with engine.begin() as conn:
            conn.execute(update(analytics.collection).where(analytics.collection.c.user_id == user)
                         .values(next_at=now-timedelta(seconds=1)))
        denied = httpx.MockTransport(lambda request: httpx.Response(429, headers={"Retry-After": "2400"}))
        assert not analytics.collect_one(engine, user, "test", "published", transport=denied)
        with engine.connect() as conn:
            assert len(conn.execute(select(analytics.snapshots).where(analytics.snapshots.c.user_id == user)).all()) == 1
        assert client.get("/api/v1/analytics/reports/weekly").json()["collection_errors"]
        from app.agents import analytics as agent

        class Model:
            def invoke(self, messages):
                assert "Measured post" in str(messages)
                return {"supervisor": [], "research": ["Explore the measured topic."], "writing": [],
                        "images": [], "scheduling": []}

        evidence = {"platform": "X (Twitter)", "components": ["likes"], "sample": 3,
                    "highest": [{"post_id": "published", "title": "Measured post"}]}
        monkeypatch.setattr(agent, "get_report", lambda *args: {**report, "cohorts": [evidence]})
        feedback = agent.generate_report(engine, user, "weekly", Model())
        assert feedback["recommendation_evidence"][0]["post_ids"] == ["published"]
        saved = client.get("/api/v1/analytics/reports/weekly").json()
        assert saved["recommendations"]["research"] == ["Explore the measured topic."]
    engine.dispose()
