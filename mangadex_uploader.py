#!/usr/bin/env python3
"""
MangaDex Chapter Uploader
Uploads a chapter ZIP to MangaDex at a scheduled time.

If a chapter with the same volume + chapter number already exists under your group,
the script will ask whether you want to replace it instead of creating a new one.

Credentials and default group IDs are read from auth.toml (git-ignored).
Per-series settings are read from a series config file (e.g. seriesName.toml).
Per-upload details (zip path, chapter, volume, title, schedule) are passed as CLI args.

Usage:
    python mangadex_uploader.py --series seriesName.toml \
        --zip "{windows file loation}" \
        --chapter 1 \
        --volume 1 \
        --schedule "2025-05-19 11:00:00"

All scheduled times are treated as America/New_York (Eastern).
"""

import argparse
import os
import sys
import time
import zipfile
import tempfile
import shutil
import requests

try:
    import tomllib          # Python 3.11+
except ModuleNotFoundError:
    try:
        import tomli as tomllib   # pip install tomli
    except ModuleNotFoundError:
        print("[Error] Python 3.11+ is required, or install tomli: pip install tomli")
        sys.exit(1)

from datetime import datetime
from zoneinfo import ZoneInfo


BASE_URL           = "https://api.mangadex.org"
ALLOWED_EXTENSIONS = {"jpg", "jpeg", "png", "gif"}
BATCH_SIZE         = 5
TIMEZONE           = ZoneInfo("America/New_York")

SCRIPT_DIR       = os.path.dirname(os.path.abspath(__file__))
AUTH_CONFIG_PATH = os.path.join(SCRIPT_DIR, "auth.toml")


# ─────────────────────────────────────────────
# Config loading
# ─────────────────────────────────────────────

def load_toml(path: str) -> dict:
    if not os.path.isfile(path):
        print(f"[Config] File not found: {path}")
        sys.exit(1)
    with open(path, "rb") as f:
        return tomllib.load(f)


def load_auth() -> dict:
    cfg = load_toml(AUTH_CONFIG_PATH)
    for key in ("username", "password"):
        if key not in cfg.get("auth", {}):
            print(f"[Config] auth.toml is missing [auth].{key}")
            sys.exit(1)
    return cfg


def load_series(path: str) -> dict:
    cfg = load_toml(path)
    if "manga_id" not in cfg.get("series", {}):
        print(f"[Config] Series config is missing [series].manga_id")
        sys.exit(1)
    return cfg


# ─────────────────────────────────────────────
# Authentication
# ─────────────────────────────────────────────

def login(username: str, password: str) -> str:
    print(f"[Auth] Logging in as '{username}'...")
    r = requests.post(
        f"{BASE_URL}/auth/login",
        json={"username": username, "password": password},
    )
    if not r.ok:
        print(f"[Auth] Login failed: {r.status_code} {r.text}")
        sys.exit(1)
    token = r.json()["token"]["session"]
    print("[Auth] Login successful.")
    return token


def auth_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ─────────────────────────────────────────────
# Chapter lookup
# ─────────────────────────────────────────────

def find_existing_chapter(
    token: str,
    manga_id: str,
    group_ids: list[str],
    chapter: str,
    volume: str | None,
    language: str,
) -> dict | None:
    """
    Search for an existing chapter on MangaDex matching this manga, group(s),
    chapter number, volume, and language. Returns the chapter data dict if found,
    or None if no match exists.
    """
    print(f"[Lookup] Checking for existing Vol.{volume or '?'} Ch.{chapter} under your group(s)...")

    params = {
        "manga":               manga_id,
        "chapter":             chapter,
        "translatedLanguage[]": language,
        "includes[]":          "scanlation_group",
        "limit":               100,
    }
    if volume:
        params["volume"] = volume

    r = requests.get(
        f"{BASE_URL}/chapter",
        headers=auth_headers(token),
        params=params,
    )
    if not r.ok:
        print(f"[Lookup] Warning: chapter search failed ({r.status_code}), skipping duplicate check.")
        return None

    group_id_set = set(g.lower() for g in group_ids)

    for ch in r.json().get("data", []):
        # Check if any of the chapter's scanlation groups match ours
        relationships = ch.get("relationships", [])
        ch_group_ids  = {
            rel["id"].lower()
            for rel in relationships
            if rel["type"] == "scanlation_group"
        }
        if ch_group_ids & group_id_set:
            attrs = ch["attributes"]
            print(f"[Lookup] Found existing chapter:")
            print(f"  Chapter ID : {ch['id']}")
            print(f"  Volume     : {attrs.get('volume') or 'N/A'}")
            print(f"  Chapter    : {attrs.get('chapter')}")
            print(f"  Title      : {attrs.get('title') or 'N/A'}")
            print(f"  Published  : {attrs.get('publishAt', 'unknown')}")
            print(f"  URL        : https://mangadex.org/chapter/{ch['id']}")
            return ch

    print("[Lookup] No existing chapter found — will upload as new.")
    return None


# ─────────────────────────────────────────────
# Session management
# ─────────────────────────────────────────────

def get_active_session(token: str) -> str | None:
    r = requests.get(f"{BASE_URL}/upload", headers=auth_headers(token))
    if r.ok:
        return r.json()["data"]["id"]
    return None


def abandon_session(token: str, session_id: str):
    print(f"[Session] Abandoning existing session {session_id}...")
    r = requests.delete(f"{BASE_URL}/upload/{session_id}", headers=auth_headers(token))
    if r.ok:
        print("[Session] Session abandoned.")
    else:
        print(f"[Session] Warning: could not abandon session: {r.status_code} {r.text}")


def create_new_session(token: str, manga_id: str, group_ids: list[str]) -> str:
    """Start a fresh upload session for a new chapter."""
    print(f"[Session] Creating new upload session...")
    r = requests.post(
        f"{BASE_URL}/upload/begin",
        headers={**auth_headers(token), "Content-Type": "application/json"},
        json={"manga": manga_id, "groups": group_ids},
    )
    if not r.ok:
        print(f"[Session] Failed to create session: {r.status_code} {r.text}")
        sys.exit(1)
    session_id = r.json()["data"]["id"]
    print(f"[Session] Session created: {session_id}")
    return session_id


def create_edit_session(token: str, chapter_id: str, chapter_version: int) -> str:
    """Start an edit session for an existing chapter, replacing all its pages."""
    print(f"[Session] Creating edit session for chapter {chapter_id} (version {chapter_version})...")
    r = requests.post(
        f"{BASE_URL}/upload/begin/{chapter_id}",
        headers={**auth_headers(token), "Content-Type": "application/json"},
        json={"version": chapter_version},
    )
    if not r.ok:
        print(f"[Session] Failed to create edit session: {r.status_code} {r.text}")
        sys.exit(1)
    session_id = r.json()["data"]["id"]
    print(f"[Session] Edit session created: {session_id}")
    return session_id


# ─────────────────────────────────────────────
# ZIP extraction
# ─────────────────────────────────────────────

def extract_images(zip_path: str, extract_dir: str) -> list[dict]:
    print(f"[ZIP] Extracting {zip_path}...")
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extract_dir)

    pages = []
    for root, _, files in os.walk(extract_dir):
        for filename in files:
            ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
            if ext not in ALLOWED_EXTENSIONS:
                continue
            pages.append({
                "filename": filename,
                "extension": ext,
                "path": os.path.join(root, filename),
            })

    if not pages:
        print("[ZIP] No valid image files found in ZIP. Aborting.")
        sys.exit(1)

    pages.sort(key=lambda p: p["filename"])
    print(f"[ZIP] Found {len(pages)} image(s).")
    return pages


# ─────────────────────────────────────────────
# Image uploading
# ─────────────────────────────────────────────

def upload_images(token: str, session_id: str, pages: list[dict]) -> list[dict]:
    successful = []
    failed     = []
    batches    = [pages[i:i + BATCH_SIZE] for i in range(0, len(pages), BATCH_SIZE)]

    for batch_num, batch in enumerate(batches, start=1):
        print(f"[Upload] Uploading batch {batch_num}/{len(batches)} ({len(batch)} file(s))...")
        files = [
            (
                f"file{idx}",
                (page["filename"], open(page["path"], "rb"), f"image/{page['extension']}"),
            )
            for idx, page in enumerate(batch, start=1)
        ]
        try:
            r = requests.post(
                f"{BASE_URL}/upload/{session_id}",
                headers=auth_headers(token),
                files=files,
            )
            for _, (_, fh, _) in files:
                fh.close()

            if r.ok:
                data = r.json().get("data", [])
                for session_file in data:
                    successful.append({
                        "id":       session_file["id"],
                        "filename": session_file["attributes"]["originalFileName"],
                    })
                uploaded_filenames = {s["filename"] for s in successful}
                for page in batch:
                    if page["filename"] not in uploaded_filenames:
                        failed.append(page)
                print(f"[Upload] Batch {batch_num}: ✓ {len(data)} uploaded, ✗ {len(batch) - len(data)} failed")
                for err in r.json().get("errors", []):
                    print(f"  [Error] {err.get('detail', err)}")
            else:
                print(f"[Upload] Batch {batch_num} failed entirely: {r.status_code}")
                print(r.text)
                failed.extend(batch)
        except Exception as e:
            import traceback
            print(f"[Upload] Exception during batch {batch_num}: {e}")
            traceback.print_exc()
            failed.extend(batch)

    if failed:
        print(f"\n[Upload] WARNING: {len(failed)} page(s) failed to upload:")
        for p in failed:
            print(f"  - {p['filename']}")
        if input("Continue with partial upload? (y/n): ").strip().lower() != "y":
            sys.exit(1)

    print(f"[Upload] {len(successful)} page(s) successfully uploaded.")
    return successful


# ─────────────────────────────────────────────
# Commit
# ─────────────────────────────────────────────

def commit_session(
    token: str,
    session_id: str,
    successful: list[dict],
    chapter: str,
    volume: str | None,
    title: str | None,
    language: str,
) -> str:
    successful_sorted = sorted(successful, key=lambda p: p["filename"])
    page_order        = [p["id"] for p in successful_sorted]

    chapter_draft = {
        "volume":             volume,
        "chapter":            chapter,
        "title":              title,
        "translatedLanguage": language,
    }

    print(f"[Commit] Committing {len(page_order)} pages...")
    print(f"  Volume: {volume or 'N/A'} | Chapter: {chapter} | Title: {title or 'N/A'} | Lang: {language}")

    r = requests.post(
        f"{BASE_URL}/upload/{session_id}/commit",
        headers={**auth_headers(token), "Content-Type": "application/json"},
        json={"chapterDraft": chapter_draft, "pageOrder": page_order},
    )

    if r.ok:
        chapter_id = r.json()["data"]["id"]
        print(f"[Commit] ✅ Success!")
        print(f"  Chapter ID : {chapter_id}")
        print(f"  URL        : https://mangadex.org/chapter/{chapter_id}")
        return chapter_id
    else:
        print(f"[Commit] Failed: {r.status_code}")
        print(r.text)
        sys.exit(1)


# ─────────────────────────────────────────────
# Scheduler
# ─────────────────────────────────────────────

def wait_until(schedule_str: str):
    """Block until the given Eastern time (YYYY-MM-DD HH:MM:SS)."""
    target = datetime.strptime(schedule_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=TIMEZONE)
    now    = datetime.now(tz=TIMEZONE)
    delta  = (target - now).total_seconds()

    if delta <= 0:
        print(f"[Schedule] {schedule_str} ET is in the past — uploading now.")
        return

    target_utc = target.astimezone(ZoneInfo("UTC"))
    print(f"[Schedule] Scheduled for : {schedule_str} ET")
    print(f"           (UTC)          : {target_utc.strftime('%Y-%m-%d %H:%M:%S')} UTC")
    print(f"           Waiting        : {delta / 3600:.2f} hours ({int(delta)}s)")

    while True:
        now       = datetime.now(tz=TIMEZONE)
        remaining = (target - now).total_seconds()
        if remaining <= 0:
            break
        mins, secs = divmod(int(remaining), 60)
        print(f"  [{now.strftime('%H:%M:%S')} ET] {mins}m {secs}s remaining...", end="\r")
        time.sleep(min(60, remaining))

    print(f"\n[Schedule] Time reached — starting upload!")


# ─────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Upload a manga chapter ZIP to MangaDex, optionally at a scheduled Eastern time."
    )
    parser.add_argument(
        "--series", required=True, metavar="SERIES_CONFIG",
        help="Path to a series TOML config file (e.g. seriesName.toml)",
    )
    parser.add_argument("--zip",      required=True, dest="zip_path",
                        help="Path to the chapter ZIP file")
    parser.add_argument("--chapter",  required=True,
                        help='Chapter number, e.g. "1" or "2.5"')
    parser.add_argument("--volume",   default=None,
                        help='Volume number, e.g. "1" (optional)')
    parser.add_argument("--title",    default=None,
                        help="Chapter subtitle (optional)")
    parser.add_argument("--schedule", default=None,
                        help='Upload at this Eastern time: "YYYY-MM-DD HH:MM:SS"')

    args = parser.parse_args()

    # ── Load configs ──────────────────────────────
    auth_cfg   = load_auth()
    series_cfg = load_series(args.series)

    username  = auth_cfg["auth"]["username"]
    password  = auth_cfg["auth"]["password"]
    group_ids = auth_cfg["auth"].get("group_ids", [])
    group_ids = series_cfg["series"].get("group_ids", group_ids)
    manga_id  = series_cfg["series"]["manga_id"]
    language  = series_cfg["series"].get("language", "en")

    # ── Validate ZIP ──────────────────────────────
    if not os.path.isfile(args.zip_path):
        print(f"[Error] ZIP not found: {args.zip_path}")
        sys.exit(1)

    # ── Wait if scheduled ─────────────────────────
    if args.schedule:
        wait_until(args.schedule)

    # ── Upload ────────────────────────────────────
    tmp_dir = tempfile.mkdtemp(prefix="mangadex_upload_")
    try:
        pages = extract_images(args.zip_path, tmp_dir)
        token = login(username, password)

        # ── Check for existing chapter ────────────
        existing_chapter = find_existing_chapter(
            token, manga_id, group_ids,
            chapter=args.chapter,
            volume=args.volume,
            language=language,
        )

        use_edit_session   = False
        existing_ch_id     = None
        existing_ch_version = None

        if existing_chapter:
            print("[Info] A chapter already exists. Replacing all files with new zip.")
            use_edit_session    = True
            existing_ch_id      = existing_chapter["id"]
            existing_ch_version = existing_chapter["attributes"]["version"]
        else:
            print("[Info] No existing chapter found, proceeding as a fresh upload.")

        # ── Handle any leftover session ───────────
        active = get_active_session(token)
        if active:
            abandon_session(token, active)

        # ── Create session (new or edit) ──────────
        if use_edit_session:
            session_id = create_edit_session(token, existing_ch_id, existing_ch_version)
        else:
            session_id = create_new_session(token, manga_id, group_ids)

        # ── Upload pages ──────────────────────────
        successful = upload_images(token, session_id, pages)

        if not successful:
            print("[Error] No pages uploaded successfully. Aborting.")
            sys.exit(1)

        # ── Commit ────────────────────────────────
        chapter_id = commit_session(
            token, session_id, successful,
            chapter=args.chapter,
            volume=args.volume,
            title=args.title,
            language=language,
        )
        print(f"FINAL_URL: https://mangadex.org/chapter/{chapter_id}")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
