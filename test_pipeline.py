import json, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import content_manager, zernio_publisher as z, animate2_renderer as r

ITEM = {"id": 1, "script": "Hi", "caption": "Cap", "hashtags": ["a"], "first_comment": "c",
        "platforms": ["tiktok", "instagram"], "status": "unused"}


class Content(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp())
        (d / "c.json").write_text(json.dumps([ITEM, {**ITEM, "id": 2}]))
        self.m = content_manager.ContentManager(d / "c.json", d / "h.json", persist=False)

    def test_states(self):
        self.m.record(1, "published")
        self.assertEqual(self.m.next_unused()["id"], 2)
        self.m.record(2, "publishing")
        self.assertIsNone(self.m.next_unused())
        self.assertEqual([i["id"] for i in self.m.pending()], [2])

    def test_three_failures(self):
        for _ in range(3):
            self.m.release(1, "boom")
        self.assertEqual(self.m.next_unused()["id"], 2)


def reply(code, body):
    return mock.Mock(status_code=code, json=lambda: body, headers={})


class Publisher(unittest.TestCase):
    def test_payload(self):
        p = z.build_payload(ITEM, "https://x/v.mp4", {"tiktok": "t", "instagram": "i"})
        self.assertEqual(p["content"], "Cap\n\n#a")
        self.assertNotIn("platformSpecificData", p["platforms"][0])
        self.assertEqual(p["platforms"][1]["platformSpecificData"]["firstComment"], "c")
        self.assertEqual(p["externalId"], "animate2-1")

    @mock.patch("time.sleep")
    def test_retry_reuses_key(self, _):
        c = z.Zernio("k")
        c.s.post = mock.Mock(side_effect=[reply(503, {}), reply(201, {"post": {"status": "published"}})])
        self.assertEqual(c.create({})["status"], "published")
        keys = {call.kwargs["headers"]["Idempotency-Key"] for call in c.s.post.call_args_list}
        self.assertEqual(len(keys), 1)

    @mock.patch("time.sleep")
    def test_errors(self, _):
        c = z.Zernio("k")
        c.s.post = mock.Mock(return_value=reply(400, {"error": "bad"}))
        self.assertRaises(z.PublishError, c.create, {})
        c.s.post = mock.Mock(return_value=reply(503, {}))
        self.assertRaises(z.UnknownOutcome, c.create, {})


class Pipeline(unittest.TestCase):
    """main.run with a real git remote; TTS, renderer and Zernio are faked."""
    def test_claim_crash_reconcile(self):
        import main
        d = Path(tempfile.mkdtemp())
        git = lambda *a, cwd: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout
        git("init", "--bare", "-b", "main", "remote.git", cwd=d)
        git("clone", "remote.git", "work", cwd=d)
        w = d / "work"
        (w / "c.json").write_text(json.dumps([ITEM]))
        (w / "h.json").write_text("{}")
        for a in (["config", "user.email", "t@t"], ["config", "user.name", "t"], ["add", "."],
                  ["commit", "-m", "i"], ["push", "-u", "origin", "HEAD:main"]):
            git(*a, cwd=w)
        api = mock.Mock()
        api.find.return_value = []
        api.accounts.return_value = {"tiktok": "t", "instagram": "i"}
        api.upload.return_value = "https://x/v.mp4"
        api.create.side_effect = z.UnknownOutcome("timeout")
        mgr = lambda: content_manager.ContentManager(w / "c.json", w / "h.json", persist=True)
        with mock.patch.object(content_manager, "ROOT", w), mock.patch.object(main, "OUT", d), \
             mock.patch.object(main, "ContentManager", mgr), mock.patch.object(main, "Zernio", lambda: api), \
             mock.patch.object(main.tts_client, "synthesize"), mock.patch.object(main.animate2_renderer, "render"):
            self.assertEqual(main.run(False), 1)
            self.assertIn('"publishing"', git("show", "main:h.json", cwd=d / "remote.git"))
            api.find.return_value = [{"_id": "p1", "status": "published", "platforms": []}]
            self.assertEqual(main.run(False), 0)
        self.assertIn('"published"', git("show", "main:h.json", cwd=d / "remote.git"))
        self.assertEqual(api.create.call_count, 1)


class Render(unittest.TestCase):
    """Uses a STAND-IN page with the same element ids. It does not test Animate2 itself."""
    def test_browser_flow(self):
        d = Path(tempfile.mkdtemp())
        ff = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi"]
        subprocess.run(ff + ["-i", "sine=duration=2", str(d / "v.wav")], check=True)
        subprocess.run(ff + ["-i", "testsrc=duration=2:size=720x1280", "-pix_fmt", "yuv420p",
                             str(d / "out.mp4")], check=True)
        (d / "index.html").write_text("""<textarea id=sc></textarea><input type=file id=af>
<button id=ux hidden>x</button><button id=rc>s</button><select id=ql><option value=1.5>h</option></select>
<button id=cx hidden>c</button><div id=st></div><div id=dw hidden><a id=dl href=out.mp4 download>d</a></div>
<script>af.onchange=()=>ux.hidden=false;rc.onclick=()=>{cx.hidden=false;setTimeout(()=>dw.hidden=false,500)}</script>""")
        with mock.patch.dict("os.environ", {"BROWSER_CHANNEL": "", "HEADLESS": "1"}):
            video = r.render("Hi", d / "v.wav", d, d)
        kinds = {s["codec_type"] for s in r.probe(video)["streams"]}
        self.assertEqual(kinds, {"video", "audio"})


if __name__ == "__main__":
    unittest.main()
