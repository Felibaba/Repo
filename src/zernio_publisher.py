"""Zernio API: presign -> PUT -> POST /v1/posts. Docs: https://docs.zernio.com"""
import json, logging, os, time, uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import requests

log = logging.getLogger("zernio")
BASE = "https://zernio.com/api/v1"
FIRST_COMMENT = {"instagram", "facebook", "youtube", "linkedin", "threads"}


class PublishError(Exception):
    """Definitely nothing was posted: safe to try again later."""


class UnknownOutcome(Exception):
    """A post may or may not exist: must be reconciled before any retry."""


def external_id(content_id):
    return f"animate2-{content_id}"


def next_slot(hhmm, now=None):
    """Next occurrence of HH:MM in Lagos, at least 10 minutes away."""
    now = now or datetime.now(ZoneInfo("Africa/Lagos"))
    hour, minute = map(int, hhmm.split(":"))
    slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if slot < now + timedelta(minutes=10):
        slot += timedelta(days=1)
    return slot.strftime("%Y-%m-%dT%H:%M:%S")


def build_payload(item, media_url, accounts):
    tags = " ".join("#" + t.lstrip("#") for t in item.get("hashtags", []) if t.strip())
    platforms = []
    for name in item["platforms"]:
        entry = {"platform": name, "accountId": accounts[name]}
        comment = item.get("first_comment")
        if comment and name in FIRST_COMMENT:
            entry["platformSpecificData"] = {"firstComment": comment}
        elif comment:
            log.warning("First comment is not supported on %s; skipped", name)
        platforms.append(entry)
    body = {"content": f"{item['caption']}\n\n{tags}".strip(),
            "mediaItems": [{"type": "video", "url": media_url}],
            "platforms": platforms, "publishNow": True,
            "externalId": external_id(item["id"])}
    if "tiktok" in item["platforms"]:
        body["tiktokSettings"] = {
            "privacyLevel": os.getenv("TIKTOK_PRIVACY") or "PUBLIC_TO_EVERYONE",
            "allowComment": True, "allowDuet": True, "allowStitch": True,
            "contentPreviewConfirmed": True, "expressConsentGiven": True}
    if os.getenv("POST_TIME"):
        del body["publishNow"]
        body.update(scheduledFor=next_slot(os.environ["POST_TIME"]), timezone="Africa/Lagos")
    return body


class Zernio:
    def __init__(self, key=None):
        key = key or os.getenv("ZERNIO_API_KEY")
        if not key:
            raise PublishError("ZERNIO_API_KEY is not set")
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Bearer {key}"

    def _get(self, path, **params):
        for attempt in range(3):
            try:
                r = self.s.get(BASE + path, params=params, timeout=60)
                if r.ok:
                    return r.json()
                problem = f"HTTP {r.status_code} {r.text[:200]}"
            except (requests.RequestException, ValueError) as e:
                problem = type(e).__name__
            time.sleep(5 * (attempt + 1))
        raise PublishError(f"Zernio GET {path} failed: {problem}")

    def accounts(self, platforms):
        chosen = json.loads(os.getenv("ZERNIO_ACCOUNT_IDS") or "{}")
        listed = self._get("/accounts")["accounts"]
        for name in platforms:
            if name in chosen:
                continue
            found = [a["_id"] for a in listed if a["platform"] == name and a.get("isActive", True)]
            if len(found) != 1:
                raise PublishError(f"{len(found)} active {name} accounts; connect one or set ZERNIO_ACCOUNT_IDS")
            chosen[name] = found[0]
        return chosen

    def find(self, content_id):
        data = self._get("/posts", externalId=external_id(content_id))
        if "posts" not in data:
            raise PublishError("Unexpected response from GET /posts; refusing to risk a duplicate")
        return data["posts"]

    def get_post(self, post_id):
        return self._get(f"/posts/{post_id}")["post"]

    def upload(self, path):
        try:
            r = self.s.post(f"{BASE}/media/presign", timeout=60,
                            json={"filename": path.name, "contentType": "video/mp4"})
            r.raise_for_status()
            info = r.json()
            with open(path, "rb") as f:
                # plain requests.put: the API key must not be sent to the storage host
                requests.put(info["uploadUrl"], data=f, headers={"Content-Type": "video/mp4"},
                             timeout=900).raise_for_status()
            return info["publicUrl"]
        except (requests.RequestException, KeyError, ValueError) as e:
            raise PublishError(f"Video upload failed: {type(e).__name__}")

    def create(self, payload):
        """Return the post dict. Retries reuse one Idempotency-Key."""
        headers = {"Idempotency-Key": str(uuid.uuid4())}
        problem, uncertain = "", False
        for attempt in range(1, 5):
            try:
                r = self.s.post(f"{BASE}/posts", json=payload, headers=headers, timeout=(20, 600))
                data = r.json()
            except (requests.RequestException, ValueError) as e:
                problem, uncertain = type(e).__name__, True
                time.sleep(10 * attempt)
                continue
            if r.status_code in (200, 201, 207) and data.get("post"):
                return data["post"]
            problem = f"HTTP {r.status_code}: {data.get('error')}"
            if r.status_code == 409 and data.get("code") == "idempotency_conflict":
                uncertain = True
                time.sleep(int(r.headers.get("Retry-After", 30)))
            elif r.status_code == 409 and data.get("details", {}).get("existingPostId"):
                return self.get_post(data["details"]["existingPostId"])
            elif r.status_code >= 500 or r.status_code == 202:
                uncertain = True
                time.sleep(10 * attempt)
            else:
                break
        raise (UnknownOutcome if uncertain else PublishError)(problem)
