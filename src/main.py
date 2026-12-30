"""Daily pipeline. DRY_RUN=1 renders a video without publishing or changing state."""
import json, logging, os, sys, time
from pathlib import Path

import tts_client, animate2_renderer
from content_manager import ContentManager, ROOT
from zernio_publisher import Zernio, UnknownOutcome, build_payload

OUT = ROOT / "output"
log = logging.getLogger("main")


def settle(manager, content_id, post):
    """Map a Zernio post status onto our state. True only when confirmed published."""
    status, post_id = post.get("status"), post.get("_id")
    (OUT / "publish_response.json").write_text(json.dumps(post, indent=2), "utf-8")
    if status == "published":
        manager.record(content_id, "published", post_id=post_id,
                       urls=[p.get("platformPostUrl") for p in post.get("platforms", [])])
        log.info("Published content %s", content_id)
        return True
    if status == "scheduled" and post.get("scheduledFor"):
        manager.record(content_id, "publishing", post_id=post_id)    # next run confirms it
        log.info("Scheduled in Zernio for %s", post.get("scheduledFor"))
        return True
    if status in ("scheduled", "publishing", "processing", "pending"):
        manager.record(content_id, "publishing", post_id=post_id)
        log.warning("Zernio has not finished (%s); the next run will check again", status)
    else:
        manager.record(content_id, "needs_review", post_id=post_id, last_error=f"Zernio status: {status}")
        log.error("Post is '%s'. Fix or retry it in the Zernio dashboard (post %s)", status, post_id)
    return False


def preview_link(video):
    """Upload the dry-run video to Zernio's temporary storage (no post is created) and show its link."""
    if not os.getenv("ZERNIO_API_KEY"):
        return
    try:
        url = Zernio().upload(video)
    except Exception as e:                       # a preview problem must not fail the dry run
        log.warning("No preview link: %s", e)
        return
    log.info("WATCH THE VIDEO: %s", url)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(f"## [▶ Watch the dry run video]({url})\n")


def run(dry_run):
    OUT.mkdir(exist_ok=True)
    manager = ContentManager()
    zernio = None if dry_run else Zernio()

    if not dry_run:
        for item in manager.pending():                    # reconcile before anything new
            rec = manager.history()[str(item["id"])]
            posts = [zernio.get_post(rec["post_id"])] if rec.get("post_id") else zernio.find(item["id"])
            if posts:
                if not settle(manager, item["id"], posts[0]):
                    return 1
                continue                                  # confirmed: still post today's item
            log.info("No post exists for %s; releasing it", item["id"])
            manager.release(item["id"], "publish request never reached Zernio")

    item = manager.next_unused()
    if not item:
        log.error("No unused content left. Add scripts to data/content.json")
        return 1
    cid = item["id"]
    log.info("Selected content %s (dry run: %s)", cid, dry_run)
    if not dry_run:
        manager.record(cid, "in_progress")                # pushed claim, before any work
    try:
        if not dry_run and zernio.find(cid):
            manager.record(cid, "needs_review", last_error="Zernio already has a post with this id")
            return 1
        accounts = {} if dry_run else zernio.accounts(item["platforms"])   # fail before rendering
        voice = tts_client.synthesize(item["script"], OUT)
        video = animate2_renderer.render(item["script"], voice,
                                         os.getenv("APP_DIR") or ROOT / "animate2", OUT)
        if dry_run:
            log.info("Dry run complete: %s", video)
            preview_link(video)
            return 0
        payload = build_payload(item, zernio.upload(video), accounts)
        manager.record(cid, "publishing")                 # pushed BEFORE the request leaves
        post = zernio.create(payload)
        for _ in range(20):                               # TikTok can take a few minutes
            waiting = ("publishing", "processing", "pending") if os.getenv("POST_TIME") else \
                      ("scheduled", "publishing", "processing", "pending")
            if post.get("status") not in waiting:
                break
            time.sleep(30)
            post = zernio.get_post(post["_id"])
    except UnknownOutcome as e:
        log.error("Outcome unknown (%s). Left as 'publishing'; next run reconciles", e)
        return 1
    except Exception as e:
        log.exception("Pipeline failed")
        # once marked 'publishing' a post may exist, so only reconciliation may release it
        if not dry_run and manager.history().get(str(cid), {}).get("status") != "publishing":
            manager.release(cid, e)
        return 1
    return 0 if settle(manager, cid, post) else 1


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler(OUT / "pipeline.log")])
    try:
        sys.exit(run(os.getenv("DRY_RUN") == "1"))
    except Exception:
        log.exception("Stopped safely")
        sys.exit(1)
