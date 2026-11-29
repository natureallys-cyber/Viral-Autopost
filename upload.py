import os
import re
import sys
import json
import time
import random
import mimetypes
import requests

GDRIVE_CLIENT_ID = os.environ["GDRIVE_CLIENT_ID"].strip()
GDRIVE_CLIENT_SECRET = os.environ["GDRIVE_CLIENT_SECRET"].strip()
GDRIVE_REFRESH_TOKEN = os.environ["GDRIVE_REFRESH_TOKEN"].strip()
GDRIVE_FOLDER_ID = os.environ["GDRIVE_FOLDER_ID"].strip()
FB_PAGE_ID = os.environ["FB_PAGE_ID"].strip()
FB_PAGE_TOKEN = os.environ["FB_PAGE_TOKEN"].strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

HISTORY_FILE = "posted_videos.txt"
CAPTION_HISTORY_FILE = "posted_captions.json"

FALLBACK_CAPTIONS = [
    "Watch till the very end—you won't see this coming! 👀\n\n#viral #mustwatch #trending #fyp #share",
    "What would you do if you were in this situation? Drop your thoughts below! 👇\n\n#trending #viralvideos #watchtilltheend #fyp #reaction",
    "This deserves way more attention than it gets. Every second hits different! 🔥\n\n#mustwatch #viral #trendingnow #reels #explore",
    "Can't stop replaying this! Tag someone who needs to see it today. 🙌\n\n#viral #fyp #trending #share #mustwatch",
    "Nobody talks about this enough, yet everyone feels it. Agree or disagree? 💭\n\n#real #trending #viralpost #thoughts #community",
    "Wait for that final moment—completely changes everything you just saw! 🤯\n\n#plottwist #viral #mustwatch #fyp #unbelievable",
]


def enforce_lowercase_hashtags(text):
    return re.sub(r"#\w+", lambda m: m.group(0).lower(), text)


def load_caption_history():
    if os.path.exists(CAPTION_HISTORY_FILE):
        try:
            with open(CAPTION_HISTORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return data
        except Exception:
            pass
    return []


def save_caption_history(history):
    with open(CAPTION_HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2, ensure_ascii=False)


def normalize_body(text):
    body = text.split("#")[0].strip().lower()
    body = re.sub(r"[^\w\s]", "", body)
    return re.sub(r"\s+", " ", body).strip()


def is_duplicate_caption(candidate, past_captions):
    cand_norm = normalize_body(candidate)
    if not cand_norm:
        return True

    cand_words = cand_norm.split()
    cand_start = " ".join(cand_words[:4])

    for old in past_captions:
        old_norm = normalize_body(old)
        if cand_norm == old_norm:
            return True
        old_words = old_norm.split()
        old_start = " ".join(old_words[:4])
        if len(cand_words) >= 4 and cand_start == old_start:
            return True
    return False


def get_active_gemini_models():
    free_tier_priority = [
        "gemini-3.8-flash",
        "gemini-3.6-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-2.5-flash",
    ]
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}"
        res = requests.get(url, timeout=30)
        if res.status_code == 200:
            models = res.json().get("models", [])
            available_names = {
                m.get("name", "").replace("models/", "")
                for m in models
                if "generateContent" in m.get("supportedGenerationMethods", [])
            }
            ordered = [m for m in free_tier_priority if m in available_names]
            blocked_keywords = ("omni", "audio", "tts", "image", "robotics", "computer-use", "customtools", "exp")
            for name in sorted(available_names, reverse=True):
                lower_name = name.lower()
                if "flash" in lower_name and name not in ordered:
                    if not any(bad in lower_name for bad in blocked_keywords):
                        ordered.append(name)
            if ordered:
                return ordered[:4]
    except Exception as e:
        print("Model list fetch warning:", e)
    return free_tier_priority[:4]


def upload_video_to_gemini(local_path, mime_type, display_name):
    file_size = os.path.getsize(local_path)
    start_url = f"https://generativelanguage.googleapis.com/upload/v1beta/files?key={GEMINI_API_KEY}"
    headers = {
        "X-Goog-Upload-Protocol": "resumable",
        "X-Goog-Upload-Command": "start",
        "X-Goog-Upload-Header-Content-Length": str(file_size),
        "X-Goog-Upload-Header-Content-Type": mime_type,
        "Content-Type": "application/json",
    }
    res = requests.post(start_url, headers=headers, json={"file": {"display_name": display_name}}, timeout=60)
    res.raise_for_status()
    upload_url = res.headers["X-Goog-Upload-URL"]

    with open(local_path, "rb") as f:
        upload_headers = {
            "Content-Length": str(file_size),
            "X-Goog-Upload-Offset": "0",
            "X-Goog-Upload-Command": "upload, finalize",
        }
        up_res = requests.post(upload_url, headers=upload_headers, data=f, timeout=300)
        up_res.raise_for_status()
        file_info = up_res.json()["file"]

    file_name = file_info["name"]
    file_uri = file_info["uri"]

    for _ in range(40):
        status_res = requests.get(
            f"https://generativelanguage.googleapis.com/v1beta/{file_name}?key={GEMINI_API_KEY}",
            timeout=30,
        )
        status_res.raise_for_status()
        state = status_res.json().get("state")
        if state == "ACTIVE":
            return file_name, file_uri
        if state == "FAILED":
            raise RuntimeError("Gemini video processing failed.")
        time.sleep(3)

    raise TimeoutError("Gemini video processing timed out.")


def generate_unique_video_caption(local_path, mime_type, original_name, past_captions):
    if not GEMINI_API_KEY:
        print("Warning: GEMINI_API_KEY missing hai, unique fallback caption use ho raha hai.")
        unused = [c for c in FALLBACK_CAPTIONS if not is_duplicate_caption(c, past_captions)]
        return random.choice(unused or FALLBACK_CAPTIONS)

    recent_list = past_captions[-30:]
    avoid_block = ""
    if recent_list:
        formatted_old = "\n".join(f"- {c.splitlines()[0]}" for c in recent_list)
        avoid_block = (
            "\n\nSTRICT ANTI-REPEAT RULE: Below are captions already used on previous videos. "
            "Do NOT reuse any of these opening words, sentence structures, or phrases:\n"
            f"{formatted_old}\n"
        )

    angles = [
        "Open with a sharp observation about what happens in the video, then ask viewers for their take.",
        "Highlight the emotional mood, tension, or surprise twist shown in this clip without cliché clickbait.",
        "Spark a relatable comment debate by asking viewers what choice they would make in this exact scenario.",
        "Describe the key story moment or visual detail directly in plain, engaging American English.",
        "Create curiosity around the turning point or message of this video with a fresh conversational hook.",
        "Write a punchy, authentic reaction line that makes viewers want to share this video with a friend.",
    ]

    active_models = get_active_gemini_models()
    print("Using Gemini models:", active_models)

    gemini_file_name = None
    try:
        gemini_file_name, file_uri = upload_video_to_gemini(local_path, mime_type, original_name)

        for attempt in range(3):
            chosen_angle = angles[(len(past_captions) + attempt) % len(angles)]
            prompt = (
                "Watch and listen carefully to this entire video to understand everything happening—its exact topic, "
                "genre, story, dialogue/narration, mood, and visual details. Write a completely fresh, natural 1-to-2 "
                "line Facebook video caption tailored for a USA audience that fits this exact video. "
                f"STYLE DIRECTION: {chosen_angle} "
                "End with 4 to 5 relevant hashtags matching the video's content. "
                "MANDATORY RULE: Every single hashtag MUST be written in all lowercase (small) letters only—zero capital letters. "
                "Output ONLY the final caption text with no quotation marks or extra notes."
                f"{avoid_block}"
            )

            parts = [
                {"file_data": {"mime_type": mime_type, "file_uri": file_uri}},
                {"text": prompt},
            ]

            payload = {
                "contents": [{"parts": parts}],
                "generationConfig": {
                    "temperature": 1.0 + (attempt * 0.1),
                },
            }

            for model_name in active_models:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
                try:
                    res = requests.post(url, json=payload, timeout=180)
                    if res.status_code == 200:
                        data = res.json()
                        caption = data["candidates"][0]["content"]["parts"][0]["text"].strip().strip('"\' ')
                        if caption:
                            caption = enforce_lowercase_hashtags(caption)
                            if not is_duplicate_caption(caption, past_captions):
                                return caption
                            print(f"Attempt {attempt + 1}: Similar opening detected, regenerating...")
                            break
                    else:
                        print(f"Gemini ({model_name}) Warning:", res.status_code, res.text[:200])
                except Exception as model_err:
                    print(f"Gemini ({model_name}) Timeout/Error:", model_err)
    except Exception as e:
        print("Gemini Caption Error:", e)
    finally:
        if gemini_file_name:
            try:
                requests.delete(
                    f"https://generativelanguage.googleapis.com/v1beta/{gemini_file_name}?key={GEMINI_API_KEY}",
                    timeout=30,
                )
            except Exception:
                pass

    unused = [c for c in FALLBACK_CAPTIONS if not is_duplicate_caption(c, past_captions)]
    return random.choice(unused or FALLBACK_CAPTIONS)


def get_gdrive_access_token():
    res = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": GDRIVE_CLIENT_ID,
            "client_secret": GDRIVE_CLIENT_SECRET,
            "refresh_token": GDRIVE_REFRESH_TOKEN,
            "grant_type": "refresh_token",
        },
        timeout=30,
    )
    res.raise_for_status()
    return res.json()["access_token"]


def get_videos_in_folder(access_token):
    query = f"'{GDRIVE_FOLDER_ID}' in parents and mimeType contains 'video/' and trashed = false"
    res = requests.get(
        "https://www.googleapis.com/drive/v3/files",
        headers={"Authorization": f"Bearer {access_token}"},
        params={
            "q": query,
            "fields": "files(id, name, mimeType, createdTime)",
            "orderBy": "createdTime asc",
        },
        timeout=30,
    )
    res.raise_for_status()
    return res.json().get("files", [])


def download_file(access_token, file_id, local_path):
    url = f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media"
    with requests.get(
        url,
        headers={"Authorization": f"Bearer {access_token}"},
        stream=True,
        timeout=300,
    ) as r:
        r.raise_for_status()
        with open(local_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=65536):
                if chunk:
                    f.write(chunk)


def fb_post_json(url, data, files=None, phase="request"):
    for _ in range(2):
        res = requests.post(url, data=data, files=files, timeout=300)
        if res.text and res.text.strip():
            try:
                return res.json()
            except Exception:
                print(f"Facebook {phase} Non-JSON Response (HTTP {res.status_code}):", res.text[:300])
                sys.exit(1)
        print(f"Facebook {phase} returned empty response (HTTP {res.status_code}), retrying...")
        time.sleep(3)

    print(f"Facebook {phase} failed with empty response after retry.")
    sys.exit(1)


def upload_video_to_facebook(local_path, original_name, mime_type, caption):
    file_size = os.path.getsize(local_path)
    if file_size == 0:
        print("Error: Downloaded video file is empty (0 bytes).")
        sys.exit(1)

    url = f"https://graph-video.facebook.com/v27.0/{FB_PAGE_ID}/videos"

    start_data = fb_post_json(
        url,
        data={
            "access_token": FB_PAGE_TOKEN,
            "upload_phase": "start",
            "file_size": str(file_size),
        },
        phase="start",
    )
    if "upload_session_id" not in start_data:
        print("Facebook Video Start Error:", start_data)
        sys.exit(1)

    upload_session_id = start_data["upload_session_id"]
    video_id = start_data["video_id"]
    start_offset = int(start_data["start_offset"])
    end_offset = int(start_data["end_offset"])

    with open(local_path, "rb") as vid_file:
        while start_offset < end_offset:
            vid_file.seek(start_offset)
            chunk = vid_file.read(end_offset - start_offset)
            transfer_data = fb_post_json(
                url,
                data={
                    "access_token": FB_PAGE_TOKEN,
                    "upload_phase": "transfer",
                    "upload_session_id": upload_session_id,
                    "start_offset": str(start_offset),
                },
                files={"video_file_chunk": (original_name, chunk, mime_type)},
                phase="transfer",
            )
            if "start_offset" not in transfer_data:
                print("Facebook Video Transfer Error:", transfer_data)
                sys.exit(1)
            next_start = int(transfer_data["start_offset"])
            next_end = int(transfer_data["end_offset"])
            if next_start == start_offset:
                break
            start_offset = next_start
            end_offset = next_end

    finish_data = fb_post_json(
        url,
        data={
            "access_token": FB_PAGE_TOKEN,
            "upload_phase": "finish",
            "upload_session_id": upload_session_id,
            "description": caption,
        },
        phase="finish",
    )
    if not finish_data.get("success"):
        print("Facebook Video Finish Error:", finish_data)
        sys.exit(1)

    return video_id


def main():
    posted_ids = set()
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            posted_ids = {line.strip() for line in f if line.strip()}

    past_captions = load_caption_history()

    access_token = get_gdrive_access_token()
    videos = get_videos_in_folder(access_token)

    next_video = None
    for vid in videos:
        if vid["id"] not in posted_ids:
            next_video = vid
            break

    if not next_video:
        print("Koi nayi video nahi mili. Folder ki sab videos post ho chuki hain.")
        return

    mime_type = next_video.get("mimeType") or mimetypes.guess_type(next_video["name"])[0] or "video/mp4"
    print(f"Downloading video: {next_video['name']} ({mime_type})")
    ext = os.path.splitext(next_video["name"])[1] or ".mp4"
    local_file = "temp_video" + ext
    download_file(access_token, next_video["id"], local_file)

    caption = generate_unique_video_caption(local_file, mime_type, next_video["name"], past_captions)
    print("Generated Unique AI Caption:\n", caption)

    print(f"Uploading video to Facebook Page: {next_video['name']}")
    fb_video_id = upload_video_to_facebook(local_file, next_video["name"], mime_type, caption)
    print(f"Success! Facebook Video ID: {fb_video_id}")

    if os.path.exists(local_file):
        os.remove(local_file)

    with open(HISTORY_FILE, "a", encoding="utf-8") as f:
        f.write(next_video["id"] + "\n")

    past_captions.append(caption)
    save_caption_history(past_captions)


if __name__ == "__main__":
    main()
