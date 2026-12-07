"""Story2Video: Browser automation pipeline for story rewriting, prompts, and media."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import mimetypes
import os
import random
import re
import shutil
import string
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar

from prompts_config import render_prompt_1, render_prompt_2, render_prompt_3

try:
    from playwright.sync_api import (
        BrowserContext,
        Error as PlaywrightError,
        Locator,
        Page,
        Playwright,
        TimeoutError as PlaywrightTimeoutError,
        sync_playwright,
    )

    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    BrowserContext = Any  # type: ignore[misc,assignment]
    Locator = Any  # type: ignore[misc,assignment]
    Page = Any  # type: ignore[misc,assignment]
    Playwright = Any  # type: ignore[misc,assignment]
    PlaywrightError = Exception  # type: ignore[misc,assignment]
    PlaywrightTimeoutError = TimeoutError  # type: ignore[misc,assignment]
    sync_playwright = None  # type: ignore[assignment]
    PLAYWRIGHT_AVAILABLE = False


APP_ROOT = Path(r"D:\Story2Video_TheHub24_Data")
CHROME_PROFILE_DIR = APP_ROOT / "chrome_profile"
PROJECTS_DIR = APP_ROOT / "Projects"
PROJECTS_IMAGES_DIR = APP_ROOT / "projects_images"
SAVE_VIDEO_DIR = APP_ROOT / "SaveVideo"
SAVE_IMAGE_DIR = APP_ROOT / "SaveImage"
FOLLOW_OVERLAY_FILE = APP_ROOT / "follow_overlay.mp4"
ONEPUBLISH_CREDS_FILE = APP_ROOT / "wp_creds.json"
ONEPUBLISH_NOTE_FILE = APP_ROOT / "note.txt"

CHATGPT_URL = "https://chatgpt.com/"
GROK_URL = "https://grok.com/"
GROK_IMAGINE_URL = "https://grok.com/imagine"
FLOW_URL = "https://flow.google.com"
ONEPUBLISH_LOGIN_URL = "https://stories.vongtronluonggiac.com/admin/login"
ONEPUBLISH_POSTS_URL = "https://stories.vongtronluonggiac.com/admin/posts"
ONEPUBLISH_CREATE_URL = "https://thehub24.com/wp-admin/post-new.php"
WP_POST_NEW_URL = ONEPUBLISH_CREATE_URL

VALID_VIDEO_PROVIDERS = ("grok", "flow")

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
VIDEO_EXTENSIONS = (".mp4", ".webm", ".mov")

T = TypeVar("T")


class UserAbortError(Exception):
    """Raised when the user chooses to abort the pipeline during a manual pause."""


@dataclass
class PipelineHooks:
    """Optional callbacks allowing Story2Video to run inside a GUI instead of CMD."""

    on_log: Optional[Callable[[str], None]] = None
    on_pause: Optional[Callable[[str, str], str]] = None
    on_step_status: Optional[Callable[[str, str], None]] = None
    on_project_created: Optional[Callable[[Path], None]] = None
    on_wait_before_close: Optional[Callable[[Path], None]] = None
    coop_tick: Optional[Callable[[], None]] = None


_thread_hooks = threading.local()


def _get_hooks() -> Optional[PipelineHooks]:
    return getattr(_thread_hooks, "current", None)


def _coop_sleep(seconds: float) -> None:
    """Sleep while yielding periodically to a cooperative background video-render poller."""
    hooks = _get_hooks()
    if hooks is not None and hooks.coop_tick is not None and not getattr(_thread_hooks, "in_tick", False):
        _thread_hooks.in_tick = True
        try:
            hooks.coop_tick()
        finally:
            _thread_hooks.in_tick = False
    time.sleep(seconds)


def _emit_step_status(step_id: str, status: str) -> None:
    hooks = _get_hooks()
    if hooks is not None and hooks.on_step_status is not None:
        hooks.on_step_status(step_id, status)


def configure_console_encoding() -> None:
    """Ensure Windows console streams handle UTF-8 text without encoding errors."""
    for stream_name in ("stdout", "stderr", "stdin"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass


def load_onepublish_creds(creds_file: Path = ONEPUBLISH_CREDS_FILE) -> tuple[str, str]:
    """Load OnePublish credentials from local JSON config or environment variables."""
    username = os.environ.get("ONEPUBLISH_USERNAME", "").strip()
    password = os.environ.get("ONEPUBLISH_PASSWORD", "")
    if creds_file.is_file():
        try:
            data = json.loads(creds_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                username = str(data.get("username", username)).strip()
                password = str(data.get("password", password))
        except Exception:
            pass
    return username, password


def save_onepublish_creds(
    username: str,
    password: str,
    creds_file: Path = ONEPUBLISH_CREDS_FILE,
) -> Path:
    """Persist OnePublish credentials to a local JSON file outside the repo."""
    creds_file.parent.mkdir(parents=True, exist_ok=True)
    payload = {"username": username.strip(), "password": password}
    creds_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return creds_file


def generate_random_slug(length: int = 4) -> str:
    """Return a random lowercase ASCII slug of the requested length."""
    size = max(1, int(length))
    return "".join(random.choice(string.ascii_lowercase) for _ in range(size))


def count_words(text: str) -> int:
    """Count whitespace-delimited words in text."""
    return len(re.findall(r"\S+", text or ""))


_PART_HEADING_RE = re.compile(
    r"^\s*(?:[#*\-_]+\s*)*Part\s*(?:\d+|one|two|i{1,3})\b.*$",
    re.IGNORECASE | re.MULTILINE,
)
_CHAPTER_1_RE = re.compile(
    r"^\s*(?:#+\s*)?(?:\*{1,2})?Chapter\s*1\b[^\n]*$",
    re.IGNORECASE | re.MULTILINE,
)
_CHAPTER_2_RE = re.compile(
    r"^\s*(?:#+\s*)?(?:\*{1,2})?Chapter\s*2\b[^\n]*$",
    re.IGNORECASE | re.MULTILINE,
)


def prepare_onepublish_story(raw_story: str) -> dict[str, Any]:
    """Strip Part headings, extract title and chapters, and format for OnePublish."""
    cleaned = _PART_HEADING_RE.sub("", raw_story or "")
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    ch1_match = _CHAPTER_1_RE.search(cleaned)
    ch2_match = _CHAPTER_2_RE.search(cleaned)

    if ch1_match and ch2_match and ch2_match.start() > ch1_match.end():
        title_block = cleaned[: ch1_match.start()].strip()
        ch1_body = cleaned[ch1_match.end() : ch2_match.start()].strip()
        ch2_body = cleaned[ch2_match.end() :].strip()
    elif ch1_match:
        title_block = cleaned[: ch1_match.start()].strip()
        ch1_body = cleaned[ch1_match.end() :].strip()
        ch2_body = ""
    else:
        title_block = ""
        ch1_body = cleaned
        ch2_body = ""

    title = "Untitled Story"
    for line in title_block.splitlines():
        candidate = line.strip().strip("#*").strip()
        candidate = re.sub(r"^title\s*:\s*", "", candidate, flags=re.IGNORECASE).strip()
        if candidate:
            title = candidate
            break

    ch1_words = count_words(ch1_body)
    ch2_words = count_words(ch2_body)
    return {
        "title": title,
        "ch1_heading": f"Chapter 1 - {title} 123",
        "ch1_body": ch1_body,
        "ch2_heading": f"Chapter 2 - {title} 123",
        "ch2_body": ch2_body,
        "ch1_words": ch1_words,
        "ch2_words": ch2_words,
    }


def validate_chapters_min_words(raw_story: str, min_words: int = 3001) -> tuple[bool, int, int]:
    """Verify that both Chapter 1 and Chapter 2 meet the minimum word count."""
    parsed = prepare_onepublish_story(raw_story)
    w1 = int(parsed["ch1_words"])
    w2 = int(parsed["ch2_words"])
    return (w1 >= min_words and w2 >= min_words), w1, w2


def log(message: str, project_dir: Optional[Path] = None) -> None:
    """Print a timestamped status line, notify UI hook, and append to run.log."""
    timestamp = datetime.now().strftime("%H:%M:%S")
    line = f"[{timestamp}] {message}"
    print(line, flush=True)
    hooks = _get_hooks()
    if hooks is not None and hooks.on_log is not None:
        hooks.on_log(line)
    if project_dir is not None:
        log_path = project_dir / "run.log"
        try:
            with log_path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def _sanitize_folder_suffix(raw_name: Optional[str]) -> str:
    """Strip invalid Windows path characters from a user-supplied folder suffix."""
    if not raw_name:
        return ""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", raw_name.strip())
    return cleaned.strip(" ._")


def _create_dated_numbered_dir(
    base_dir: Path,
    label: str,
    custom_name: Optional[str] = None,
) -> Path:
    """Create a unique YYYY-MM-DD_<custom_name> or YYYY-MM-DD_HH-MM-SS_<label>_<n> directory."""
    base_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    safe_custom = _sanitize_folder_suffix(custom_name)
    if safe_custom:
        candidate = base_dir / f"{date_str}_{safe_custom}"
        suffix = 2
        while candidate.exists():
            candidate = base_dir / f"{date_str}_{safe_custom}_{suffix}"
            suffix += 1
        candidate.mkdir(parents=True, exist_ok=True)
        (candidate / "browser_downloads").mkdir(exist_ok=True)
        return candidate

    time_str = now.strftime("%H-%M-%S")
    idx = 1
    while any(base_dir.glob(f"{date_str}_*_{label}_{idx}")):
        idx += 1
    candidate = base_dir / f"{date_str}_{time_str}_{label}_{idx}"
    candidate.mkdir(parents=True, exist_ok=True)
    (candidate / "browser_downloads").mkdir(exist_ok=True)
    return candidate


def create_project_dir(
    base_projects_dir: Path = PROJECTS_DIR,
    custom_name: Optional[str] = None,
) -> Path:
    """Create a dated directory under Projects for Video Mode jobs."""
    return _create_dated_numbered_dir(base_projects_dir, "Video", custom_name=custom_name)


def create_image_project_dir(
    base_projects_dir: Path = PROJECTS_IMAGES_DIR,
    custom_name: Optional[str] = None,
) -> Path:
    """Create a dated directory under projects_images for Image Mode jobs."""
    return _create_dated_numbered_dir(base_projects_dir, "Hinh", custom_name=custom_name)


def build_media_output_stem(
    target_dir: Path,
    custom_name: Optional[str],
    fallback_prefix: str,
    index: int,
) -> Path:
    """Return an output file stem like <target_dir>/a_1 (without overwriting existing files)."""
    target_dir.mkdir(parents=True, exist_ok=True)
    prefix = _sanitize_folder_suffix(custom_name) or _sanitize_folder_suffix(fallback_prefix) or "media"
    base_stem = f"{prefix}_{index}"
    candidate = target_dir / base_stem
    suffix = 2
    while any(target_dir.glob(f"{candidate.name}.*")):
        candidate = target_dir / f"{base_stem}_{suffix}"
        suffix += 1
    return candidate


def build_final_video_path(
    target_dir: Path,
    custom_name: Optional[str],
    fallback_prefix: str,
) -> Path:
    """Return a non-colliding final .mp4 path like <target_dir>/<name>.mp4."""
    target_dir.mkdir(parents=True, exist_ok=True)
    prefix = _sanitize_folder_suffix(custom_name) or _sanitize_folder_suffix(fallback_prefix) or "story"
    candidate = target_dir / f"{prefix}.mp4"
    suffix = 2
    while candidate.exists():
        candidate = target_dir / f"{prefix}_{suffix}.mp4"
        suffix += 1
    return candidate


def _get_ffmpeg_executable() -> Optional[str]:
    """Locate ffmpeg from PATH or imageio-ffmpeg."""
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg  # type: ignore[import-not-found]

        return str(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        return None


def _video_has_audio(ffmpeg_exe: str, video_path: Path) -> bool:
    """Return True if the video file contains an audio stream."""
    try:
        kwargs: dict[str, Any] = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "ignore",
            "timeout": 15,
        }
        if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = subprocess.run([ffmpeg_exe, "-nostdin", "-i", str(video_path)], **kwargs)
        return "Audio:" in (proc.stderr or "")
    except Exception:
        return False


def merge_videos_with_follow_overlay(
    video_1_path: Path,
    video_2_path: Path,
    output_path: Path,
    overlay_path: Path = FOLLOW_OVERLAY_FILE,
    project_dir: Optional[Path] = None,
) -> Path:
    """Concatenate video_1 + video_2, chromakey green-screen Follow overlay, and save output_path."""
    if not video_1_path.is_file() or not video_2_path.is_file():
        raise FileNotFoundError("Thiếu video_1 hoặc video_2 để ghép.")

    ffmpeg_exe = _get_ffmpeg_executable()
    if not ffmpeg_exe:
        raise RuntimeError("Không tìm thấy FFmpeg / imageio-ffmpeg để ghép video.")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    has_a1 = _video_has_audio(ffmpeg_exe, video_1_path)
    has_a2 = _video_has_audio(ffmpeg_exe, video_2_path)
    both_audio = has_a1 and has_a2

    cmd: list[str] = [ffmpeg_exe, "-nostdin", "-y", "-i", str(video_1_path), "-i", str(video_2_path)]
    use_overlay = overlay_path.is_file()
    if use_overlay:
        cmd.extend(["-i", str(overlay_path)])

    filter_parts = [
        "[0:v]fps=30,setsar=1,format=yuv420p[v0]",
        "[1:v][v0]scale2ref[v1s][v0r]",
        "[v1s]fps=30,setsar=1,format=yuv420p[v1]",
    ]
    if both_audio:
        filter_parts.append("[v0r][0:a][v1][1:a]concat=n=2:v=1:a=1[base][outa]")
    else:
        filter_parts.append("[v0r][v1]concat=n=2:v=1:a=0[base]")

    if use_overlay:
        filter_parts.extend(
            [
                "[2:v][base]scale2ref[ovr][baseref]",
                "[ovr]colorkey=0x00FF00:0.22:0.08[ovr_key]",
                "[baseref][ovr_key]overlay=0:0:eof_action=pass,format=yuv420p[outv]",
            ]
        )
    else:
        filter_parts.append("[base]format=yuv420p[outv]")

    cmd.extend(["-filter_complex", ";".join(filter_parts), "-map", "[outv]"])
    if both_audio:
        cmd.extend(["-map", "[outa]", "-c:a", "aac", "-b:a", "192k"])
    elif has_a1 or has_a2:
        audio_idx = "0:a" if has_a1 else "1:a"
        cmd.extend(["-map", audio_idx, "-c:a", "aac", "-b:a", "192k", "-shortest"])

    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    )

    log(f"[FFmpeg] Đang ghép Video 1 + Video 2{' + Follow' if use_overlay else ''} -> {output_path}", project_dir)
    run_kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "ignore",
        "timeout": 600,
    }
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        run_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    proc = subprocess.run(cmd, **run_kwargs)
    if proc.returncode != 0 or not output_path.is_file() or output_path.stat().st_size < 20000:
        err_tail = (proc.stderr or "")[-600:]
        raise RuntimeError(f"FFmpeg ghép video thất bại (mã {proc.returncode}): {err_tail}")
    log(f"[FFmpeg] Đã ghép xong video thành phẩm: {output_path}", project_dir)
    return output_path


def save_text(path: Path, content: str) -> Path:
    """Write UTF-8 text to disk, ensuring parent folders exist."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


REWRITTEN_STORY_FOOTER = (
    "Thank you for your understanding and support! ❤️ If you want to see the full story, "
    "please comment “YES” below, give us a LIKE, and FOLLOW our page so you don’t miss the rest of the story! 👇\n"
    "I’ve updated the post with the FULL STORY. If you can’t see it [the blue text], try this: "
    'In the comment section pick ""Most relevant"" and switch it to All comments - then see '
    "𝐚 𝐥𝐢𝐧𝐞 𝐨𝐟 𝐛𝐥𝐮𝐞 𝐭𝐞𝐱𝐭—𝐭𝐚𝐩 𝐢𝐭 and it will take you to the full story. Enjoy the read!"
)


def format_rewritten_story_for_file(story: str) -> str:
    """Append 2 blank lines and the CTA footer when saving 01_rewritten_story.txt."""
    clean = (story or "").strip()
    if not clean:
        return ""
    return f"{clean}\n\n\n{REWRITTEN_STORY_FOOTER}"


def read_input_story() -> str:
    """Read multi-line story text or a .txt file path from the console."""
    print("\n" + "=" * 70)
    print("NHẬP TRUYỆN GỐC (INPUT STORY)")
    print("- Cách 1: Dán toàn bộ truyện (nhiều dòng), sau đó gõ END ở một dòng riêng rồi Enter.")
    print("- Cách 2: Dán đường dẫn tới file .txt (ví dụ: D:\\stories\\story1.txt) rồi Enter.")
    print("=" * 70)

    while True:
        lines: list[str] = []
        while True:
            try:
                line = input()
            except EOFError:
                break

            stripped = line.strip()
            if not lines and stripped:
                candidate = stripped.strip('"').strip("'")
                candidate_path = Path(candidate)
                if candidate.lower().endswith(".txt") and candidate_path.is_file():
                    content = candidate_path.read_text(encoding="utf-8").strip()
                    if content:
                        print(f"Đã đọc truyện từ file: {candidate_path}")
                        return content
                    print("File .txt bị rỗng. Vui lòng nhập lại:")
                    continue

            if stripped.upper() == "END":
                break
            lines.append(line)

        story = "\n".join(lines).strip()
        if story:
            return story
        print("Nội dung truyện đang trống. Vui lòng dán truyện hoặc đường dẫn .txt:")


def pause_for_user(
    reason: str,
    hint: str = "",
    page: Optional[Page] = None,
    project_dir: Optional[Path] = None,
) -> str:
    """Pause automation and wait for the user to resolve login/CAPTCHA/UI issues.

    Returns 'continue', 'skip', or 'quit'.
    """
    if page is not None:
        try:
            page.bring_to_front()
        except Exception:
            pass

    print("\n" + "!" * 70)
    print("[TẠM DỪNG - CẦN BẠN XỬ LÝ TRÊN TRÌNH DUYỆT]")
    print(f"Lý do: {reason}")
    if hint:
        print(f"Hướng dẫn: {hint}")
    print("!" * 70)
    log(f"PAUSE: {reason}", project_dir)

    hooks = _get_hooks()
    if hooks is not None and hooks.on_pause is not None:
        return hooks.on_pause(reason, hint)

    while True:
        try:
            choice = input(
                "👉 Sau khi xử lý xong, nhấn [Enter] để tiếp tục/thử lại "
                "(hoặc gõ 'skip' để bỏ qua bước này, 'quit' để thoát): "
            ).strip().lower()
        except EOFError:
            return "quit"

        if choice == "":
            return "continue"
        if choice in {"skip", "s"}:
            return "skip"
        if choice in {"quit", "q", "exit"}:
            return "quit"
        print("Lựa chọn không hợp lệ. Chỉ nhấn Enter, 'skip', hoặc 'quit'.")


def run_step_with_recovery(
    step_label: str,
    action: Callable[[], T],
    project_dir: Path,
    page_getter: Optional[Callable[[], Optional[Page]]] = None,
    manual_fallback: Optional[Callable[[], Optional[T]]] = None,
) -> Optional[T]:
    """Execute a workflow step with try/except retry, manual fallback, or skip."""
    while True:
        try:
            return action()
        except UserAbortError:
            raise
        except KeyboardInterrupt:
            raise UserAbortError("Người dùng đã nhấn Ctrl+C.")
        except Exception as exc:
            log(f"LỖI ở {step_label}: {type(exc).__name__}: {exc}", project_dir)
            page = page_getter() if page_getter else None
            decision = pause_for_user(
                reason=f"Gặp lỗi tại {step_label}: {exc}",
                hint=(
                    "Bạn có thể tự đăng nhập / vượt CAPTCHA / hoàn thành thao tác trên Chrome, "
                    "hoặc kiểm tra file đã lưu trong thư mục dự án rồi nhấn Enter."
                ),
                page=page,
                project_dir=project_dir,
            )
            if decision == "quit":
                raise UserAbortError(f"Người dùng dừng tại {step_label}.")
            if decision == "skip":
                log(f"Bỏ qua {step_label} theo yêu cầu người dùng.", project_dir)
                return None

            if manual_fallback is not None:
                fallback_result = manual_fallback()
                if fallback_result is not None:
                    log(f"Đã nhận dữ liệu thủ công cho {step_label}.", project_dir)
                    return fallback_result


def launch_browser_context(
    playwright: Playwright,
    profile_dir: Path,
    downloads_dir: Path,
    project_dir: Optional[Path] = None,
) -> BrowserContext:
    """Launch Chrome with a persistent profile directory and headed mode."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    downloads_dir.mkdir(parents=True, exist_ok=True)

    launch_kwargs: dict[str, Any] = {
        "user_data_dir": str(profile_dir),
        "headless": False,
        "accept_downloads": True,
        "downloads_path": str(downloads_dir),
        "no_viewport": True,
        "args": ["--start-maximized"],
    }

    while True:
        try:
            log(f"Đang mở Chrome với profile: {profile_dir}", project_dir)
            return playwright.chromium.launch_persistent_context(
                channel="chrome",
                **launch_kwargs,
            )
        except PlaywrightError as exc:
            message = str(exc)
            lower_msg = message.lower()
            if "executable" in lower_msg or "channel" in lower_msg or "not found" in lower_msg:
                log(
                    "Không tìm thấy Google Chrome bản hệ thống, chuyển sang Chromium của Playwright...",
                    project_dir,
                )
                return playwright.chromium.launch_persistent_context(**launch_kwargs)

            decision = pause_for_user(
                reason=f"Không thể khởi chạy Chrome profile ({message})",
                hint=(
                    "Nếu đang có cửa sổ Chrome khác dùng chung profile D:\\Story2Video\\chrome_profile, "
                    "hãy đóng cửa sổ đó rồi nhấn Enter để thử lại."
                ),
                project_dir=project_dir,
            )
            if decision != "continue":
                raise UserAbortError("Không thể khởi chạy trình duyệt.") from exc


def find_first_visible(
    page: Page,
    selectors: tuple[str, ...],
    timeout_ms: int = 1200,
    require_enabled: bool = False,
) -> Optional[Locator]:
    """Return the first visible (and optionally enabled) locator matching any selector."""
    deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
    while True:
        for selector in selectors:
            locator = page.locator(selector)
            try:
                count = locator.count()
            except PlaywrightError:
                continue
            for idx in range(min(count, 8)):
                candidate = locator.nth(idx)
                try:
                    if candidate.is_visible() and (not require_enabled or not candidate.is_disabled()):
                        return candidate
                except PlaywrightError:
                    continue
        if timeout_ms <= 0 or time.monotonic() >= deadline:
            return None
        time.sleep(0.2)


def click_first_visible(page: Page, selectors: tuple[str, ...], timeout_ms: int = 1500) -> bool:
    """Wait for and click the first visible and enabled element matching any selector."""
    locator = find_first_visible(page, selectors, timeout_ms=timeout_ms, require_enabled=True)
    if locator is None:
        return False
    try:
        locator.click()
        return True
    except PlaywrightError:
        return False


def has_captcha_or_cloudflare(page: Page) -> bool:
    """Detect Cloudflare/CAPTCHA verification gates without attempting any bypass."""
    try:
        title = page.title().lower()
    except PlaywrightError:
        title = ""

    if "just a moment" in title or "attention required" in title or "verify" in title:
        return True

    challenge_selectors = (
        "#challenge-running",
        "#challenge-stage",
        ".cf-turnstile",
        'iframe[src*="challenges.cloudflare.com"]',
        'iframe[src*="recaptcha"]',
        'iframe[src*="hcaptcha"]',
        'text="Verify you are human"',
        'text="Checking your browser"',
    )
    return find_first_visible(page, challenge_selectors, timeout_ms=0) is not None


def _dismiss_page_overlays(page: Page) -> None:
    """Dismiss Angular CDK / modal backdrops or popups that could intercept clicks."""
    try:
        has_overlay = bool(
            page.evaluate(
                """() => {
                    const bd = document.querySelector('.cdk-overlay-backdrop-showing, .cdk-overlay-backdrop');
                    if (!bd) return false;
                    const r = bd.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                }"""
            )
        )
    except Exception:
        has_overlay = False

    if not has_overlay:
        return

    for _ in range(2):
        try:
            page.keyboard.press("Escape")
            time.sleep(0.3)
        except Exception:
            break
    try:
        page.evaluate(
            """() => {
                const bd = document.querySelector('.cdk-overlay-backdrop-showing, .cdk-overlay-backdrop');
                if (bd) bd.click();
            }"""
        )
        time.sleep(0.25)
    except Exception:
        pass


def insert_prompt_text(page: Page, selectors: tuple[str, ...], text: str) -> Locator:
    """Insert multi-line prompt text safely into a textarea or contenteditable composer."""
    _dismiss_page_overlays(page)
    editor = find_first_visible(page, selectors, timeout_ms=15000)
    if editor is None:
        raise TimeoutError(f"Không tìm thấy ô nhập prompt theo các selector: {selectors}")

    try:
        editor.click(timeout=6000)
    except PlaywrightError:
        _dismiss_page_overlays(page)
        try:
            editor.click(timeout=4000, force=True)
        except PlaywrightError:
            editor.evaluate("el => el.focus()")
    time.sleep(0.15)
    try:
        editor.press("Control+A")
        editor.press("Backspace")
    except PlaywrightError:
        page.keyboard.press("Control+A")
        page.keyboard.press("Backspace")
    time.sleep(0.15)

    tag_name = editor.evaluate("el => el.tagName.toLowerCase()")
    if tag_name in {"textarea", "input"}:
        editor.fill(text)
    else:
        # Use a synthetic paste event first so ProseMirror/rich editors preserve blank lines cleanly.
        pasted = editor.evaluate(
            """(el, value) => {
                el.focus();
                const dt = new DataTransfer();
                dt.setData('text/plain', value);
                const event = new ClipboardEvent('paste', {
                    clipboardData: dt,
                    bubbles: true,
                    cancelable: true,
                });
                el.dispatchEvent(event);
                return (el.innerText || el.textContent || '').trim().length;
            }""",
            text,
        )
        time.sleep(0.25)
        if not pasted:
            editor.evaluate("el => el.focus()")
            page.keyboard.insert_text(text)

    time.sleep(0.3)
    current_len = editor.evaluate(
        "el => (el.value !== undefined ? el.value : (el.innerText || el.textContent || '')).trim().length"
    )
    if current_len == 0:
        raise RuntimeError("Đã thử dán prompt nhưng ô nhập liệu vẫn trống.")
    return editor


# ---------------------------------------------------------------------------
# ChatGPT Automation (Steps 1, 2, 3)
# ---------------------------------------------------------------------------

CHATGPT_INPUT_SELECTORS = (
    "#prompt-textarea",
    'div[contenteditable="true"][id="prompt-textarea"]',
    'div.ProseMirror[contenteditable="true"]',
    'textarea[name="prompt-textarea"]',
    'textarea[placeholder*="Message"]',
)

CHATGPT_SEND_SELECTORS = (
    'button[data-testid="send-button"]',
    'button[aria-label="Send prompt"]',
    'form button[aria-label*="Send" i]',
    'form button[type="submit"]',
)

CHATGPT_STOP_SELECTORS = (
    'button[data-testid="stop-button"]',
    'button[aria-label="Stop streaming"]',
    'button[aria-label="Stop generating"]',
    'form button[aria-label*="Stop" i]',
    '[data-is-streaming="true"]',
    ".result-streaming",
)

CHATGPT_CONTINUE_SELECTORS = (
    'button:has-text("Continue generating")',
    'main button:has-text("Continue generating")',
    'button:text-is("Continue")',
)

CHATGPT_LOGIN_SELECTORS = (
    'button[data-testid="login-button"]',
    'a[href*="/auth/login"]',
    'button:has-text("Log in")',
)


def _is_chatgpt_login_screen(page: Page) -> bool:
    url = page.url.lower()
    if "auth.openai.com" in url or "/auth/" in url:
        return True
    has_editor = find_first_visible(page, CHATGPT_INPUT_SELECTORS, timeout_ms=500) is not None
    has_login = find_first_visible(page, CHATGPT_LOGIN_SELECTORS, timeout_ms=500) is not None
    return has_login and not has_editor


def _ensure_chatgpt_ready(page: Page, project_dir: Path, prompt_login_once: bool = False) -> None:
    """Open a clean new ChatGPT conversation and wait for login/CAPTCHA if needed."""
    page.goto(CHATGPT_URL, wait_until="domcontentloaded", timeout=60000)

    while True:
        time.sleep(1.5)
        if has_captcha_or_cloudflare(page):
            decision = pause_for_user(
                reason="ChatGPT đang hiển thị kiểm tra bảo mật / CAPTCHA.",
                hint="Vui lòng xác nhận thủ công trên trình duyệt rồi nhấn Enter.",
                page=page,
                project_dir=project_dir,
            )
            if decision == "quit":
                raise UserAbortError("Dừng do người dùng thoát tại CAPTCHA ChatGPT.")
            if decision == "skip":
                return
            continue

        if _is_chatgpt_login_screen(page):
            decision = pause_for_user(
                reason="ChatGPT yêu cầu đăng nhập.",
                hint=(
                    "Hãy đăng nhập bằng Email + Mật khẩu trên trình duyệt rồi nhấn Tiếp tục. "
                    "(Nếu bấm Google bị báo 'This browser or app may not be secure', hãy đóng cửa sổ và dùng nút "
                    "'Mở Chrome đăng nhập tài khoản' để đăng nhập Google bằng Chrome thường trước.)"
                ),
                page=page,
                project_dir=project_dir,
            )
            if decision == "quit":
                raise UserAbortError("Dừng khi chưa đăng nhập ChatGPT.")
            if decision == "skip":
                return
            continue

        if prompt_login_once and find_first_visible(page, CHATGPT_LOGIN_SELECTORS, timeout_ms=600) is not None:
            decision = pause_for_user(
                reason="ChatGPT đang ở chế độ chưa đăng nhập (có nút Log in).",
                hint=(
                    "Khuyên dùng tài khoản ChatGPT đã đăng nhập (đặc biệt để viết đủ 7.000 từ ở Bước 3). "
                    "Hãy đăng nhập ngay trên Chrome hoặc nhấn Enter để chạy tiếp."
                ),
                page=page,
                project_dir=project_dir,
            )
            if decision == "quit":
                raise UserAbortError("Dừng theo yêu cầu người dùng.")
            prompt_login_once = False
            continue

        if find_first_visible(page, CHATGPT_INPUT_SELECTORS, timeout_ms=8000) is not None:
            break

        decision = pause_for_user(
            reason="Không tìm thấy ô nhập prompt trên ChatGPT (có thể giao diện thay đổi hoặc mạng chậm).",
            hint="Kiểm tra tab ChatGPT trên Chrome, đảm bảo đã vào giao diện chat mới rồi nhấn Enter.",
            page=page,
            project_dir=project_dir,
        )
        if decision == "quit":
            raise UserAbortError("Dừng vì không thấy ô nhập ChatGPT.")
        if decision == "skip":
            return

    # Guarantee we are on a brand-new conversation (0 assistant replies).
    if "/c/" in page.url or page.locator(
        '[data-message-author-role="assistant"], article[data-turn="assistant"]'
    ).count() > 0:
        if not click_first_visible(
            page,
            (
                'a[data-testid="create-new-chat-button"]',
                'button[data-testid="create-new-chat-button"]',
                'a:has-text("New chat")',
                'button:has-text("New chat")',
                'a[href="/"]',
            ),
            timeout_ms=2000,
        ):
            page.goto(CHATGPT_URL, wait_until="domcontentloaded", timeout=60000)
        time.sleep(1.2)


_PROMPT_ECHO_MARKERS = (
    "Create EXACTLY 2 IMAGE PROMPTS and 2 VIDEO PROMPTS",
    "All outputs must strictly follow the story content",
    "Provide EXACTLY 2 IMAGE PROMPTS (Image 1 and Image 2).",
    "Build the continuation with clear emotional and narrative progression:",
    "BIG MIDPOINT SHOCK RULE",
    "Remember to leave a blank line between points.",
    "Rewrite the English content below to make it more engaging",
)


def _sanitize_extracted_reply(reply: str, prompt_text: str = "") -> str:
    """Reject Thinking placeholders or accidental echoes of the user's own prompt."""
    cleaned = (reply or "").replace("\r\n", "\n")
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if not cleaned:
        return ""

    # ChatGPT reasoning/thinking indicator with no final answer yet.
    if re.fullmatch(r"(?:[\u2026.]*\s*thinking\s*[\u2026.]*)+", cleaned, flags=re.IGNORECASE):
        return ""
    if cleaned.endswith("ThinkingThinking") or cleaned.endswith("…Thinking"):
        return ""

    # Never accept our own prompt boilerplate as the assistant's reply.
    if prompt_text and cleaned == prompt_text.strip():
        return ""
    if any(marker in cleaned for marker in _PROMPT_ECHO_MARKERS):
        return ""
    if cleaned.startswith("[STORY START]") or cleaned.startswith("[ORIGINAL STORY START]"):
        return ""
    return cleaned


def _extract_latest_chatgpt_reply(page: Page, prompt_text: str = "") -> str:
    """Extract clean text from ChatGPT's latest assistant response across DOM versions."""
    lines = [ln.strip() for ln in prompt_text.splitlines() if ln.strip()]
    prompt_head = lines[0][:36] if lines else ""
    prompt_tail = lines[-1][-40:] if lines else ""

    text = page.evaluate(
        """(args) => {
            const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
            const head = norm(args.head);
            const tail = norm(args.tail);

            const cleanNodeText = (node) => {
                if (!node) return '';
                const blocks = Array.from(node.querySelectorAll('[class*="markdown"], [class*="prose"]'));
                if (blocks.length > 0) {
                    return blocks
                        .map(b => (b.innerText || b.textContent || '').trim())
                        .filter(Boolean)
                        .join('\\n\\n');
                }
                const clone = node.cloneNode(true);
                for (const junk of clone.querySelectorAll('button, nav, aside, svg, .sr-only, form')) {
                    junk.remove();
                }
                let raw = (clone.innerText || clone.textContent || '').trim();
                raw = raw.replace(/^ChatGPT said:\\s*/i, '').trim();
                return raw;
            };

            // Layer 1: Standard data-message-author-role attributes.
            // If user role exists on this page, never fall through to Layer 4 scraping inside user prompt.
            const messages = Array.from(document.querySelectorAll('[data-message-author-role]'));
            if (messages.length > 0) {
                let lastUserIdx = -1;
                for (let i = messages.length - 1; i >= 0; i--) {
                    if (messages[i].getAttribute('data-message-author-role') === 'user') {
                        lastUserIdx = i;
                        break;
                    }
                }
                const assistantMsgs = messages
                    .slice(lastUserIdx + 1)
                    .filter(el => el.getAttribute('data-message-author-role') === 'assistant');

                const chunks = assistantMsgs.map(cleanNodeText).filter(Boolean);
                return chunks.join('\\n\\n');
            }

            // Layer 2: Turn containers anywhere in document.
            const turns = Array.from(document.querySelectorAll('article, [data-testid*="conversation-turn"], [data-turn]'))
                .filter(el => !el.closest('aside, nav, form'))
                .filter(el => !el.parentElement?.closest('article, [data-testid*="conversation-turn"], [data-turn]'));
            if (turns.length > 0) {
                let lastUserTurn = -1;
                for (let i = turns.length - 1; i >= 0; i--) {
                    const art = turns[i];
                    if (
                        art.getAttribute('data-turn') === 'user' ||
                        art.querySelector('[data-message-author-role="user"]')
                    ) {
                        lastUserTurn = i;
                        break;
                    }
                }
                const candidateTurns = turns.slice(lastUserTurn + 1).filter(art => {
                    if (art.getAttribute('data-turn') === 'user') return false;
                    return (
                        art.getAttribute('data-turn') === 'assistant' ||
                        art.querySelector('[data-message-author-role="assistant"], [class*="markdown"], [class*="prose"]') ||
                        turns.length >= 2
                    );
                });
                const turnChunks = candidateTurns.map(cleanNodeText).filter(Boolean);
                return turnChunks.join('\\n\\n');
            }

            // Layer 3: Markdown / prose blocks outside sidebar, composer, and user turns
            const mdBlocks = Array.from(document.querySelectorAll('[class*="markdown"], [class*="prose"]'))
                .filter(el => !el.closest('aside, nav, header, form, #prompt-textarea, [data-message-author-role="user"], [data-turn="user"]'));
            if (mdBlocks.length > 0) {
                const lastMd = mdBlocks[mdBlocks.length - 1];
                const txt = (lastMd.innerText || lastMd.textContent || '').trim();
                if (txt && (!head || !norm(txt).includes(head))) {
                    return txt;
                }
            }

            // Layer 4: Anchor-based DOM walker from entire user prompt bubble to composer
            const anchorNeedle = head || tail;
            if (!anchorNeedle) return '';

            const composer = document.querySelector('#prompt-textarea, form textarea, form [contenteditable="true"]');
            const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
            let anchorEl = null;
            let node;
            while ((node = walker.nextNode())) {
                const parent = node.parentElement;
                if (!parent) continue;
                if (parent.closest('aside, nav, header, button, svg, script, style, noscript, form, #prompt-textarea')) continue;
                if (norm(node.nodeValue).includes(anchorNeedle)) {
                    anchorEl = parent;
                }
            }
            if (!anchorEl) {
                const candidates = Array.from(document.querySelectorAll('p, div, span'));
                for (const el of candidates) {
                    if (el.closest('aside, nav, header, button, svg, form, #prompt-textarea')) continue;
                    if (composer && el.contains(composer)) continue;
                    if (norm(el.textContent).includes(anchorNeedle)) {
                        anchorEl = el;
                    }
                }
            }
            if (!anchorEl) return '';

            // Expand userBubble until it covers the full user prompt (including tail) without enclosing composer.
            let userBubble = anchorEl;
            if (tail) {
                let probe = userBubble;
                while (probe && probe !== document.body) {
                    if (composer && probe.contains(composer)) break;
                    if (norm(probe.innerText || probe.textContent).includes(tail)) {
                        userBubble = probe;
                        break;
                    }
                    probe = probe.parentElement;
                }
            }
            while (userBubble.parentElement && userBubble.parentElement !== document.body) {
                const p = userBubble.parentElement;
                if (composer && p.contains(composer)) break;
                if (p.children.length > 1) {
                    const nextSib = userBubble.nextElementSibling;
                    if (nextSib && norm(nextSib.innerText || nextSib.textContent).length > 0) break;
                }
                userBubble = p;
            }

            const NOISE_EXACT = new Set([
                'do you like this personality?',
                'chatgpt can make mistakes. check important info.',
                'chatgpt can make mistakes.',
                'think',
                'thinking',
                'ask chatgpt',
                'upgrade',
                'copy',
                'read aloud',
                'share',
                'good response',
                'bad response',
                'continue generating',
                'retry',
            ]);

            const replyWalker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
            const blockTexts = [];
            const seenBlocks = new Set();
            let tNode;
            while ((tNode = replyWalker.nextNode())) {
                const parent = tNode.parentElement;
                if (!parent) continue;
                if (userBubble.contains(parent)) continue;
                if (!(userBubble.compareDocumentPosition(parent) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
                if (composer && (composer.contains(parent) || (composer.compareDocumentPosition(parent) & Node.DOCUMENT_POSITION_FOLLOWING))) continue;
                if (parent.closest('aside, nav, header, footer, button, svg, script, style, noscript, form, #prompt-textarea, .sr-only, [aria-hidden="true"]')) continue;

                const rawText = (tNode.nodeValue || '').trim();
                if (!rawText) continue;
                const lower = norm(rawText).toLowerCase();
                if (NOISE_EXACT.has(lower)) continue;

                const rect = parent.getBoundingClientRect();
                if (rect.width === 0 || rect.height === 0) continue;

                const blockEl = parent.closest('p, li, h1, h2, h3, h4, h5, h6, pre, blockquote, div') || parent;
                if (seenBlocks.has(blockEl)) continue;
                seenBlocks.add(blockEl);

                const blockClone = blockEl.cloneNode(true);
                for (const junk of blockClone.querySelectorAll('button, svg, nav, aside, form, .sr-only')) {
                    junk.remove();
                }
                const cleaned = (blockClone.innerText || blockClone.textContent || '').trim();
                const cleanedLower = norm(cleaned).toLowerCase();
                if (!cleaned || NOISE_EXACT.has(cleanedLower)) continue;
                if (cleanedLower.includes('do you like this personality?')) continue;
                if (cleanedLower.includes('chatgpt can make mistakes')) continue;
                blockTexts.push(cleaned);
            }

            return blockTexts.join('\\n\\n');
        }""",
        {"head": prompt_head, "tail": prompt_tail},
    )
    return _sanitize_extracted_reply(text or "", prompt_text)


def _has_copy_button_on_last_turn(page: Page) -> bool:
    """Check whether a visible Copy action button exists on the assistant reply turn."""
    return bool(
        page.evaluate(
            """() => {
                const copySel = 'button[data-testid="copy-turn-action-button"], button[data-testid*="copy" i], button[aria-label="Copy"], button[aria-label*="Copy" i], button[aria-label*="Sao chép" i]';

                // Prefer checking strictly inside the last assistant turn so user-turn copy buttons are ignored.
                const assistantTurns = Array.from(
                    document.querySelectorAll('[data-message-author-role="assistant"], [data-turn="assistant"]')
                );
                if (assistantTurns.length > 0) {
                    const lastAssistant = assistantTurns[assistantTurns.length - 1];
                    const container = lastAssistant.closest('article, [data-testid*="conversation-turn"]') || lastAssistant;
                    const btns = Array.from(container.querySelectorAll(copySel))
                        .filter(btn => !btn.closest('pre, code'));
                    return btns.some(btn => {
                        const r = btn.getBoundingClientRect();
                        return r.width > 0 && r.height > 0;
                    });
                }

                // Fallback: require >= 2 copy buttons in chat area (user turn + assistant turn)
                const buttons = Array.from(document.querySelectorAll(copySel)).filter(btn => {
                    if (btn.closest('aside, nav, header, form, pre, code, #prompt-textarea')) return false;
                    const rect = btn.getBoundingClientRect();
                    return rect.width > 0 && rect.height > 0;
                });
                return buttons.length >= 2;
            }"""
        )
    )


def _get_chatgpt_dom_summary(page: Page) -> str:
    """Return a concise DOM structure summary to aid troubleshooting in run.log."""
    return str(
        page.evaluate(
            """() => {
                const roles = document.querySelectorAll('[data-message-author-role]').length;
                const articles = document.querySelectorAll('article').length;
                const turns = document.querySelectorAll('[data-testid*="conversation-turn"], [data-turn]').length;
                const md = document.querySelectorAll('[class*="markdown"], [class*="prose"]').length;
                const copyBtns = document.querySelectorAll('button[data-testid*="copy" i], button[aria-label*="Copy" i]').length;
                const hasMain = Boolean(document.querySelector('main'));
                return `url=${location.pathname}, main=${hasMain}, roles=${roles}, articles=${articles}, turns=${turns}, md=${md}, copy=${copyBtns}`;
            }"""
        )
    )


def _detect_chatgpt_error_banner(page: Page) -> Optional[str]:
    """Return an error reason if ChatGPT displays a blocking error/rate-limit message."""
    error_selectors = (
        'text="Something went wrong"',
        'text="There was an error generating a response"',
        'text="You\'ve reached our limit"',
        'text="Too many requests"',
        'text="NetworkError"',
        'text="An error occurred"',
        'button:has-text("Try again")',
        'button:has-text("Retry")',
    )
    hit = find_first_visible(page, error_selectors, timeout_ms=0)
    if hit is not None:
        try:
            return hit.inner_text().strip() or "Lỗi phản hồi ChatGPT"
        except PlaywrightError:
            return "Lỗi phản hồi ChatGPT"
    return None


def _try_click_chatgpt_retry(page: Page, step_name: str, project_dir: Path) -> bool:
    """Click ChatGPT's visible Retry / Try again button when an error banner appears."""
    retry_btn = find_first_visible(
        page,
        (
            'button:has-text("Retry")',
            'button:has-text("Try again")',
            '[role="button"]:has-text("Retry")',
            '[role="button"]:has-text("Try again")',
        ),
        timeout_ms=0,
    )
    if retry_btn is None:
        return False
    try:
        retry_btn.scroll_into_view_if_needed(timeout=1000)
        retry_btn.click(timeout=1500)
        log(f"[{step_name}] ChatGPT báo lỗi -> Đã tự động bấm Retry.", project_dir)
        time.sleep(1.5)
        return True
    except PlaywrightError:
        return False


def _dispatch_chatgpt_message(
    page: Page,
    prompt_text: str,
    step_name: str,
    project_dir: Path,
    check_reply: bool = True,
) -> None:
    """Insert prompt into ChatGPT composer, click enabled Send, and retry if not dispatched."""
    pre_send_url = page.url
    initial_user_count = page.locator(
        '[data-message-author-role="user"], article[data-turn="user"]'
    ).count()

    editor = insert_prompt_text(page, CHATGPT_INPUT_SELECTORS, prompt_text)
    if len(prompt_text) > 2000:
        time.sleep(0.8)

    def _trigger_send() -> None:
        if not click_first_visible(page, CHATGPT_SEND_SELECTORS, timeout_ms=4000):
            editor.focus()
            editor.press("Enter")

    _trigger_send()
    log(f"[{step_name}] Đã gửi prompt tới ChatGPT, đang chờ phản hồi...", project_dir)

    dispatched = False
    for attempt in range(3):
        dispatch_deadline = time.monotonic() + 5.0
        while time.monotonic() < dispatch_deadline:
            if page.url != pre_send_url:
                dispatched = True
                break
            if (
                page.locator('[data-message-author-role="user"], article[data-turn="user"]').count()
                > initial_user_count
            ):
                dispatched = True
                break
            if find_first_visible(page, CHATGPT_STOP_SELECTORS, timeout_ms=0) is not None:
                dispatched = True
                break
            if check_reply and _extract_latest_chatgpt_reply(page, prompt_text):
                dispatched = True
                break
            time.sleep(0.4)
        if dispatched:
            break
        if attempt < 2:
            log(f"[{step_name}] Tin nhắn chưa rời khung nhập, thử bấm Gửi lại (lần {attempt + 2})...", project_dir)
            _trigger_send()


_CLARIFICATION_PHRASES = (
    "please provide",
    "could you provide",
    "could you share",
    "would you like me to",
    "do you want me to",
    "before i can",
    "contains only a title",
    "not an actual storyline",
    "please clarify",
    "let me know if you",
    "which option",
    "are you sure",
    "i need more details",
    "can you tell me",
    "send the story",
    "provide the complete story",
    "share the full story",
)


def looks_like_ai_clarification(text: str) -> bool:
    """Detect when ChatGPT asks a clarifying question instead of generating the output."""
    stripped = (text or "").strip()
    if not stripped or len(stripped) > 1800:
        return False
    lower = stripped.lower()
    if any(phrase in lower for phrase in _CLARIFICATION_PHRASES):
        return True
    if len(stripped) < 900 and stripped.endswith("?"):
        return True
    return False


_IMAGE_RETRY_REPLY_PHRASES = (
    "the image generation did not complete",
    "no image was produced",
    "no image was generated",
    "was not able to generate",
    "unable to generate",
    "couldn't generate",
    "could not generate",
    "failed to generate",
    "generation failed",
    "did not generate",
    "didn't generate",
    "no reference image is necessary",
    "please upload the reference image",
    "upload the reference image",
    "please upload a reference",
    "upload a reference image",
)


def looks_like_failed_image_reply(text: str) -> bool:
    """Detect when ChatGPT outputs text saying image generation did not complete instead of an image."""
    stripped = (text or "").strip()
    if not stripped or len(stripped) > 2500:
        return False
    lower = stripped.lower()
    return any(phrase in lower for phrase in _IMAGE_RETRY_REPLY_PHRASES)


def _fix_prompt_via_chatgpt_with_retry(
    context: BrowserContext,
    prompt_text: str,
    step_name: str,
    project_dir: Path,
    timeout_seconds: int = 300,
) -> str:
    """Send a prompt-fix request to ChatGPT with 300s timeout and 1 automatic retry on a fresh tab."""
    for attempt in range(2):
        page = context.new_page()
        try:
            page.bring_to_front()
        except Exception:
            pass
        try:
            return send_chatgpt_prompt_and_wait(
                page=page,
                prompt_text=prompt_text,
                step_name=step_name,
                project_dir=project_dir,
                timeout_seconds=timeout_seconds,
            ).strip()
        except TimeoutError:
            if attempt == 0:
                log(
                    f"[{step_name}] Hết thời gian chờ {timeout_seconds}s -> Đóng tab cũ, mở tab ChatGPT mới thử lại...",
                    project_dir,
                )
                continue
            raise
        finally:
            try:
                if not page.is_closed():
                    page.close()
            except Exception:
                pass
    return ""


def _wait_chatgpt_reply_loop(
    page: Page,
    prompt_text: str,
    step_name: str,
    project_dir: Path,
    timeout_seconds: int = 600,
) -> str:
    """Wait for ChatGPT to finish streaming (auto-clicking Continue generating)."""
    last_text = ""
    stable_rounds = 0
    stalled_streaming_rounds = 0
    continue_clicks = 0
    retry_clicks = 0
    last_heartbeat = time.monotonic()
    logged_dom_diag = False
    deadline = time.monotonic() + timeout_seconds

    while time.monotonic() < deadline:
        if has_captcha_or_cloudflare(page):
            decision = pause_for_user(
                reason=f"[{step_name}] Xuất hiện CAPTCHA/xác minh trong lúc ChatGPT đang trả lời.",
                hint="Hãy hoàn thành xác minh trên Chrome rồi nhấn Enter để chờ tiếp.",
                page=page,
                project_dir=project_dir,
            )
            if decision == "quit":
                raise UserAbortError("Dừng tại CAPTCHA ChatGPT.")
            if decision == "skip":
                return _extract_latest_chatgpt_reply(page, prompt_text)
            deadline = time.monotonic() + timeout_seconds
            continue

        # Handle "Continue generating" automatically when ChatGPT pauses long outputs.
        if click_first_visible(page, CHATGPT_CONTINUE_SELECTORS, timeout_ms=0):
            continue_clicks += 1
            log(f"[{step_name}] Đã tự động bấm 'Continue generating' (lần {continue_clicks}).", project_dir)
            stable_rounds = 0
            time.sleep(1.5)
            continue

        # Handle A/B preference prompt if ChatGPT shows two competing responses.
        ab_btn = find_first_visible(
            page,
            ('button:has-text("Prefer this response")', 'button:has-text("I prefer this response")'),
            timeout_ms=0,
        )
        if ab_btn is not None:
            try:
                ab_btn.click()
                log(f"[{step_name}] Đã chọn phương án đầu tiên trong A/B response.", project_dir)
                time.sleep(1.0)
                continue
            except PlaywrightError:
                pass

        is_streaming = find_first_visible(page, CHATGPT_STOP_SELECTORS, timeout_ms=0) is not None
        current_text = _extract_latest_chatgpt_reply(page, prompt_text)

        if time.monotonic() - last_heartbeat >= 10.0:
            log(
                f"[{step_name}] Đang theo dõi ChatGPT (streaming={is_streaming}, đã thu {len(current_text)} ký tự)...",
                project_dir,
            )
            if not current_text and not logged_dom_diag:
                log(f"[{step_name}] DOM chẩn đoán: {_get_chatgpt_dom_summary(page)}", project_dir)
                logged_dom_diag = True
            last_heartbeat = time.monotonic()

        if not is_streaming:
            err_msg = _detect_chatgpt_error_banner(page)
            if err_msg:
                if retry_clicks < 3 and _try_click_chatgpt_retry(page, step_name, project_dir):
                    retry_clicks += 1
                    stable_rounds = 0
                    continue
                decision = pause_for_user(
                    reason=f"[{step_name}] ChatGPT báo lỗi hoặc giới hạn: {err_msg}",
                    hint="Hãy bấm Retry / xử lý lỗi trên trình duyệt, chờ trả lời xong rồi nhấn Enter.",
                    page=page,
                    project_dir=project_dir,
                )
                if decision == "quit":
                    raise UserAbortError("Dừng do lỗi ChatGPT.")
                if decision == "skip":
                    return current_text
                stable_rounds = 0
                continue

        has_copy_btn = _has_copy_button_on_last_turn(page) if current_text else False

        if is_streaming and not has_copy_btn:
            stable_rounds = 0
            if current_text and current_text == last_text:
                stalled_streaming_rounds += 1
            else:
                stalled_streaming_rounds = 0
                last_text = current_text
            if stalled_streaming_rounds >= 12 and current_text:
                log(f"[{step_name}] ChatGPT đã dừng xuất chữ ({len(current_text)} ký tự), lấy kết quả ngay.", project_dir)
                return current_text
        elif current_text:
            stalled_streaming_rounds = 0
            if current_text == last_text:
                stable_rounds += 1
            else:
                last_text = current_text
                stable_rounds = 0

            required_stable = 2
            if stable_rounds >= required_stable:
                # Re-check Continue generating one last time before declaring done.
                if click_first_visible(page, CHATGPT_CONTINUE_SELECTORS, timeout_ms=200):
                    continue_clicks += 1
                    log(f"[{step_name}] Đã tự động bấm 'Continue generating' (lần {continue_clicks}).", project_dir)
                    stable_rounds = 0
                    time.sleep(1.5)
                    continue
                log(f"[{step_name}] ChatGPT đã trả lời xong ({len(current_text)} ký tự).", project_dir)
                return current_text

        _coop_sleep(1.0)

    raise TimeoutError(f"[{step_name}] Hết thời gian chờ ChatGPT trả lời ({timeout_seconds}s).")


def send_chatgpt_prompt_and_wait(
    page: Page,
    prompt_text: str,
    step_name: str,
    project_dir: Path,
    timeout_seconds: int = 600,
    prompt_login_once: bool = False,
) -> str:
    """Open a fresh ChatGPT conversation, send prompt, click Continue generating, and return reply."""
    _ensure_chatgpt_ready(page, project_dir, prompt_login_once=prompt_login_once)
    _dispatch_chatgpt_message(page, prompt_text, step_name, project_dir, check_reply=True)
    return _wait_chatgpt_reply_loop(page, prompt_text, step_name, project_dir, timeout_seconds)


def send_chatgpt_followup_and_wait(
    page: Page,
    followup_text: str,
    step_name: str,
    project_dir: Path,
    timeout_seconds: int = 600,
) -> str:
    """Reply inside the active ChatGPT conversation when the AI asks a clarifying question."""
    _dispatch_chatgpt_message(page, followup_text, step_name, project_dir, check_reply=False)
    return _wait_chatgpt_reply_loop(page, followup_text, step_name, project_dir, timeout_seconds)


# ---------------------------------------------------------------------------
# Prompt 2 Parsing (Step 2)
# ---------------------------------------------------------------------------

_PROMPT_SECTION_PATTERN = re.compile(
    r"(?im)^[ \t]*(?:#{1,6}[ \t]*|\*{1,2}|_{1,2}|[1-4][.)][ \t]+)*"
    r"(?P<kind>IMAGE|VIDEO)[ \t]+PROMPT[ \t]+(?P<num>[12])"
    r"(?:[ \t]*\([^)\n]{1,30}\))?"
    r"(?:[ \t]*[:\-–—][ \t]*[^\n.]{1,50})?"
    r"[ \t]*:?[ \t]*(?:\*{1,2}|_{1,2})?[ \t]*:?[ \t]*$"
)


def _clean_prompt_block(block: str) -> str:
    """Strip markdown code fences, dividers, and excess outer whitespace."""
    cleaned = block.strip()
    cleaned = re.sub(r"^(?:[-=_]{3,}\s*)+", "", cleaned)
    cleaned = re.sub(r"(?:\s*[-=_]{3,})+$", "", cleaned)
    cleaned = cleaned.strip()
    fence_match = re.match(r"^```[a-zA-Z0-9_-]*\n(.*?)\n```$", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    cleaned = re.sub(r"^(?:[-=_]{3,}\s*)+", "", cleaned.strip())
    cleaned = re.sub(r"(?:\s*[-=_]{3,})+$", "", cleaned)
    return cleaned.strip()


def parse_media_prompts(raw_text: str) -> dict[str, str]:
    """Parse IMAGE PROMPT 1/2 and VIDEO PROMPT 1/2 from raw ChatGPT output."""
    text = raw_text.replace("\r\n", "\n")
    matches = list(_PROMPT_SECTION_PATTERN.finditer(text))

    extracted: dict[str, str] = {}
    for idx, match in enumerate(matches):
        kind = match.group("kind").lower()
        num = match.group("num")
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        body = _clean_prompt_block(text[start:end])

        key = f"{kind}_prompt_{num}"
        if body:
            extracted[key] = body

    required_keys = ("image_prompt_1", "image_prompt_2", "video_prompt_1", "video_prompt_2")
    missing = [k for k in required_keys if not extracted.get(k)]
    if missing:
        raise ValueError(f"Thiếu hoặc rỗng các mục sau khi tách prompt: {', '.join(missing)}")
    return extracted


def load_or_parse_media_prompts(project_dir: Path, raw_text: str) -> dict[str, str]:
    """Parse raw text and save the 4 prompt files, pausing for manual fix if needed."""
    file_map = {
        "image_prompt_1": project_dir / "image_prompt_1.txt",
        "image_prompt_2": project_dir / "image_prompt_2.txt",
        "video_prompt_1": project_dir / "video_prompt_1.txt",
        "video_prompt_2": project_dir / "video_prompt_2.txt",
    }

    while True:
        try:
            prompts = parse_media_prompts(raw_text)
            for key, path in file_map.items():
                save_text(path, prompts[key])
            return prompts
        except ValueError as exc:
            # Check if the user manually populated all 4 files already.
            if all(p.is_file() and p.read_text(encoding="utf-8").strip() for p in file_map.values()):
                return {k: p.read_text(encoding="utf-8").strip() for k, p in file_map.items()}

            raw_path = project_dir / "02_media_prompts_raw.txt"
            decision = pause_for_user(
                reason=f"Không tách tự động được đủ 4 prompt: {exc}",
                hint=(
                    f"Hãy kiểm tra/sửa file '{raw_path}' hoặc tự tạo 4 file "
                    "image_prompt_1.txt, image_prompt_2.txt, video_prompt_1.txt, video_prompt_2.txt "
                    f"trong '{project_dir}' rồi nhấn Enter."
                ),
                project_dir=project_dir,
            )
            if decision == "quit":
                raise UserAbortError("Dừng khi tách media prompts.")
            if decision == "skip":
                return {
                    k: (p.read_text(encoding="utf-8").strip() if p.is_file() else "")
                    for k, p in file_map.items()
                }
            if raw_path.is_file():
                raw_text = raw_path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Grok Automation (Step 4)
# ---------------------------------------------------------------------------

GROK_INPUT_SELECTORS = (
    'textarea[aria-label*="Ask"]',
    'textarea[placeholder*="Imagine"]',
    'textarea[placeholder*="Ask"]',
    'textarea[placeholder*="Describe"]',
    "textarea",
    'div[contenteditable="true"][role="textbox"]',
    'div[contenteditable="true"]',
)

GROK_SUBMIT_SELECTORS = (
    'button[type="submit"]',
    'button[aria-label*="Submit"]',
    'button[aria-label*="Send"]',
    'button[aria-label*="Generate"]',
    'button[aria-label*="Create"]',
)

GROK_LOGIN_SELECTORS = (
    'a[href*="accounts.x.ai"]',
    'button:has-text("Sign in")',
    'button:has-text("Log in")',
    'a:has-text("Sign in")',
    'a:has-text("Log in")',
)


def _guess_extension(content_type: str, filename: str, default_ext: str) -> str:
    """Infer file extension from suggested filename, MIME type, or fallback."""
    if filename:
        suffix = Path(filename).suffix.lower()
        if suffix in IMAGE_EXTENSIONS + VIDEO_EXTENSIONS:
            return suffix
    if content_type:
        mime = content_type.split(";")[0].strip().lower()
        guessed = mimetypes.guess_extension(mime)
        if guessed == ".jpe":
            return ".jpg"
        if guessed in IMAGE_EXTENSIONS + VIDEO_EXTENSIONS:
            return guessed
    return default_ext


def find_newest_media_file(
    directories: list[Path],
    extensions: tuple[str, ...],
    min_mtime: float,
    min_bytes: int = 4096,
) -> Optional[Path]:
    """Find the most recently modified media file created after min_mtime."""
    candidates: list[Path] = []
    for folder in directories:
        if not folder.is_dir():
            continue
        for item in folder.iterdir():
            if not item.is_file():
                continue
            if item.suffix.lower() not in extensions:
                continue
            try:
                stat = item.stat()
            except OSError:
                continue
            if stat.st_mtime >= min_mtime and stat.st_size >= min_bytes:
                candidates.append(item)

    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def _ensure_grok_ready(page: Page, project_dir: Path, prefer_imagine: bool = True) -> None:
    """Navigate to Grok (and Grok Imagine if available) and handle login/CAPTCHA."""
    target_url = GROK_IMAGINE_URL if prefer_imagine else GROK_URL
    page.goto(GROK_URL, wait_until="domcontentloaded", timeout=60000)
    time.sleep(2.0)

    while True:
        if has_captcha_or_cloudflare(page):
            decision = pause_for_user(
                reason="Grok đang hiển thị CAPTCHA / kiểm tra bảo mật.",
                hint="Vui lòng xác nhận thủ công trên trình duyệt rồi nhấn Enter.",
                page=page,
                project_dir=project_dir,
            )
            if decision == "quit":
                raise UserAbortError("Dừng tại CAPTCHA Grok.")
            if decision == "skip":
                return
            continue

        url_lower = page.url.lower()
        has_editor = find_first_visible(page, GROK_INPUT_SELECTORS, timeout_ms=1000) is not None
        has_login = find_first_visible(page, GROK_LOGIN_SELECTORS, timeout_ms=500) is not None
        if "accounts.x.ai" in url_lower or (has_login and not has_editor):
            decision = pause_for_user(
                reason="Grok yêu cầu đăng nhập.",
                hint=(
                    "Hãy đăng nhập Grok trên tab đang mở rồi nhấn Tiếp tục. "
                    "(Nếu đăng nhập Google bị báo 'This browser or app may not be secure', hãy dùng nút "
                    "'Mở Chrome đăng nhập tài khoản' để đăng nhập bằng Chrome thường trước hoặc đăng nhập bằng Email/X.)"
                ),
                page=page,
                project_dir=project_dir,
            )
            if decision == "quit":
                raise UserAbortError("Dừng khi chưa đăng nhập Grok.")
            if decision == "skip":
                return
            continue

        if prefer_imagine and "/imagine" not in page.url.lower():
            if not click_first_visible(
                page,
                ('a[href*="/imagine"]', 'button:has-text("Imagine")', 'a:has-text("Imagine")'),
                timeout_ms=2000,
            ):
                page.goto(target_url, wait_until="domcontentloaded", timeout=60000)
            time.sleep(2.0)

        if find_first_visible(page, GROK_INPUT_SELECTORS, timeout_ms=8000) is not None:
            return

        decision = pause_for_user(
            reason="Không tìm thấy ô nhập prompt trên Grok.",
            hint="Hãy kiểm tra đăng nhập hoặc chuyển sang trang tạo ảnh/video của Grok trên tab hiện tại rồi nhấn Enter.",
            page=page,
            project_dir=project_dir,
        )
        if decision == "quit":
            raise UserAbortError("Dừng vì không thấy ô nhập Grok.")
        if decision == "skip":
            return


def _snapshot_media_sources(page: Page) -> tuple[set[str], set[str]]:
    """Capture current image and video URLs on the page before submitting a generation prompt."""
    data = page.evaluate(
        """() => {
            const imgs = new Set();
            for (const img of document.querySelectorAll('img')) {
                const s = img.currentSrc || img.src || '';
                if (s) imgs.add(s);
            }
            const vids = new Set();
            for (const v of document.querySelectorAll('video')) {
                if (v.currentSrc) vids.add(v.currentSrc);
                if (v.src) vids.add(v.src);
                for (const srcEl of v.querySelectorAll('source')) {
                    if (srcEl.src) vids.add(srcEl.src);
                }
            }
            return { imgs: Array.from(imgs), vids: Array.from(vids) };
        }"""
    )
    return set(data["imgs"]), set(data["vids"])


def _fetch_browser_media_bytes(page: Page, media_url: str) -> tuple[bytes, str]:
    """Download media bytes using either Playwright's cookie-aware request or in-page fetch for blob/data URLs."""
    if media_url.startswith("data:"):
        header, _, payload = media_url.partition(",")
        mime = header[5:].split(";")[0] if header.startswith("data:") else ""
        return base64.b64decode(payload), mime

    if media_url.startswith("blob:"):
        data_url_and_mime = page.evaluate(
            """async (url) => {
                const res = await fetch(url);
                const mime = res.headers.get('content-type') || '';
                const blob = await res.blob();
                const dataUrl = await new Promise((resolve, reject) => {
                    const reader = new FileReader();
                    reader.onloadend = () => resolve(reader.result);
                    reader.onerror = () => reject(new Error('FileReader failed'));
                    reader.readAsDataURL(blob);
                });
                return { dataUrl, mime };
            }""",
            media_url,
        )
        _, _, payload = data_url_and_mime["dataUrl"].partition(",")
        return base64.b64decode(payload), data_url_and_mime["mime"]

    response = page.context.request.get(
        media_url,
        headers={"Referer": page.url},
        timeout=90000,
    )
    if not response.ok:
        raise RuntimeError(f"HTTP {response.status} khi tải media từ {media_url}")
    content_type = response.headers.get("content-type", "")
    return response.body(), content_type


def _click_scoped_download_button(
    page: Page,
    media_src: Optional[str],
    download_selectors: tuple[str, ...],
) -> bool:
    """Click a Download button belonging to the newly generated media element, if present."""
    if media_src:
        clicked_scoped = page.evaluate(
            """(targetSrc) => {
                const els = Array.from(document.querySelectorAll('img, video, source'));
                const match = els.find(el => (el.currentSrc || el.src || '') === targetSrc);
                if (!match) return false;
                let node = match.parentElement;
                for (let depth = 0; depth < 7 && node; depth++) {
                    const buttons = node.querySelectorAll('button, a');
                    for (const btn of buttons) {
                        const label = (
                            (btn.getAttribute('aria-label') || '') + ' ' +
                            (btn.innerText || '') + ' ' +
                            (btn.hasAttribute('download') ? 'download' : '')
                        ).toLowerCase();
                        if (label.includes('download')) {
                            btn.click();
                            return true;
                        }
                    }
                    node = node.parentElement;
                }
                return false;
            }""",
            media_src,
        )
        if clicked_scoped:
            return True

    # Only fall back to global download button when inside a dedicated post detail page.
    if "/post/" in page.url.lower():
        return click_first_visible(page, download_selectors, timeout_ms=2000)
    return False


def _save_media_via_download_or_src(
    page: Page,
    download_selectors: tuple[str, ...],
    media_src: Optional[str],
    output_stem: Path,
    default_ext: str,
    min_bytes: int,
) -> Optional[Path]:
    """Try saving media via UI download button first, then direct URL/blob fetch."""
    try:
        with page.expect_download(timeout=15000) as download_info:
            clicked = _click_scoped_download_button(page, media_src, download_selectors)
            if not clicked:
                raise PlaywrightTimeoutError("Không có nút Download gắn với media mới.")
        download = download_info.value
        ext = _guess_extension("", download.suggested_filename or "", default_ext)
        final_path = output_stem.with_suffix(ext)
        download.save_as(str(final_path))
        if final_path.is_file() and final_path.stat().st_size >= min_bytes:
            return final_path
    except PlaywrightError:
        pass

    if media_src:
        raw_bytes, content_type = _fetch_browser_media_bytes(page, media_src)
        if "text/html" in content_type.lower() or len(raw_bytes) < min_bytes:
            return None
        ext = _guess_extension(content_type, media_src.split("?")[0], default_ext)
        final_path = output_stem.with_suffix(ext)
        final_path.write_bytes(raw_bytes)
        return final_path

    return None


def _collect_manual_media_file(
    project_dir: Path,
    output_stem: Path,
    extensions: tuple[str, ...],
    start_ts: float,
    min_bytes: int,
) -> Optional[Path]:
    """Check if the user placed or downloaded a media file manually during pause."""
    for ext in extensions:
        direct_candidate = output_stem.with_suffix(ext)
        if direct_candidate.is_file() and direct_candidate.stat().st_size >= min_bytes:
            return direct_candidate

    search_dirs = [
        project_dir / "browser_downloads",
        project_dir,
        Path.home() / "Downloads",
    ]
    found = find_newest_media_file(search_dirs, extensions, min_mtime=start_ts - 2.0, min_bytes=min_bytes)
    if found is None:
        return None

    dest = output_stem.with_suffix(found.suffix.lower())
    if found.resolve() != dest.resolve():
        shutil.copy2(found, dest)
    return dest


def _chatgpt_generate_image(
    page: Page,
    prompt_text: str,
    index: int,
    project_dir: Path,
    new_chat: bool = True,
) -> Optional[Path]:
    """Generate an image on ChatGPT using image_prompt_{index} and save image_{index}.<ext>."""
    output_stem = project_dir / f"image_{index}"
    start_ts = time.time()
    full_prompt = f"Generate an image (2:3 aspect ratio) strictly following this prompt:\n\n{prompt_text.strip()}"

    def _attempt() -> Path:
        if new_chat or "chatgpt.com" not in page.url.lower():
            _ensure_chatgpt_ready(page, project_dir)

        existing_imgs, _ = _snapshot_media_sources(page)
        _dispatch_chatgpt_message(
            page,
            full_prompt,
            step_name=f"Bước 4 - Ảnh {index}",
            project_dir=project_dir,
            check_reply=False,
        )

        def _find_new_chatgpt_img() -> Optional[str]:
            return page.evaluate(
                """(knownSrcs) => {
                    const known = new Set(knownSrcs);
                    const imgs = Array.from(document.querySelectorAll('img'));
                    for (let i = imgs.length - 1; i >= 0; i--) {
                        const img = imgs[i];
                        if (img.closest('aside, nav, header, form, #prompt-textarea')) continue;
                        const src = img.currentSrc || img.src || '';
                        if (!src || known.has(src)) continue;
                        if (src.startsWith('data:image/svg')) continue;
                        if (!img.complete) continue;
                        if (img.naturalWidth >= 256 && img.naturalHeight >= 256) {
                            return src;
                        }
                    }
                    return null;
                }""",
                list(existing_imgs),
            )

        new_img_src: Optional[str] = None
        deadline = time.monotonic() + 420.0
        last_heartbeat = time.monotonic()
        no_stream_rounds = 0
        auto_replied = False
        retry_clicks = 0

        while time.monotonic() < deadline:
            if has_captcha_or_cloudflare(page):
                raise RuntimeError(f"ChatGPT yêu cầu xác minh CAPTCHA khi tạo ảnh {index}.")

            is_streaming = find_first_visible(page, CHATGPT_STOP_SELECTORS, timeout_ms=0) is not None
            candidate_src = _find_new_chatgpt_img()

            if time.monotonic() - last_heartbeat >= 12.0:
                log(
                    f"[Bước 4 - Ảnh {index}] Đang chờ ChatGPT tạo ảnh (streaming={is_streaming}, có_ảnh={bool(candidate_src)})...",
                    project_dir,
                )
                last_heartbeat = time.monotonic()

            if not is_streaming:
                err_msg = _detect_chatgpt_error_banner(page)
                if err_msg:
                    if retry_clicks < 3 and _try_click_chatgpt_retry(page, f"Bước 4 - Ảnh {index}", project_dir):
                        retry_clicks += 1
                        no_stream_rounds = 0
                        continue
                    raise RuntimeError(f"ChatGPT báo lỗi khi tạo ảnh {index}: {err_msg}")

                if candidate_src:
                    # Wait briefly after streaming ends so final crisp image URL settles.
                    time.sleep(2.5)
                    new_img_src = _find_new_chatgpt_img() or candidate_src
                    break

                no_stream_rounds += 1
                if no_stream_rounds >= 8:
                    reply_txt = _extract_latest_chatgpt_reply(page, full_prompt)
                    if reply_txt:
                        if not auto_replied and (
                            looks_like_ai_clarification(reply_txt) or looks_like_failed_image_reply(reply_txt)
                        ):
                            auto_replied = True
                            no_stream_rounds = 0
                            log(
                                f"[Bước 4 - Ảnh {index}] ChatGPT hỏi lại -> Tự động trả lời để yêu cầu vẽ ảnh ngay...",
                                project_dir,
                            )
                            _dispatch_chatgpt_message(
                                page,
                                "Do not ask any questions. Generate the image right now strictly following the prompt above.",
                                step_name=f"Bước 4 - Ảnh {index} (Trả lời lại)",
                                project_dir=project_dir,
                                check_reply=False,
                            )
                            time.sleep(2.0)
                            continue
                        raise RuntimeError(
                            f"ChatGPT trả lời văn bản thay vì tạo ảnh {index}: {reply_txt[:140]}"
                        )
            else:
                no_stream_rounds = 0

            _coop_sleep(1.5)

        if not new_img_src:
            raise TimeoutError(f"Hết thời gian chờ ChatGPT tạo ảnh {index}.")

        saved = _save_media_via_download_or_src(
            page=page,
            download_selectors=(
                'button[aria-label*="Download" i]',
                'a[download]',
                'button:has-text("Download")',
            ),
            media_src=new_img_src,
            output_stem=output_stem,
            default_ext=".png",
            min_bytes=5000,
        )
        if saved is None:
            raise RuntimeError(f"Không thể tự tải xuống ảnh {index} từ ChatGPT: {new_img_src}")

        log(f"[Bước 4 - Ảnh {index}] Đã lưu: {saved}", project_dir)
        return saved

    return run_step_with_recovery(
        step_label=f"Bước 4 - Tạo ảnh {index} (ChatGPT)",
        action=_attempt,
        project_dir=project_dir,
        page_getter=lambda: page,
        manual_fallback=lambda: _collect_manual_media_file(
            project_dir=project_dir,
            output_stem=output_stem,
            extensions=IMAGE_EXTENSIONS,
            start_ts=start_ts,
            min_bytes=5000,
        ),
    )


def _grok_generate_image(page: Page, prompt_text: str, index: int, project_dir: Path) -> Optional[Path]:
    """Generate a single image on Grok and save it as image_{index}.<ext>."""
    output_stem = project_dir / f"image_{index}"
    start_ts = time.time()

    def _attempt() -> Path:
        _ensure_grok_ready(page, project_dir, prefer_imagine=True)

        # Best-effort mode & 2:3 aspect ratio selection when UI controls are visible.
        click_first_visible(page, ('button:has-text("Image")', '[role="tab"]:has-text("Image")'), timeout_ms=1000)
        if not click_first_visible(page, ('button:has-text("2:3")', '[role="option"]:has-text("2:3")'), timeout_ms=800):
            if click_first_visible(page, ('button[aria-label*="Aspect"]', 'button[aria-label*="ratio"]'), timeout_ms=800):
                click_first_visible(page, ('button:has-text("2:3")', '[role="menuitem"]:has-text("2:3")'), timeout_ms=1000)

        existing_imgs, _ = _snapshot_media_sources(page)
        editor = insert_prompt_text(page, GROK_INPUT_SELECTORS, prompt_text)
        if not click_first_visible(page, GROK_SUBMIT_SELECTORS, timeout_ms=2000):
            editor.press("Enter")

        log(f"[Grok - Ảnh {index}] Đã gửi prompt tạo ảnh, đang chờ kết quả...", project_dir)

        def _find_new_img_src() -> Optional[str]:
            return page.evaluate(
                """(knownSrcs) => {
                    const known = new Set(knownSrcs);
                    const imgs = Array.from(document.querySelectorAll('img'));
                    for (let i = imgs.length - 1; i >= 0; i--) {
                        const img = imgs[i];
                        const src = img.currentSrc || img.src || '';
                        if (!src || known.has(src)) continue;
                        if (src.startsWith('data:image/svg')) continue;
                        if (!img.complete) continue;
                        if (img.naturalWidth >= 256 && img.naturalHeight >= 256) {
                            return src;
                        }
                    }
                    return null;
                }""",
                list(existing_imgs),
            )

        new_img_src: Optional[str] = None
        deadline = time.monotonic() + 120.0
        while time.monotonic() < deadline:
            if has_captcha_or_cloudflare(page):
                raise RuntimeError("Grok yêu cầu xác minh CAPTCHA khi tạo ảnh.")

            candidate_src = _find_new_img_src()
            if candidate_src:
                # Wait briefly in case Grok swaps a low-res preview for the full render.
                time.sleep(2.5)
                new_img_src = _find_new_img_src() or candidate_src
                break
            time.sleep(1.5)

        if not new_img_src:
            raise TimeoutError(f"Hết thời gian chờ Grok tạo ảnh {index}.")

        saved = _save_media_via_download_or_src(
            page=page,
            download_selectors=(
                'button[aria-label*="Download"]',
                'a[download]',
                'button:has-text("Download")',
            ),
            media_src=new_img_src,
            output_stem=output_stem,
            default_ext=".png",
            min_bytes=5000,
        )
        if saved is None:
            raise RuntimeError(f"Không thể tự tải xuống ảnh {index} từ URL: {new_img_src}")

        log(f"[Grok - Ảnh {index}] Đã lưu: {saved}", project_dir)
        return saved

    return run_step_with_recovery(
        step_label=f"Bước 4 - Tạo ảnh {index}",
        action=_attempt,
        project_dir=project_dir,
        page_getter=lambda: page,
        manual_fallback=lambda: _collect_manual_media_file(
            project_dir=project_dir,
            output_stem=output_stem,
            extensions=IMAGE_EXTENSIONS,
            start_ts=start_ts,
            min_bytes=5000,
        ),
    )


def _upload_image_file(
    page: Page,
    image_path: Path,
    attach_selectors: tuple[str, ...],
    site_name: str,
) -> None:
    """Attach a local image file via <input type=file> or file chooser button."""
    image_file_input = page.locator('input[type="file"][accept*="image"]')
    if image_file_input.count() > 0:
        image_file_input.first.set_input_files(str(image_path))
        time.sleep(2.5)
        return

    file_inputs = page.locator('input[type="file"]')
    if file_inputs.count() > 0:
        file_inputs.first.set_input_files(str(image_path))
        time.sleep(2.5)
        return

    attach_btn = find_first_visible(page, attach_selectors, timeout_ms=3000)
    if attach_btn is None:
        raise RuntimeError(f"Không tìm thấy nút upload ảnh (hoặc input[type=file]) trên {site_name}.")

    with page.expect_file_chooser(timeout=8000) as fc_info:
        attach_btn.click()
    fc_info.value.set_files(str(image_path))
    time.sleep(2.5)


def _find_new_video_src_once(page: Page, existing_videos: set[str]) -> Optional[str]:
    """Perform a single non-blocking check for a newly rendered <video> source."""
    return page.evaluate(
        """(knownSrcs) => {
            const known = new Set(knownSrcs);
            const videos = Array.from(document.querySelectorAll('video'));
            for (let i = videos.length - 1; i >= 0; i--) {
                const v = videos[i];
                const srcs = [v.currentSrc, v.src];
                for (const s of v.querySelectorAll('source')) srcs.push(s.src);
                for (const src of srcs) {
                    if (src && !known.has(src)) {
                        return src;
                    }
                }
            }
            return null;
        }""",
        list(existing_videos),
    )


def _wake_flow_cards_and_find_video(page: Page, existing_videos: set[str]) -> Optional[str]:
    """Wake lazy-loaded Google Flow cards via JS mouse events and check for a new <video>."""
    try:
        page.evaluate(
            """() => {
                const imgs = Array.from(document.querySelectorAll('img, video')).filter(el => !el.closest('aside, nav, header'));
                for (const el of imgs.slice(-4)) {
                    const target = el.parentElement || el;
                    target.dispatchEvent(new MouseEvent('mouseenter', { bubbles: true }));
                    target.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));
                }
            }"""
        )
    except Exception:
        pass
    return _find_new_video_src_once(page, existing_videos)


def _count_video_policy_violations(page: Page) -> int:
    """Count visible policy-violation error cards on Flow/Grok."""
    try:
        return int(
            page.evaluate(
                """() => {
                    const kw = ['vi phạm chính sách', 'không thành công', 'violate', 'policy', 'người nổi tiếng', 'celebrity', 'thử một câu lệnh khác'];
                    const nodes = Array.from(document.querySelectorAll('div, section, article, [role="alert"]'));
                    let count = 0;
                    for (const el of nodes) {
                        if (el.closest('aside, nav, header, form, textarea')) continue;
                        const txt = (el.innerText || '').trim().toLowerCase();
                        if (!txt || txt.length > 500) continue;
                        if (kw.some(k => txt.includes(k))) {
                            // Count only leaf-like cards (not parent wrappers that contain another matching child)
                            const hasChildMatch = Array.from(el.children).some(ch => {
                                const ct = (ch.innerText || '').trim().toLowerCase();
                                return ct && kw.some(k => ct.includes(k));
                            });
                            if (!hasChildMatch) count++;
                        }
                    }
                    return count;
                }"""
            )
        )
    except Exception:
        return 0


def _wait_for_new_video_src(
    page: Page,
    existing_videos: set[str],
    timeout_seconds: float,
    label: str,
) -> str:
    """Poll until a newly generated <video> source appears on the page."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if has_captcha_or_cloudflare(page):
            raise RuntimeError(f"{label} yêu cầu xác minh CAPTCHA khi tạo video.")

        candidate_src = _find_new_video_src_once(page, existing_videos)
        if candidate_src:
            time.sleep(3.0)
            return _find_new_video_src_once(page, existing_videos) or candidate_src
        time.sleep(2.0)

    raise TimeoutError(f"Hết thời gian chờ {label} render video.")


def _grok_submit_video_in_chat(
    page: Page,
    image_path: Path,
    prompt_text: str,
    index: int,
    project_dir: Path,
) -> set[str]:
    """Open Grok chat, activate '/video' mode, attach image, insert prompt, and submit."""
    _ensure_grok_ready(page, project_dir, prefer_imagine=False)
    click_first_visible(
        page,
        (
            'button:has-text("Chấp nhận mọi cookie")',
            'button:has-text("Từ chối tất cả")',
            'button:has-text("Accept all")',
        ),
        timeout_ms=600,
    )
    _, existing_videos = _snapshot_media_sources(page)

    editor = find_first_visible(page, GROK_INPUT_SELECTORS, timeout_ms=15000)
    if editor is None:
        raise TimeoutError("Không tìm thấy ô nhập chat trên Grok.")

    def _is_grok_video_mode_active() -> bool:
        try:
            return bool(
                page.evaluate(
                    """() => {
                        const form = document.querySelector('form') || document.body;
                        const txt = (form.innerText || '').toLowerCase();
                        if (txt.includes('describe a video')) return true;
                        const inputs = Array.from(form.querySelectorAll('textarea, div[contenteditable="true"], input'));
                        if (inputs.some(el => (el.getAttribute('placeholder') || el.getAttribute('aria-label') || '').toLowerCase().includes('describe a video'))) {
                            return true;
                        }
                        const chips = Array.from(form.querySelectorAll('button, span, div'));
                        return chips.some(el => {
                            const r = el.getBoundingClientRect();
                            return r.width > 20 && r.width < 120 && r.height > 14 && r.height < 48 && (el.innerText || '').trim() === 'Video';
                        });
                    }"""
                )
            )
        except Exception:
            return False

    for _ in range(3):
        if _is_grok_video_mode_active():
            break
        editor = find_first_visible(page, GROK_INPUT_SELECTORS, timeout_ms=5000) or editor
        editor.click(timeout=5000)
        page.keyboard.press("Control+A")
        page.keyboard.press("Backspace")
        time.sleep(0.2)
        editor.press_sequentially("/video", delay=50)
        time.sleep(0.7)
        if not click_first_visible(
            page,
            (
                '[role="option"]:has-text("Video")',
                '[role="menuitem"]:has-text("Video")',
                '[role="option"]:has-text("Tạo video")',
                'div[role="listbox"] >> text=Video',
                'button:has-text("/video")',
            ),
            timeout_ms=1200,
        ):
            page.keyboard.press("Tab")
            time.sleep(0.3)
            if not _is_grok_video_mode_active():
                page.keyboard.press("Enter")
        time.sleep(0.6)

    log(
        f"[Grok - Video {index}] Trạng thái chế độ /video: {'ĐÃ BẬT' if _is_grok_video_mode_active() else 'chưa xác nhận chip Video'}.",
        project_dir,
    )

    editor = find_first_visible(page, GROK_INPUT_SELECTORS, timeout_ms=8000) or editor
    pasted = _paste_image_into_editor(editor, image_path, retry_if_missing=False)
    if not pasted:
        _upload_image_file(
            page,
            image_path,
            attach_selectors=(
                'button[aria-label*="Attach"]',
                'button[aria-label*="Upload"]',
                'button[aria-label*="image"]',
                'button:has-text("+")',
                'button:has-text("Upload")',
            ),
            site_name="Grok",
        )
    time.sleep(2.0)

    clean_prompt = " ".join((prompt_text or "").split())
    editor = find_first_visible(page, GROK_INPUT_SELECTORS, timeout_ms=8000) or editor
    editor.click(timeout=5000)
    time.sleep(0.2)
    page.keyboard.insert_text(clean_prompt)
    time.sleep(0.5)

    if not click_first_visible(page, GROK_SUBMIT_SELECTORS, timeout_ms=2500):
        editor.press("Enter")
    return existing_videos


def _grok_generate_video(
    page: Page,
    image_path: Path,
    prompt_text: str,
    index: int,
    project_dir: Path,
) -> Optional[Path]:
    """Generate a 10s video on Grok from a reference image + prompt and save video_{index}.mp4."""
    output_stem = project_dir / f"video_{index}"
    start_ts = time.time()

    def _attempt() -> Path:
        existing_videos = _grok_submit_video_in_chat(page, image_path, prompt_text, index, project_dir)

        log(
            f"[Grok - Video {index}] Đã dán {image_path.name} + prompt vào /video, đang chờ render...",
            project_dir,
        )

        new_video_src = _wait_for_new_video_src(
            page,
            existing_videos,
            timeout_seconds=300.0,
            label=f"Grok - Video {index}",
        )

        saved = _save_media_via_download_or_src(
            page=page,
            download_selectors=(
                'button[aria-label*="Download"]',
                'a[download]',
                'button:has-text("Download")',
            ),
            media_src=new_video_src,
            output_stem=output_stem,
            default_ext=".mp4",
            min_bytes=20000,
        )
        if saved is None:
            raise RuntimeError(f"Không thể tự tải xuống video {index} từ URL: {new_video_src}")

        log(f"[Grok - Video {index}] Đã lưu: {saved}", project_dir)
        return saved

    return run_step_with_recovery(
        step_label=f"Bước 5 - Tạo video {index} trên Grok (10s)",
        action=_attempt,
        project_dir=project_dir,
        page_getter=lambda: page,
        manual_fallback=lambda: _collect_manual_media_file(
            project_dir=project_dir,
            output_stem=output_stem,
            extensions=VIDEO_EXTENSIONS,
            start_ts=start_ts,
            min_bytes=20000,
        ),
    )


# ---------------------------------------------------------------------------
# Google Flow Automation (Step 5 alternative)
# ---------------------------------------------------------------------------

FLOW_INPUT_SELECTORS = (
    'textarea[placeholder*="Bạn muốn tạo"]',
    'input[placeholder*="Bạn muốn tạo"]',
    'div[contenteditable="true"][data-placeholder*="Bạn muốn tạo"]',
    '[placeholder*="Bạn muốn tạo"]',
    'textarea[placeholder*="Generate"]',
    'textarea[placeholder*="Describe"]',
    'textarea[placeholder*="prompt" i]',
    'div[contenteditable="true"][role="textbox"]',
    'div[contenteditable="true"]',
    "textarea",
)

FLOW_SUBMIT_SELECTORS = (
    'button[aria-label*="Create" i]',
    'button[aria-label*="Generate" i]',
    'button[aria-label*="Tạo" i]',
    'button[aria-label*="Gửi" i]',
    'button[aria-label*="Send" i]',
    'button[type="submit"]',
    'button:has-text("Generate")',
    'button:has-text("Create")',
    'button:has-text("Tạo")',
)

FLOW_LOGIN_SELECTORS = (
    'button:has-text("Sign in")',
    'a:has-text("Sign in")',
    'button:has-text("Đăng nhập")',
    'a:has-text("Đăng nhập")',
    'button:has-text("Sign in with Google")',
    'button:has-text("Get started")',
)

FLOW_NEW_PROJECT_SELECTORS = (
    'button:has-text("Dự án mới")',
    '[role="button"]:has-text("Dự án mới")',
    'a:has-text("Dự án mới")',
    'text=Dự án mới',
    'button:has-text("New project")',
    '[role="button"]:has-text("New project")',
    'a:has-text("New project")',
    'text=New project',
    'button:has-text("Create with Flow")',
)


def _click_flow_new_project(page: Page) -> bool:
    """Locate and click '+ Dự án mới' / 'New project' even on custom clickable cards."""
    target = find_first_visible(page, FLOW_NEW_PROJECT_SELECTORS, timeout_ms=12000)
    if target is not None:
        try:
            target.scroll_into_view_if_needed()
            target.click(timeout=4000)
            return True
        except PlaywrightError:
            try:
                target.evaluate("el => el.click()")
                return True
            except PlaywrightError:
                pass

    return bool(
        page.evaluate(
            """() => {
                const candidates = Array.from(document.querySelectorAll('button, a, [role="button"], div, span'));
                for (const el of candidates) {
                    const txt = (el.innerText || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                    if (txt === '+ dự án mới' || txt === 'dự án mới' || txt === '+ new project' || txt === 'new project') {
                        const rect = el.getBoundingClientRect();
                        if (rect.width > 0 && rect.height > 0) {
                            el.scrollIntoView({ block: 'center' });
                            el.click();
                            return true;
                        }
                    }
                }
                return false;
            }"""
        )
    )


def _ensure_flow_ready(page: Page, project_dir: Path, new_project: bool = True) -> None:
    """Open flow.google.com, click '+ Dự án mới' when requested, and wait for the prompt input."""
    url_now = page.url.lower()
    if "flow.google.com" not in url_now or new_project:
        page.goto(FLOW_URL, wait_until="domcontentloaded", timeout=60000)
        time.sleep(3.0)

    while True:
        if has_captcha_or_cloudflare(page):
            decision = pause_for_user(
                reason="Google Flow đang hiển thị kiểm tra bảo mật / CAPTCHA.",
                hint="Vui lòng xác nhận thủ công trên Chrome rồi nhấn Tiếp tục.",
                page=page,
                project_dir=project_dir,
            )
            if decision == "quit":
                raise UserAbortError("Dừng tại CAPTCHA Google Flow.")
            if decision == "skip":
                return
            continue

        url_lower = page.url.lower()
        has_editor = find_first_visible(page, FLOW_INPUT_SELECTORS, timeout_ms=1000) is not None
        has_login = find_first_visible(page, FLOW_LOGIN_SELECTORS, timeout_ms=500) is not None

        if "accounts.google.com" in url_lower or (has_login and not has_editor):
            decision = pause_for_user(
                reason="Google Flow yêu cầu đăng nhập tài khoản Google.",
                hint=(
                    "Hãy đăng nhập Google trên Chrome (nếu bị báo 'This browser or app may not be secure', "
                    "hãy dùng nút 'Mở Chrome đăng nhập tài khoản' để đăng nhập bằng Chrome thường trước)."
                ),
                page=page,
                project_dir=project_dir,
            )
            if decision == "quit":
                raise UserAbortError("Dừng khi chưa đăng nhập Google Flow.")
            if decision == "skip":
                return
            continue

        if not has_editor:
            if _click_flow_new_project(page):
                log("[Google Flow] Đã bấm '+ Dự án mới', đang vào studio...", project_dir)
                time.sleep(3.0)
            else:
                diag = page.evaluate(
                    "() => `url=${location.href}, btns=${document.querySelectorAll('button,[role=button]').length}`"
                )
                log(f"[Google Flow] Chưa thấy nút '+ Dự án mới' ({diag}).", project_dir)

        if find_first_visible(page, FLOW_INPUT_SELECTORS, timeout_ms=8000) is not None:
            return

        decision = pause_for_user(
            reason="Chưa thấy ô nhập prompt ('Bạn muốn tạo những gì?') trong Google Flow.",
            hint="Hãy bấm '+ Dự án mới' trên tab flow.google.com rồi nhấn Tiếp tục.",
            page=page,
            project_dir=project_dir,
        )
        if decision == "quit":
            raise UserAbortError("Dừng vì không thấy ô nhập Google Flow.")
        if decision == "skip":
            return


def _paste_image_into_editor(
    editor: Locator,
    image_path: Path,
    click_editor: bool = True,
    retry_if_missing: bool = True,
) -> bool:
    """Paste an image file directly into a web composer (Ctrl+V style) and verify preview attachment."""
    raw_bytes = image_path.read_bytes()
    b64_data = base64.b64encode(raw_bytes).decode("ascii")
    mime_type = mimetypes.guess_type(str(image_path))[0] or "image/png"

    def _count_non_nav_imgs() -> int:
        return int(
            editor.evaluate(
                """() => {
                    return Array.from(document.querySelectorAll('img'))
                        .filter(img => !img.closest('aside, nav, header'))
                        .length;
                }"""
            )
        )

    def _dispatch_paste() -> None:
        if click_editor:
            editor.click()
            time.sleep(0.15)
        editor.evaluate(
            """(el, args) => {
                el.focus();
                const bin = atob(args.b64);
                const arr = new Uint8Array(bin.length);
                for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
                const file = new File([arr], args.name, { type: args.mime });
                const dt = new DataTransfer();
                dt.items.add(file);
                const ev = new ClipboardEvent('paste', {
                    clipboardData: dt,
                    bubbles: true,
                    cancelable: true,
                });
                el.dispatchEvent(ev);
            }""",
            {"b64": b64_data, "name": image_path.name, "mime": mime_type},
        )

    before_count = _count_non_nav_imgs()
    _dispatch_paste()

    deadline = time.monotonic() + 45.0
    retried = False
    start_t = time.monotonic()
    while time.monotonic() < deadline:
        if _count_non_nav_imgs() > before_count:
            return True
        if retry_if_missing and not retried and (time.monotonic() - start_t) >= 10.0:
            retried = True
            _dispatch_paste()
        time.sleep(0.5)
    return False


def _upload_image_to_flow(page: Page, image_path: Path) -> None:
    """Attach reference image using file input or Flow's bottom-left '+' -> 'Tải nội dung' menu."""
    image_file_input = page.locator('input[type="file"][accept*="image"]')
    if image_file_input.count() > 0:
        image_file_input.first.set_input_files(str(image_path))
        time.sleep(2.5)
        return

    file_inputs = page.locator('input[type="file"]')
    if file_inputs.count() > 0:
        file_inputs.first.set_input_files(str(image_path))
        time.sleep(2.5)
        return

    # Click the bottom-left '+' button inside the Flow composer card (supports icon-only buttons).
    editor = find_first_visible(page, FLOW_INPUT_SELECTORS, timeout_ms=3000)
    if editor is not None:
        clicked_plus = editor.evaluate(
            """(el) => {
                let box = el.parentElement;
                let card = null;
                for (let i = 0; i < 6 && box; i++) {
                    if (box.closest('aside, nav')) break;
                    const txt = (box.innerText || '');
                    if (box.querySelectorAll('button').length >= 2 && (txt.includes('Video') || txt.includes('720p') || txt.includes('10'))) {
                        card = box;
                        break;
                    }
                    if (box.querySelectorAll('button').length >= 2) card = box;
                    box = box.parentElement;
                }
                if (!card) return false;
                const btns = Array.from(card.querySelectorAll('button')).filter(b => {
                    const r = b.getBoundingClientRect();
                    return r.width > 0 && r.height > 0 && !b.disabled;
                });
                if (btns.length === 0) return false;
                // Bottom-leftmost button inside composer card is '+'.
                btns.sort((a, b) => {
                    const ra = a.getBoundingClientRect();
                    const rb = b.getBoundingClientRect();
                    return (rb.bottom - rb.left) - (ra.bottom - ra.left);
                });
                btns[0].click();
                return true;
            }"""
        )
        if clicked_plus:
            time.sleep(1.0)
            upload_trigger = find_first_visible(
                page,
                (
                    'button:has-text("Tải nội dung")',
                    'text=Tải nội dung',
                    'button:has-text("Upload")',
                ),
                timeout_ms=3000,
            )
            if upload_trigger is not None:
                with page.expect_file_chooser(timeout=8000) as fc_info:
                    upload_trigger.click()
                fc_info.value.set_files(str(image_path))
                time.sleep(2.5)
                return
            page.keyboard.press("Escape")

    _upload_image_file(
        page,
        image_path,
        attach_selectors=(
            'button:has-text("Tải nội dung")',
            'button[aria-label*="frame" i]',
            'button[aria-label*="Upload" i]',
            'button[aria-label*="Tải" i]',
        ),
        site_name="Google Flow",
    )


def _wait_for_flow_image_ready(
    editor: Locator,
    project_dir: Path,
    timeout_seconds: float = 45.0,
) -> None:
    """Wait until attached image finishes uploading/loading and Flow's Send button is enabled."""
    log("[Google Flow] Đang đợi ảnh tải lên hoàn tất...", project_dir)
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        status = editor.evaluate(
            """(el) => {
                let box = el.parentElement;
                let card = null;
                for (let i = 0; i < 6 && box; i++) {
                    if (box.closest('aside, nav')) break;
                    const txt = (box.innerText || '');
                    if (box.querySelectorAll('button').length >= 2 && (txt.includes('Video') || txt.includes('720p') || txt.includes('10'))) {
                        card = box;
                        break;
                    }
                    if (box.querySelectorAll('button').length >= 2) card = box;
                    box = box.parentElement;
                }
                const scope = card || document;
                const spinners = scope.querySelectorAll(
                    '[role="progressbar"], [aria-busy="true"], [class*="spinner" i], [class*="loading" i], [class*="progress" i], [class*="animate-spin" i]'
                );
                const hasSpinner = Array.from(spinners).some(s => {
                    const r = s.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                });
                const imgs = Array.from(scope.querySelectorAll('img'));
                const imgsLoaded = imgs.length > 0 && imgs.every(img => img.complete && img.naturalWidth > 0);
                const btns = Array.from(scope.querySelectorAll('button')).filter(b => {
                    const r = b.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                });
                btns.sort((a, b) => {
                    const ra = a.getBoundingClientRect();
                    const rb = b.getBoundingClientRect();
                    return (rb.bottom + rb.right) - (ra.bottom + ra.right);
                });
                const submitBtn = btns.length > 0 ? btns[0] : null;
                const submitEnabled = Boolean(
                    submitBtn && !submitBtn.disabled && submitBtn.getAttribute('aria-disabled') !== 'true'
                );
                return { hasSpinner, imgsLoaded, imgCount: imgs.length, submitEnabled };
            }"""
        )
        if not status["hasSpinner"] and status["imgsLoaded"] and status["submitEnabled"]:
            time.sleep(1.0)
            log("[Google Flow] Ảnh đã load xong, tiến hành bấm gửi.", project_dir)
            return
        time.sleep(0.5)

    log("[Google Flow] Hết thời gian chờ trạng thái ảnh, vẫn thử bấm gửi...", project_dir)


def _submit_flow_prompt(page: Page, editor: Locator, project_dir: Optional[Path] = None) -> None:
    """Click the bottom-right white arrow button inside Flow's composer card once."""
    if find_first_visible(page, ('text=Tìm kiếm thành phần', 'button:has-text("Tải nội dung")'), timeout_ms=0):
        page.keyboard.press("Escape")
        time.sleep(0.4)

    clicked_arrow = editor.evaluate(
        """(el) => {
            let box = el.parentElement;
            let card = null;
            for (let i = 0; i < 6 && box; i++) {
                if (box.closest('aside, nav')) break;
                const txt = (box.innerText || '');
                if (box.querySelectorAll('button').length >= 2 && (txt.includes('Video') || txt.includes('720p') || txt.includes('10'))) {
                    card = box;
                    break;
                }
                if (box.querySelectorAll('button').length >= 2) card = box;
                box = box.parentElement;
            }
            if (!card) return false;
            const btns = Array.from(card.querySelectorAll('button')).filter(b => {
                const r = b.getBoundingClientRect();
                return r.width > 0 && r.height > 0 && !b.disabled && b.getAttribute('aria-disabled') !== 'true';
            });
            if (btns.length === 0) return false;
            // Bottom-rightmost enabled button inside composer card is the white '->' send button.
            btns.sort((a, b) => {
                const ra = a.getBoundingClientRect();
                const rb = b.getBoundingClientRect();
                return (rb.bottom + rb.right) - (ra.bottom + ra.right);
            });
            btns[0].click();
            return true;
        }"""
    )
    if not clicked_arrow:
        editor.press("Enter")
    time.sleep(1.0)


def _flow_hover_and_download_720p(
    page: Page,
    new_video_src: Optional[str],
    output_stem: Path,
    project_dir: Path,
) -> Optional[Path]:
    """Hover the newly generated Flow video card, open vertical '⋮' -> 'Tải xuống' -> '720p'."""
    box = page.evaluate(
        """(targetSrc) => {
            let target = null;
            if (targetSrc) {
                const els = Array.from(document.querySelectorAll('video, source'));
                const match = els.find(el => (el.currentSrc || el.src || '') === targetSrc);
                if (match) target = match;
            }
            if (!target) {
                const vids = Array.from(document.querySelectorAll('video')).filter(v => !v.closest('aside, nav'));
                if (vids.length > 0) target = vids[vids.length - 1];
            }
            if (!target) return null;

            let card = target;
            for (let i = 0; i < 6 && card.parentElement; i++) {
                const p = card.parentElement;
                if (p.closest('aside, nav')) break;
                const r = p.getBoundingClientRect();
                if (r.width >= 100 && r.height >= 100 && r.width <= 460 && r.height <= 640) {
                    card = p;
                }
            }
            card.scrollIntoView({ block: 'center' });
            const rect = card.getBoundingClientRect();
            return { x: rect.left, y: rect.top, width: rect.width, height: rect.height };
        }""",
        new_video_src,
    )
    if not box or box["width"] <= 0 or box["height"] <= 0:
        return None

    # Hover over the card so the top-right [heart] [reuse] [⋮] toolbar appears.
    cx = box["x"] + box["width"] / 2.0
    cy = box["y"] + box["height"] / 2.0
    page.mouse.move(cx, cy)
    time.sleep(0.35)

    # Click the vertical 3-dots ('⋮') button at the top-right corner of the hovered card.
    dots_pos = page.evaluate(
        """(cardBox) => {
            const buttons = Array.from(document.querySelectorAll('button, [role="button"]')).filter(b => {
                if (b.closest('aside, nav, header')) return false;
                const r = b.getBoundingClientRect();
                if (r.width === 0 || r.height === 0 || r.width > 64 || r.height > 64) return false;
                return (
                    r.left >= cardBox.x - 8 &&
                    r.right <= cardBox.x + cardBox.width + 8 &&
                    r.top >= cardBox.y - 8 &&
                    r.bottom <= cardBox.y + cardBox.height * 0.45
                );
            });
            if (buttons.length === 0) return null;
            // Rightmost top-bar button on the card is '⋮'.
            buttons.sort((a, b) => b.getBoundingClientRect().right - a.getBoundingClientRect().right);
            const r = buttons[0].getBoundingClientRect();
            return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
        }""",
        box,
    )
    if not dots_pos:
        return None

    page.mouse.click(dots_pos["x"], dots_pos["y"])
    time.sleep(0.35)

    download_item = find_first_visible(
        page,
        (
            '[role="menuitem"]:has-text("Tải xuống")',
            'button:has-text("Tải xuống")',
            'text=Tải xuống',
            '[role="menuitem"]:has-text("Download")',
            'button:has-text("Download")',
            'text=Download',
        ),
        timeout_ms=3000,
    )
    if download_item is None:
        page.keyboard.press("Escape")
        return None

    # Hover (and click if needed) 'Tải xuống' to open the resolution submenu (270p / 720p / 1080p).
    try:
        download_item.hover()
        time.sleep(0.5)
    except PlaywrightError:
        pass

    res_720 = find_first_visible(
        page,
        (
            '[role="menuitem"]:has-text("720p")',
            'button:has-text("720p")',
            'text=720p',
        ),
        timeout_ms=1500,
    )
    if res_720 is None:
        try:
            download_item.click()
            time.sleep(0.5)
        except PlaywrightError:
            pass
        res_720 = find_first_visible(
            page,
            (
                '[role="menuitem"]:has-text("720p")',
                'button:has-text("720p")',
                'text=720p',
            ),
            timeout_ms=2500,
        )

    if res_720 is None:
        page.keyboard.press("Escape")
        return None

    try:
        with page.expect_download(timeout=35000) as download_info:
            res_720.click()
        download = download_info.value
        ext = _guess_extension("", download.suggested_filename or "", ".mp4")
        final_path = output_stem.with_suffix(ext)
        download.save_as(str(final_path))
        if final_path.is_file() and final_path.stat().st_size >= 20000:
            log(f"[Google Flow] Đã tải video 720p: {final_path}", project_dir)
            return final_path
    except PlaywrightError:
        pass
    return None


def _flow_generate_video(
    page: Page,
    image_path: Path,
    prompt_text: str,
    index: int,
    project_dir: Path,
) -> Optional[Path]:
    """Generate a video on Google Flow from a reference image + prompt and save video_{index}.mp4."""
    output_stem = project_dir / f"video_{index}"
    start_ts = time.time()

    def _attempt() -> Path:
        _ensure_flow_ready(page, project_dir, new_project=True)
        _wake_flow_cards_and_find_video(page, set())
        _, existing_videos = _snapshot_media_sources(page)

        editor = insert_prompt_text(page, FLOW_INPUT_SELECTORS, prompt_text)
        if not _paste_image_into_editor(editor, image_path, retry_if_missing=False):
            raise RuntimeError(
                f"Đã dán (Ctrl+V) ảnh {image_path.name} vào Flow nhưng chưa thấy ảnh tải lên. "
                "Bạn có thể Ctrl+V thủ công vào ô prompt rồi bấm Tiếp tục."
            )
        log(f"[Google Flow - Video {index}] Đã dán ảnh {image_path.name} vào khung prompt.", project_dir)

        _wait_for_flow_image_ready(editor, project_dir, timeout_seconds=45.0)
        _submit_flow_prompt(page, editor, project_dir)

        log(
            f"[Google Flow - Video {index}] Đã đính kèm {image_path.name} và gửi prompt, đang chờ render...",
            project_dir,
        )

        new_video_src = _wait_for_new_video_src(
            page,
            existing_videos,
            timeout_seconds=360.0,
            label=f"Google Flow - Video {index}",
        )

        saved = _flow_hover_and_download_720p(page, new_video_src, output_stem, project_dir)
        if saved is None:
            saved = _save_media_via_download_or_src(
                page=page,
                download_selectors=(
                    'button[aria-label*="Download" i]',
                    'button[aria-label*="Tải" i]',
                    'a[download]',
                    'button:has-text("Download")',
                    'button:has-text("Tải xuống")',
                ),
                media_src=new_video_src,
                output_stem=output_stem,
                default_ext=".mp4",
                min_bytes=20000,
            )
        if saved is None:
            raise RuntimeError(f"Không thể tự tải video {index} từ Google Flow: {new_video_src}")

        log(f"[Google Flow - Video {index}] Đã lưu: {saved}", project_dir)
        return saved

    return run_step_with_recovery(
        step_label=f"Bước 5 - Tạo video {index} trên Google Flow",
        action=_attempt,
        project_dir=project_dir,
        page_getter=lambda: page,
        manual_fallback=lambda: _collect_manual_media_file(
            project_dir=project_dir,
            output_stem=output_stem,
            extensions=VIDEO_EXTENSIONS,
            start_ts=start_ts,
            min_bytes=20000,
        ),
    )


# ---------------------------------------------------------------------------
# Main 4-Step Pipeline
# ---------------------------------------------------------------------------


def find_system_chrome_executable() -> Optional[Path]:
    """Locate the installed Google Chrome binary on Windows."""
    which_chrome = shutil.which("chrome")
    candidates: list[Path] = []
    if which_chrome:
        candidates.append(Path(which_chrome))

    local_app_data = os.environ.get("LOCALAPPDATA", "")
    candidates.extend(
        [
            Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        ]
    )
    if local_app_data:
        candidates.append(Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe")

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def open_profile_for_login(
    stop_event: threading.Event,
    hooks: Optional[PipelineHooks] = None,
) -> None:
    """Open standard Google Chrome on D:\\Story2Video\\chrome_profile for Google/ChatGPT/Grok login."""
    _thread_hooks.current = hooks
    try:
        CHROME_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        chrome_exe = find_system_chrome_executable()

        if chrome_exe is not None:
            log(
                "Đang mở Chrome thường (không gắn Playwright) với profile D:\\Story2Video\\chrome_profile "
                "để bạn đăng nhập Google / ChatGPT / Grok hợp lệ...",
            )
            proc = subprocess.Popen(
                [
                    str(chrome_exe),
                    f"--user-data-dir={CHROME_PROFILE_DIR}",
                    "--no-first-run",
                    CHATGPT_URL,
                    GROK_URL,
                    FLOW_URL,
                ]
            )
            log(
                "Hãy đăng nhập ChatGPT, Grok và Google Flow trên các tab vừa mở, sau đó ĐÓNG CỬA SỔ CHROME rồi quay lại bấm 'Bắt đầu tạo Story & Video'.",
            )
            while not stop_event.is_set():
                if proc.poll() is not None:
                    break
                time.sleep(0.3)

            if proc.poll() is None:
                # Ask Chrome nicely to close via WM_CLOSE without force-killing profile state.
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid)],
                    capture_output=True,
                    check=False,
                )
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            return

        if not PLAYWRIGHT_AVAILABLE:
            raise RuntimeError(
                "Không tìm thấy Google Chrome trên máy và chưa cài đặt 'playwright'."
            )

        log("Không tìm thấy Google Chrome bản cài đặt; mở Chromium qua Playwright (nên đăng nhập bằng Email thay vì Google).")
        with sync_playwright() as playwright:
            context = launch_browser_context(
                playwright=playwright,
                profile_dir=CHROME_PROFILE_DIR,
                downloads_dir=APP_ROOT / "manual_downloads",
                project_dir=None,
            )
            try:
                chatgpt_tab = context.pages[0] if context.pages else context.new_page()
                chatgpt_tab.goto(CHATGPT_URL, wait_until="domcontentloaded", timeout=60000)
                grok_tab = context.new_page()
                grok_tab.goto(GROK_URL, wait_until="domcontentloaded", timeout=60000)
                while not stop_event.is_set():
                    if not context.pages:
                        break
                    try:
                        context.pages[0].wait_for_timeout(300)
                    except PlaywrightError:
                        break
            finally:
                try:
                    context.close()
                except Exception:
                    pass
    finally:
        _thread_hooks.current = None


def read_video_provider() -> str:
    """Prompt CLI users to choose Grok or Google Flow for video generation."""
    print("\nChọn nền tảng tạo video (Bước 5):")
    print("  1. Grok (https://grok.com) [Mặc định]")
    print("  2. Google Flow (https://flow.google.com)")
    try:
        choice = input("Nhập 1 hoặc 2 rồi Enter [1]: ").strip().lower()
    except EOFError:
        return "grok"
    if choice in {"2", "flow", "google flow"}:
        return "flow"
    return "grok"


def _run_chatgpt_steps_1_to_4(
    chatgpt_page: Page,
    story_text: str,
    project_dir: Path,
) -> tuple[dict[str, str], dict[int, Path]]:
    """Run Steps 1-4 on ChatGPT and return (media_prompts, image_paths)."""
    # ---------------------------------------------------------------
    # BƯỚC 1: ChatGPT cuộc trò chuyện 1 -> PROMPT_1 + input_story
    # ---------------------------------------------------------------
    _emit_step_status("step1", "running")
    log("=== BƯỚC 1: Viết lại phần mở đầu truyện (ChatGPT - Chat 1) ===", project_dir)
    step1_file = project_dir / "01_rewritten_story.txt"

    def _do_step_1() -> str:
        reply = send_chatgpt_prompt_and_wait(
            page=chatgpt_page,
            prompt_text=render_prompt_1(story_text),
            step_name="Bước 1",
            project_dir=project_dir,
            timeout_seconds=360,
            prompt_login_once=True,
        )
        for retry_idx in range(2):
            if not reply or not looks_like_ai_clarification(reply):
                break
            log(
                f"[Bước 1] ChatGPT hỏi lại -> Tự động nhắn lại để yêu cầu viết truyện (lần {retry_idx + 1})...",
                project_dir,
            )
            reply = send_chatgpt_followup_and_wait(
                page=chatgpt_page,
                followup_text=(
                    "Do not ask any questions or request more details. "
                    "Treat the input above as the core premise/seed and immediately write "
                    "the complete engaging English story. Output ONLY the rewritten story "
                    "without any intro, outro, or questions."
                ),
                step_name="Bước 1 (Trả lời lại)",
                project_dir=project_dir,
                timeout_seconds=360,
            )
        if not reply:
            raise ValueError("Phản hồi Bước 1 bị rỗng.")
        save_text(step1_file, format_rewritten_story_for_file(reply))
        return reply

    rewritten_story = run_step_with_recovery(
        step_label="Bước 1 (Viết lại truyện)",
        action=_do_step_1,
        project_dir=project_dir,
        page_getter=lambda: chatgpt_page,
        manual_fallback=lambda: (
            step1_file.read_text(encoding="utf-8").strip()
            if step1_file.is_file() and step1_file.read_text(encoding="utf-8").strip()
            else None
        ),
    )
    if rewritten_story:
        _emit_step_status("step1", "done")
        log(f"Đã lưu Bước 1: {step1_file}", project_dir)
    else:
        _emit_step_status("step1", "skipped")

    # ---------------------------------------------------------------
    # BƯỚC 2: ChatGPT cuộc trò chuyện mới 2 -> PROMPT_2 + input_story
    # ---------------------------------------------------------------
    _emit_step_status("step2", "running")
    log("=== BƯỚC 2: Tạo 2 Image Prompts & 2 Video Prompts (ChatGPT - Chat 2) ===", project_dir)
    step2_raw_file = project_dir / "02_media_prompts_raw.txt"

    def _do_step_2() -> dict[str, str]:
        reply = send_chatgpt_prompt_and_wait(
            page=chatgpt_page,
            prompt_text=render_prompt_2(story_text),
            step_name="Bước 2",
            project_dir=project_dir,
            timeout_seconds=360,
        )
        for retry_idx in range(2):
            if not reply:
                break
            try:
                parse_media_prompts(reply)
                break
            except ValueError:
                if not looks_like_ai_clarification(reply) and retry_idx > 0:
                    break
                log(
                    f"[Bước 2] ChatGPT hỏi lại hoặc chưa đủ 4 prompt -> Tự động nhắn lại (lần {retry_idx + 1})...",
                    project_dir,
                )
                reply = send_chatgpt_followup_and_wait(
                    page=chatgpt_page,
                    followup_text=(
                        "Do not ask any questions or request more details. "
                        "Use the story or title/premise already provided above (expanding any brief details naturally) "
                        "and immediately output ALL 4 complete sections in the exact OUTPUT FORMAT:\n\n"
                        "IMAGE PROMPT 1\n\nIMAGE PROMPT 2\n\nVIDEO PROMPT 1 (10s)\n\nVIDEO PROMPT 2 (10s)"
                    ),
                    step_name="Bước 2 (Trả lời lại)",
                    project_dir=project_dir,
                    timeout_seconds=360,
                )
        if not reply:
            raise ValueError("Phản hồi Bước 2 bị rỗng.")
        save_text(step2_raw_file, reply)
        return load_or_parse_media_prompts(project_dir, reply)

    media_prompts = (
        run_step_with_recovery(
            step_label="Bước 2 (Tạo Image & Video Prompts)",
            action=_do_step_2,
            project_dir=project_dir,
            page_getter=lambda: chatgpt_page,
            manual_fallback=lambda: (
                load_or_parse_media_prompts(
                    project_dir,
                    step2_raw_file.read_text(encoding="utf-8"),
                )
                if step2_raw_file.is_file()
                else None
            ),
        )
        or {}
    )
    if media_prompts and any(media_prompts.values()):
        _emit_step_status("step2", "done")
        log("Đã lưu 02_media_prompts_raw.txt và 4 file prompt riêng biệt.", project_dir)
    else:
        _emit_step_status("step2", "skipped")

    # ---------------------------------------------------------------
    # BƯỚC 3: ChatGPT cuộc trò chuyện mới 3 -> PROMPT_3 + rewritten_story
    # ---------------------------------------------------------------
    _emit_step_status("step3", "running")
    if not rewritten_story and step1_file.is_file():
        rewritten_story = step1_file.read_text(encoding="utf-8").strip()

    story_for_step3 = rewritten_story if rewritten_story else story_text
    if not rewritten_story:
        log("Cảnh báo: Chưa có rewritten_story từ Bước 1, dùng tạm input_story cho Bước 3.", project_dir)

    log("=== BƯỚC 3: Viết tiếp truyện 2 chương 7.000 từ (ChatGPT - Chat 3) ===", project_dir)
    step3_file = project_dir / "03_full_story_2_chapters.txt"

    def _do_step_3() -> str:
        reply = send_chatgpt_prompt_and_wait(
            page=chatgpt_page,
            prompt_text=render_prompt_3(story_for_step3),
            step_name="Bước 3",
            project_dir=project_dir,
            timeout_seconds=900,
        )
        for retry_idx in range(2):
            if not reply or "chapter 1" in reply.lower() or not looks_like_ai_clarification(reply):
                break
            log(
                f"[Bước 3] ChatGPT hỏi lại -> Tự động nhắn lại để yêu cầu viết tiếp 2 chương (lần {retry_idx + 1})...",
                project_dir,
            )
            reply = send_chatgpt_followup_and_wait(
                page=chatgpt_page,
                followup_text=(
                    "Do not ask any questions or request confirmation. "
                    "Proceed immediately and write the full title, Chapter 1, CTA, and Chapter 2 "
                    "in English following every instruction above."
                ),
                step_name="Bước 3 (Trả lời lại)",
                project_dir=project_dir,
                timeout_seconds=900,
            )
        if not reply:
            raise ValueError("Phản hồi Bước 3 bị rỗng.")
        for expand_idx in range(2):
            ok_len, w1, w2 = validate_chapters_min_words(reply, min_words=3001)
            if ok_len:
                break
            log(
                f"[Bước 3] Độ dài chưa đủ >3000 từ/chương (Ch1: {w1}, Ch2: {w2}) -> Yêu cầu ChatGPT viết lại/mở rộng (lần {expand_idx + 1})...",
                project_dir,
            )
            reply = send_chatgpt_followup_and_wait(
                page=chatgpt_page,
                followup_text=(
                    f"Your previous draft is too short (Chapter 1 has {w1} words, Chapter 2 has {w2} words). "
                    "Both Chapter 1 AND Chapter 2 MUST each strictly exceed 3,000 words (at least 3,200 words per chapter). "
                    "Do NOT use 'Part 1' or 'Part 2' headings—use only 'Chapter 1' and 'Chapter 2'. "
                    "Rewrite and expand the complete story now with Title, Chapter 1 (>3,000 words), CTA, and Chapter 2 (>3,000 words)."
                ),
                step_name=f"Bước 3 (Mở rộng {expand_idx + 1})",
                project_dir=project_dir,
                timeout_seconds=900,
            )
        save_text(step3_file, reply)
        return reply

    full_story = run_step_with_recovery(
        step_label="Bước 3 (Viết truyện 2 chương)",
        action=_do_step_3,
        project_dir=project_dir,
        page_getter=lambda: chatgpt_page,
        manual_fallback=lambda: (
            step3_file.read_text(encoding="utf-8").strip()
            if step3_file.is_file() and step3_file.read_text(encoding="utf-8").strip()
            else None
        ),
    )
    if full_story:
        _emit_step_status("step3", "done")
        log(f"Đã lưu Bước 3: {step3_file}", project_dir)
    else:
        _emit_step_status("step3", "skipped")

    # ---------------------------------------------------------------
    # BƯỚC 4: ChatGPT -> Tạo 2 ảnh từ image_prompt_1 & image_prompt_2
    # ---------------------------------------------------------------
    image_paths: dict[int, Path] = {}
    if not media_prompts or not any(media_prompts.get(f"image_prompt_{i}", "").strip() for i in (1, 2)):
        _emit_step_status("step4", "skipped")
        log("Không có image_prompt từ Bước 2 -> Bỏ qua Bước 4 (tạo ảnh).", project_dir)
    else:
        _emit_step_status("step4", "running")
        log("=== BƯỚC 4: Tạo 2 ảnh trên ChatGPT từ kết quả Bước 2 ===", project_dir)
        for idx in (1, 2):
            prompt_val = media_prompts.get(f"image_prompt_{idx}", "").strip()
            if not prompt_val:
                log(f"Thiếu image_prompt_{idx}, bỏ qua tạo ảnh {idx}.", project_dir)
                continue
            use_new_chat = idx == 1 or 1 not in image_paths
            saved_img = _chatgpt_generate_image(
                chatgpt_page,
                prompt_val,
                idx,
                project_dir,
                new_chat=use_new_chat,
            )
            if saved_img is not None:
                image_paths[idx] = saved_img
        _emit_step_status("step4", "done" if image_paths else "skipped")

    return media_prompts, image_paths


def _submit_video_async_start(
    video_page: Page,
    provider: str,
    image_path: Path,
    prompt_text: str,
    index: int,
    project_dir: Path,
    new_flow_project: bool = True,
    allow_pause: bool = True,
) -> Optional[tuple[set[str], float]]:
    """Submit a video generation prompt on Flow or Grok and return immediately for overlapped rendering."""

    def _submit() -> tuple[set[str], float]:
        start_ts = time.time()
        if provider == "flow":
            _ensure_flow_ready(video_page, project_dir, new_project=new_flow_project)
            _wake_flow_cards_and_find_video(video_page, set())
            _, existing_videos = _snapshot_media_sources(video_page)
            editor = insert_prompt_text(video_page, FLOW_INPUT_SELECTORS, prompt_text)
            if not _paste_image_into_editor(editor, image_path, retry_if_missing=False):
                raise RuntimeError(
                    f"Đã dán (Ctrl+V) ảnh {image_path.name} vào Flow nhưng chưa thấy ảnh tải lên."
                )
            log(f"[Google Flow - Video {index}] Đã dán ảnh, đợi ảnh load xong rồi bấm gửi...", project_dir)
            _wait_for_flow_image_ready(editor, project_dir, timeout_seconds=45.0)
            _submit_flow_prompt(video_page, editor, project_dir)
            log(f"[Google Flow - Video {index}] Đã gửi render nền, chuyển sang chạy tiếp ChatGPT!", project_dir)
            return existing_videos, start_ts

        existing_videos = _grok_submit_video_in_chat(video_page, image_path, prompt_text, index, project_dir)
        log(f"[Grok - Video {index}] Đã gửi /video render nền, đang chờ tạo xong để lưu...", project_dir)
        return existing_videos, start_ts

    if not allow_pause:
        return _submit()

    return run_step_with_recovery(
        step_label=f"Bước 5 - Gửi Video {index} ({'Google Flow' if provider == 'flow' else 'Grok'})",
        action=_submit,
        project_dir=project_dir,
        page_getter=lambda: video_page,
    )


def _download_rendered_video(
    video_page: Page,
    provider: str,
    new_video_src: str,
    index: int,
    project_dir: Path,
    start_ts: float,
    output_dir: Optional[Path] = None,
    filename_prefix: Optional[str] = None,
    allow_pause: bool = True,
) -> Optional[Path]:
    """Download a completed video from Flow (720p menu) or Grok into SaveVideo or project_dir."""
    if output_dir is not None:
        output_stem = build_media_output_stem(output_dir, filename_prefix, project_dir.name, index)
    else:
        output_stem = project_dir / f"video_{index}"

    def _save() -> Path:
        try:
            video_page.bring_to_front()
        except Exception:
            pass
        saved: Optional[Path] = None
        if provider == "flow":
            saved = _flow_hover_and_download_720p(video_page, new_video_src, output_stem, project_dir)
        if saved is None:
            saved = _save_media_via_download_or_src(
                page=video_page,
                download_selectors=(
                    'button[aria-label*="Download" i]',
                    'button[aria-label*="Tải" i]',
                    'a[download]',
                    'button:has-text("Download")',
                    'button:has-text("Tải xuống")',
                ),
                media_src=new_video_src,
                output_stem=output_stem,
                default_ext=".mp4",
                min_bytes=20000,
            )
        if saved is None:
            raise RuntimeError(f"Không thể tự tải video {index}: {new_video_src}")
        log(f"[Video {index}] Đã lưu: {saved}", project_dir)
        return saved

    if not allow_pause:
        try:
            return _save()
        except Exception as exc:
            log(f"[Video {index}] Lỗi tải video: {exc}", project_dir)
            return None

    return run_step_with_recovery(
        step_label=f"Bước 5 - Tải Video {index}",
        action=_save,
        project_dir=project_dir,
        page_getter=lambda: video_page,
        manual_fallback=lambda: _collect_manual_media_file(
            project_dir=project_dir,
            output_stem=output_stem,
            extensions=VIDEO_EXTENSIONS,
            start_ts=start_ts,
            min_bytes=20000,
        ),
    )


@dataclass
class _BackgroundVideoJob:
    """Tracks a job currently rendering Step 5 videos while the next job runs on ChatGPT."""

    job_ref: Any
    project_dir: Path
    provider: str
    items: list[tuple[int, Path, str]]  # [(1, img1, vp1), (2, img2, vp2)]
    current_pos: int = 0
    existing_videos: Optional[set[str]] = None
    start_ts: float = 0.0
    deadline: float = 0.0
    last_poll: float = 0.0
    new_flow_project: bool = True


@dataclass
class _ChatGPTPollState:
    """Tracks non-blocking completion polling for an active ChatGPT text prompt."""

    prompt_text: str
    step_name: str
    timeout_seconds: float
    last_text: str = ""
    stable_rounds: int = 0
    continue_clicks: int = 0
    retry_clicks: int = 0
    followup_count: int = 0
    last_heartbeat: float = 0.0
    logged_dom_diag: bool = False
    deadline: float = 0.0


def _poll_chatgpt_once(
    page: Page,
    state: _ChatGPTPollState,
    project_dir: Path,
) -> Optional[str]:
    """Perform a single non-blocking poll of ChatGPT's response; return final text when ready."""
    if time.monotonic() >= state.deadline:
        is_streaming_end = find_first_visible(page, CHATGPT_STOP_SELECTORS, timeout_ms=0) is not None
        final_text = _extract_latest_chatgpt_reply(page, state.prompt_text)
        if not is_streaming_end and len(final_text) >= 500:
            log(f"[{state.step_name}] ChatGPT đã trả lời xong ({len(final_text)} ký tự).", project_dir)
            return final_text
        raise TimeoutError(f"[{state.step_name}] Hết thời gian chờ ChatGPT trả lời ({state.timeout_seconds}s).")

    if has_captcha_or_cloudflare(page):
        decision = pause_for_user(
            reason=f"[{state.step_name}] Xuất hiện CAPTCHA/xác minh trong lúc ChatGPT đang trả lời.",
            hint="Hãy hoàn thành xác minh trên Chrome rồi nhấn Tiếp tục.",
            page=page,
            project_dir=project_dir,
        )
        if decision == "quit":
            raise UserAbortError("Dừng tại CAPTCHA ChatGPT.")
        if decision == "skip":
            return _extract_latest_chatgpt_reply(page, state.prompt_text)
        state.deadline = time.monotonic() + state.timeout_seconds
        return None

    if click_first_visible(page, CHATGPT_CONTINUE_SELECTORS, timeout_ms=0):
        state.continue_clicks += 1
        log(f"[{state.step_name}] Đã tự động bấm 'Continue generating' (lần {state.continue_clicks}).", project_dir)
        state.stable_rounds = 0
        return None

    ab_btn = find_first_visible(
        page,
        ('button:has-text("Prefer this response")', 'button:has-text("I prefer this response")'),
        timeout_ms=0,
    )
    if ab_btn is not None:
        try:
            ab_btn.click()
            log(f"[{state.step_name}] Đã chọn phương án đầu tiên trong A/B response.", project_dir)
            return None
        except PlaywrightError:
            pass

    is_streaming = find_first_visible(page, CHATGPT_STOP_SELECTORS, timeout_ms=0) is not None
    current_text = _extract_latest_chatgpt_reply(page, state.prompt_text)

    if time.monotonic() - state.last_heartbeat >= 10.0:
        log(
            f"[{state.step_name}] Đang theo dõi ChatGPT (streaming={is_streaming}, đã thu {len(current_text)} ký tự)...",
            project_dir,
        )
        if not current_text and not state.logged_dom_diag:
            log(f"[{state.step_name}] DOM chẩn đoán: {_get_chatgpt_dom_summary(page)}", project_dir)
            state.logged_dom_diag = True
        state.last_heartbeat = time.monotonic()

    if not is_streaming:
        err_msg = _detect_chatgpt_error_banner(page)
        if err_msg:
            if state.retry_clicks < 3 and _try_click_chatgpt_retry(page, state.step_name, project_dir):
                state.retry_clicks += 1
                state.stable_rounds = 0
                return None
            decision = pause_for_user(
                reason=f"[{state.step_name}] ChatGPT báo lỗi hoặc giới hạn: {err_msg}",
                hint="Hãy bấm Retry / xử lý lỗi trên trình duyệt, chờ trả lời xong rồi nhấn Tiếp tục.",
                page=page,
                project_dir=project_dir,
            )
            if decision == "quit":
                raise UserAbortError("Dừng do lỗi ChatGPT.")
            if decision == "skip":
                return current_text
            state.stable_rounds = 0
            return None

    has_copy_btn = _has_copy_button_on_last_turn(page) if current_text else False

    if is_streaming and not has_copy_btn:
        state.stable_rounds = 0
        state.last_text = current_text
        return None

    if current_text:
        if current_text == state.last_text:
            state.stable_rounds += 1
        else:
            state.last_text = current_text
            state.stable_rounds = 0

        required_stable = 2 if (has_copy_btn and not is_streaming) else 4
        if state.stable_rounds >= required_stable:
            if click_first_visible(page, CHATGPT_CONTINUE_SELECTORS, timeout_ms=200):
                state.continue_clicks += 1
                log(
                    f"[{state.step_name}] Đã tự động bấm 'Continue generating' (lần {state.continue_clicks}).",
                    project_dir,
                )
                state.stable_rounds = 0
                return None
            log(f"[{state.step_name}] ChatGPT đã trả lời xong ({len(current_text)} ký tự).", project_dir)
            return current_text

    return None


def _ensure_onepublish_logged_in(page: Page, project_dir: Path) -> None:
    """Ensure the browser session is authenticated on OnePublish admin."""
    if "/admin/login" not in (page.url or "").lower():
        return

    username, password = load_onepublish_creds()
    if not username or not password:
        decision = pause_for_user(
            reason="Cần đăng nhập OnePublish (chưa có tài khoản/mật khẩu đã lưu).",
            hint="Hãy đăng nhập trực tiếp trên trình duyệt hoặc nhập tài khoản OnePublish trên GUI rồi bấm Tiếp tục.",
            page=page,
            project_dir=project_dir,
        )
        if decision == "quit":
            raise UserAbortError("Dừng tại bước đăng nhập OnePublish.")
        username, password = load_onepublish_creds()
        if "/admin/login" not in (page.url or "").lower():
            return

    if username and password and "/admin/login" in (page.url or "").lower():
        user_input = find_first_visible(
            page,
            (
                'input[name="username"]',
                'input[name="email"]',
                'input[id*="user" i]',
                'input[type="text"]',
            ),
            timeout_ms=4000,
        )
        pass_input = find_first_visible(
            page,
            ('input[type="password"]', 'input[name="password"]'),
            timeout_ms=4000,
        )
        if user_input is not None and pass_input is not None:
            user_input.fill(username)
            pass_input.fill(password)
            try:
                remember = page.locator('input[type="checkbox"]').first
                if remember.count() > 0 and not remember.is_checked():
                    remember.check()
            except Exception:
                pass
            if not click_first_visible(
                page,
                ('button[type="submit"]', 'button:has-text("Đăng nhập")'),
                timeout_ms=3000,
            ):
                pass_input.press("Enter")
            try:
                page.wait_for_function(
                    "() => !window.location.pathname.includes('/admin/login')",
                    timeout=12000,
                )
            except Exception:
                pass

    if "/admin/login" in (page.url or "").lower():
        decision = pause_for_user(
            reason="Đăng nhập OnePublish chưa thành công.",
            hint="Hãy kiểm tra/đăng nhập thủ công trên trình duyệt rồi bấm Tiếp tục.",
            page=page,
            project_dir=project_dir,
        )
        if decision == "quit":
            raise UserAbortError("Dừng tại bước đăng nhập OnePublish.")


def _inspect_onepublish_featured_image_state(page: Page) -> dict[str, Any]:
    """Return preview/error state of the OnePublish Ảnh đại diện uploader."""
    try:
        state = page.evaluate(
            """() => {
                const labels = Array.from(document.querySelectorAll('label, div, span, p'));
                const avatarLabel = labels.find(el => (el.textContent || '').trim() === 'Ảnh đại diện');
                let section = avatarLabel ? avatarLabel.parentElement : null;
                for (let i = 0; i < 4 && section; i++) {
                    const txt = section.innerText || '';
                    if (txt.includes('Chọn ảnh') || txt.includes('tối đa 5 MB')) break;
                    section = section.parentElement;
                }

                let hasPreview = false;
                if (section) {
                    const sectionImgs = Array.from(section.querySelectorAll('img'));
                    const hasLoadedImg = sectionImgs.some(img => {
                        const rect = img.getBoundingClientRect();
                        return img.complete && img.naturalWidth > 40 && rect.width > 40 && rect.height > 40;
                    });
                    const sectionText = section.innerText || '';
                    const hasSelectedMarker = sectionText.includes('Hủy chọn') || sectionText.includes('Đã chọn từ thư viện');
                    hasPreview = hasLoadedImg && hasSelectedMarker;
                } else {
                    const imgs = Array.from(document.querySelectorAll('img')).filter(img => !img.closest('aside, nav, header'));
                    hasPreview = imgs.some(img => {
                        const src = img.currentSrc || img.src || '';
                        return (
                            (src.startsWith('blob:') || src.startsWith('data:image') || src.includes('/uploads') || src.includes('/storage') || src.includes('/media'))
                            && img.complete
                            && img.naturalWidth > 40
                        );
                    });
                }

                const errRegex = /(lỗi|thất bại|không thể|error|failed|upload failed)/i;
                let hasError = false;
                if (section && errRegex.test(section.innerText || '')) {
                    hasError = true;
                }
                if (!hasError) {
                    const alerts = Array.from(document.querySelectorAll('[role="alert"], [role="status"], [data-sonner-toast], .text-red-500, .text-red-600, .text-destructive, [class*="error" i]'));
                    hasError = alerts.some(el => {
                        const rect = el.getBoundingClientRect();
                        return rect.width > 0 && rect.height > 0 && errRegex.test(el.innerText || '');
                    });
                }
                return { hasPreview, hasError };
            }"""
        )
        if isinstance(state, dict):
            return {
                "hasPreview": bool(state.get("hasPreview")),
                "hasError": bool(state.get("hasError")),
            }
    except Exception:
        pass
    return {"hasPreview": False, "hasError": False}


def _paste_featured_image_onepublish(
    page: Page,
    image_path: Path,
    project_dir: Path,
    max_attempts: int = 4,
) -> bool:
    """Upload image_1 as OnePublish Ảnh đại diện via 'Chọn ảnh' -> 'Tải ảnh lên từ máy', retrying on failure."""
    if not image_path.is_file():
        return False

    def _close_library_modal() -> None:
        try:
            cancel_btn = find_first_visible(
                page,
                ('button:has-text("Hủy")', '[role="dialog"] button[aria-label*="Close" i]'),
                timeout_ms=500,
            )
            if cancel_btn is not None:
                cancel_btn.click()
                time.sleep(0.3)
        except Exception:
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass

    def _upload_via_library_once() -> tuple[bool, bool]:
        upload_btn = find_first_visible(
            page,
            ('button:has-text("Tải ảnh lên từ máy")', 'text=Tải ảnh lên từ máy'),
            timeout_ms=600,
        )
        if upload_btn is None:
            choose_btn = find_first_visible(
                page,
                ('button:has-text("Chọn ảnh")', 'text=Chọn ảnh'),
                timeout_ms=4000,
            )
            if choose_btn is None:
                return False, False
            choose_btn.scroll_into_view_if_needed(timeout=1500)
            choose_btn.click(timeout=2000)
            upload_btn = find_first_visible(
                page,
                ('button:has-text("Tải ảnh lên từ máy")', 'text=Tải ảnh lên từ máy'),
                timeout_ms=5000,
            )
            if upload_btn is None:
                return False, False

        try:
            with page.expect_file_chooser(timeout=5000) as fc_info:
                upload_btn.click(timeout=2000)
            fc_info.value.set_files(str(image_path))
        except Exception:
            try:
                file_inputs = page.locator('[role="dialog"] input[type="file"], input[type="file"][accept*="image"], input[type="file"]')
                if file_inputs.count() > 0:
                    file_inputs.last.set_input_files(str(image_path))
                else:
                    return False, False
            except Exception:
                return False, False

        upload_start = time.monotonic()
        deadline = upload_start + 20.0
        clicked_first_tile = False
        while time.monotonic() < deadline:
            state = _inspect_onepublish_featured_image_state(page)
            if state["hasError"]:
                _close_library_modal()
                return False, True

            use_btn = find_first_visible(page, ('button:has-text("Dùng ảnh này")',), timeout_ms=0)
            if use_btn is not None:
                try:
                    if use_btn.is_enabled():
                        use_btn.click(timeout=2000)
                        time.sleep(0.8)
                    elif not clicked_first_tile and (time.monotonic() - upload_start) >= 3.5:
                        clicked_first_tile = True
                        page.evaluate(
                            """() => {
                                const modal = Array.from(document.querySelectorAll('[role="dialog"], div')).find(
                                    el => (el.innerText || '').includes('Thư viện ảnh') && (el.innerText || '').includes('Tải ảnh lên từ máy')
                                );
                                if (!modal) return;
                                const imgs = Array.from(modal.querySelectorAll('img'));
                                if (imgs.length > 0) {
                                    const target = imgs[0].closest('button, [role="button"], div');
                                    if (target) target.click();
                                }
                            }"""
                        )
                        time.sleep(0.5)
                        continue
                except Exception:
                    pass

            state = _inspect_onepublish_featured_image_state(page)
            if state["hasError"]:
                _close_library_modal()
                return False, True
            if state["hasPreview"] and find_first_visible(page, ('button:has-text("Tải ảnh lên từ máy")',), timeout_ms=0) is None:
                time.sleep(0.6)
                recheck = _inspect_onepublish_featured_image_state(page)
                if recheck["hasError"]:
                    return False, True
                if recheck["hasPreview"]:
                    return True, False
            time.sleep(0.5)

        _close_library_modal()
        final_state = _inspect_onepublish_featured_image_state(page)
        return final_state["hasPreview"] and not final_state["hasError"], final_state["hasError"]

    for attempt in range(1, max(1, max_attempts) + 1):
        ok, had_error = _upload_via_library_once()
        if ok:
            log(f"[OnePublish] Đã tải ảnh đại diện lên từ máy thành công (lần {attempt}): {image_path.name}", project_dir)
            return True
        if attempt < max_attempts:
            reason = "bị lỗi tải ảnh" if had_error else "chưa thấy ảnh lên"
            log(
                f"[OnePublish] Tải ảnh đại diện lần {attempt}/{max_attempts} {reason}, thử tải lại...",
                project_dir,
            )
            time.sleep(1.0)

    log(f"[OnePublish] Không tải được ảnh đại diện từ máy: {image_path.name}", project_dir)
    return False


def _fill_onepublish_draft_editor(
    page: Page,
    title: str,
    ch1_heading: str,
    ch1_body: str,
    ch2_heading: str,
    ch2_body: str,
    image_1_path: Optional[Path],
    project_dir: Path,
) -> None:
    """Insert title, Chapter 1 heading, paste image_1, Chapter 1 body, then Chapter 2 into the draft editor."""
    editor = find_first_visible(
        page,
        (
            '.ProseMirror[contenteditable="true"]',
            '.ql-editor[contenteditable="true"]',
            '[contenteditable="true"]',
            'textarea[name*="content" i]',
            'textarea',
        ),
        timeout_ms=5000,
    )
    if editor is None:
        raise RuntimeError("Không tìm thấy ô soạn thảo 'Nội dung bản thảo' trên OnePublish.")

    editor.scroll_into_view_if_needed(timeout=2000)
    editor.click(timeout=2000)
    page.keyboard.press("Control+A")
    page.keyboard.press("Backspace")
    time.sleep(0.3)

    is_contenteditable = bool(editor.evaluate("el => el.isContentEditable === true"))

    if is_contenteditable:
        def _move_caret_to_end() -> None:
            editor.evaluate(
                """(el) => {
                    el.focus();
                    const range = document.createRange();
                    range.selectNodeContents(el);
                    range.collapse(false);
                    const sel = window.getSelection();
                    if (sel) {
                        sel.removeAllRanges();
                        sel.addRange(range);
                    }
                }"""
            )
            page.keyboard.press("Control+End")

        page.keyboard.insert_text(title)
        page.keyboard.press("Enter")
        time.sleep(7.0)

        _move_caret_to_end()
        page.keyboard.insert_text(ch1_heading)
        page.keyboard.press("Enter")
        time.sleep(7.0)

        _move_caret_to_end()
        if image_1_path is not None and image_1_path.is_file():
            pasted = _paste_image_into_editor(editor, image_1_path, click_editor=False)
            if pasted:
                log(f"[OnePublish] Đã dán {image_1_path.name} vào dưới '{ch1_heading}'.", project_dir)
            else:
                log(f"[OnePublish] Cảnh báo: Chưa xác nhận dán được {image_1_path.name} vào bản thảo.", project_dir)
        time.sleep(7.0)

        _move_caret_to_end()
        page.keyboard.press("Enter")
        page.keyboard.insert_text(ch1_body)
        page.keyboard.press("Enter")
        time.sleep(7.0)

        _move_caret_to_end()
        page.keyboard.insert_text(ch2_heading)
        page.keyboard.press("Enter")
        time.sleep(7.0)

        _move_caret_to_end()
        page.keyboard.insert_text(ch2_body)
        time.sleep(7.0)
    else:
        editor.fill(f"{title}\n{ch1_heading}\n{ch1_body}\n{ch2_heading}\n{ch2_body}")
        time.sleep(7.0)


def _check_onepublish_part_word_counts(page: Page) -> tuple[bool, list[int]]:
    """Read Part 1 and Part 2 word counts shown after clicking 'Phân tích phần'."""
    try:
        body_text = page.locator("body").inner_text(timeout=3000)
    except Exception:
        return True, []
    counts: list[int] = []
    for part_no in (1, 2):
        m = re.search(
            rf"Phần\s*{part_no}\b.{{0,120}}?([\d.,]+)\s*từ\b",
            body_text,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if m:
            digits = re.sub(r"[^\d]", "", m.group(1))
            if digits:
                counts.append(int(digits))
    if len(counts) >= 2:
        return (counts[0] > 3000 and counts[1] > 3000), counts
    return True, counts


_ONEPUBLISH_DUP_KEYWORDS = ("trùng", "đã tồn tại", "duplicate", "already exists", "taken")


def _onepublish_read_alert_text(page: Page) -> str:
    """Read visible error/toast/alert messages on OnePublish without scanning story content."""
    try:
        return page.evaluate(
            """() => {
                const sels = '[role="alert"], .alert, .toast, .text-red-500, .text-red-600, .text-danger, .error, [class*="error" i], [class*="toast" i]';
                return Array.from(document.querySelectorAll(sels))
                    .map(el => (el.innerText || '').trim())
                    .filter(Boolean)
                    .join(' | ')
                    .toLowerCase();
            }"""
        )
    except Exception:
        return ""


def _onepublish_set_slug(page: Page, slug_val: str) -> None:
    """Scroll to top, locate the Slug input on OnePublish, and set its value."""
    try:
        page.evaluate("() => window.scrollTo(0, 0)")
    except Exception:
        pass
    slug_box = find_first_visible(
        page,
        (
            'xpath=//*[normalize-space()="Slug"]/following::input[1]',
            'xpath=//label[contains(., "Slug")]/following::input[1]',
            'input[name="slug"]',
            'input[id*="slug" i]',
            'input[placeholder*="slug" i]',
        ),
        timeout_ms=5000,
        require_enabled=True,
    )
    if slug_box is None:
        raise RuntimeError("Không tìm thấy ô 'Slug' trên OnePublish.")
    slug_box.scroll_into_view_if_needed(timeout=2000)
    try:
        slug_box.fill(slug_val, timeout=5000)
    except Exception:
        slug_box.click(force=True, timeout=3000)
        page.keyboard.press("Control+A")
        page.keyboard.press("Backspace")
        page.keyboard.type(slug_val, delay=25)
        slug_box.evaluate(
            """(el, val) => {
                if (el.value !== val) el.value = val;
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
            }""",
            slug_val,
        )


def _onepublish_open_and_prepare(page: Page, title: str, project_dir: Path) -> None:
    """Open /admin/posts/create, log in if needed, select split mode, and fill title."""
    page.bring_to_front()
    page.goto(ONEPUBLISH_CREATE_URL, wait_until="domcontentloaded", timeout=45000)
    time.sleep(1.5)
    _ensure_onepublish_logged_in(page, project_dir)
    if "/admin/posts/create" not in (page.url or "").lower():
        if click_first_visible(
            page,
            (
                'a:has-text("Thêm mới")',
                'button:has-text("Thêm mới")',
                'a:has-text("Tạo nội dung")',
            ),
            timeout_ms=3000,
        ):
            time.sleep(1.5)
        if "/admin/posts/create" not in (page.url or "").lower():
            page.goto(ONEPUBLISH_CREATE_URL, wait_until="domcontentloaded", timeout=45000)
            time.sleep(1.5)

    split_opt = find_first_visible(
        page,
        (
            'label:has-text("Chia bản thảo thành phần")',
            'div:has-text("Chia bản thảo thành phần")',
            'text=Chia bản thảo thành phần',
        ),
        timeout_ms=5000,
    )
    if split_opt is not None:
        split_opt.click()
        time.sleep(0.5)

    title_input = find_first_visible(
        page,
        (
            'xpath=//label[contains(., "Tiêu đề")]/following::input[1]',
            'input[name="title"]',
            'input[placeholder*="tiêu đề" i]',
        ),
        timeout_ms=5000,
        require_enabled=True,
    )
    if title_input is None:
        raise RuntimeError("Không tìm thấy ô 'Tiêu đề' trên OnePublish.")
    title_input.scroll_into_view_if_needed(timeout=2000)
    title_input.fill(title, timeout=8000)


def _onepublish_find_draft_editor(page: Page) -> Locator:
    """Locate the OnePublish draft editor element."""
    editor = find_first_visible(
        page,
        (
            '.ProseMirror[contenteditable="true"]',
            '.ql-editor[contenteditable="true"]',
            '[contenteditable="true"]',
            'textarea[name*="content" i]',
            'textarea',
        ),
        timeout_ms=5000,
    )
    if editor is None:
        raise RuntimeError("Không tìm thấy ô soạn thảo 'Nội dung bản thảo' trên OnePublish.")
    return editor


def _onepublish_move_caret_to_end(page: Page, editor: Locator) -> None:
    """Focus the draft editor and place the caret at the very end."""
    editor.evaluate(
        """(el) => {
            el.focus();
            const range = document.createRange();
            range.selectNodeContents(el);
            range.collapse(false);
            const sel = window.getSelection();
            if (sel) {
                sel.removeAllRanges();
                sel.addRange(range);
            }
        }"""
    )
    page.keyboard.press("Control+End")


def _onepublish_analyze_and_cat_and_slug(page: Page, project_dir: Path) -> str:
    """Click Phân tích phần, verify >3000 words/part, select Everyday Life, and fill 4-letter Slug."""
    if click_first_visible(page, ('button:has-text("Phân tích phần")',), timeout_ms=4000):
        time.sleep(2.0)
        ok_parts, part_counts = _check_onepublish_part_word_counts(page)
        if len(part_counts) >= 2:
            log(
                f"[OnePublish] Kết quả Phân tích phần: Phần 1 = {part_counts[0]} từ, Phần 2 = {part_counts[1]} từ.",
                project_dir,
            )
            if not ok_parts:
                raise RuntimeError(
                    f"Phân tích phần chưa đạt >3000 từ mỗi phần (Phần 1: {part_counts[0]}, Phần 2: {part_counts[1]})."
                )
        elif part_counts:
            log(f"[OnePublish] Kết quả Phân tích phần: {part_counts} từ.", project_dir)

    try:
        page.evaluate("() => window.scrollTo(0, 0)")
    except Exception:
        pass
    cat_opt = find_first_visible(
        page,
        (
            'label:has-text("Everyday Life")',
            'span:has-text("Everyday Life")',
            'text=Everyday Life',
        ),
        timeout_ms=4000,
    )
    if cat_opt is None:
        raise RuntimeError("Không tìm thấy danh mục 'Everyday Life' trên OnePublish.")
    cat_opt.scroll_into_view_if_needed(timeout=2000)
    cat_opt.click()
    time.sleep(0.5)

    slug_val = generate_random_slug(4)
    _onepublish_set_slug(page, slug_val)
    log(f"[OnePublish] Đã chọn 'Everyday Life', nhập Slug '{slug_val}' -> Đợi 10s kiểm tra trùng...", project_dir)
    return slug_val


def _onepublish_fill_rest_and_slug(
    page: Page,
    parsed: dict[str, Any],
    image_1_path: Optional[Path],
    project_dir: Path,
) -> str:
    """Paste image_1, fill draft editor, click Phân tích phần, select Everyday Life, and fill Slug."""
    if image_1_path is not None and image_1_path.is_file():
        if not _paste_featured_image_onepublish(page, image_1_path, project_dir, max_attempts=5):
            raise RuntimeError(
                f"Chưa dán được ảnh đại diện {image_1_path.name} lên OnePublish nên chưa chuyển sang làm bản thảo."
            )

    _fill_onepublish_draft_editor(
        page=page,
        title=parsed["title"],
        ch1_heading=parsed["ch1_heading"],
        ch1_body=parsed["ch1_body"],
        ch2_heading=parsed["ch2_heading"],
        ch2_body=parsed["ch2_body"],
        image_1_path=image_1_path,
        project_dir=project_dir,
    )
    return _onepublish_analyze_and_cat_and_slug(page, project_dir)


def append_onepublish_note(
    link: str,
    folder_label: str,
    note_file: Path = ONEPUBLISH_NOTE_FILE,
) -> Path:
    """Append '<link> - <folder_label>' as a new line in D:\\Story2Video\\note.txt."""
    note_file.parent.mkdir(parents=True, exist_ok=True)
    clean_link = (link or "").strip()
    clean_label = (folder_label or "").strip() or "untitled"
    with note_file.open("a", encoding="utf-8") as f:
        f.write(f"{clean_link} - {clean_label}\n")
    return note_file


def _onepublish_copy_post_link_from_list(
    page: Page,
    title: str,
    slug: str,
    project_dir: Path,
) -> str:
    """On /admin/posts, click 'Sao chép liên kết' on the row matching title/slug and return the URL."""
    try:
        page.wait_for_function(
            "() => window.location.pathname.endsWith('/admin/posts')",
            timeout=8000,
        )
    except Exception:
        pass

    for attempt in range(2):
        if attempt > 0 or "/admin/posts/create" in (page.url or "").lower() or "/admin/posts" not in (page.url or "").lower():
            page.goto(ONEPUBLISH_POSTS_URL, wait_until="domcontentloaded", timeout=30000)
            time.sleep(1.5)
        else:
            time.sleep(1.0)

        copied = page.evaluate(
            """async ({ titleText, slugText }) => {
                window.__agyCopiedLink = '';
                try {
                    if (navigator.clipboard && navigator.clipboard.writeText) {
                        const orig = navigator.clipboard.writeText.bind(navigator.clipboard);
                        navigator.clipboard.writeText = async (txt) => {
                            window.__agyCopiedLink = String(txt || '');
                            try { return await orig(txt); } catch (_) { return; }
                        };
                    }
                } catch (_) {}

                const rows = Array.from(document.querySelectorAll('tbody tr'));
                if (rows.length === 0) return '';
                let targetRow = null;
                const tLower = (titleText || '').trim().toLowerCase();
                const sLower = (slugText || '').trim().toLowerCase();
                if (sLower) {
                    targetRow = rows.find(r => (r.innerHTML || '').toLowerCase().includes(sLower)) || null;
                }
                if (!targetRow && tLower) {
                    targetRow = rows.find(r => (r.innerText || '').toLowerCase().includes(tLower)) || null;
                }
                if (!targetRow) return '';

                const copyBtn =
                    targetRow.querySelector('button[title*="Sao chép liên kết" i], button[aria-label*="Sao chép liên kết" i], [title*="Sao chép" i]') ||
                    targetRow.querySelector('td:last-child button:nth-of-type(2), td:last-child a + button, td:last-child button');
                if (copyBtn) {
                    copyBtn.click();
                    await new Promise(r => setTimeout(r, 400));
                }
                if (window.__agyCopiedLink) return window.__agyCopiedLink;

                const eyeLink = targetRow.querySelector('a[href*="/stories/"], a[href*="/posts/"], a[target="_blank"]');
                if (eyeLink && eyeLink.href) return eyeLink.href;
                return '';
            }""",
            {"titleText": title, "slugText": slug},
        )
        url = str(copied or "").strip()
        if url:
            log(f"[OnePublish] Đã sao chép liên kết bài viết: {url}", project_dir)
            return url
        time.sleep(1.2)

    if slug:
        origin = "https://stories.vongtronluonggiac.com"
        try:
            origin = str(page.evaluate("() => window.location.origin") or origin)
        except Exception:
            pass
        fallback_url = f"{origin}/stories/{slug}-1"
        log(f"[OnePublish] Dùng liên kết theo slug của bài: {fallback_url}", project_dir)
        return fallback_url
    log("[OnePublish] Cảnh báo: Không lấy được liên kết sau khi lưu bài.", project_dir)
    return ""


def _onepublish_click_save(page: Page, current_slug: str, project_dir: Path) -> str:
    """Click Lưu phần and wait up to 20s for redirect/success before returning 'saved' or 'dup'."""
    save_btn = find_first_visible(page, ('button:has-text("Lưu phần")',), timeout_ms=4000, require_enabled=True)
    if save_btn is None:
        raise RuntimeError("Không tìm thấy nút 'Lưu phần' trên OnePublish.")
    save_btn.scroll_into_view_if_needed(timeout=2000)
    save_btn.click()

    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        time.sleep(0.5)
        if "/admin/posts/create" not in (page.url or "").lower():
            log(f"[OnePublish] Đã lưu bài thành công (slug: {current_slug})!", project_dir)
            return "saved"
        alert_text = _onepublish_read_alert_text(page)
        if any(kw in alert_text for kw in _ONEPUBLISH_DUP_KEYWORDS):
            return "dup"
        if any(kw in alert_text for kw in ("thành công", "đã lưu", "saved", "created")):
            log(f"[OnePublish] Đã lưu bài thành công (slug: {current_slug})!", project_dir)
            return "saved"

    final_alert = _onepublish_read_alert_text(page)
    if final_alert:
        raise RuntimeError(f"OnePublish báo lỗi khi lưu bài: {final_alert}")
    raise RuntimeError("Đã bấm 'Lưu phần' nhưng sau 20s trang vẫn chưa chuyển sang danh sách bài viết.")



def _wp_ensure_logged_in(page: Page, project_dir: Path) -> None:
    """Open wp-admin/post-new.php and log in on wp-login.php using saved WordPress creds."""
    username, password = load_onepublish_creds()
    if not username or not password:
        decision = pause_for_user(
            reason="Cần đăng nhập TheHub24 WordPress (chưa có tài khoản/mật khẩu đã lưu).",
            hint="Hãy đăng nhập trực tiếp trên trình duyệt hoặc nhập tài khoản TheHub24 trên GUI rồi bấm Tiếp tục.",
            page=page,
            project_dir=project_dir,
        )
        if decision == "quit":
            raise UserAbortError("Dừng tại bước đăng nhập TheHub24.")
        username, password = load_onepublish_creds()

    page.goto(WP_POST_NEW_URL, wait_until="domcontentloaded", timeout=90000)
    time.sleep(3.0)

    if "wp-login.php" in page.url.lower() or page.locator("#user_login").count() > 0:
        if username and password:
            log("[TheHub24] Đang đăng nhập tài khoản WordPress...", project_dir)
            page.locator("#user_login").first.fill(username)
            time.sleep(0.4)
            page.locator("#user_pass").first.fill(password)
            time.sleep(0.4)
            login_btn = find_first_visible(
                page,
                ("#wp-submit", 'button:has-text("Log In")', 'input[type="submit"]'),
                timeout_ms=5000,
            )
            if login_btn is not None:
                login_btn.click()
                page.wait_for_load_state("domcontentloaded", timeout=90000)
                time.sleep(3.5)

    if "wp-login.php" in page.url.lower():
        decision = pause_for_user(
            reason="Đăng nhập TheHub24 WordPress chưa thành công.",
            hint="Hãy hoàn tất đăng nhập WordPress trên Chrome rồi bấm Tiếp tục.",
            page=page,
            project_dir=project_dir,
        )
        if decision == "quit":
            raise UserAbortError("Dừng tại bước đăng nhập TheHub24.")

    if "post-new.php" not in page.url.lower():
        page.goto(WP_POST_NEW_URL, wait_until="domcontentloaded", timeout=90000)
        time.sleep(3.0)


def _wp_editor_root(page: Page) -> Any:
    try:
        if page.locator('iframe[name="editor-canvas"]').count() > 0:
            frame = page.frame(name="editor-canvas")
            if frame is not None:
                return frame
    except Exception:
        pass
    return page


def _wp_dismiss_welcome_guide(page: Page) -> None:
    close_btn = find_first_visible(
        page,
        (
            '.edit-post-welcome-guide button[aria-label="Close"]',
            'button[aria-label="Close dialog"]',
            'button:has-text("Get started")',
        ),
        timeout_ms=2000,
    )
    if close_btn is not None:
        try:
            close_btn.click()
            time.sleep(0.8)
        except Exception:
            pass


def _wp_paste_text_block(root: Any, page: Page, txt: str) -> None:
    import html as _html

    clean = (txt or "").strip()
    if not clean:
        return
    lines = [ln.strip() for ln in clean.replace("\r\n", "\n").split("\n") if ln.strip()]
    if not lines:
        return
    plain_norm = "\n\n".join(lines)
    html_norm = "".join(f"<p>{_html.escape(ln)}</p>" for ln in lines)

    before_len = 0
    try:
        before_len = int(
            root.evaluate("() => (document.body.innerText || '').trim().length") or 0
        )
    except Exception:
        before_len = 0

    dispatched = False
    try:
        dispatched = bool(
            root.evaluate(
                """({ plainVal, htmlVal }) => {
                    const el = document.activeElement || document.body;
                    if (!el) return false;
                    const dt = new DataTransfer();
                    dt.setData('text/plain', plainVal);
                    dt.setData('text/html', htmlVal);
                    const ev = new ClipboardEvent('paste', {
                        clipboardData: dt,
                        bubbles: true,
                        cancelable: true,
                    });
                    el.dispatchEvent(ev);
                    return true;
                }""",
                {"plainVal": plain_norm, "htmlVal": html_norm},
            )
        )
    except Exception:
        dispatched = False

    pasted = False
    if dispatched:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            time.sleep(0.4)
            try:
                cur_len = int(
                    root.evaluate("() => (document.body.innerText || '').trim().length") or 0
                )
                if cur_len > before_len + 10:
                    pasted = True
                    break
            except Exception:
                pass

    if not pasted:
        for ln in lines:
            page.keyboard.insert_text(ln)
            page.keyboard.press("Enter")
            time.sleep(0.08)
    time.sleep(1.5)


def _wp_insert_image_block(root: Any, page: Page, image_path: Path) -> None:
    if not image_path.is_file():
        return
    before_imgs = int(root.locator("img").count())
    mime = mimetypes.guess_type(image_path.name)[0] or "image/png"
    b64_data = base64.b64encode(image_path.read_bytes()).decode("ascii")

    try:
        root.evaluate(
            """({ b64, mime, filename }) => {
                const bin = atob(b64);
                const arr = new Uint8Array(bin.length);
                for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
                const file = new File([arr], filename, { type: mime });
                const dt = new DataTransfer();
                dt.items.add(file);
                const el = document.activeElement || document.body;
                el.dispatchEvent(new ClipboardEvent('paste', {
                    clipboardData: dt,
                    bubbles: true,
                    cancelable: true,
                }));
            }""",
            {"b64": b64_data, "mime": mime, "filename": image_path.name},
        )
    except Exception:
        pass

    deadline = time.monotonic() + 8.0
    inserted = False
    while time.monotonic() < deadline:
        if int(root.locator("img").count()) > before_imgs:
            inserted = True
            break
        time.sleep(0.6)

    if not inserted:
        page.keyboard.insert_text("/image")
        time.sleep(0.8)
        page.keyboard.press("Enter")
        time.sleep(1.2)
        try:
            fi = root.locator('.wp-block-image input[type="file"], input[type="file"]').last
            if fi.count() > 0:
                fi.set_input_files(str(image_path))
                inserted = True
        except Exception:
            pass

    if inserted:
        up_deadline = time.monotonic() + 45.0
        while time.monotonic() < up_deadline:
            ready = bool(
                root.evaluate(
                    """(prevCount) => {
                        const imgs = Array.from(document.querySelectorAll('img'));
                        if (imgs.length <= prevCount) return false;
                        const last = imgs[imgs.length - 1];
                        const src = last.currentSrc || last.src || '';
                        return src && !src.startsWith('blob:') && last.complete && last.naturalWidth > 40;
                    }""",
                    before_imgs,
                )
            )
            if ready:
                break
            time.sleep(0.8)

    appender = find_first_visible(
        root,
        (
            'button[aria-label="Add default block"]',
            '.block-editor-default-block-appender__content',
            'p[data-empty="true"]',
        ),
        timeout_ms=3000,
    )
    if appender is not None:
        appender.click()
    else:
        page.keyboard.press("Enter")
    time.sleep(0.8)


def _wp_fill_title_and_body(
    page: Page,
    title: str,
    chapter_label: str,
    body: str,
    image_path: Optional[Path] = None,
) -> None:
    _wp_dismiss_welcome_guide(page)
    deadline = time.monotonic() + 40.0
    title_loc = None
    root: Any = page
    while time.monotonic() < deadline:
        root = _wp_editor_root(page)
        title_loc = find_first_visible(
            root,
            (
                'h1[aria-label="Add title"]',
                '[aria-label="Add title"]',
                'textarea[placeholder="Add title"]',
                '.editor-post-title__input',
            ),
            timeout_ms=1500,
        )
        if title_loc is not None:
            break
        time.sleep(0.6)

    if title_loc is None:
        raise RuntimeError("Không tìm thấy ô 'Add title' trên TheHub24.")

    title_loc.click(timeout=5000)
    time.sleep(0.4)
    page.keyboard.press("Control+A")
    page.keyboard.insert_text(title)
    time.sleep(0.8)

    body_loc = find_first_visible(
        root,
        (
            'button[aria-label="Add default block"]',
            '[aria-label*="Add default block" i]',
            'p[data-empty="true"]',
            'text=Type / to choose a block',
        ),
        timeout_ms=5000,
    )
    if body_loc is not None:
        body_loc.click(timeout=3000)
    else:
        page.keyboard.press("Enter")
    time.sleep(0.7)

    page.keyboard.insert_text(chapter_label)
    time.sleep(0.3)
    page.keyboard.press("Enter")
    time.sleep(0.8)

    if image_path is not None and image_path.is_file():
        _wp_insert_image_block(root, page, image_path)

    _wp_paste_text_block(root, page, body)


def _wp_open_post_sidebar(page: Page) -> None:
    post_tab = find_first_visible(
        page,
        (
            'button[aria-label="Post"]',
            'button[role="tab"]:has-text("Post")',
            '.edit-post-sidebar__panel-tab:has-text("Post")',
        ),
        timeout_ms=3000,
    )
    if post_tab is None:
        settings_btn = find_first_visible(
            page,
            ('button[aria-label="Settings"]', 'button[aria-label*="Settings" i]'),
            timeout_ms=4000,
        )
        if settings_btn is not None:
            settings_btn.click()
            time.sleep(1.0)
        post_tab = find_first_visible(
            page,
            (
                'button[aria-label="Post"]',
                'button[role="tab"]:has-text("Post")',
                '.edit-post-sidebar__panel-tab:has-text("Post")',
            ),
            timeout_ms=4000,
        )
    if post_tab is not None:
        post_tab.click()
        time.sleep(1.0)


def _wp_safe_scroll(target: Any) -> None:
    try:
        target.evaluate("el => el.scrollIntoView({ block: 'center', behavior: 'instant' })")
        time.sleep(0.25)
    except Exception:
        try:
            target.scroll_into_view_if_needed(timeout=5000)
        except Exception:
            pass


def _wp_ensure_panel_expanded(page: Page, panel_title: str) -> None:
    btn = find_first_visible(
        page,
        (
            f'.components-panel__body-toggle:has-text("{panel_title}")',
            f'button[aria-expanded]:has-text("{panel_title}")',
        ),
        timeout_ms=3000,
    )
    if btn is not None:
        try:
            _wp_safe_scroll(btn)
            if btn.get_attribute("aria-expanded") == "false":
                btn.click(timeout=8000)
                time.sleep(0.8)
        except Exception:
            pass


def _wp_select_category(page: Page, category_name: str = "Family Drama") -> None:
    _wp_ensure_panel_expanded(page, "Categories")
    label = find_first_visible(
        page,
        (
            f'.editor-post-taxonomies__hierarchical-terms-list label:has-text("{category_name}")',
            f'label:has-text("{category_name}")',
        ),
        timeout_ms=6000,
    )
    if label is None:
        raise RuntimeError(f"Không tìm thấy danh mục '{category_name}' trong Categories.")
    _wp_safe_scroll(label)
    try:
        cb = label.locator('input[type="checkbox"]').first
        if cb.count() > 0 and cb.is_checked():
            return
    except Exception:
        pass
    label.click(timeout=8000)
    time.sleep(0.7)


def _wp_add_taxonomy_term(page: Page, panel_title: str, term: str) -> None:
    _wp_ensure_panel_expanded(page, panel_title)
    term_input = page.evaluate_handle(
        """(panelTitle) => {
            const panels = Array.from(document.querySelectorAll('.components-panel__body'));
            const panel = panels.find(p => (p.innerText || '').toLowerCase().includes(panelTitle.toLowerCase()));
            if (!panel) return null;
            return panel.querySelector('input[type="text"], input:not([type="checkbox"]):not([type="hidden"])');
        }""",
        panel_title,
    ).as_element()
    if term_input is None:
        raise RuntimeError(f"Không tìm thấy ô nhập trong mục '{panel_title}'.")
    _wp_safe_scroll(term_input)
    term_input.click(timeout=8000)
    time.sleep(0.3)
    term_input.fill("")
    page.keyboard.insert_text(term)
    time.sleep(0.5)
    page.keyboard.press("Enter")
    time.sleep(0.9)


def _wp_select_tag(page: Page, tag_name: str = "Merry Christmas") -> None:
    _wp_ensure_panel_expanded(page, "Tags")
    clicked_most_used = bool(
        page.evaluate(
            """(tagName) => {
                const panels = Array.from(document.querySelectorAll('.components-panel__body'));
                const panel = panels.find(p => (p.innerText || '').toLowerCase().includes('tags'));
                if (!panel) return false;
                const btns = Array.from(panel.querySelectorAll('button, a'));
                const match = btns.find(b => (b.innerText || '').trim().toLowerCase() === tagName.toLowerCase());
                if (!match) return false;
                match.scrollIntoView({ block: 'center' });
                match.click();
                return true;
            }""",
            tag_name,
        )
    )
    if clicked_most_used:
        time.sleep(0.8)
        return
    _wp_add_taxonomy_term(page, "Tags", tag_name)


def _wp_set_slug(page: Page, slug_val: str) -> None:
    slug_btn = find_first_visible(
        page,
        (
            'button.editor-post-url__panel-toggle',
            '.editor-post-panel__row:has-text("Slug") button',
            '.edit-post-post-status button[aria-label*="URL" i]',
        ),
        timeout_ms=5000,
    )
    if slug_btn is None:
        slug_btn = page.evaluate_handle(
            """() => {
                const rows = Array.from(document.querySelectorAll('.editor-post-panel__row, .components-panel__row'));
                const row = rows.find(r => (r.innerText || '').toLowerCase().includes('slug'));
                return row ? row.querySelector('button') : null;
            }"""
        ).as_element()
    if slug_btn is None:
        raise RuntimeError("Không tìm thấy nút chỉnh 'Slug' trong tab Post.")

    _wp_safe_scroll(slug_btn)
    slug_btn.click(timeout=8000)
    time.sleep(0.9)

    slug_input = find_first_visible(
        page,
        (
            '.editor-post-url__input input[type="text"]',
            '.components-popover input[type="text"]',
            'input[aria-label*="Slug" i]',
            'input[aria-label*="Permalink" i]',
        ),
        timeout_ms=5000,
    )
    if slug_input is None:
        raise RuntimeError("Không tìm thấy ô nhập 'Slug' sau khi mở.")
    slug_input.click()
    time.sleep(0.3)
    page.keyboard.press("Control+A")
    page.keyboard.insert_text(slug_val)
    time.sleep(0.5)
    page.keyboard.press("Enter")
    time.sleep(0.6)
    page.keyboard.press("Escape")
    time.sleep(0.8)


def _wp_start_featured_image_from_library(page: Page) -> None:
    set_btn = find_first_visible(
        page,
        ('button.editor-post-featured-image__toggle', 'button:has-text("Set featured image")'),
        timeout_ms=8000,
    )
    if set_btn is None:
        raise RuntimeError("Không tìm thấy nút 'Set featured image'.")
    _wp_safe_scroll(set_btn)
    set_btn.click(timeout=8000)
    time.sleep(1.2)

    lib_tab = find_first_visible(
        page,
        ('.media-modal button:has-text("Media Library")', '.media-modal a:has-text("Media Library")', '#menu-item-browse'),
        timeout_ms=4000,
    )
    if lib_tab is not None:
        lib_tab.click()
        time.sleep(1.0)

    first_item = find_first_visible(
        page,
        ('.media-modal ul.attachments li.attachment', '.media-modal li.attachment'),
        timeout_ms=20000,
    )
    if first_item is None:
        raise RuntimeError("Không thấy ảnh nào trong Media Library.")
    first_item.click()
    time.sleep(1.0)


def _wp_start_featured_image_upload(page: Page, image_path: Path) -> None:
    set_btn = find_first_visible(
        page,
        ('button.editor-post-featured-image__toggle', 'button:has-text("Set featured image")'),
        timeout_ms=8000,
    )
    if set_btn is None:
        raise RuntimeError("Không tìm thấy nút 'Set featured image'.")
    _wp_safe_scroll(set_btn)
    set_btn.click(timeout=8000)
    time.sleep(1.2)

    upload_tab = find_first_visible(
        page,
        (
            '.media-modal button:has-text("Upload files")',
            '.media-modal a:has-text("Upload files")',
            '#menu-item-upload',
            'button:has-text("Upload files")',
        ),
        timeout_ms=8000,
    )
    if upload_tab is not None:
        upload_tab.click()
        time.sleep(1.0)

    select_btn = find_first_visible(
        page,
        ('.media-modal button:has-text("Select Files")', 'button:has-text("Select Files")'),
        timeout_ms=8000,
    )
    if select_btn is None:
        raise RuntimeError("Không tìm thấy nút 'Select Files' trong Media Library.")

    try:
        with page.expect_file_chooser(timeout=8000) as fc_info:
            select_btn.click()
        fc_info.value.set_files(str(image_path))
    except Exception:
        file_input = page.locator('.media-modal input[type="file"], input[type="file"]').last
        file_input.set_input_files(str(image_path))
    time.sleep(1.0)


def _wp_poll_featured_image_ready(page: Page) -> bool:
    cand = find_first_visible(
        page,
        ('.media-modal button.media-button-select', '.media-modal button:has-text("Set featured image")'),
        timeout_ms=0,
    )
    if cand is None:
        return False
    try:
        if not cand.is_enabled():
            return False
    except Exception:
        return False
    cand.click()
    time.sleep(1.5)
    return True


def _wp_click_publish_twice(page: Page) -> None:
    pub_toggle = find_first_visible(
        page,
        ('button.editor-post-publish-panel__toggle', 'button:has-text("Publish")'),
        timeout_ms=8000,
    )
    if pub_toggle is None:
        raise RuntimeError("Không tìm thấy nút 'Publish'.")
    pub_toggle.click()
    time.sleep(1.2)

    pub_confirm = find_first_visible(
        page,
        ('button.editor-post-publish-button', '.editor-post-publish-panel button:has-text("Publish")'),
        timeout_ms=8000,
    )
    if pub_confirm is None:
        raise RuntimeError("Không tìm thấy nút xác nhận 'Publish' lần 2.")
    pub_confirm.click()
    time.sleep(1.2)


def _wp_poll_published_url(page: Page) -> str:
    return str(
        page.evaluate(
            """() => {
                const panel = document.querySelector('.editor-post-publish-panel, .post-publish-panel__postpublish');
                if (!panel) return '';
                const txt = panel.innerText || '';
                if (!txt.includes('is now live') && !txt.includes('POST ADDRESS')) return '';
                const inp = panel.querySelector('input[readonly], input[type="text"]');
                if (inp && inp.value && inp.value.startsWith('http')) return inp.value.trim();
                const link = panel.querySelector('a[href^="http"]');
                if (link && link.href) return link.href.trim();
                return '';
            }"""
        )
        or ""
    )


def _publish_to_onepublish(
    page: Page,
    raw_story: str,
    image_1_path: Optional[Path],
    folder_label: str,
    project_dir: Path,
) -> Optional[str]:
    """Publish Chapter 1 and Chapter 2 to TheHub24 WordPress and save Chapter 1 link to note.txt."""
    parsed = prepare_onepublish_story(raw_story)
    series_code = generate_random_slug(6)

    def _run() -> str:
        _wp_ensure_logged_in(page, project_dir)

        # Chapter 1
        ch1_slug = generate_random_slug(6)
        _wp_fill_title_and_body(page, parsed["title"], "Chapter 1", parsed["ch1_body"], image_path=image_1_path)
        _wp_open_post_sidebar(page)
        _wp_set_slug(page, ch1_slug)
        _wp_select_category(page, "Family Drama")
        _wp_select_tag(page, "Merry Christmas")
        _wp_add_taxonomy_term(page, "Series", series_code)
        if image_1_path is not None and image_1_path.is_file():
            _wp_start_featured_image_upload(page, image_1_path)
            deadline = time.monotonic() + 60.0
            while time.monotonic() < deadline and not _wp_poll_featured_image_ready(page):
                time.sleep(0.8)
        _wp_click_publish_twice(page)
        pub_deadline = time.monotonic() + 60.0
        ch1_url = ""
        while time.monotonic() < pub_deadline and not ch1_url:
            ch1_url = _wp_poll_published_url(page)
            time.sleep(0.8)
        if not ch1_url:
            raise RuntimeError("Đã bấm Publish Chapter 1 nhưng chưa thấy đường link.")
        append_onepublish_note(ch1_url, folder_label)
        log(f"[TheHub24] Đã lưu note Ch.1: {ch1_url} - {folder_label}", project_dir)

        # Chapter 2
        add_btn = find_first_visible(
            page,
            ('.editor-post-publish-panel a:has-text("Add Post")', '.editor-post-publish-panel button:has-text("Add Post")', 'a:has-text("Add Post")'),
            timeout_ms=6000,
        )
        if add_btn is not None:
            add_btn.click()
            page.wait_for_load_state("domcontentloaded", timeout=90000)
            time.sleep(3.0)
        else:
            page.goto(WP_POST_NEW_URL, wait_until="domcontentloaded", timeout=90000)
            time.sleep(3.0)

        ch2_slug = generate_random_slug(6)
        _wp_fill_title_and_body(page, parsed["title"], "Chapter 2", parsed["ch2_body"], image_path=image_1_path)
        _wp_open_post_sidebar(page)
        _wp_set_slug(page, ch2_slug)
        _wp_select_category(page, "Family Drama")
        _wp_select_tag(page, "Merry Christmas")
        _wp_add_taxonomy_term(page, "Series", series_code)
        if image_1_path is not None and image_1_path.is_file():
            _wp_start_featured_image_from_library(page)
            deadline = time.monotonic() + 35.0
            while time.monotonic() < deadline and not _wp_poll_featured_image_ready(page):
                time.sleep(0.8)
        _wp_click_publish_twice(page)
        pub_deadline = time.monotonic() + 60.0
        ch2_url = ""
        while time.monotonic() < pub_deadline and not ch2_url:
            ch2_url = _wp_poll_published_url(page)
            time.sleep(0.8)
        log(f"[TheHub24] Hoàn tất đăng 2 Chapter cho '{folder_label}'!", project_dir)
        return ch1_url

    return run_step_with_recovery(
        step_label="Bước 5 (Đăng TheHub24)",
        action=_run,
        project_dir=project_dir,
        page_getter=lambda: page,
    )


@dataclass
class _ParallelSlot:
    """Independent worker slot owning 1 ChatGPT tab + 1 Video tab inside the shared Chrome window."""

    slot_id: int
    chatgpt_page: Optional[Page] = None
    video_page: Optional[Page] = None
    slot_mode: str = "any"
    job_ref: Any = None
    project_dir: Optional[Path] = None
    story_text: str = ""
    provider: str = "grok"
    stage: str = "idle"
    rewritten_story: Optional[str] = None
    media_prompts: dict[str, str] = None  # type: ignore[assignment]
    image_paths: dict[int, Path] = None  # type: ignore[assignment]
    video_paths: dict[int, Path] = None  # type: ignore[assignment]
    poll_state: Optional[_ChatGPTPollState] = None
    img_idx: int = 1
    existing_imgs: set[str] = None  # type: ignore[assignment]
    img_start_ts: float = 0.0
    img_deadline: float = 0.0
    img_no_stream: int = 0
    img_retry_clicks: int = 0
    img_timeout_retries: int = 0
    img_auto_replied: bool = False
    img_prompt_full: str = ""
    vid_idx: int = 1
    existing_videos: Optional[set[str]] = None
    vid_start_ts: float = 0.0
    vid_deadline: float = 0.0
    vid_new_flow_project: bool = True
    vid_violation_count: int = 0
    vid_policy_retries: int = 0
    vid_img_regen_retries: int = 0
    vid_last_poke: float = 0.0
    step3_expand_count: int = 0
    full_story: str = ""
    onepublish_page: Optional[Page] = None
    onepublish_done: bool = False
    onepublish_stage: str = "idle"
    onepublish_parsed: Optional[dict[str, Any]] = None
    onepublish_slug: str = ""
    onepublish_slug_deadline: float = 0.0
    onepublish_slug_tries: int = 0
    job_mode: str = "video"
    input_image_path: Optional[Path] = None
    custom_name: str = ""

    def __post_init__(self) -> None:
        if self.media_prompts is None:
            self.media_prompts = {}
        if self.image_paths is None:
            self.image_paths = {}
        if self.video_paths is None:
            self.video_paths = {}
        if self.existing_imgs is None:
            self.existing_imgs = set()

    def reset_for_job(
        self,
        job_ref: Any,
        story_text: str,
        provider: str,
        project_dir: Path,
        job_mode: str = "video",
        input_image_path: Optional[Path] = None,
        custom_name: str = "",
    ) -> None:
        self.job_ref = job_ref
        self.story_text = story_text
        self.provider = provider
        self.project_dir = project_dir
        self.job_mode = job_mode
        self.input_image_path = input_image_path
        self.custom_name = custom_name
        self.stage = "step3_send" if job_mode == "image" else "step1_send"
        self.rewritten_story = None
        self.media_prompts = {}
        self.image_paths = {}
        self.video_paths = {}
        self.poll_state = None
        self.img_idx = 1
        self.img_retry_clicks = 0
        self.img_timeout_retries = 0
        self.vid_idx = 1
        self.existing_videos = None
        self.vid_new_flow_project = True
        self.vid_violation_count = 0
        self.vid_policy_retries = 0
        self.vid_img_regen_retries = 0
        self.vid_last_poke = 0.0
        self.step3_expand_count = 0
        self.full_story = ""
        self.onepublish_done = False
        self.onepublish_stage = "idle"
        self.onepublish_parsed = None
        self.onepublish_slug = ""
        self.onepublish_slug_deadline = 0.0
        self.onepublish_slug_tries = 0


def run_parallel_queue(
    fetch_next_job: Callable[[], Optional[Any]],
    get_job_fields: Callable[[Any], tuple[str, str]],
    on_job_start: Callable[[Any, Path], None],
    on_job_status: Callable[[Any, str], None],
    on_job_done: Callable[[Any, str], None],
    max_parallel: int = 2,
    hooks: Optional[PipelineHooks] = None,
    stop_check: Optional[Callable[[], bool]] = None,
    enable_onepublish: bool = True,
    get_job_image_info: Optional[Callable[[Any], tuple[str, Optional[Path]]]] = None,
    fetch_next_job_by_mode: Optional[Callable[[str], Optional[Any]]] = None,
    get_job_folder_name: Optional[Callable[[Any], str]] = None,
    keep_alive: bool = False,
) -> None:
    """Run up to max_parallel jobs simultaneously across tabs in the same Chrome window."""
    configure_console_encoding()
    if not PLAYWRIGHT_AVAILABLE:
        raise RuntimeError("Chưa cài đặt 'playwright'.")

    num_slots = max(1, min(3, int(max_parallel)))
    _thread_hooks.current = hooks

    def _safe_front(page: Optional[Page]) -> None:
        if page is not None:
            try:
                if not page.is_closed():
                    page.bring_to_front()
            except Exception:
                pass

    def _ensure_live_page(page: Optional[Page], ctx: BrowserContext) -> Page:
        if page is None or page.is_closed():
            return ctx.new_page()
        return page

    def _close_page_safely(page: Optional[Page], ctx: BrowserContext) -> None:
        if page is None:
            return
        try:
            if not page.is_closed() and len(ctx.pages) > 1:
                page.close()
        except Exception:
            pass

    def _finish_slot(slot: _ParallelSlot, ctx: BrowserContext, final_status: str) -> None:
        _close_page_safely(slot.video_page, ctx)
        slot.video_page = None
        _close_page_safely(slot.onepublish_page, ctx)
        slot.onepublish_page = None
        _close_page_safely(slot.chatgpt_page, ctx)
        if slot.chatgpt_page is not None and slot.chatgpt_page.is_closed():
            slot.chatgpt_page = None
        finished = slot.job_ref
        slot.stage = "idle"
        slot.job_ref = None
        on_job_done(finished, final_status)

    def _start_chatgpt_prompt(slot: _ParallelSlot, prompt: str, step_name: str, timeout_s: float, login_once: bool = False) -> None:
        assert slot.project_dir is not None
        _safe_front(slot.chatgpt_page)
        _ensure_chatgpt_ready(slot.chatgpt_page, slot.project_dir, prompt_login_once=login_once)
        _dispatch_chatgpt_message(slot.chatgpt_page, prompt, f"Bài #{slot.slot_id} - {step_name}", slot.project_dir, check_reply=True)
        slot.poll_state = _ChatGPTPollState(
            prompt_text=prompt,
            step_name=f"Bài #{slot.slot_id} - {step_name}",
            timeout_seconds=timeout_s,
            last_heartbeat=time.monotonic(),
            deadline=time.monotonic() + timeout_s,
        )

    def _start_image_prompt(slot: _ParallelSlot) -> bool:
        assert slot.project_dir is not None
        while slot.img_idx <= 2:
            pv = slot.media_prompts.get(f"image_prompt_{slot.img_idx}", "").strip()
            if pv:
                break
            slot.img_idx += 1
        if slot.img_idx > 2:
            return False

        _safe_front(slot.chatgpt_page)
        use_new = slot.img_idx == 1 or 1 not in slot.image_paths or "chatgpt.com" not in slot.chatgpt_page.url.lower()
        if use_new:
            _ensure_chatgpt_ready(slot.chatgpt_page, slot.project_dir)
        slot.existing_imgs, _ = _snapshot_media_sources(slot.chatgpt_page)
        slot.img_prompt_full = f"Generate an image (2:3 aspect ratio) strictly following this prompt:\n\n{pv}"
        slot.img_start_ts = time.time()
        slot.img_deadline = time.monotonic() + 420.0
        slot.img_no_stream = 0
        slot.img_retry_clicks = 0
        slot.img_auto_replied = False
        _dispatch_chatgpt_message(
            slot.chatgpt_page,
            slot.img_prompt_full,
            f"Bài #{slot.slot_id} - Bước 4 Ảnh {slot.img_idx}",
            slot.project_dir,
            check_reply=False,
        )
        return True

    def _start_video_item(slot: _ParallelSlot, context: BrowserContext) -> bool:
        assert slot.project_dir is not None
        while slot.vid_idx <= 2:
            vp = slot.media_prompts.get(f"video_prompt_{slot.vid_idx}", "").strip()
            ip = slot.image_paths.get(slot.vid_idx)
            if vp and ip is not None:
                break
            slot.vid_idx += 1
        if slot.vid_idx > 2:
            return False

        slot.video_page = _ensure_live_page(slot.video_page, context)
        _safe_front(slot.video_page)
        before_violations = _count_video_policy_violations(slot.video_page)
        other_active = any(s is not slot and s.stage != "idle" for s in slots)
        res = _submit_video_async_start(
            video_page=slot.video_page,
            provider=slot.provider,
            image_path=slot.image_paths[slot.vid_idx],
            prompt_text=slot.media_prompts[f"video_prompt_{slot.vid_idx}"].strip(),
            index=slot.vid_idx,
            project_dir=slot.project_dir,
            new_flow_project=slot.vid_new_flow_project,
            allow_pause=not other_active,
        )
        slot.vid_new_flow_project = False
        if res is None:
            slot.vid_idx += 1
            slot.vid_policy_retries = 0
            slot.vid_img_regen_retries = 0
            return _start_video_item(slot, context)
        slot.existing_videos, slot.vid_start_ts = res
        slot.vid_violation_count = before_violations
        slot.vid_last_poke = time.monotonic()
        slot.vid_deadline = time.monotonic() + 360.0
        return True

    def _advance_onepublish(slot: _ParallelSlot, context: BrowserContext, pdir: Path) -> None:
        """Advance TheHub24 WordPress publishing non-blockingly in parallel with Step 4 & Step 6."""
        if not enable_onepublish or slot.onepublish_stage in ("idle", "done"):
            return
        try:
            if slot.onepublish_stage == "open":
                story_for_pub = slot.full_story
                if not story_for_pub and (pdir / "03_full_story_2_chapters.txt").is_file():
                    story_for_pub = (pdir / "03_full_story_2_chapters.txt").read_text(encoding="utf-8")
                if not story_for_pub:
                    slot.onepublish_stage = "done"
                    slot.onepublish_done = True
                    return
                slot.onepublish_parsed = prepare_onepublish_story(story_for_pub)
                slot.onepublish_slug = generate_random_slug(6)  # shared Series code
                slot.onepublish_page = _ensure_live_page(slot.onepublish_page, context)
                _safe_front(slot.onepublish_page)
                log(
                    f"=== [Bài #{slot.slot_id}] BƯỚC 5 (Song song): Mở TheHub24 cho '{slot.onepublish_parsed['title']}' (Series: {slot.onepublish_slug}) ===",
                    pdir,
                )
                _wp_ensure_logged_in(slot.onepublish_page, pdir)
                slot.onepublish_stage = "wait_img1"

            elif slot.onepublish_stage == "wait_img1":
                if 1 not in slot.image_paths and not slot.stage.startswith("step6") and slot.stage != "wait_onepublish":
                    return
                assert slot.onepublish_page is not None and slot.onepublish_parsed is not None
                _safe_front(slot.onepublish_page)
                p = slot.onepublish_parsed
                img1 = slot.image_paths.get(1)
                ch1_slug = generate_random_slug(6)
                log(
                    f"[Bài #{slot.slot_id} - TheHub24 Ch.1] Nhập '{p['title']}' (Slug: {ch1_slug}, Tag: Merry Christmas, Series: {slot.onepublish_slug})",
                    pdir,
                )
                _wp_fill_title_and_body(slot.onepublish_page, p["title"], "Chapter 1", p["ch1_body"], image_path=img1)
                _wp_open_post_sidebar(slot.onepublish_page)
                _wp_set_slug(slot.onepublish_page, ch1_slug)
                _wp_select_category(slot.onepublish_page, "Family Drama")
                _wp_select_tag(slot.onepublish_page, "Merry Christmas")
                _wp_add_taxonomy_term(slot.onepublish_page, "Series", slot.onepublish_slug)
                if img1 is not None and img1.is_file():
                    _wp_start_featured_image_upload(slot.onepublish_page, img1)
                    slot.onepublish_slug_deadline = time.monotonic() + 60.0
                    slot.onepublish_stage = "wp_ch1_wait_img"
                else:
                    _wp_click_publish_twice(slot.onepublish_page)
                    slot.onepublish_slug_deadline = time.monotonic() + 60.0
                    slot.onepublish_stage = "wp_ch1_wait_pub"

            elif slot.onepublish_stage == "wp_ch1_wait_img":
                assert slot.onepublish_page is not None
                _safe_front(slot.onepublish_page)
                if _wp_poll_featured_image_ready(slot.onepublish_page):
                    _wp_click_publish_twice(slot.onepublish_page)
                    slot.onepublish_slug_deadline = time.monotonic() + 60.0
                    slot.onepublish_stage = "wp_ch1_wait_pub"
                elif time.monotonic() >= slot.onepublish_slug_deadline:
                    raise TimeoutError("Hết thời gian chờ tải ảnh đại diện Chapter 1 trên TheHub24.")

            elif slot.onepublish_stage == "wp_ch1_wait_pub":
                assert slot.onepublish_page is not None
                live_url = _wp_poll_published_url(slot.onepublish_page)
                if live_url:
                    label_for_note = slot.custom_name.strip() or pdir.name
                    note_path = append_onepublish_note(live_url, label_for_note)
                    log(f"[Bài #{slot.slot_id} - TheHub24] Đã lưu link Ch.1 vào {note_path}: {live_url} - {label_for_note}", pdir)
                    _safe_front(slot.onepublish_page)
                    add_btn = find_first_visible(
                        slot.onepublish_page,
                        ('.editor-post-publish-panel a:has-text("Add Post")', '.editor-post-publish-panel button:has-text("Add Post")', 'a:has-text("Add Post")'),
                        timeout_ms=6000,
                    )
                    if add_btn is not None:
                        add_btn.click()
                        slot.onepublish_page.wait_for_load_state("domcontentloaded", timeout=90000)
                        time.sleep(3.0)
                    else:
                        slot.onepublish_page.goto(WP_POST_NEW_URL, wait_until="domcontentloaded", timeout=90000)
                        time.sleep(3.0)
                    slot.onepublish_stage = "wp_ch2_fill"
                elif time.monotonic() >= slot.onepublish_slug_deadline:
                    raise TimeoutError("Hết thời gian chờ Publish Chapter 1 trên TheHub24.")

            elif slot.onepublish_stage == "wp_ch2_fill":
                assert slot.onepublish_page is not None and slot.onepublish_parsed is not None
                _safe_front(slot.onepublish_page)
                p = slot.onepublish_parsed
                img1 = slot.image_paths.get(1)
                ch2_slug = generate_random_slug(6)
                log(
                    f"[Bài #{slot.slot_id} - TheHub24 Ch.2] Nhập '{p['title']}' (Slug: {ch2_slug}, Tag: Merry Christmas, Series: {slot.onepublish_slug})",
                    pdir,
                )
                _wp_fill_title_and_body(slot.onepublish_page, p["title"], "Chapter 2", p["ch2_body"], image_path=img1)
                _wp_open_post_sidebar(slot.onepublish_page)
                _wp_set_slug(slot.onepublish_page, ch2_slug)
                _wp_select_category(slot.onepublish_page, "Family Drama")
                _wp_select_tag(slot.onepublish_page, "Merry Christmas")
                _wp_add_taxonomy_term(slot.onepublish_page, "Series", slot.onepublish_slug)
                if img1 is not None and img1.is_file():
                    _wp_start_featured_image_from_library(slot.onepublish_page)
                    slot.onepublish_slug_deadline = time.monotonic() + 35.0
                    slot.onepublish_stage = "wp_ch2_wait_img"
                else:
                    _wp_click_publish_twice(slot.onepublish_page)
                    slot.onepublish_slug_deadline = time.monotonic() + 60.0
                    slot.onepublish_stage = "wp_ch2_wait_pub"

            elif slot.onepublish_stage == "wp_ch2_wait_img":
                assert slot.onepublish_page is not None
                _safe_front(slot.onepublish_page)
                if _wp_poll_featured_image_ready(slot.onepublish_page):
                    _wp_click_publish_twice(slot.onepublish_page)
                    slot.onepublish_slug_deadline = time.monotonic() + 60.0
                    slot.onepublish_stage = "wp_ch2_wait_pub"
                elif time.monotonic() >= slot.onepublish_slug_deadline:
                    raise TimeoutError("Hết thời gian chờ chọn ảnh Media Library Chapter 2 trên TheHub24.")

            elif slot.onepublish_stage == "wp_ch2_wait_pub":
                assert slot.onepublish_page is not None
                live_url = _wp_poll_published_url(slot.onepublish_page)
                if live_url:
                    log(f"[Bài #{slot.slot_id} - TheHub24] Hoàn tất đăng cả 2 Chapter!", pdir)
                    slot.onepublish_stage = "done"
                    slot.onepublish_done = True
                    _close_page_safely(slot.onepublish_page, context)
                    slot.onepublish_page = None
                elif time.monotonic() >= slot.onepublish_slug_deadline:
                    raise TimeoutError("Hết thời gian chờ Publish Chapter 2 trên TheHub24.")
        except UserAbortError:
            raise
        except Exception as pub_exc:
            log(f"[Bài #{slot.slot_id}] Lỗi TheHub24 ({slot.onepublish_stage}): {pub_exc}", pdir)
            other_active = any(s is not slot and s.stage != "idle" for s in slots)
            if other_active:
                log(f"[Bài #{slot.slot_id}] Bỏ qua TheHub24 bị lỗi để các bài khác tiếp tục chạy.", pdir)
                slot.onepublish_stage = "done"
                slot.onepublish_done = True
                _close_page_safely(slot.onepublish_page, context)
                slot.onepublish_page = None
                return
            _safe_front(slot.onepublish_page)
            decision = pause_for_user(
                reason=f"[Bài #{slot.slot_id} - TheHub24] {pub_exc}",
                hint="Hãy xử lý trực tiếp trên tab TheHub24 rồi bấm Tiếp tục / Bỏ qua.",
                page=slot.onepublish_page,
                project_dir=pdir,
            )
            if decision == "quit":
                raise UserAbortError("Dừng tại TheHub24.")
            if decision == "skip":
                slot.onepublish_stage = "done"
                slot.onepublish_done = True
                _close_page_safely(slot.onepublish_page, context)
                slot.onepublish_page = None

    def _advance_slot(slot: _ParallelSlot, context: BrowserContext) -> None:
        if slot.stage == "idle" or slot.project_dir is None:
            return
        pdir = slot.project_dir

        try:
            slot.chatgpt_page = _ensure_live_page(slot.chatgpt_page, context)
            if slot.stage == "step1_send":
                on_job_status(slot.job_ref, "Bước 1/6")
                log(f"=== [Bài #{slot.slot_id}] BƯỚC 1: Viết lại mở đầu (ChatGPT) ===", pdir)
                _start_chatgpt_prompt(slot, render_prompt_1(slot.story_text), "Bước 1", 360.0, login_once=(slot.slot_id == 1))
                slot.stage = "step1_wait"

            elif slot.stage == "step1_wait":
                assert slot.poll_state is not None
                reply = _poll_chatgpt_once(slot.chatgpt_page, slot.poll_state, pdir)
                if reply is None:
                    return
                if looks_like_ai_clarification(reply) and slot.poll_state.followup_count < 2:
                    slot.poll_state.followup_count += 1
                    log(f"[Bài #{slot.slot_id} - Bước 1] ChatGPT hỏi lại -> Tự động nhắn lại...", pdir)
                    _safe_front(slot.chatgpt_page)
                    fu = (
                        "Do not ask any questions or request more details. "
                        "Treat the input above as the core premise/seed and immediately write "
                        "the complete engaging English story. Output ONLY the rewritten story."
                    )
                    _dispatch_chatgpt_message(slot.chatgpt_page, fu, f"Bài #{slot.slot_id} - Bước 1", pdir, check_reply=False)
                    slot.poll_state.prompt_text = fu
                    slot.poll_state.last_text = ""
                    slot.poll_state.stable_rounds = 0
                    return
                save_text(pdir / "01_rewritten_story.txt", format_rewritten_story_for_file(reply))
                slot.rewritten_story = reply
                log(f"[Bài #{slot.slot_id}] Đã lưu 01_rewritten_story.txt", pdir)
                slot.stage = "step2_send"

            elif slot.stage == "step2_send":
                on_job_status(slot.job_ref, "Bước 2/6")
                log(f"=== [Bài #{slot.slot_id}] BƯỚC 2: Tạo 4 prompts (ChatGPT) ===", pdir)
                _start_chatgpt_prompt(slot, render_prompt_2(slot.story_text), "Bước 2", 360.0)
                slot.stage = "step2_wait"

            elif slot.stage == "step2_wait":
                assert slot.poll_state is not None
                reply = _poll_chatgpt_once(slot.chatgpt_page, slot.poll_state, pdir)
                if reply is None:
                    return
                need_fu = False
                try:
                    parse_media_prompts(reply)
                except ValueError:
                    if slot.poll_state.followup_count < 2:
                        need_fu = True
                if need_fu:
                    slot.poll_state.followup_count += 1
                    log(f"[Bài #{slot.slot_id} - Bước 2] ChatGPT hỏi lại/thiếu mục -> Tự động nhắn lại...", pdir)
                    _safe_front(slot.chatgpt_page)
                    fu = (
                        "Do not ask any questions. Use the story or premise above and immediately output ALL 4 sections "
                        "in exact OUTPUT FORMAT:\n\nIMAGE PROMPT 1\n\nIMAGE PROMPT 2\n\nVIDEO PROMPT 1 (10s)\n\nVIDEO PROMPT 2 (10s)"
                    )
                    _dispatch_chatgpt_message(slot.chatgpt_page, fu, f"Bài #{slot.slot_id} - Bước 2", pdir, check_reply=False)
                    slot.poll_state.prompt_text = fu
                    slot.poll_state.last_text = ""
                    slot.poll_state.stable_rounds = 0
                    return
                save_text(pdir / "02_media_prompts_raw.txt", reply)
                slot.media_prompts = load_or_parse_media_prompts(pdir, reply)
                log(f"[Bài #{slot.slot_id}] Đã tách xong 4 file prompt.", pdir)
                slot.stage = "step3_send"

            elif slot.stage == "step3_send":
                on_job_status(slot.job_ref, "Bước 3/6")
                log(f"=== [Bài #{slot.slot_id}] BƯỚC 3: Viết truyện 2 chương (ChatGPT) ===", pdir)
                story3 = slot.rewritten_story or slot.story_text
                _start_chatgpt_prompt(slot, render_prompt_3(story3), "Bước 3", 900.0)
                slot.stage = "step3_wait"

            elif slot.stage == "step3_wait":
                assert slot.poll_state is not None
                reply = _poll_chatgpt_once(slot.chatgpt_page, slot.poll_state, pdir)
                if reply is None:
                    return
                if "chapter 1" not in reply.lower() and looks_like_ai_clarification(reply) and slot.poll_state.followup_count < 2:
                    slot.poll_state.followup_count += 1
                    log(f"[Bài #{slot.slot_id} - Bước 3] ChatGPT hỏi lại -> Tự động nhắn lại...", pdir)
                    _safe_front(slot.chatgpt_page)
                    fu = (
                        "Do not ask any questions or request confirmation. "
                        "Proceed immediately and write the full title, Chapter 1, CTA, and Chapter 2 in English."
                    )
                    _dispatch_chatgpt_message(slot.chatgpt_page, fu, f"Bài #{slot.slot_id} - Bước 3", pdir, check_reply=False)
                    slot.poll_state.prompt_text = fu
                    slot.poll_state.last_text = ""
                    slot.poll_state.stable_rounds = 0
                    return
                ok_len, w1, w2 = validate_chapters_min_words(reply, min_words=3001)
                if not ok_len and slot.step3_expand_count < 2:
                    slot.step3_expand_count += 1
                    log(
                        f"[Bài #{slot.slot_id} - Bước 3] Chưa đủ >3000 từ/chương (Ch1: {w1}, Ch2: {w2}) -> Yêu cầu viết lại/mở rộng (lần {slot.step3_expand_count})...",
                        pdir,
                    )
                    _safe_front(slot.chatgpt_page)
                    fu = (
                        f"Your previous draft is too short (Chapter 1 has {w1} words, Chapter 2 has {w2} words). "
                        "Both Chapter 1 AND Chapter 2 MUST each strictly exceed 3,000 words (at least 3,200 words per chapter). "
                        "Do NOT use 'Part 1' or 'Part 2' headings—use only 'Chapter 1' and 'Chapter 2'. "
                        "Rewrite and expand the complete story now with Title, Chapter 1 (>3,000 words), CTA, and Chapter 2 (>3,000 words)."
                    )
                    _dispatch_chatgpt_message(slot.chatgpt_page, fu, f"Bài #{slot.slot_id} - Bước 3 (Mở rộng)", pdir, check_reply=False)
                    slot.poll_state.prompt_text = fu
                    slot.poll_state.last_text = ""
                    slot.poll_state.stable_rounds = 0
                    slot.poll_state.deadline = time.monotonic() + 900.0
                    return
                slot.full_story = reply
                save_text(pdir / "03_full_story_2_chapters.txt", reply)
                log(f"[Bài #{slot.slot_id}] Đã lưu 03_full_story_2_chapters.txt (Ch1: {w1} từ, Ch2: {w2} từ)", pdir)
                if slot.job_mode == "image":
                    slot.stage = "img_edit_send"
                else:
                    slot.img_idx = 1
                    slot.stage = "step4_send"

            elif slot.stage == "img_edit_send":
                on_job_status(slot.job_ref, "Đổi màu áo ảnh (ChatGPT)")
                if slot.input_image_path is None or not slot.input_image_path.is_file():
                    raise RuntimeError("Thiếu ảnh đầu vào cho chế độ Làm Ảnh.")
                _safe_front(slot.chatgpt_page)
                _ensure_chatgpt_ready(slot.chatgpt_page, pdir)
                slot.existing_imgs, _ = _snapshot_media_sources(slot.chatgpt_page)
                slot.img_prompt_full = "thay đổi màu áo và chỉnh ảnh theo kích thước 9:16 làm liền đừng hỏi lại"
                slot.img_start_ts = time.time()
                slot.img_deadline = time.monotonic() + 420.0
                slot.img_no_stream = 0
                slot.img_retry_clicks = 0
                slot.img_auto_replied = False
                editor = find_first_visible(slot.chatgpt_page, CHATGPT_INPUT_SELECTORS, timeout_ms=8000)
                if editor is None:
                    raise RuntimeError("Không tìm thấy ô nhập chat trên ChatGPT.")
                if not _paste_image_into_editor(editor, slot.input_image_path):
                    raise RuntimeError(f"Không dán được ảnh {slot.input_image_path.name} vào ChatGPT.")
                time.sleep(1.5)
                editor = insert_prompt_text(slot.chatgpt_page, CHATGPT_INPUT_SELECTORS, slot.img_prompt_full)
                if not click_first_visible(slot.chatgpt_page, CHATGPT_SEND_SELECTORS, timeout_ms=2500):
                    editor.press("Enter")
                log(f"[Bài #{slot.slot_id}] Đã dán ảnh + gửi lệnh '{slot.img_prompt_full}'.", pdir)
                slot.stage = "img_edit_wait"

            elif slot.stage == "img_edit_wait":
                if has_captcha_or_cloudflare(slot.chatgpt_page):
                    raise RuntimeError("ChatGPT yêu cầu xác minh CAPTCHA khi đổi màu áo ảnh.")
                is_streaming = find_first_visible(slot.chatgpt_page, CHATGPT_STOP_SELECTORS, timeout_ms=0) is not None
                cand_src = slot.chatgpt_page.evaluate(
                    """(knownSrcs) => {
                        const known = new Set(knownSrcs);
                        const imgs = Array.from(document.querySelectorAll('img'));
                        for (let i = imgs.length - 1; i >= 0; i--) {
                            const img = imgs[i];
                            if (img.closest('aside, nav, header, form, #prompt-textarea')) continue;
                            const src = img.currentSrc || img.src || '';
                            if (!src || known.has(src) || src.startsWith('data:image/svg') || !img.complete) continue;
                            if (img.naturalWidth >= 256 && img.naturalHeight >= 256) return src;
                        }
                        return null;
                    }""",
                    list(slot.existing_imgs),
                )
                if not is_streaming:
                    err = _detect_chatgpt_error_banner(slot.chatgpt_page)
                    if err:
                        if slot.img_retry_clicks < 3 and _try_click_chatgpt_retry(
                            slot.chatgpt_page, f"Bài #{slot.slot_id} - Đổi màu áo ảnh", pdir
                        ):
                            slot.img_retry_clicks += 1
                            slot.img_no_stream = 0
                            return
                        raise RuntimeError(f"ChatGPT báo lỗi đổi màu áo ảnh: {err}")
                    if cand_src:
                        time.sleep(2.0)
                        _safe_front(slot.chatgpt_page)
                        img_out_stem = build_media_output_stem(SAVE_IMAGE_DIR, slot.custom_name, pdir.name, 1)
                        saved = _save_media_via_download_or_src(
                            page=slot.chatgpt_page,
                            download_selectors=('button[aria-label*="Download" i]', 'a[download]', 'button:has-text("Download")'),
                            media_src=cand_src,
                            output_stem=img_out_stem,
                            default_ext=".png",
                            min_bytes=5000,
                        )
                        if saved is None:
                            raise RuntimeError("Không tải được ảnh đã đổi màu áo.")
                        slot.image_paths[1] = saved
                        log(f"[Bài #{slot.slot_id}] Đã lưu ảnh mới: {saved}", pdir)
                        _close_page_safely(slot.chatgpt_page, context)
                        if slot.chatgpt_page is not None and slot.chatgpt_page.is_closed():
                            slot.chatgpt_page = None
                        if enable_onepublish:
                            slot.onepublish_stage = "open"
                            slot.stage = "wait_onepublish"
                            on_job_status(slot.job_ref, "Bước 5/6 (OnePublish)")
                            _advance_onepublish(slot, context, pdir)
                        else:
                            _finish_slot(slot, context, "Hoàn tất")
                        return
                    slot.img_no_stream += 1
                    if slot.img_no_stream >= 8:
                        rtxt = _extract_latest_chatgpt_reply(slot.chatgpt_page, slot.img_prompt_full)
                        if rtxt and not slot.img_auto_replied and (
                            looks_like_ai_clarification(rtxt) or looks_like_failed_image_reply(rtxt)
                        ):
                            slot.img_auto_replied = True
                            slot.img_no_stream = 0
                            _safe_front(slot.chatgpt_page)
                            _dispatch_chatgpt_message(
                                slot.chatgpt_page,
                                "thay đổi màu áo và chỉnh ảnh theo kích thước 9:16 làm liền đừng hỏi lại. Tạo ảnh ngay bây giờ.",
                                f"Bài #{slot.slot_id} - Đổi màu áo",
                                pdir,
                                check_reply=False,
                            )
                            return
                        if rtxt and slot.img_auto_replied and looks_like_failed_image_reply(rtxt) and slot.img_timeout_retries < 1:
                            slot.img_timeout_retries += 1
                            log(
                                f"[Bài #{slot.slot_id}] ChatGPT báo chưa tạo được ảnh -> Mở chat mới thử lại...",
                                pdir,
                            )
                            _close_page_safely(slot.chatgpt_page, context)
                            slot.chatgpt_page = context.new_page()
                            slot.stage = "img_edit_send"
                            return
                else:
                    slot.img_no_stream = 0

                if time.monotonic() >= slot.img_deadline:
                    if slot.img_timeout_retries < 1:
                        slot.img_timeout_retries += 1
                        log(
                            f"[Bài #{slot.slot_id}] Hết thời gian chờ tạo ảnh đổi màu áo (420s) -> Mở chat ChatGPT mới thử lại...",
                            pdir,
                        )
                        _close_page_safely(slot.chatgpt_page, context)
                        slot.chatgpt_page = context.new_page()
                        slot.stage = "img_edit_send"
                        return
                    raise TimeoutError("Hết thời gian chờ ChatGPT tạo ảnh đổi màu áo.")

            elif slot.stage == "step4_send":
                on_job_status(slot.job_ref, f"Bước 4/6 (Ảnh {slot.img_idx})")
                if _start_image_prompt(slot):
                    slot.stage = "step4_wait"
                else:
                    _close_page_safely(slot.chatgpt_page, context)
                    if slot.chatgpt_page is not None and slot.chatgpt_page.is_closed():
                        slot.chatgpt_page = None
                    if enable_onepublish and slot.onepublish_stage == "idle":
                        slot.onepublish_stage = "open"
                    slot.vid_idx = 1
                    slot.stage = "step6_send"

            elif slot.stage == "step4_wait":
                if has_captcha_or_cloudflare(slot.chatgpt_page):
                    raise RuntimeError("ChatGPT yêu cầu xác minh CAPTCHA khi tạo ảnh.")
                is_streaming = find_first_visible(slot.chatgpt_page, CHATGPT_STOP_SELECTORS, timeout_ms=0) is not None
                cand_src = slot.chatgpt_page.evaluate(
                    """(knownSrcs) => {
                        const known = new Set(knownSrcs);
                        const imgs = Array.from(document.querySelectorAll('img'));
                        for (let i = imgs.length - 1; i >= 0; i--) {
                            const img = imgs[i];
                            if (img.closest('aside, nav, header, form, #prompt-textarea')) continue;
                            const src = img.currentSrc || img.src || '';
                            if (!src || known.has(src) || src.startsWith('data:image/svg') || !img.complete) continue;
                            if (img.naturalWidth >= 256 && img.naturalHeight >= 256) return src;
                        }
                        return null;
                    }""",
                    list(slot.existing_imgs),
                )
                if not is_streaming:
                    err = _detect_chatgpt_error_banner(slot.chatgpt_page)
                    if err:
                        if slot.img_retry_clicks < 3 and _try_click_chatgpt_retry(
                            slot.chatgpt_page, f"Bài #{slot.slot_id} - Ảnh {slot.img_idx}", pdir
                        ):
                            slot.img_retry_clicks += 1
                            slot.img_no_stream = 0
                            return
                        raise RuntimeError(f"ChatGPT báo lỗi tạo ảnh {slot.img_idx}: {err}")
                    if cand_src:
                        time.sleep(2.0)
                        _safe_front(slot.chatgpt_page)
                        saved = _save_media_via_download_or_src(
                            page=slot.chatgpt_page,
                            download_selectors=('button[aria-label*="Download" i]', 'a[download]', 'button:has-text("Download")'),
                            media_src=cand_src,
                            output_stem=pdir / f"image_{slot.img_idx}",
                            default_ext=".png",
                            min_bytes=5000,
                        )
                        if saved is None:
                            raise RuntimeError(f"Không tải được ảnh {slot.img_idx}.")
                        finished_img_idx = slot.img_idx
                        slot.image_paths[finished_img_idx] = saved
                        slot.img_timeout_retries = 0
                        log(f"[Bài #{slot.slot_id} - Ảnh {finished_img_idx}] Đã lưu: {saved}", pdir)
                        if finished_img_idx == 1 and enable_onepublish and slot.onepublish_stage == "idle":
                            slot.onepublish_stage = "open"
                        slot.img_idx += 1
                        slot.stage = "step4_send"
                        _advance_onepublish(slot, context, pdir)
                        return
                    slot.img_no_stream += 1
                    if slot.img_no_stream >= 8:
                        rtxt = _extract_latest_chatgpt_reply(slot.chatgpt_page, slot.img_prompt_full)
                        if rtxt and not slot.img_auto_replied and (
                            looks_like_ai_clarification(rtxt) or looks_like_failed_image_reply(rtxt)
                        ):
                            slot.img_auto_replied = True
                            slot.img_no_stream = 0
                            _safe_front(slot.chatgpt_page)
                            _dispatch_chatgpt_message(
                                slot.chatgpt_page,
                                "There is no reference image to upload—use the prompt above as the master scene. Do not ask any questions. Generate the image right now strictly following the prompt above.",
                                f"Bài #{slot.slot_id} - Ảnh {slot.img_idx}",
                                pdir,
                                check_reply=False,
                            )
                            return
                        if rtxt and slot.img_auto_replied and looks_like_failed_image_reply(rtxt) and slot.img_timeout_retries < 1:
                            slot.img_timeout_retries += 1
                            log(
                                f"[Bài #{slot.slot_id} - Ảnh {slot.img_idx}] ChatGPT báo chưa tạo được ảnh -> Mở chat mới thử lại...",
                                pdir,
                            )
                            _close_page_safely(slot.chatgpt_page, context)
                            slot.chatgpt_page = context.new_page()
                            slot.stage = "step4_send"
                            return
                else:
                    slot.img_no_stream = 0

                if time.monotonic() >= slot.img_deadline:
                    if slot.img_timeout_retries < 1:
                        slot.img_timeout_retries += 1
                        log(
                            f"[Bài #{slot.slot_id} - Ảnh {slot.img_idx}] Hết thời gian chờ tạo ảnh (420s) -> Mở chat ChatGPT mới thử lại...",
                            pdir,
                        )
                        _close_page_safely(slot.chatgpt_page, context)
                        slot.chatgpt_page = context.new_page()
                        slot.stage = "step4_send"
                        return
                    raise TimeoutError(f"Hết thời gian chờ ChatGPT tạo ảnh {slot.img_idx}.")

            elif slot.stage == "step6_send":
                on_job_status(slot.job_ref, f"Bước 6/6 (Video {slot.vid_idx})")
                if _start_video_item(slot, context):
                    slot.stage = "step6_wait"
                else:
                    if enable_onepublish and slot.onepublish_stage not in ("idle", "done"):
                        slot.stage = "wait_onepublish"
                        on_job_status(slot.job_ref, "Bước 5/6 (Đang hoàn tất OnePublish)")
                    else:
                        _finish_slot(slot, context, "Hoàn tất")
                        return

            elif slot.stage == "step6_wait":
                assert slot.video_page is not None and slot.existing_videos is not None
                if slot.provider == "flow":
                    cand = _wake_flow_cards_and_find_video(slot.video_page, slot.existing_videos)
                    if not cand and (time.monotonic() - slot.vid_last_poke) >= 8.0:
                        slot.vid_last_poke = time.monotonic()
                        _safe_front(slot.video_page)
                        time.sleep(0.2)
                        cand = _wake_flow_cards_and_find_video(slot.video_page, slot.existing_videos)
                else:
                    cand = _find_new_video_src_once(slot.video_page, slot.existing_videos)
                if cand:
                    final_src = cand
                    other_active = any(s is not slot and s.stage != "idle" for s in slots)
                    saved_vid = _download_rendered_video(
                        video_page=slot.video_page,
                        provider=slot.provider,
                        new_video_src=final_src,
                        index=slot.vid_idx,
                        project_dir=pdir,
                        start_ts=slot.vid_start_ts,
                        output_dir=None,
                        filename_prefix=None,
                        allow_pause=not other_active,
                    )
                    if saved_vid is not None:
                        slot.video_paths[slot.vid_idx] = saved_vid
                    _close_page_safely(slot.video_page, context)
                    slot.video_page = None
                    slot.vid_idx += 1
                    slot.vid_policy_retries = 0
                    slot.vid_img_regen_retries = 0
                    slot.vid_new_flow_project = True
                    slot.existing_videos = None
                    if _start_video_item(slot, context):
                        on_job_status(slot.job_ref, f"Bước 6/6 (Video {slot.vid_idx})")
                        slot.stage = "step6_wait"
                    else:
                        if 1 in slot.video_paths and 2 in slot.video_paths:
                            on_job_status(slot.job_ref, "Đang ghép Video + Follow")
                            final_out = build_final_video_path(SAVE_VIDEO_DIR, slot.custom_name, pdir.name)
                            merge_videos_with_follow_overlay(
                                slot.video_paths[1],
                                slot.video_paths[2],
                                final_out,
                                overlay_path=FOLLOW_OVERLAY_FILE,
                                project_dir=pdir,
                            )
                        if enable_onepublish and slot.onepublish_stage not in ("idle", "done"):
                            slot.stage = "wait_onepublish"
                            on_job_status(slot.job_ref, "Bước 5/6 (Đang hoàn tất OnePublish)")
                        else:
                            _finish_slot(slot, context, "Hoàn tất")
                            return
                elif _count_video_policy_violations(slot.video_page) > slot.vid_violation_count:
                    if slot.vid_policy_retries < 2:
                        slot.vid_policy_retries += 1
                        old_vp = slot.media_prompts.get(f"video_prompt_{slot.vid_idx}", "").strip()
                        log(
                            f"[Bài #{slot.slot_id} - Video {slot.vid_idx}] Flow báo Không thành công -> Mở ChatGPT sửa prompt video (lần {slot.vid_policy_retries}/2)...",
                            pdir,
                        )
                        _close_page_safely(slot.chatgpt_page, context)
                        slot.chatgpt_page = None
                        fix_prompt = (
                            f"{old_vp}\n\n"
                            "hãy sửa promt này tránh vi phạm sửa mạnh tay làm liền \n"
                            "(Chỉ trả về duy nhất 1 đoạn prompt tiếng Anh đã sửa dưới dạng văn bản thường trong khung chat, không giải thích, không mở Canvas/Writing.)"
                        )
                        fixed_vp = _fix_prompt_via_chatgpt_with_retry(
                            context=context,
                            prompt_text=fix_prompt,
                            step_name=f"Sửa Video Prompt {slot.vid_idx}",
                            project_dir=pdir,
                            timeout_seconds=300,
                        )
                        if fixed_vp:
                            slot.media_prompts[f"video_prompt_{slot.vid_idx}"] = fixed_vp
                            save_text(pdir / f"video_prompt_{slot.vid_idx}.txt", fixed_vp)
                    else:
                        if slot.vid_img_regen_retries >= 5:
                            raise RuntimeError(
                                f"Video {slot.vid_idx} vẫn tiếp tục báo 'Không thành công' sau 5 lần sửa lại cả ảnh và prompt."
                            )
                        slot.vid_img_regen_retries += 1
                        slot.vid_policy_retries = 0
                        old_ip = slot.media_prompts.get(f"image_prompt_{slot.vid_idx}", "").strip()
                        log(
                            f"[Bài #{slot.slot_id} - Video {slot.vid_idx}] Đã sửa prompt video quá 2 lần vẫn lỗi -> Mở tab ChatGPT mới sửa prompt ảnh & tạo lại ảnh (vòng {slot.vid_img_regen_retries})...",
                            pdir,
                        )
                        _close_page_safely(slot.chatgpt_page, context)
                        slot.chatgpt_page = None

                        fix_img_prompt = (
                            f"{old_ip}\n\n"
                            "Bạn hãy sửa promt ảnh tránh vi phạm sửa mạnh tay \n"
                            "(Chỉ trả về duy nhất 1 đoạn prompt tiếng Anh đã sửa dưới dạng văn bản thường trong khung chat, không giải thích, không mở Canvas/Writing.)"
                        )
                        fixed_ip = _fix_prompt_via_chatgpt_with_retry(
                            context=context,
                            prompt_text=fix_img_prompt,
                            step_name=f"Sửa Image Prompt {slot.vid_idx}",
                            project_dir=pdir,
                            timeout_seconds=300,
                        )
                        if fixed_ip:
                            slot.media_prompts[f"image_prompt_{slot.vid_idx}"] = fixed_ip
                            save_text(pdir / f"image_prompt_{slot.vid_idx}.txt", fixed_ip)
                        else:
                            fixed_ip = old_ip

                        regen_img_page = context.new_page()
                        _safe_front(regen_img_page)
                        new_img_path = _chatgpt_generate_image(
                            page=regen_img_page,
                            prompt_text=fixed_ip,
                            index=slot.vid_idx,
                            project_dir=pdir,
                            new_chat=True,
                        )
                        _close_page_safely(regen_img_page, context)
                        if new_img_path is not None and new_img_path.is_file():
                            slot.image_paths[slot.vid_idx] = new_img_path

                        _close_page_safely(slot.video_page, context)
                        slot.video_page = None
                        slot.vid_new_flow_project = True

                    if _start_video_item(slot, context):
                        on_job_status(slot.job_ref, f"Bước 6/6 (Video {slot.vid_idx} - Gửi lại)")
                        slot.stage = "step6_wait"
                    else:
                        slot.stage = "step6_send"
                elif time.monotonic() >= slot.vid_deadline:
                    other_active = any(s is not slot and s.stage != "idle" for s in slots)
                    _download_rendered_video(
                        video_page=slot.video_page,
                        provider=slot.provider,
                        new_video_src="",
                        index=slot.vid_idx,
                        project_dir=pdir,
                        start_ts=slot.vid_start_ts,
                        output_dir=SAVE_VIDEO_DIR,
                        filename_prefix=slot.custom_name,
                        allow_pause=not other_active,
                    )
                    slot.vid_idx += 1
                    slot.existing_videos = None
                    slot.stage = "step6_send"

            elif slot.stage == "wait_onepublish":
                if slot.onepublish_stage in ("idle", "done"):
                    _finish_slot(slot, context, "Hoàn tất")
                    return

            if slot.stage not in ("step6_send", "step6_wait"):
                _advance_onepublish(slot, context, pdir)
            if slot.stage == "wait_onepublish" and slot.onepublish_stage in ("idle", "done"):
                _finish_slot(slot, context, "Hoàn tất")

        except UserAbortError as exc:
            log(f"[Bài #{slot.slot_id}] Dừng bởi người dùng: {exc}", pdir)
            finished = slot.job_ref
            slot.stage = "idle"
            slot.job_ref = None
            on_job_done(finished, "Lỗi")
        except Exception as exc:
            if "has been closed" in str(exc).lower():
                try:
                    if slot.stage.startswith("step6"):
                        slot.video_page = context.new_page()
                    else:
                        slot.chatgpt_page = context.new_page()
                    if slot.stage.endswith("_wait"):
                        slot.stage = slot.stage.replace("_wait", "_send")
                    log(f"[Bài #{slot.slot_id}] Tab vừa bị đóng -> Đã tự mở tab mới để chạy lại {slot.stage}.", pdir)
                    return
                except Exception:
                    pass
            log(f"[Bài #{slot.slot_id}] Lỗi tại {slot.stage}: {exc}", pdir)
            other_active = any(s is not slot and s.stage != "idle" for s in slots)
            if other_active:
                log(
                    f"[Bài #{slot.slot_id}] Đánh dấu Lỗi để các bài khác vẫn tiếp tục chạy song song.",
                    pdir,
                )
                _finish_slot(slot, context, "Lỗi")
                return
            if slot.stage.startswith("step6"):
                page_for_err = slot.video_page
            elif slot.stage.startswith("step5"):
                page_for_err = slot.onepublish_page
            else:
                page_for_err = slot.chatgpt_page
            _safe_front(page_for_err)
            decision = pause_for_user(
                reason=f"[Bài #{slot.slot_id} - {slot.stage}] {exc}",
                hint="Hãy xử lý trực tiếp trên tab trình duyệt đang mở, rồi bấm Tiếp tục / Bỏ qua bước.",
                page=page_for_err,
                project_dir=pdir,
            )
            if decision == "quit":
                finished = slot.job_ref
                slot.stage = "idle"
                slot.job_ref = None
                on_job_done(finished, "Lỗi")
            elif decision == "skip":
                if slot.stage.startswith("step1"):
                    slot.stage = "step2_send"
                elif slot.stage.startswith("step2"):
                    slot.stage = "step3_send"
                elif slot.stage.startswith("step3"):
                    if slot.job_mode == "image":
                        slot.stage = "img_edit_send"
                    else:
                        slot.img_idx = 1
                        slot.stage = "step4_send"
                elif slot.stage.startswith("img_edit"):
                    if enable_onepublish:
                        slot.onepublish_stage = "open"
                        slot.stage = "wait_onepublish"
                    else:
                        finished = slot.job_ref
                        slot.stage = "idle"
                        slot.job_ref = None
                        on_job_done(finished, "Hoàn tất")
                elif slot.stage.startswith("step4"):
                    slot.img_idx += 1
                    slot.stage = "step4_send"
                elif slot.stage.startswith("step5"):
                    slot.vid_idx = 1
                    slot.stage = "step6_send"
                else:
                    slot.vid_idx += 1
                    slot.stage = "step6_send"
            else:
                # Retry current send/stage
                if slot.stage.endswith("_wait"):
                    slot.stage = slot.stage.replace("_wait", "_send")

    try:
        with sync_playwright() as playwright:
            context = launch_browser_context(
                playwright=playwright,
                profile_dir=CHROME_PROFILE_DIR,
                downloads_dir=APP_ROOT / "browser_downloads",
                project_dir=None,
            )
            try:
                slots: list[_ParallelSlot] = []
                if fetch_next_job_by_mode is not None:
                    first_pg = context.pages[0] if context.pages else None
                    for idx in range(num_slots):
                        slots.append(
                            _ParallelSlot(
                                slot_id=idx + 1,
                                chatgpt_page=first_pg if idx == 0 else None,
                                slot_mode="video",
                            )
                        )
                    for idx in range(num_slots):
                        slots.append(
                            _ParallelSlot(
                                slot_id=num_slots + idx + 1,
                                chatgpt_page=None,
                                slot_mode="image",
                            )
                        )
                else:
                    for idx in range(num_slots):
                        pg = context.pages[idx] if idx < len(context.pages) else context.new_page()
                        slots.append(_ParallelSlot(slot_id=idx + 1, chatgpt_page=pg, slot_mode="any"))

                while not (stop_check and stop_check()):
                    video_focus_slot = next(
                        (s for s in slots if s.stage in ("step6_send", "step6_wait")),
                        None,
                    )
                    if video_focus_slot is None:
                        for slot in slots:
                            if slot.stage == "idle":
                                if fetch_next_job_by_mode is not None:
                                    job = fetch_next_job_by_mode(slot.slot_mode)
                                else:
                                    job = fetch_next_job()
                                if job is not None:
                                    slot.chatgpt_page = _ensure_live_page(slot.chatgpt_page, context)
                                    story_text, provider = get_job_fields(job)
                                    job_mode, input_img = get_job_image_info(job) if get_job_image_info else ("video", None)
                                    custom_folder = get_job_folder_name(job) if get_job_folder_name else ""
                                    if job_mode == "image":
                                        project_dir = create_image_project_dir(custom_name=custom_folder)
                                        if input_img is not None and input_img.is_file():
                                            copied_img = project_dir / f"input_image{input_img.suffix or '.png'}"
                                            shutil.copy2(input_img, copied_img)
                                            input_img = copied_img
                                    else:
                                        project_dir = create_project_dir(custom_name=custom_folder)
                                    save_text(project_dir / "00_input_story.txt", story_text)
                                    slot.reset_for_job(
                                        job,
                                        story_text,
                                        provider,
                                        project_dir,
                                        job_mode=job_mode,
                                        input_image_path=input_img,
                                        custom_name=custom_folder,
                                    )
                                    on_job_start(job, project_dir)
                                    log(
                                        f"[Luồng {slot.slot_id}] Nhận bài mới ({'Làm Ảnh' if job_mode == 'image' else f'Video: {provider}'}) -> {project_dir}",
                                        project_dir,
                                    )

                    active_slots = [s for s in slots if s.stage != "idle"]
                    if not active_slots:
                        if keep_alive:
                            try:
                                _ = context.pages
                            except Exception:
                                break
                            time.sleep(0.8)
                            continue
                        break

                    if video_focus_slot is not None:
                        _advance_slot(video_focus_slot, context)
                    else:
                        for slot in active_slots:
                            if stop_check and stop_check():
                                break
                            _advance_slot(slot, context)

                    time.sleep(0.6)
            finally:
                try:
                    context.close()
                except Exception:
                    pass
    finally:
        _thread_hooks.current = None


def run_overlapped_queue(
    fetch_next_job: Callable[[], Optional[Any]],
    get_job_fields: Callable[[Any], tuple[str, str]],
    on_job_start: Callable[[Any, Path], None],
    on_job_done: Callable[[Any, str], None],
    hooks: Optional[PipelineHooks] = None,
    stop_check: Optional[Callable[[], bool]] = None,
) -> None:
    """Run jobs in overlapped mode on 1 Chrome profile: Video Step 5 renders in Tab 2 while next job runs ChatGPT Steps 1-4 in Tab 1."""
    configure_console_encoding()
    if not PLAYWRIGHT_AVAILABLE:
        raise RuntimeError("Chưa cài đặt 'playwright'.")

    bg_state: Optional[_BackgroundVideoJob] = None
    video_page: Optional[Page] = None
    chatgpt_page: Optional[Page] = None

    def _start_current_video_item() -> None:
        nonlocal bg_state
        assert bg_state is not None and video_page is not None
        while bg_state.current_pos < len(bg_state.items):
            idx, img_path, v_prompt = bg_state.items[bg_state.current_pos]
            res = _submit_video_async_start(
                video_page=video_page,
                provider=bg_state.provider,
                image_path=img_path,
                prompt_text=v_prompt,
                index=idx,
                project_dir=bg_state.project_dir,
                new_flow_project=bg_state.new_flow_project,
            )
            bg_state.new_flow_project = False
            if res is not None:
                existing_videos, start_ts = res
                bg_state.existing_videos = existing_videos
                bg_state.start_ts = start_ts
                bg_state.deadline = time.monotonic() + 360.0
                bg_state.last_poll = 0.0
                return
            bg_state.current_pos += 1

        # All items skipped/finished
        finished_job = bg_state.job_ref
        bg_state = None
        on_job_done(finished_job, "Hoàn tất")

    def _tick_background_video(force_wait: bool = False) -> None:
        nonlocal bg_state
        if bg_state is None or video_page is None:
            return
        now = time.monotonic()
        if not force_wait and (now - bg_state.last_poll) < 3.0:
            return
        bg_state.last_poll = now

        if bg_state.existing_videos is None:
            _start_current_video_item()
            return

        idx, _, _ = bg_state.items[bg_state.current_pos]
        try:
            candidate_src = _find_new_video_src_once(video_page, bg_state.existing_videos)
        except PlaywrightError:
            candidate_src = None

        if candidate_src:
            final_src = candidate_src
            _download_rendered_video(
                video_page=video_page,
                provider=bg_state.provider,
                new_video_src=final_src,
                index=idx,
                project_dir=bg_state.project_dir,
                start_ts=bg_state.start_ts,
            )
            bg_state.current_pos += 1
            bg_state.existing_videos = None
            _start_current_video_item()
            if chatgpt_page is not None and not force_wait:
                try:
                    chatgpt_page.bring_to_front()
                except Exception:
                    pass
            return

        if time.monotonic() >= bg_state.deadline:
            log(f"[Video {idx}] Hết thời gian chờ render nền, chuyển sang xử lý thủ công...", bg_state.project_dir)
            _download_rendered_video(
                video_page=video_page,
                provider=bg_state.provider,
                new_video_src="",
                index=idx,
                project_dir=bg_state.project_dir,
                start_ts=bg_state.start_ts,
            )
            bg_state.current_pos += 1
            bg_state.existing_videos = None
            _start_current_video_item()

    active_hooks = PipelineHooks(
        on_log=hooks.on_log if hooks else None,
        on_pause=hooks.on_pause if hooks else None,
        on_step_status=hooks.on_step_status if hooks else None,
        on_project_created=hooks.on_project_created if hooks else None,
        on_wait_before_close=None,
        coop_tick=lambda: _tick_background_video(force_wait=False),
    )
    _thread_hooks.current = active_hooks

    try:
        with sync_playwright() as playwright:
            context = launch_browser_context(
                playwright=playwright,
                profile_dir=CHROME_PROFILE_DIR,
                downloads_dir=APP_ROOT / "browser_downloads",
                project_dir=None,
            )
            try:
                chatgpt_page = context.pages[0] if context.pages else context.new_page()
                video_page = context.new_page()

                while not (stop_check and stop_check()):
                    job = fetch_next_job()
                    if job is None:
                        break

                    story_text, provider = get_job_fields(job)
                    project_dir = create_project_dir()
                    save_text(project_dir / "00_input_story.txt", story_text)
                    on_job_start(job, project_dir)
                    log(f"Đã tạo thư mục dự án: {project_dir} (Video provider: {provider})", project_dir)

                    try:
                        media_prompts, image_paths = _run_chatgpt_steps_1_to_4(
                            chatgpt_page, story_text, project_dir
                        )
                    except UserAbortError as exc:
                        log(f"Dừng bài hiện tại: {exc}", project_dir)
                        on_job_done(job, "Lỗi")
                        break
                    except Exception as exc:
                        log(f"Lỗi bài hiện tại: {exc}", project_dir)
                        on_job_done(job, "Lỗi")
                        continue

                    video_items: list[tuple[int, Path, str]] = []
                    for idx in (1, 2):
                        vp = (media_prompts or {}).get(f"video_prompt_{idx}", "").strip()
                        ip = image_paths.get(idx)
                        if vp and ip is not None:
                            video_items.append((idx, ip, vp))

                    if not video_items:
                        _emit_step_status("step5", "skipped")
                        log("Thiếu ảnh hoặc video_prompt -> Bỏ qua Bước 5.", project_dir)
                        on_job_done(job, "Hoàn tất")
                        continue

                    # Wait for any previous background video job before starting this job's Step 5.
                    while bg_state is not None and not (stop_check and stop_check()):
                        _tick_background_video(force_wait=True)
                        if bg_state is not None:
                            time.sleep(1.5)

                    _emit_step_status("step5", "running")
                    bg_state = _BackgroundVideoJob(
                        job_ref=job,
                        project_dir=project_dir,
                        provider=provider,
                        items=video_items,
                        new_flow_project=True,
                    )
                    _start_current_video_item()
                    # Immediately loop to fetch next job on ChatGPT while bg_state renders!

                # Finish remaining background video job after queue empties.
                while bg_state is not None and not (stop_check and stop_check()):
                    _tick_background_video(force_wait=True)
                    if bg_state is not None:
                        time.sleep(1.5)

            finally:
                try:
                    context.close()
                except Exception:
                    pass
    finally:
        _thread_hooks.current = None


def run_pipeline(
    input_story: Optional[str] = None,
    hooks: Optional[PipelineHooks] = None,
    video_provider: Optional[str] = None,
    enable_onepublish: bool = True,
) -> Optional[Path]:
    """Execute the full Story2Video pipeline."""
    configure_console_encoding()
    _thread_hooks.current = hooks

    try:
        if not PLAYWRIGHT_AVAILABLE:
            msg = (
                "Lỗi: Chưa cài đặt thư viện 'playwright'.\n"
                "Hãy chạy lệnh sau trong PowerShell/CMD:\n"
                "  pip install playwright\n"
                "  playwright install chromium"
            )
            log(msg)
            return None

        story_text = (input_story or "").strip() or read_input_story()
        selected_provider = (video_provider or "").strip().lower()
        if selected_provider not in VALID_VIDEO_PROVIDERS:
            selected_provider = read_video_provider() if input_story is None else "grok"

        project_dir = create_project_dir()
        save_text(project_dir / "00_input_story.txt", story_text)
        if hooks is not None and hooks.on_project_created is not None:
            hooks.on_project_created(project_dir)
        log(f"Đã tạo thư mục dự án: {project_dir} (Video provider: {selected_provider})", project_dir)

        with sync_playwright() as playwright:
            try:
                context = launch_browser_context(
                    playwright=playwright,
                    profile_dir=CHROME_PROFILE_DIR,
                    downloads_dir=project_dir / "browser_downloads",
                    project_dir=project_dir,
                )
            except UserAbortError as exc:
                log(f"Quy trình dừng sớm: {exc} | Dữ liệu đã lưu tại {project_dir}", project_dir)
                return project_dir

            try:
                chatgpt_page = context.pages[0] if context.pages else context.new_page()
                media_prompts, image_paths = _run_chatgpt_steps_1_to_4(chatgpt_page, story_text, project_dir)

                # ---------------------------------------------------------------
                # BƯỚC 5: Đăng truyện 2 chương lên OnePublish
                # ---------------------------------------------------------------
                step3_file = project_dir / "03_full_story_2_chapters.txt"
                if enable_onepublish and step3_file.is_file():
                    _emit_step_status("step5", "running")
                    story_for_pub = step3_file.read_text(encoding="utf-8")
                    onepublish_page = context.new_page()
                    pub_ok = run_step_with_recovery(
                        step_label="Bước 5 (Đăng OnePublish)",
                        action=lambda: _publish_to_onepublish(
                            page=onepublish_page,
                            full_story_text=story_for_pub,
                            image_1_path=image_paths.get(1),
                            project_dir=project_dir,
                        ),
                        project_dir=project_dir,
                        page_getter=lambda: onepublish_page,
                    )
                    _emit_step_status("step5", "done" if pub_ok else "skipped")
                else:
                    _emit_step_status("step5", "skipped")

                # ---------------------------------------------------------------
                # BƯỚC 6: Tạo 2 video từ 2 ảnh trên Grok hoặc Google Flow
                # ---------------------------------------------------------------
                has_video_prompts = bool(
                    media_prompts
                    and any(media_prompts.get(f"video_prompt_{i}", "").strip() for i in (1, 2))
                )
                if not has_video_prompts or not image_paths:
                    _emit_step_status("step6", "skipped")
                    log("Thiếu ảnh hoặc video_prompt -> Bỏ qua Bước 6 (tạo video).", project_dir)
                else:
                    _emit_step_status("step6", "running")
                    provider_label = "Google Flow" if selected_provider == "flow" else "Grok"
                    log(f"=== BƯỚC 6: Tạo 2 video trên {provider_label} (tab mới) ===", project_dir)
                    video_page = context.new_page()

                    for idx in (1, 2):
                        prompt_val = media_prompts.get(f"video_prompt_{idx}", "").strip()
                        img_path = image_paths.get(idx)
                        if not prompt_val or img_path is None:
                            log(
                                f"Thiếu {'ảnh nguồn' if img_path is None else 'video prompt'} cho Video {idx}, bỏ qua.",
                                project_dir,
                            )
                            continue
                        if selected_provider == "flow":
                            _flow_generate_video(video_page, img_path, prompt_val, idx, project_dir)
                        else:
                            _grok_generate_video(video_page, img_path, prompt_val, idx, project_dir)

                    _emit_step_status("step6", "done")

                log(f"=== HOÀN TẤT QUY TRÌNH! Kiểm tra kết quả tại: {project_dir} ===", project_dir)
                if hooks is not None and hooks.on_wait_before_close is not None:
                    hooks.on_wait_before_close(project_dir)
                else:
                    try:
                        input("\nNhấn [Enter] để đóng trình duyệt và thoát chương trình...")
                    except EOFError:
                        pass

            except UserAbortError as exc:
                log(f"Quy trình dừng sớm: {exc} | Dữ liệu đã lưu vẫn được giữ nguyên tại {project_dir}", project_dir)
            finally:
                try:
                    context.close()
                except Exception:
                    pass
        return project_dir
    finally:
        _thread_hooks.current = None


if __name__ == "__main__":
    run_pipeline()
