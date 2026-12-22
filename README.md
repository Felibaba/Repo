# Daily Animate2 video publisher

Script from `data/content.json` → your TTS → Animate2 in Chrome → MP4 → Zernio.
No AI API is called. Animate2 is not copied or modified: the workflow checks out `Felibaba/Animate2` each run.

## 1. Upload to GitHub
Create a new repository (private is fine), then upload everything in this folder, including the hidden `.github` folder.
From a computer: `git init && git add -A && git commit -m start && git branch -M main`, then add your remote and push.
In the GitHub web UI, if `.github` will not upload, use **Add file → Create new file**, name it `.github/workflows/daily-content.yml` and paste the contents.

## 2. Add scripts (`data/content.json`)
Add objects to the list. Rules:
- `id` must be unique and **never reused**.
- `status` must be `"unused"`. The sample item is `"draft"` so it cannot be published by accident.
- Platform names: `tiktok`, `instagram`, `youtube`, `facebook`, `linkedin`, `threads`.
- The first comment is sent to all of these except TikTok.

To add more later, just edit the file. The automation never writes to it.

## 3. TTS setup
Ask your TTS provider for: endpoint URL, HTTP method, how the key is sent, a sample JSON request, and what comes back.
The service must answer in one request (job-and-poll APIs are not supported) with MP3 or WAV.

| Name | Type | Example |
|---|---|---|
| `TTS_API_URL` | Secret | your endpoint |
| `TTS_API_KEY` | Secret | your key (leave unset if none) |
| `TTS_BODY_TEMPLATE` | Variable | `{"YOUR_TEXT_FIELD": "{{script}}"}` |
| `TTS_METHOD` | Variable | default `POST` |
| `TTS_AUTH_HEADER` / `TTS_AUTH_PREFIX` | Variable | default `Authorization` / `Bearer ` |
| `TTS_RESPONSE_TYPE` | Variable | `audio` (default), `json_url`, `json_base64` |
| `TTS_RESPONSE_FIELD` | Variable | dot path, e.g. `data.url` |

For a key header with no prefix, GitHub cannot store an empty variable: edit the `TTS_AUTH_PREFIX` line in the workflow to `""`.

## 4. Zernio
1. Sign in at zernio.com and connect your social accounts.
2. Create an API key in the dashboard.
3. Save it as the secret `ZERNIO_API_KEY`.

If you have two accounts on one platform, set the variable `ZERNIO_ACCOUNT_IDS`, e.g. `{"instagram":"ACCOUNT_ID"}`.
For TikTok, the publisher sends your consent and "content previewed" confirmations and allows comments, duets and stitches.
Review your scripts first, and edit `build_payload` if you want other choices. `TIKTOK_PRIVACY` defaults to `PUBLIC_TO_EVERYONE`.

## 5. Secrets and variables
Repository **Settings → Secrets and variables → Actions**.
- Secrets: `TTS_API_URL`, `TTS_API_KEY`, `ZERNIO_API_KEY`
- Variables: the TTS ones above, plus optional `PUBLISH_ENABLED`, `VIDEO_SCALE` (`1.5` = 1080×1920, `1` = 720×1280), `RENDER_TIMEOUT` (seconds), `ANIMATE2_REF` (pin a commit)

## 6. Enable Actions
Open the **Actions** tab and enable workflows. Under **Settings → Actions → General → Workflow permissions**, choose **Read and write**.
If `main` is branch-protected, the bot cannot save state and the run will stop.

## 7. Test, then go live
1. Put one real script in `content.json` with status `unused`.
2. **Actions → Daily content → Run workflow**, keep **dry_run** ticked.
3. Download the run's artifact. Watch `video.mp4`: check voice, lips, captions and length.
4. Run again with dry_run unticked to publish one real post.
5. When happy, set the variable `PUBLISH_ENABLED` to `true`. Until then, scheduled runs are dry runs.

## 8. Change the time
Edit the `cron` line (UTC). Lagos is UTC+1, so `0 17 * * *` is 6 pm Lagos. GitHub may start scheduled runs late.

## 9. How state is kept
Runners are temporary, so status lives in `data/publishing_history.json`, committed to the repo:
`in_progress` → `publishing` (saved **before** the request is sent) → `published`.
- A failure before publishing releases the item. After 3 failures it becomes `failed`.
- An unclear publish outcome stays `publishing`. The next run asks Zernio (by `externalId`) before doing anything.
- `needs_review` (partial or failed on a platform) is never reposted automatically. Retry it in Zernio.

To retry a `failed` item, delete its entry from the history file.

## 10. Troubleshooting
Open the run log and artifact: `pipeline.log`, `error.png`, `browser.log`, `animate2_source.txt`.

| Problem | Check |
|---|---|
| TTS rejected | URL, key, body template |
| Waiting for `#ux` timed out | Animate2 did not accept the audio |
| Render timeout | Raise `RENDER_TIMEOUT`, or set `VIDEO_SCALE=1` |
| "NO audio track" warning | Linux Chrome may not encode AAC; the audio is added with ffmpeg, so check lip sync |
| Zernio account error | Reconnect the account in Zernio |
| Push failed | Workflow permissions or branch protection |

Schedules in inactive public repositories can be disabled by GitHub; re-enable in the Actions tab.
