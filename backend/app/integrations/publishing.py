"""Official platform publishing transports. Creation and verification are separate operations."""
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import os
import re
from urllib.parse import quote, urlsplit

import httpx


class DeliveryError(Exception):
    def __init__(self, message, *, retry_after=None, uncertain=False):
        super().__init__(message)
        self.retry_after, self.uncertain = retry_after, uncertain


@dataclass(frozen=True)
class ImageAsset:
    data: bytes
    mime: str
    public_url: str | None = None


class Adapter:
    limit = 0
    scopes: frozenset[str] = frozenset()

    def __init__(self, client, token, account):
        self.client, self.account = client, account
        self.before_create = None
        self.headers = {"Authorization": f"Bearer {token}"}

    def request(self, method, url, *, creates=False, signed=False, **kwargs):
        if creates and self.before_create:
            self.before_create()
        try:
            response = self.client.request(method, url, headers={} if signed else self.headers, **kwargs)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise DeliveryError("Provider connection unavailable.", retry_after=30) from None
        except httpx.RequestError:
            raise DeliveryError("Provider request did not complete.", retry_after=None if creates else 30,
                                uncertain=creates) from None
        status = response.status_code
        if status == 429:
            delay = response.headers.get("Retry-After", "60")
            try:
                seconds = int(delay)
            except ValueError:
                try:
                    seconds = int((parsedate_to_datetime(delay) - datetime.now(UTC)).total_seconds())
                except (ValueError, TypeError):
                    seconds = 60
            raise DeliveryError("Provider rate limit.", retry_after=max(1, seconds))
        if status >= 500:
            raise DeliveryError(f"Provider returned HTTP {status}.", retry_after=None if creates else 30,
                                uncertain=creates)
        if status in {401, 403}:
            raise DeliveryError("Provider rejected the token or permission. Reconnect the account.")
        if not response.is_success:
            raise DeliveryError(f"Provider rejected the request (HTTP {status}).")
        return response

    @staticmethod
    def field(response, *keys):
        try:
            value = response.json()
            for key in keys:
                value = value[key]
            if isinstance(value, str) and value:
                return value
        except (ValueError, TypeError, KeyError):
            pass
        raise DeliveryError("Provider response omitted the expected identifier.", uncertain=True)


class LinkedIn(Adapter):
    limit = 3000
    base = "https://api.linkedin.com/rest/"
    scopes = frozenset({"w_member_social"})

    def __init__(self, client, token, account):
        super().__init__(client, token, account)
        self.headers.update({"LinkedIn-Version": os.getenv("PUBLISH_LINKEDIN_VERSION", "202607"),
                             "X-Restli-Protocol-Version": "2.0.0"})

    def upload_image(self, image: ImageAsset) -> dict:
        response = self.request("POST", self.base + "images?action=initializeUpload",
                                json={"initializeUploadRequest": {"owner": self.account}})
        upload = self.field(response, "value", "uploadUrl")
        urn = self.field(response, "value", "image")
        host = urlsplit(upload)
        if host.scheme != "https" or host.hostname != "www.linkedin.com" or host.username or host.password:
            raise DeliveryError("LinkedIn returned an unexpected image upload URL.")
        self.request("PUT", upload, content=image.data)
        return {"id": urn}

    def create(self, text, image):
        payload = {"author": self.account, "commentary": text, "visibility": "PUBLIC",
                   "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [],
                                    "thirdPartyDistributionChannels": []},
                   "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False}
        if isinstance(image, tuple):
            if not 2 <= len(image) <= 20:
                raise DeliveryError("LinkedIn supports 2 to 20 images in a multi-image post.")
            payload["content"] = {"multiImage": {"images": [self.upload_image(item) for item in image]}}
        elif image:
            payload["content"] = {"media": self.upload_image(image)}
        response = self.request("POST", self.base + "posts", creates=True, json=payload)
        identifier = response.headers.get("x-restli-id")
        if response.status_code != 201 or not identifier or not re.fullmatch(r"urn:li:(?:share|ugcPost):[0-9]+", identifier):
            raise DeliveryError("LinkedIn did not confirm creation.", uncertain=True)
        return identifier

    def verify(self, identifier):
        # This read requires the applicable LinkedIn read entitlement.
        result = self.request("GET", self.base + "posts/" + quote(identifier, safe="")).json()
        if result.get("id") != identifier or result.get("lifecycleState") != "PUBLISHED":
            raise DeliveryError("LinkedIn has not confirmed publication.", uncertain=True)
        return "https://www.linkedin.com/feed/update/" + identifier + "/"


class Facebook(Adapter):
    limit = 63206
    scopes = frozenset({"pages_manage_posts", "pages_read_engagement"})
    base = "https://graph.facebook.com/" + os.getenv("PUBLISH_META_VERSION", "v27.0") + "/"

    def create(self, text, image):
        if image:
            response = self.request("POST", self.base + self.account + "/photos", creates=True,
                                    data={"caption": text, "published": "true"},
                                    files={"source": ("post-image", image.data, image.mime)})
            return self.field(response, "post_id")
        return self.field(self.request("POST", self.base + self.account + "/feed", creates=True,
                                       data={"message": text}), "id")

    def verify(self, identifier):
        result = self.request("GET", self.base + quote(identifier, safe=""),
                              params={"fields": "id,is_published,permalink_url"}).json()
        if result.get("id") != identifier or result.get("is_published") is not True:
            raise DeliveryError("Facebook has not confirmed publication.", uncertain=True)
        return result.get("permalink_url")


class Instagram(Adapter):
    limit = 2200
    scopes = frozenset({"instagram_business_basic", "instagram_business_content_publish"})
    base = "https://graph.instagram.com/" + os.getenv("PUBLISH_META_VERSION", "v27.0") + "/"

    def create(self, text, image):
        if not image or image.mime != "image/jpeg" or not image.public_url:
            raise DeliveryError("Instagram requires a JPEG served through the publishing media URL.")
        container = self.field(self.request("POST", self.base + self.account + "/media",
                               data={"image_url": image.public_url, "caption": text}), "id")
        status = self.request("GET", self.base + quote(container, safe=""),
                              params={"fields": "status_code"}).json().get("status_code")
        if status != "FINISHED":
            raise DeliveryError("Instagram has not prepared the image container.", retry_after=60)
        return self.field(self.request("POST", self.base + self.account + "/media_publish", creates=True,
                                       data={"creation_id": container}), "id")

    def verify(self, identifier):
        result = self.request("GET", self.base + quote(identifier, safe=""),
                              params={"fields": "id,permalink,timestamp"}).json()
        if result.get("id") != identifier or not result.get("timestamp"):
            raise DeliveryError("Instagram has not confirmed publication.", uncertain=True)
        return result.get("permalink")


class X(Adapter):
    limit = 280
    scopes = frozenset({"tweet.write", "tweet.read", "users.read"})
    base = "https://api.x.com/2/"

    def create(self, text, image):
        payload = {"text": text}
        if image:
            result = self.request("POST", self.base + "media/upload",
                                  files={"media": ("post-image", image.data, image.mime)},
                                  data={"media_category": "tweet_image"})
            payload["media"] = {"media_ids": [self.field(result, "data", "id")]}
        return self.field(self.request("POST", self.base + "tweets", creates=True, json=payload), "data", "id")

    def verify(self, identifier):
        result = self.request("GET", self.base + "tweets/" + quote(identifier, safe=""))
        if self.field(result, "data", "id") != identifier:
            raise DeliveryError("X has not confirmed publication.", uncertain=True)
        return "https://x.com/i/web/status/" + identifier


ADAPTERS = {"LinkedIn": LinkedIn, "Facebook": Facebook, "Instagram": Instagram, "X (Twitter)": X}
