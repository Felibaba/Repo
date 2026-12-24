"""Provider-agnostic TTS client. The request shape comes entirely from configuration."""
import base64, json, logging, os, re, subprocess, time
from pathlib import Path
import requests

log = logging.getLogger("tts")


class TTSError(Exception):
    pass


def audio_duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                          "format=duration", "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    try:
        return float(out.stdout.strip())
    except ValueError:
        return 0.0


def fill(node, script):
    if isinstance(node, str):
        return node.replace("{{script}}", script)
    if isinstance(node, dict):
        return {k: fill(v, script) for k, v in node.items()}
    if isinstance(node, list):
        return [fill(v, script) for v in node]
    return node


def dig(data, path):
    for part in path.split("."):
        data = data[int(part)] if isinstance(data, list) else data[part]
    return data


def request(method, url, **kw):
    for attempt in range(1, 4):
        try:
            r = requests.request(method, url, timeout=(20, 240), **kw)
            if r.status_code < 500 and r.status_code != 429:
                if not r.ok:
                    raise TTSError(f"TTS request rejected: HTTP {r.status_code} {r.text[:300]}")
                return r
            problem = f"HTTP {r.status_code}"
        except requests.RequestException as e:
            problem = type(e).__name__
        log.warning("TTS attempt %d failed: %s", attempt, problem)
        if attempt < 3:
            time.sleep(10 * attempt)
    raise TTSError(f"TTS service unavailable: {problem}")


def spoken(script):
    """Remove [bracketed cues] and emoji so the voice reads only the words."""
    text = re.sub(r"\[[^\]]*\]", " ", script)
    text = re.sub("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u20E3]", "", text)
    return re.sub(r" +([.,!?;:])", r"\1", " ".join(text.split()))


def synthesize(script, out_dir):
    script = spoken(script)
    if not script:
        raise TTSError("Script has no words once cues and emoji are removed")
    url = os.getenv("TTS_API_URL")
    template = os.getenv("TTS_BODY_TEMPLATE")
    if not url or not template:
        raise TTSError("Set TTS_API_URL and TTS_BODY_TEMPLATE (see README)")
    headers = {}
    if os.getenv("TTS_API_KEY"):
        headers[os.getenv("TTS_AUTH_HEADER") or "Authorization"] = \
            os.getenv("TTS_AUTH_PREFIX", "Bearer ") + os.environ["TTS_API_KEY"]
    r = request(os.getenv("TTS_METHOD") or "POST", url, headers=headers,
                json=fill(json.loads(template), script))
    kind = os.getenv("TTS_RESPONSE_TYPE") or "audio"
    try:
        if kind == "audio":
            data = r.content
        elif kind == "json_url":
            data = request("GET", dig(r.json(), os.environ["TTS_RESPONSE_FIELD"])).content
        elif kind == "json_base64":
            data = base64.b64decode(dig(r.json(), os.environ["TTS_RESPONSE_FIELD"]))
        else:
            raise TTSError(f"Unknown TTS_RESPONSE_TYPE: {kind}")
    except (KeyError, IndexError, ValueError, TypeError) as e:
        raise TTSError(f"Unexpected TTS response: {e!r}")
    if not data:
        raise TTSError("TTS returned empty audio")
    ext = "wav" if data[:4] == b"RIFF" else "mp3"
    path = Path(out_dir) / f"voice.{ext}"
    path.write_bytes(data)
    if audio_duration(path) < 0.5:
        raise TTSError("TTS response is not playable audio")
    return path
