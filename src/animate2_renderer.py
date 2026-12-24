"""Drive the unmodified Animate2 page with Playwright and return a validated MP4."""
import base64, functools, json, logging, os, re, subprocess, threading, time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from playwright.sync_api import sync_playwright, Error as PlaywrightError
from tts_client import audio_duration

log = logging.getLogger("renderer")
PICTURES = Path(__file__).resolve().parents[1] / "data" / "pictures"
ARGS = ["--autoplay-policy=no-user-gesture-required", "--ignore-gpu-blocklist",
        "--enable-unsafe-swiftshader", "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows"]


class RenderError(Exception):
    pass


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json",
                          str(path)], capture_output=True, text=True)
    if out.returncode:
        raise RenderError("Downloaded file is not a valid video")
    return json.loads(out.stdout)


def finalize(raw, voice, out):
    """Validate, and convert to H.264/AAC if the browser produced something else."""
    raw, out = Path(raw), Path(out)
    if raw.stat().st_size < 10_000:
        raise RenderError("Video is empty or far too small")
    info = probe(raw)
    streams = {s["codec_type"]: s for s in info["streams"]}
    if "video" not in streams:
        raise RenderError("No video stream in the render")
    wanted = audio_duration(voice)
    length = float(info["format"].get("duration") or 0)
    # MediaRecorder output can lack a duration header; it is re-checked after conversion.
    v_ok = streams["video"]["codec_name"] == "h264"
    a = streams.get("audio")
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(raw)]
    if a is None:
        log.warning("Render has NO audio track; adding the TTS audio. Check lip sync.")
        cmd += ["-i", str(voice), "-map", "0:v:0", "-map", "1:a:0", "-shortest"]
    cmd += ["-c:v", "copy"] if v_ok and length else ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20"]
    cmd += ["-c:a", "copy" if a and a["codec_name"] == "aac" else "aac", "-movflags", "+faststart", str(out)]
    if subprocess.run(cmd).returncode:
        raise RenderError("ffmpeg could not process the render")
    final = float(probe(out)["format"]["duration"])
    if final < wanted - 1.5:
        raise RenderError(f"Video is cut short: {final:.1f}s for {wanted:.1f}s of audio")
    return out


def render(script, voice, app_dir, out_dir):
    app_dir, out_dir = Path(app_dir), Path(out_dir)
    if not (app_dir / "index.html").exists():
        raise RenderError(f"Animate2 index.html not found in {app_dir}")
    scale = os.getenv("VIDEO_SCALE") or "1.5"          # 1 = 720x1280, 1.5 = 1080x1920
    timeout = int(os.getenv("RENDER_TIMEOUT") or 900)
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(app_dir)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    console, errors = [], []
    try:
        with sync_playwright() as p:
            options = {"headless": os.getenv("HEADLESS") == "1", "args": ARGS}
            channel = os.getenv("BROWSER_CHANNEL", "chrome")   # real Chrome has H.264
            if channel:
                options["channel"] = channel
            browser = p.chromium.launch(**options)
            context = browser.new_context(accept_downloads=True, viewport={"width": 480, "height": 1000})
            page = context.new_page()
            page.on("console", lambda m: console.append(f"{m.type}: {m.text}"))
            page.on("pageerror", lambda e: errors.append(str(e)))
            try:
                page.goto(f"http://127.0.0.1:{server.server_port}/index.html", timeout=60_000)
                for selector in ("#sc", "#af", "#rc", "#ql"):
                    page.wait_for_selector(selector, state="attached", timeout=30_000)
                caps = page.evaluate("""() => ({webcodecs: 'VideoEncoder' in window,
                    webgl: !!document.createElement('canvas').getContext('webgl')})""")
                log.info("Browser capabilities: %s", caps)
                page.fill("#sc", script)
                page.set_input_files("#af", str(voice))
                page.wait_for_selector("#ux", state="visible", timeout=90_000)   # "Remove" = audio accepted
                _add_pictures(page, script)
                page.select_option("#ql", scale)
                page.click("#rc", timeout=60_000)
                _wait_for_render(page, errors, timeout)
                raw = out_dir / "raw.mp4"
                _save_video(page, raw)
            except (PlaywrightError, RenderError) as e:
                try:
                    page.screenshot(path=str(out_dir / "error.png"), full_page=True)
                    console.append("status: " + (page.text_content("#st") or ""))
                except PlaywrightError:
                    pass
                raise RenderError(f"Render failed: {e}; page errors: {errors[:3]}")
            finally:
                (out_dir / "browser.log").write_text("\n".join(console + errors), "utf-8")
                browser.close()
    except PlaywrightError as e:
        raise RenderError(f"Browser could not start: {e}")
    finally:
        server.shutdown()
    return finalize(raw, voice, out_dir / "video.mp4")


def _add_pictures(page, script):
    """Upload data/pictures/* for [pic1], [pic2]... in number-aware filename order."""
    wanted = [int(n) for n in re.findall(r"\[\s*pic\s*(\d+)\s*\]", script, re.I)]
    if not wanted:
        return
    files = sorted((f for f in PICTURES.glob("*") if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")),
                   key=lambda f: [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", f.name)])
    if max(wanted) > len(files) or min(wanted) < 1:
        raise RenderError(f"Script uses [pic{max(wanted)}] but data/pictures has {len(files)} picture(s)")
    page.set_input_files("#pf", [str(f) for f in files])
    page.wait_for_function("n => document.querySelector('#ph').textContent.startsWith(n + ' picture')",
                           arg=len(files), timeout=60_000)


def _save_video(page, path):
    """Read the finished Blob (Animate2's `vidBlob`) directly; no download click needed."""
    data = page.evaluate("""() => new Promise((resolve, reject) => {
        if (typeof vidBlob === 'undefined' || !vidBlob) return reject(new Error('no finished video'));
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.split(',')[1]);
        reader.onerror = () => reject(reader.error);
        reader.readAsDataURL(vidBlob);
    })""")
    Path(path).write_bytes(base64.b64decode(data))


def _wait_for_render(page, errors, timeout):
    start, started, idle_since, last = time.time(), False, None, None
    while time.time() - start < timeout:
        # Not "#dw is visible": Animate2's CSS shows that row even while it has `hidden` set.
        if page.evaluate("() => typeof vidBlob !== 'undefined' && vidBlob !== null"):
            return
        busy = page.is_visible("#cx") or page.is_visible("#pg")
        started |= busy
        if started and not busy:
            idle_since = idle_since or time.time()
            if time.time() - idle_since > 30:
                raise RenderError(f"Rendering stopped without a video: {page.text_content('#st')}")
        else:
            idle_since = None
        if not started and time.time() - start > 60 and errors:
            raise RenderError("Page error before rendering started")
        status = page.text_content("#st")
        if status != last:
            log.info("Animate2: %s", status)
            last = status
        page.wait_for_timeout(2000)
    raise RenderError(f"Rendering timed out after {timeout}s")
