"""Read-only analytics adapters for the official provider endpoints."""
from urllib.parse import quote

from app.integrations.publishing import Facebook, Instagram, LinkedIn, X, DeliveryError


def from_keys(raw, mapping):
    return {name: raw.get(key) for name, key in mapping.items()}


def nested(raw, *keys):
    for key in keys:
        if not isinstance(raw, dict):
            return {}
        raw = raw.get(key)
    return raw if isinstance(raw, dict) else {}


def collect_x(client, token, external_id, *, recent=False):
    reader = X(client, token["access_token"], token["account"])
    lookup = reader.base + "tweets/" + quote(external_id, safe="")
    fields = "public_metrics,non_public_metrics" if recent else "public_metrics"
    try:
        data = nested(reader.request("GET", lookup, params={"tweet.fields": fields}).json(), "data")
    except DeliveryError as error:
        if not recent or error.retry_after is not None:
            raise
        data = nested(reader.request("GET", lookup, params={"tweet.fields": "public_metrics"}).json(), "data")

    raw = nested(data, "public_metrics")
    metrics = from_keys(raw, {"likes": "like_count", "comments": "reply_count", "shares": "retweet_count",
                              "quotes": "quote_count", "impressions": "impression_count"})
    private = nested(data, "non_public_metrics")
    if private:
        metrics["clicks"] = private.get("url_link_clicks")
        raw = {**raw, "non_public_metrics": private}
    return raw, metrics


def collect_facebook(client, token, external_id):
    reader = Facebook(client, token["access_token"], token["account"])
    endpoint = reader.base + quote(external_id, safe="")
    raw = reader.request("GET", endpoint, params={
        "fields": "reactions.limit(0).summary(true),comments.limit(0).summary(true),shares"
    }).json()
    metrics = {key: nested(raw, key, "summary").get("total_count") for key in ("reactions", "comments")}
    metrics["shares"] = nested(raw, "shares").get("count")
    if "read_insights" in token.get("scope", "").split():
        result = reader.request("GET", endpoint + "/insights", params={"metric": "post_clicks"}).json()
        clicks = insight_values(result)
        metrics["clicks"] = clicks.get("post_clicks")
        raw["insights"] = clicks
    return raw, metrics


def insight_values(payload):
    values = {}
    for item in payload.get("data", []):
        entries = item.get("values") or []
        if len(entries) == 1 and isinstance(entries[0], dict):
            values[item["name"]] = entries[0].get("value")
    return values


def collect_instagram(client, token, external_id):
    reader = Instagram(client, token["access_token"], token["account"])
    raw = insight_values(reader.request("GET", reader.base + quote(external_id, safe="") + "/insights",
                         params={"metric": "likes,comments,shares,reach,saved,views"}).json())
    return raw, from_keys(raw, {key: key for key in ("likes", "comments", "shares", "reach", "saved", "views")})


def collect_linkedin(client, token, external_id):
    reader = LinkedIn(client, token["access_token"], token["account"])
    if token["account"].startswith("urn:li:organization:"):
        result = reader.request("GET", reader.base + "organizationalEntityShareStatistics", params={
            "q": "organizationalEntity", "organizationalEntity": token["account"],
            "ugcPosts" if external_id.startswith("urn:li:ugcPost:") else "shares": f"List({external_id})",
        }).json()
        totals = [item.get("totalShareStatistics") for item in result.get("elements", [])]
        raw = totals[0] if len(totals) == 1 and isinstance(totals[0], dict) else {}
        return raw, from_keys(raw, {"likes": "likeCount", "comments": "commentCount", "shares": "shareCount",
                                    "impressions": "impressionCount", "reach": "uniqueImpressionsCount", "clicks": "clickCount"})
    mapping = {"reactions": "REACTION", "comments": "COMMENT", "shares": "RESHARE",
               "impressions": "IMPRESSION", "reach": "MEMBERS_REACHED"}
    raw = {}
    for name, provider_name in mapping.items():
        result = reader.request("GET", reader.base + "memberCreatorPostAnalytics", params={
            "q": "entity", "entity": "(ugc:" + external_id + ")" if ":ugcPost:" in external_id else "(share:" + external_id + ")",
            "queryType": provider_name, "aggregation": "TOTAL",
        }).json()
        totals = result.get("elements", [])
        raw[provider_name] = totals[0].get("count") if len(totals) == 1 else None
    return raw, from_keys(raw, mapping)


COLLECTORS = {"X (Twitter)": collect_x, "Instagram": collect_instagram, "LinkedIn": collect_linkedin,
              "Facebook": collect_facebook}


def required_scope(platform, token):
    if platform == "LinkedIn":
        return "rw_organization_admin" if token["account"].startswith("urn:li:organization:") else "r_member_postAnalytics"
    return {"X (Twitter)": "tweet.read", "Facebook": "pages_read_engagement",
            "Instagram": "instagram_business_manage_insights"}[platform]


def followers(client, platform, token):
    reader_type, path, params = {
        "X (Twitter)": (X, "users/", {"user.fields": "public_metrics"}),
        "Facebook": (Facebook, "", {"fields": "followers_count"}),
        "Instagram": (Instagram, "", {"fields": "followers_count"}),
    }.get(platform, (None, "", {}))
    if reader_type is None:
        return None
    reader = reader_type(client, token["access_token"], token["account"])
    if not str(token["account"]).isdigit():
        raise DeliveryError("Analytics account identity is invalid.")
    payload = reader.request("GET", reader.base + path + token["account"], params=params).json()
    return nested(payload, "data", "public_metrics").get("followers_count") if platform == "X (Twitter)" else payload.get("followers_count")
