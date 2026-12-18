# MangaDex Chapter Uploader

A Python script that uploads a manga chapter from a ZIP file to MangaDex at a scheduled time.

---

## Requirements

- Python 3.11 or newer
- The `requests` library

Install the dependency with:

```
pip install requests
```

---

## File Layout

```
mangadex_uploader.py   ← the main script
auth.toml              ← your credentials (git-ignored, never commit this)
auth.toml.example      ← template showing the format of auth.toml
myfavoriteseries.toml         ← example series config
.gitignore
```

Add one `.toml` file per series. `auth.toml` is the only file that should never be committed to git.

---

## Setup

### 1. Create your auth.toml

Copy the example file and fill it in:

```
cp auth.toml.example auth.toml
```

Then edit `auth.toml`:

```toml
[auth]
username  = "pespositotlr"
password  = "your_password"
group_ids = ["aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"]
```

- **username** — your MangaDex username, no `@`
- **password** — your MangaDex password
- **group_ids** — your scanlation group UUID, found in your group's MangaDex URL:
  `https://mangadex.org/group/YOUR-UUID-HERE/your-group-name`

### 2. Create a series config

Make one `.toml` file per series. For example, `myfavoriteseries.toml`:

```toml
[series]
manga_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
language = "en"
```

- **manga_id** — the UUID from the manga's MangaDex URL:
  `https://mangadex.org/title/THIS-UUID/series-name`
- **language** — translation language code (default `en`)
- **group_ids** — optional; add this to override the global group from `auth.toml` for this series only

---

## Usage

```
python mangadex_uploader.py --series SERIES_CONFIG --zip ZIP_PATH --chapter NUM [options]
```

### Arguments

| Argument | Required | Description |
|---|---|---|
| `--series` | Yes | Path to your series `.toml` file |
| `--zip` | Yes | Path to the chapter ZIP file |
| `--chapter` | Yes | Chapter number, e.g. `1` or `2.5` |
| `--volume` | No | Volume number, e.g. `1` |
| `--title` | No | Chapter subtitle, if it has one (not the series title) |
| `--schedule` | No | Upload at this Eastern time: `"YYYY-MM-DD HH:MM:SS"` |
| `--no-partial` | No | Never commit a chapter with missing pages: abandon the upload session instead. This is also what happens when stdin is not a terminal (e.g. run by another script). |

A failed page batch is retried up to 4 times (10s, 30s, 60s, 120s apart) before its pages count as missing. If pages are still missing, an interactive run asks whether to commit the partial chapter; an unattended run (or `--no-partial`) abandons the session, so an existing chapter is left unchanged.

### Examples

Upload immediately:
```
python mangadex_uploader.py --series myfavoriteseries.toml --zip "C:\My Files\My Favorite Series\Chapter 1\Chp1.zip" --chapter 1 --volume 1
```

Upload at a scheduled time:
```
python mangadex_uploader.py --series myfavoriteseries.toml --zip "C:\My Files\My Favorite Series\Chapter 1\Chp1.zip" --chapter 1 --volume 1 --schedule "2026-05-19 11:00:00"
```

---

## Scheduling

All scheduled times are **Eastern (America/New_York)**, which automatically handles EST/EDT daylight saving changes.

When `--schedule` is used, the script waits locally on your machine and uploads when the time is reached. This means:

- Your computer needs to stay on and the terminal needs to stay open for the entire wait
- If your PC goes to sleep or the terminal is closed, the upload will not happen
- To be safe, set your PC's sleep setting to **Never** for the night before a scheduled upload (Windows: Settings → System → Power & Sleep)

The script prints a countdown while it waits and shows the equivalent UTC time for reference.

---

## Replacing an Existing Chapter

If you need to re-upload a chapter to fix errors (wrong pages, wrong order, etc.), the script handles this automatically.

Every time you run it, it checks MangaDex for an existing chapter that matches your group, manga, language, volume, and chapter number. If one is found, it shows you the details and asks what you want to do:

```
[Lookup] Found existing chapter:
  Chapter ID : 11224abcd-...
  Volume     : 1
  Chapter    : 1
  Title      : N/A
  Published  : 2026-03-01T00:00:00+00:00
  URL        : https://mangadex.org/chapter/11224abcd-...

A chapter already exists. Replacing all files with new zip.:
```

Originally I had this prompting the user y/n if you wanted to replace the original but I've never NOT wanted to replace the original. And replacing the original usually has no downside. There's a possible tradeoff of not having a guardraile here, but I'm opting for speed and avoiding needing to do a lot of confirmations.

The command to replace is exactly the same as a normal upload — no extra flags needed:

```
python mangadex_uploader.py --series myfavoriteseries.toml --zip "C:\My Files\My Favorite Series\Chapter 1\Chp1_fixed.zip" --chapter 1 --volume 1
```

---

## ZIP File Requirements

MangaDex only accepts individual image files — not archives. The script handles this automatically by extracting your ZIP before uploading.

- Accepted formats: **JPEG, PNG, GIF**
- Max file size: 20MB per image
- Max total: 500 images or 150MB per chapter
- Max resolution: 10,000 × 10,000 pixels per image
- **Page order is determined by filename**, sorted alphabetically. Use zero-padded filenames to ensure correct order — e.g. `001.png`, `002.png`, not `1.png`, `2.png`, `10.png`.

---

## First Upload Note

The first time you upload a chapter to a manga, MangaDex holds it for **manual staff review** before it appears on the site. This usually takes a few hours but can take up to 48 hours. Subsequent uploads are auto-approved (though they still take 1–5 minutes to process).
