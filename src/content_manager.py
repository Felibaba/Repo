"""Content library (read-only, yours) + publishing state (written by the automation)."""
import json, logging, os, subprocess
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("content")
ROOT = Path(__file__).resolve().parents[1]
MAX_ATTEMPTS = 3


class ContentError(Exception):
    pass


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ContentManager:
    def __init__(self, content=None, history=None, persist=None):
        self.content_path = Path(content or ROOT / "data/content.json")
        self.history_path = Path(history or ROOT / "data/publishing_history.json")
        self.persist = os.getenv("PERSIST_GIT") == "1" if persist is None else persist

    def items(self):
        try:
            items = json.loads(self.content_path.read_text("utf-8"))
        except (OSError, ValueError) as e:
            raise ContentError(f"Cannot read content.json: {e}")
        if not isinstance(items, list) or not items:
            raise ContentError("content.json is empty")
        ids = [str(i.get("id", "")) for i in items]
        if "" in ids or len(ids) != len(set(ids)):
            raise ContentError("Every item needs a unique id")
        return items

    def history(self):
        if not self.history_path.exists():
            return {}
        # A damaged history must stop the run: treating it as empty would repost everything.
        return json.loads(self.history_path.read_text("utf-8"))

    @staticmethod
    def validate(item):
        for key in ("script", "caption"):
            if not isinstance(item.get(key), str) or not item[key].strip():
                return f"'{key}' is missing or empty"
        if not isinstance(item.get("platforms"), list) or not item["platforms"]:
            return "'platforms' must be a non-empty list"
        if not isinstance(item.get("hashtags", []), list):
            return "'hashtags' must be a list"
        return None

    def pending(self):
        """Items that reached the publishing stage but were never confirmed."""
        hist = self.history()
        return [i for i in self.items() if hist.get(str(i["id"]), {}).get("status") == "publishing"]

    def next_unused(self):
        hist = self.history()
        for item in self.items():
            rec = hist.get(str(item["id"]), {})
            # in_progress = a run died before anything was sent, so it is safe to take again
            if rec.get("status", "unused") not in ("unused", "in_progress"):
                continue
            if item.get("status", "unused") != "unused" or rec.get("attempts", 0) >= MAX_ATTEMPTS:
                continue
            problem = self.validate(item)
            if problem:
                log.warning("Skipping id %s: %s", item["id"], problem)
                continue
            return item
        return None

    def record(self, content_id, status, **extra):
        hist = self.history()
        rec = hist.setdefault(str(content_id), {})
        rec.update(status=status, updated_at=now(), **extra)
        if status == "published":
            rec["published_at"] = now()
            rec.pop("last_error", None)
        tmp = self.history_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(hist, indent=2) + "\n", "utf-8")
        tmp.replace(self.history_path)
        if self.persist:
            self._commit(f"content {content_id}: {status} [skip ci]")

    def release(self, content_id, error):
        attempts = self.history().get(str(content_id), {}).get("attempts", 0) + 1
        status = "failed" if attempts >= MAX_ATTEMPTS else "unused"
        self.record(content_id, status, attempts=attempts, last_error=str(error)[:500])

    def _commit(self, message):
        """Commit and push the history. A push that cannot succeed stops the pipeline."""
        def git(*args, check=True):
            return subprocess.run(["git", *args], cwd=ROOT, check=check, capture_output=True, text=True)
        git("add", str(self.history_path))
        git("commit", "-m", message)
        for _ in range(3):
            if git("push", check=False).returncode == 0:
                return
            if git("pull", "--rebase", check=False).returncode != 0:
                git("rebase", "--abort", check=False)
                break
        raise ContentError("Could not push publishing_history.json (conflict or permissions)")
