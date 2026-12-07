"""Desktop GUI for Story2Video built with Python's standard tkinter library."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import os
import queue
import shutil
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext
from typing import Any, Optional

try:
    from PIL import Image, ImageGrab, ImageTk

    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

import main


@dataclass
class QueueJob:
    """Single story job (video or image mode) managed by the GUI queue."""

    job_id: int
    story_text: str
    video_provider: str
    label: str
    status: str = "Chờ chạy"
    project_dir: Optional[Path] = None
    mode: str = "video"
    input_image_path: Optional[Path] = None
    custom_folder_name: str = ""


# Color tokens (Flat Design, accessible contrast)
BG_APP = "#F4F7F8"
BG_CARD = "#FFFFFF"
BG_SUBTLE = "#E8EFF2"
BORDER_COLOR = "#CBD5E1"
TEXT_PRIMARY = "#0F172A"
TEXT_SECONDARY = "#475569"

PRIMARY = "#0F766E"
PRIMARY_HOVER = "#115E59"
ACCENT = "#C2410C"
DANGER = "#B91C1C"

WARN_BG = "#FFFBEB"
WARN_BORDER = "#D97706"
WARN_TEXT = "#78350F"

STATUS_STYLES = {
    "pending": ("Chờ", "#E2E8F0", "#334155"),
    "running": ("Đang chạy", "#CCFBF1", "#115E59"),
    "paused": ("Tạm dừng", "#FEF3C7", "#92400E"),
    "done": ("Hoàn tất", "#DCFCE7", "#166534"),
    "skipped": ("Bỏ qua", "#F1F5F9", "#475569"),
    "error": ("Lỗi", "#FEE2E2", "#991B1B"),
}

STEP_LABELS = (
    ("step1", "Bước 1: Viết lại mở đầu (ChatGPT - Chat 1)"),
    ("step2", "Bước 2: Tạo 2 Ảnh & 2 Video Prompt (ChatGPT - Chat 2)"),
    ("step3", "Bước 3: Viết truyện 2 chương 7.000 từ (ChatGPT - Chat 3)"),
    ("step4", "Bước 4: Tạo 2 ảnh từ Prompt 1 & 2 (ChatGPT)"),
    ("step5", "Bước 5: Đăng truyện 2 chương lên TheHub24"),
    ("step6", "Bước 6: Tạo 2 video 10s từ 2 ảnh (Grok)"),
)

PLACEHOLDER_TEXT = (
    "Dán toàn bộ nội dung truyện tiếng Anh gốc vào đây...\n\n"
    "Hoặc bấm nút 'Chọn file .txt' ở phía trên để nạp truyện từ file."
)


class Story2VideoApp:
    """Tkinter studio interface orchestrating the Story2Video Playwright worker."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Story2Video — Tự động hóa truyện & video")
        self.root.geometry("1120x740")
        self.root.minsize(960, 640)
        self.root.configure(bg=BG_APP)

        self.ui_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self.worker_thread: Optional[threading.Thread] = None
        self.login_thread: Optional[threading.Thread] = None
        self.login_stop_event: Optional[threading.Event] = None

        self.pause_event = threading.Event()
        self.pause_decision = "continue"
        self.close_browser_event = threading.Event()

        self.current_project_dir: Optional[Path] = None
        self.has_placeholder = True
        self.step_badges: dict[str, tk.Label] = {}
        self.step_title_labels: dict[str, tk.Label] = {}
        self.step_states: dict[str, str] = {}
        self.active_step_id: Optional[str] = None
        self.video_provider_var = tk.StringVar(value="grok")
        self.job_mode_var = tk.StringVar(value="video")
        self.folder_name_var = tk.StringVar(value="")
        self.only_errors_log_var = tk.BooleanVar(value=True)
        self.max_parallel_var = tk.IntVar(value=3)
        self.pasted_image_path: Optional[Path] = None
        self.pasted_preview_photo: Optional[Any] = None
        saved_pub_user, saved_pub_pass = main.load_onepublish_creds()
        self.enable_onepublish_var = tk.BooleanVar(value=True)
        self.onepublish_user_var = tk.StringVar(value=saved_pub_user)
        self.onepublish_pass_var = tk.StringVar(value=saved_pub_pass)

        self.job_queue: list[QueueJob] = []
        self.job_lock = threading.Lock()
        self.next_job_id = 1
        self.queue_stop_requested = False

        self._build_ui()
        self._apply_placeholder()
        self._poll_events()

        self.root.protocol("WM_DELETE_WINDOW", self._on_window_close)

    def _build_ui(self) -> None:
        # Header bar
        header = tk.Frame(self.root, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1)
        header.pack(fill="x", padx=16, pady=(14, 10))

        header_left = tk.Frame(header, bg=BG_CARD)
        header_left.pack(side="left", padx=16, pady=12)

        tk.Label(
            header_left,
            text="Story2Video",
            font=("Segoe UI", 16, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
        ).pack(anchor="w")
        tk.Label(
            header_left,
            text=f"Chrome Profile riêng: {main.CHROME_PROFILE_DIR}",
            font=("Segoe UI", 9),
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
        ).pack(anchor="w", pady=(2, 0))

        header_right = tk.Frame(header, bg=BG_CARD)
        header_right.pack(side="right", padx=16, pady=12)

        self.login_btn = tk.Button(
            header_right,
            text="Mở Chrome đăng nhập tài khoản",
            font=("Segoe UI", 10, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_SUBTLE,
            activebackground="#CBD5E1",
            relief="flat",
            padx=14,
            pady=8,
            cursor="hand2",
            command=self._toggle_login_browser,
        )
        self.login_btn.pack(side="right")

        # Main 2-column content area
        content = tk.Frame(self.root, bg=BG_APP)
        content.pack(fill="both", expand=True, padx=16, pady=(0, 14))
        content.grid_columnconfigure(0, weight=13)
        content.grid_columnconfigure(1, weight=11)
        content.grid_rowconfigure(0, weight=1)

        self._build_left_panel(content)
        self._build_right_panel(content)

    def _build_left_panel(self, parent: tk.Frame) -> None:
        left_card = tk.Frame(parent, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1)
        left_card.grid(row=0, column=0, sticky="nsew", padx=(0, 8))

        top_bar = tk.Frame(left_card, bg=BG_CARD)
        top_bar.pack(fill="x", padx=14, pady=(12, 8))

        tk.Label(
            top_bar,
            text="Nội dung truyện gốc (Input Story)",
            font=("Segoe UI", 11, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
        ).pack(side="left")

        self.counter_label = tk.Label(
            top_bar,
            text="0 từ | 0 ký tự",
            font=("Segoe UI", 9),
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
        )
        self.counter_label.pack(side="right")

        mode_row = tk.Frame(left_card, bg=BG_SUBTLE, padx=10, pady=6)
        mode_row.pack(fill="x", padx=14, pady=(0, 8))

        tk.Label(
            mode_row,
            text="Chế độ:",
            font=("Segoe UI", 9, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_SUBTLE,
        ).pack(side="left", padx=(0, 10))

        for mval, mtext in (
            ("video", "Làm Video (Đủ 6 bước)"),
            ("image", "Làm Ảnh (Prompt + Ảnh Ctrl+V -> TheHub24)"),
        ):
            tk.Radiobutton(
                mode_row,
                text=mtext,
                value=mval,
                variable=self.job_mode_var,
                font=("Segoe UI", 9, "bold"),
                fg=TEXT_PRIMARY,
                bg=BG_SUBTLE,
                activebackground=BG_SUBTLE,
                selectcolor="#FFFFFF",
                cursor="hand2",
                command=self._on_mode_changed,
            ).pack(side="left", padx=(0, 12))

        toolbar = tk.Frame(left_card, bg=BG_CARD)
        toolbar.pack(fill="x", padx=14, pady=(0, 8))

        for label, cmd in (
            ("Chọn file .txt", self._load_txt_file),
            ("Nạp nhiều .txt", self._load_multiple_txt_files),
            ("Dán từ Clipboard", self._paste_clipboard),
            ("Xóa nội dung", self._clear_story),
        ):
            tk.Button(
                toolbar,
                text=label,
                font=("Segoe UI", 9),
                fg=TEXT_PRIMARY,
                bg=BG_SUBTLE,
                activebackground="#CBD5E1",
                relief="flat",
                padx=10,
                pady=5,
                cursor="hand2",
                command=cmd,
            ).pack(side="left", padx=(0, 8))

        folder_row = tk.Frame(left_card, bg=BG_CARD)
        folder_row.pack(fill="x", padx=14, pady=(0, 8))
        tk.Label(
            folder_row,
            text="Tên thư mục lưu (bắt buộc):",
            font=("Segoe UI", 9, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
        ).pack(side="left", padx=(0, 8))
        self.folder_name_entry = tk.Entry(
            folder_row,
            textvariable=self.folder_name_var,
            width=22,
            font=("Segoe UI", 9),
        )
        self.folder_name_entry.pack(side="left", padx=(0, 8))
        tk.Label(
            folder_row,
            text="VD: nhập 'a' -> YYYY-MM-DD_a (bắt buộc đặt tên)",
            font=("Segoe UI", 8),
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
        ).pack(side="left")

        self.story_text = scrolledtext.ScrolledText(
            left_card,
            wrap="word",
            height=8,
            font=("Segoe UI", 10),
            fg=TEXT_PRIMARY,
            bg="#FFFFFF",
            insertbackground=TEXT_PRIMARY,
            relief="solid",
            bd=1,
            padx=10,
            pady=10,
        )
        self.story_text.pack(fill="both", expand=True, padx=14, pady=(0, 10))
        self.story_text.bind("<FocusIn>", self._on_editor_focus_in)
        self.story_text.bind("<FocusOut>", self._on_editor_focus_out)
        self.story_text.bind("<KeyRelease>", lambda _e: self._update_counter())
        self.root.bind("<Control-v>", self._on_global_ctrl_v)
        self.root.bind("<Control-V>", self._on_global_ctrl_v)

        footer = tk.Frame(left_card, bg=BG_CARD)
        footer.pack(fill="x", padx=14, pady=(0, 14))

        self.mode_slot_frame = tk.Frame(footer, bg=BG_CARD)
        self.mode_slot_frame.pack(fill="x", pady=(0, 8))

        self.image_input_row = tk.Frame(self.mode_slot_frame, bg=BG_SUBTLE, padx=10, pady=8)

        self.pasted_image_preview = tk.Label(
            self.image_input_row,
            text="Chưa có\nảnh",
            font=("Segoe UI", 8),
            fg=TEXT_SECONDARY,
            bg="#FFFFFF",
            width=12,
            height=5,
            relief="solid",
            bd=1,
            cursor="hand2",
        )
        self.pasted_image_preview.pack(side="left", padx=(0, 12))
        self.pasted_image_preview.bind("<Button-1>", lambda _e: self._open_pasted_image_full())

        img_controls = tk.Frame(self.image_input_row, bg=BG_SUBTLE)
        img_controls.pack(side="left", fill="both", expand=True)

        btn_row = tk.Frame(img_controls, bg=BG_SUBTLE)
        btn_row.pack(anchor="w", pady=(0, 6))

        tk.Button(
            btn_row,
            text="Dán ảnh (Ctrl+V)",
            font=("Segoe UI", 9, "bold"),
            fg="#FFFFFF",
            bg=PRIMARY,
            activebackground=PRIMARY_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            padx=10,
            pady=4,
            cursor="hand2",
            command=self._paste_image_from_clipboard,
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            btn_row,
            text="Xem ảnh lớn",
            font=("Segoe UI", 9),
            fg=TEXT_PRIMARY,
            bg="#FFFFFF",
            relief="solid",
            bd=1,
            padx=8,
            pady=3,
            cursor="hand2",
            command=self._open_pasted_image_full,
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            btn_row,
            text="Xóa ảnh",
            font=("Segoe UI", 9),
            fg=TEXT_PRIMARY,
            bg="#FFFFFF",
            relief="solid",
            bd=1,
            padx=8,
            pady=3,
            cursor="hand2",
            command=self._clear_pasted_image,
        ).pack(side="left")

        self.pasted_image_label = tk.Label(
            img_controls,
            text="Copy ảnh rồi bấm Ctrl+V (ảnh sẽ hiện ngay bên trái để kiểm tra)",
            font=("Segoe UI", 9),
            fg=TEXT_SECONDARY,
            bg=BG_SUBTLE,
            anchor="w",
        )
        self.pasted_image_label.pack(anchor="w")

        self.provider_row = tk.Frame(self.mode_slot_frame, bg=BG_SUBTLE, padx=10, pady=8)
        self.provider_row.pack(fill="x")
        provider_row = self.provider_row

        tk.Label(
            provider_row,
            text="Nền tảng tạo video (Bước 6):",
            font=("Segoe UI", 9, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_SUBTLE,
        ).pack(side="left", padx=(0, 12))

        for val, text in (
            ("grok", "Grok (grok.com)"),
            ("flow", "Google Flow (flow.google.com)"),
        ):
            tk.Radiobutton(
                provider_row,
                text=text,
                value=val,
                variable=self.video_provider_var,
                font=("Segoe UI", 9),
                fg=TEXT_PRIMARY,
                bg=BG_SUBTLE,
                activebackground=BG_SUBTLE,
                selectcolor="#FFFFFF",
                cursor="hand2",
                command=self._on_provider_changed,
            ).pack(side="left", padx=(0, 14))

        parallel_row = tk.Frame(footer, bg=BG_SUBTLE, padx=10, pady=6)
        parallel_row.pack(fill="x", pady=(0, 10))

        tk.Label(
            parallel_row,
            text="Số bài chạy song song (nhiều tab cùng lúc):",
            font=("Segoe UI", 9, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_SUBTLE,
        ).pack(side="left", padx=(0, 12))

        for count_val, count_text in (
            (1, "1 bài"),
            (2, "2 bài"),
            (3, "3 bài (Nhanh nhất)"),
        ):
            tk.Radiobutton(
                parallel_row,
                text=count_text,
                value=count_val,
                variable=self.max_parallel_var,
                font=("Segoe UI", 9),
                fg=TEXT_PRIMARY,
                bg=BG_SUBTLE,
                activebackground=BG_SUBTLE,
                selectcolor="#FFFFFF",
                cursor="hand2",
            ).pack(side="left", padx=(0, 12))

        onepub_row = tk.Frame(footer, bg=BG_SUBTLE, padx=10, pady=6)
        onepub_row.pack(fill="x", pady=(0, 10))

        tk.Checkbutton(
            onepub_row,
            text="Đăng TheHub24 (Bước 5)",
            variable=self.enable_onepublish_var,
            font=("Segoe UI", 9, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_SUBTLE,
            activebackground=BG_SUBTLE,
            selectcolor="#FFFFFF",
            cursor="hand2",
        ).pack(side="left", padx=(0, 10))

        tk.Label(onepub_row, text="TK:", font=("Segoe UI", 9), fg=TEXT_SECONDARY, bg=BG_SUBTLE).pack(side="left")
        tk.Entry(onepub_row, textvariable=self.onepublish_user_var, width=12, font=("Segoe UI", 9)).pack(
            side="left", padx=(4, 8)
        )
        tk.Label(onepub_row, text="MK:", font=("Segoe UI", 9), fg=TEXT_SECONDARY, bg=BG_SUBTLE).pack(side="left")
        tk.Entry(onepub_row, textvariable=self.onepublish_pass_var, width=12, show="*", font=("Segoe UI", 9)).pack(
            side="left", padx=(4, 8)
        )
        tk.Button(
            onepub_row,
            text="Lưu TK",
            font=("Segoe UI", 8, "bold"),
            fg=TEXT_PRIMARY,
            bg="#FFFFFF",
            relief="solid",
            bd=1,
            padx=8,
            pady=2,
            cursor="hand2",
            command=self._save_onepublish_creds,
        ).pack(side="left")

        self.start_btn = tk.Button(
            footer,
            text="Thêm vào hàng đợi & Tự chạy",
            font=("Segoe UI", 11, "bold"),
            fg="#FFFFFF",
            bg=PRIMARY,
            activebackground=PRIMARY_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            padx=18,
            pady=10,
            cursor="hand2",
            command=self._enqueue_current_story,
        )
        self.start_btn.pack(fill="x")

    def _build_right_panel(self, parent: tk.Frame) -> None:
        right_col = tk.Frame(parent, bg=BG_APP)
        right_col.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        right_col.grid_rowconfigure(3, weight=1)
        right_col.grid_columnconfigure(0, weight=1)

        # Queue card (row 0)
        queue_card = tk.Frame(right_col, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1)
        queue_card.grid(row=0, column=0, sticky="ew", pady=(0, 10))

        q_header = tk.Frame(queue_card, bg=BG_CARD)
        q_header.pack(fill="x", padx=14, pady=(10, 6))

        self.queue_title_label = tk.Label(
            q_header,
            text="Hàng đợi tự động (0 bài)",
            font=("Segoe UI", 10, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
        )
        self.queue_title_label.pack(side="left")

        tk.Button(
            q_header,
            text="Mở thư mục bài chọn",
            font=("Segoe UI", 8, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_SUBTLE,
            relief="flat",
            padx=8,
            pady=3,
            cursor="hand2",
            command=self._open_selected_job_folder,
        ).pack(side="right", padx=(6, 0))

        tk.Button(
            q_header,
            text="Xóa mục chờ",
            font=("Segoe UI", 8),
            fg=TEXT_PRIMARY,
            bg=BG_SUBTLE,
            relief="flat",
            padx=8,
            pady=3,
            cursor="hand2",
            command=self._remove_selected_pending_job,
        ).pack(side="right")

        self.queue_listbox = tk.Listbox(
            queue_card,
            height=4,
            font=("Segoe UI", 9),
            fg=TEXT_PRIMARY,
            bg="#F8FAFC",
            selectbackground="#CCFBF1",
            selectforeground=TEXT_PRIMARY,
            relief="solid",
            bd=1,
            activestyle="none",
        )
        self.queue_listbox.pack(fill="x", padx=14, pady=(0, 10))

        # Progress card (row 1)
        progress_card = tk.Frame(right_col, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1)
        progress_card.grid(row=1, column=0, sticky="ew", pady=(0, 10))

        tk.Label(
            progress_card,
            text="Tiến trình tự động hóa",
            font=("Segoe UI", 11, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
        ).pack(anchor="w", padx=14, pady=(12, 8))

        for step_id, step_title in STEP_LABELS:
            row = tk.Frame(progress_card, bg=BG_CARD)
            row.pack(fill="x", padx=14, pady=4)
            title_lbl = tk.Label(
                row,
                text=step_title,
                font=("Segoe UI", 9),
                fg=TEXT_PRIMARY,
                bg=BG_CARD,
            )
            title_lbl.pack(side="left")
            self.step_title_labels[step_id] = title_lbl

            badge_text, badge_bg, badge_fg = STATUS_STYLES["pending"]
            badge = tk.Label(
                row,
                text=badge_text,
                font=("Segoe UI", 8, "bold"),
                fg=badge_fg,
                bg=badge_bg,
                padx=8,
                pady=2,
                width=10,
            )
            badge.pack(side="right")
            self.step_badges[step_id] = badge

        project_row = tk.Frame(progress_card, bg=BG_CARD)
        project_row.pack(fill="x", padx=14, pady=(10, 12))

        self.project_path_label = tk.Label(
            project_row,
            text=f"Thư mục xuất: {main.PROJECTS_DIR}",
            font=("Segoe UI", 8),
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
            anchor="w",
        )
        self.project_path_label.pack(side="left", fill="x", expand=True)

        self.open_folder_btn = tk.Button(
            project_row,
            text="Mở thư mục",
            font=("Segoe UI", 9, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_SUBTLE,
            relief="flat",
            padx=10,
            pady=4,
            cursor="hand2",
            state="disabled",
            command=self._open_project_folder,
        )
        self.open_folder_btn.pack(side="right")

        # Interactive Pause / Completion Banner (placed in row 1 when active)
        self.action_banner = tk.Frame(
            right_col,
            bg=WARN_BG,
            highlightbackground=WARN_BORDER,
            highlightthickness=2,
        )

        self.banner_title = tk.Label(
            self.action_banner,
            text="",
            font=("Segoe UI", 10, "bold"),
            fg=WARN_TEXT,
            bg=WARN_BG,
            anchor="w",
            justify="left",
            wraplength=420,
        )
        self.banner_title.pack(fill="x", padx=12, pady=(10, 4))

        self.banner_hint = tk.Label(
            self.action_banner,
            text="",
            font=("Segoe UI", 9),
            fg=WARN_TEXT,
            bg=WARN_BG,
            anchor="w",
            justify="left",
            wraplength=420,
        )
        self.banner_hint.pack(fill="x", padx=12, pady=(0, 8))

        self.banner_buttons = tk.Frame(self.action_banner, bg=WARN_BG)
        self.banner_buttons.pack(fill="x", padx=12, pady=(0, 10))

        # Log panel (row 3; row 2 is reserved for action_banner when paused)
        log_card = tk.Frame(right_col, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1)
        log_card.grid(row=3, column=0, sticky="nsew")

        log_header = tk.Frame(log_card, bg=BG_CARD)
        log_header.pack(fill="x", padx=14, pady=(12, 6))

        tk.Label(
            log_header,
            text="Nhật ký hoạt động",
            font=("Segoe UI", 11, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
        ).pack(side="left")

        tk.Checkbutton(
            log_header,
            text="Chỉ hiện lỗi",
            variable=self.only_errors_log_var,
            font=("Segoe UI", 9),
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
            activebackground=BG_CARD,
            selectcolor="#FFFFFF",
            cursor="hand2",
        ).pack(side="right")

        self.log_box = scrolledtext.ScrolledText(
            log_card,
            wrap="word",
            font=("Consolas", 9),
            fg=TEXT_PRIMARY,
            bg="#F8FAFC",
            relief="solid",
            bd=1,
            padx=8,
            pady=8,
            state="disabled",
        )
        self.log_box.pack(fill="both", expand=True, padx=14, pady=(0, 14))

    # -----------------------------------------------------------------------
    # Editor & File Input Actions
    # -----------------------------------------------------------------------

    def _apply_placeholder(self) -> None:
        self.story_text.delete("1.0", "end")
        self.story_text.insert("1.0", PLACEHOLDER_TEXT)
        self.story_text.configure(fg=TEXT_SECONDARY)
        self.has_placeholder = True
        self._update_counter()

    def _on_editor_focus_in(self, _event: tk.Event) -> None:
        if self.has_placeholder:
            self.story_text.delete("1.0", "end")
            self.story_text.configure(fg=TEXT_PRIMARY)
            self.has_placeholder = False

    def _on_editor_focus_out(self, _event: tk.Event) -> None:
        if not self.story_text.get("1.0", "end").strip():
            self._apply_placeholder()

    def _get_story_content(self) -> str:
        if self.has_placeholder:
            return ""
        return self.story_text.get("1.0", "end").strip()

    def _set_story_content(self, text: str) -> None:
        self.story_text.delete("1.0", "end")
        self.story_text.configure(fg=TEXT_PRIMARY)
        self.has_placeholder = False
        self.story_text.insert("1.0", text)
        self._update_counter()

    def _update_counter(self) -> None:
        content = self._get_story_content()
        words = len(content.split()) if content else 0
        chars = len(content)
        self.counter_label.configure(text=f"{words} từ | {chars} ký tự")

    def _load_txt_file(self) -> None:
        selected = filedialog.askopenfilename(
            title="Chọn file truyện gốc (.txt)",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if not selected:
            return
        try:
            content = Path(selected).read_text(encoding="utf-8").strip()
        except OSError as exc:
            messagebox.showerror("Không đọc được file", str(exc))
            return
        if not content:
            messagebox.showwarning("File rỗng", "File .txt bạn chọn không có nội dung.")
            return
        self._set_story_content(content)
        self._append_log(f"Đã nạp truyện từ file: {selected}")

    def _load_multiple_txt_files(self) -> None:
        selected_files = filedialog.askopenfilenames(
            title="Chọn nhiều file truyện (.txt) để thêm vào hàng đợi",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if not selected_files:
            return
        provider = self.video_provider_var.get()
        added = 0
        for fpath_str in selected_files:
            fpath = Path(fpath_str)
            try:
                content = fpath.read_text(encoding="utf-8").strip()
            except OSError as exc:
                self._append_log(f"Không đọc được {fpath.name}: {exc}")
                continue
            if not content:
                continue
            self._add_job_to_queue(content, provider, label=fpath.name)
            added += 1
        if added > 0:
            self._append_log(f"Đã thêm {added} file truyện vào hàng đợi.")
            self._ensure_queue_worker_running()

    def _paste_clipboard(self) -> None:
        try:
            clip = self.root.clipboard_get().strip()
        except tk.TclError:
            messagebox.showinfo("Clipboard trống", "Không có nội dung văn bản trong Clipboard.")
            return
        if clip:
            self._set_story_content(clip)

    def _clear_story(self) -> None:
        self._apply_placeholder()
        self.root.focus_set()

    def _open_project_folder(self) -> None:
        if self.current_project_dir and self.current_project_dir.exists():
            os.startfile(str(self.current_project_dir))  # type: ignore[attr-defined]

    # -----------------------------------------------------------------------
    # Login Profile Setup Mode
    # -----------------------------------------------------------------------

    def _toggle_login_browser(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            messagebox.showinfo("Đang chạy", "Quy trình đang chạy. Hãy dùng Chrome đang mở để xử lý.")
            return

        if self.login_thread and self.login_thread.is_alive():
            if self.login_stop_event is not None:
                self.login_stop_event.set()
            self.login_btn.configure(text="Đang đóng Chrome...", state="disabled")
            return

        if main.find_system_chrome_executable() is None and not main.PLAYWRIGHT_AVAILABLE:
            messagebox.showerror(
                "Thiếu Google Chrome và Playwright",
                "Không tìm thấy Google Chrome trên máy và chưa cài Playwright.\n"
                "Hãy cài Google Chrome hoặc chạy: pip install playwright",
            )
            return

        self.login_stop_event = threading.Event()
        self.login_btn.configure(text="Đóng Chrome (sau khi đăng nhập xong)")
        self.start_btn.configure(state="disabled")

        hooks = main.PipelineHooks(
            on_log=lambda msg: self.ui_queue.put(("log", msg)),
        )

        def _login_worker() -> None:
            try:
                assert self.login_stop_event is not None
                main.open_profile_for_login(self.login_stop_event, hooks=hooks)
            except Exception as exc:
                self.ui_queue.put(("log", f"Lỗi mở Chrome đăng nhập: {exc}"))
            finally:
                self.ui_queue.put(("login_closed", None))

        self.login_thread = threading.Thread(target=_login_worker, daemon=True)
        self.login_thread.start()

    # -----------------------------------------------------------------------
    # Job Queue & Pipeline Execution
    # -----------------------------------------------------------------------

    def _make_job_label(self, story: str, custom_label: Optional[str] = None) -> str:
        if custom_label:
            return custom_label
        first_line = " ".join(story.strip().splitlines()[:1]).strip()
        return (first_line[:40] + "...") if len(first_line) > 40 else (first_line or "Truyện mới")

    def _add_job_to_queue(
        self,
        story_text: str,
        video_provider: str,
        label: Optional[str] = None,
        mode: str = "video",
        input_image_path: Optional[Path] = None,
        custom_folder_name: str = "",
    ) -> QueueJob:
        with self.job_lock:
            job = QueueJob(
                job_id=self.next_job_id,
                story_text=story_text.strip(),
                video_provider=video_provider,
                label=self._make_job_label(story_text, label),
                mode=mode,
                input_image_path=input_image_path,
                custom_folder_name=custom_folder_name.strip(),
            )
            self.next_job_id += 1
            self.job_queue.append(job)
        self._refresh_queue_ui()
        return job

    def _refresh_queue_ui(self) -> None:
        with self.job_lock:
            jobs_snapshot = list(self.job_queue)
            pending_count = sum(1 for j in jobs_snapshot if j.status == "Chờ chạy")
        self.queue_title_label.configure(
            text=f"Hàng đợi tự động ({len(jobs_snapshot)} bài | {pending_count} đang chờ)"
        )
        self.queue_listbox.delete(0, "end")
        for job in jobs_snapshot:
            tag = "Ảnh" if job.mode == "image" else ("Flow" if job.video_provider == "flow" else "Grok")
            self.queue_listbox.insert("end", f"#{job.job_id} [{job.status}] [{tag}] {job.label}")

    def _remove_selected_pending_job(self) -> None:
        sel = self.queue_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        with self.job_lock:
            if 0 <= idx < len(self.job_queue) and self.job_queue[idx].status == "Chờ chạy":
                removed = self.job_queue.pop(idx)
                self._append_log(f"Đã xóa bài #{removed.job_id} khỏi hàng đợi.")
            else:
                messagebox.showinfo("Không thể xóa", "Chỉ xóa được các bài đang ở trạng thái 'Chờ chạy'.")
                return
        self._refresh_queue_ui()

    def _open_selected_job_folder(self) -> None:
        sel = self.queue_listbox.curselection()
        target_dir: Optional[Path] = None
        if sel:
            idx = sel[0]
            with self.job_lock:
                if 0 <= idx < len(self.job_queue):
                    target_dir = self.job_queue[idx].project_dir
        if target_dir is None:
            target_dir = self.current_project_dir
        if target_dir and target_dir.exists():
            os.startfile(str(target_dir))  # type: ignore[attr-defined]
        else:
            messagebox.showinfo("Chưa có thư mục", "Bài bạn chọn chưa tạo thư mục kết quả.")

    def _enqueue_current_story(self) -> None:
        if self.login_thread and self.login_thread.is_alive():
            messagebox.showwarning(
                "Hãy đóng Chrome đăng nhập trước",
                "Vui lòng đóng cửa sổ Chrome đăng nhập trước khi chạy quy trình để tránh khóa profile.",
            )
            return

        if not main.PLAYWRIGHT_AVAILABLE:
            messagebox.showerror(
                "Thiếu Playwright",
                "Bạn chưa cài đặt Playwright.\nHãy mở Terminal tại thư mục dự án và chạy:\n  pip install playwright",
            )
            return

        story = self._get_story_content()
        if not story:
            messagebox.showwarning(
                "Chưa có nội dung truyện",
                "Vui lòng dán truyện gốc hoặc chọn file .txt trước khi thêm vào hàng đợi.",
            )
            return

        mode = self.job_mode_var.get()
        if mode == "image" and (self.pasted_image_path is None or not self.pasted_image_path.is_file()):
            messagebox.showwarning(
                "Chưa có ảnh đầu vào",
                "Ở chế độ Làm Ảnh, hãy copy ảnh rồi bấm Ctrl+V (hoặc nút 'Dán ảnh (Ctrl+V)') trước khi thêm.",
            )
            return

        provider = self.video_provider_var.get()
        custom_folder = self.folder_name_var.get().strip()
        if not custom_folder:
            messagebox.showwarning(
                "Chưa đặt tên",
                "Vui lòng nhập Tên thư mục lưu trước khi tạo!",
            )
            self.folder_name_entry.focus_set()
            return
        job = self._add_job_to_queue(
            story,
            provider,
            mode=mode,
            input_image_path=self.pasted_image_path if mode == "image" else None,
            custom_folder_name=custom_folder,
        )
        self._clear_story()
        self.folder_name_var.set("")
        if mode == "image":
            self._clear_pasted_image()
        self._append_log(
            f"Đã thêm bài #{job.job_id} ({job.label}) vào hàng đợi. Bạn có thể dán tiếp bài khác ngay!"
        )
        self._ensure_queue_worker_running()

    def _ensure_queue_worker_running(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            return

        self.queue_stop_requested = False
        self.login_btn.configure(state="disabled")

        def _fetch_next_job() -> Optional[QueueJob]:
            with self.job_lock:
                for job in self.job_queue:
                    if job.status == "Chờ chạy":
                        job.status = "Đang chạy"
                        return job
            return None

        def _fetch_next_job_by_mode(target_mode: str) -> Optional[QueueJob]:
            with self.job_lock:
                for job in self.job_queue:
                    if job.status == "Chờ chạy" and job.mode == target_mode:
                        job.status = "Đang chạy"
                        return job
            return None

        def _on_job_start(job: QueueJob, project_dir: Path) -> None:
            with self.job_lock:
                job.project_dir = project_dir
            self.ui_queue.put(("job_start", job))
            self.ui_queue.put(("project", project_dir))
            self.ui_queue.put(("queue_refresh", None))

        def _on_job_status(job: QueueJob, step_label: str) -> None:
            with self.job_lock:
                job.status = step_label
            self.ui_queue.put(("queue_refresh", None))

        def _on_job_done(job: QueueJob, final_status: str) -> None:
            with self.job_lock:
                job.status = final_status
            self.ui_queue.put(("queue_refresh", None))

        hooks = main.PipelineHooks(
            on_log=lambda msg: self.ui_queue.put(("log", msg)),
            on_step_status=lambda sid, st: self.ui_queue.put(("step", (sid, st))),
            on_pause=self._handle_worker_pause,
        )

        max_parallel = self.max_parallel_var.get()
        enable_onepublish = self.enable_onepublish_var.get()
        pub_user = self.onepublish_user_var.get().strip()
        pub_pass = self.onepublish_pass_var.get()
        if pub_user and pub_pass:
            main.save_onepublish_creds(pub_user, pub_pass)

        def _queue_worker() -> None:
            try:
                main.run_parallel_queue(
                    fetch_next_job=_fetch_next_job,
                    get_job_fields=lambda j: (j.story_text, j.video_provider),
                    on_job_start=_on_job_start,
                    on_job_status=_on_job_status,
                    on_job_done=_on_job_done,
                    max_parallel=max_parallel,
                    hooks=hooks,
                    stop_check=lambda: self.queue_stop_requested,
                    enable_onepublish=enable_onepublish,
                    get_job_image_info=lambda j: (j.mode, j.input_image_path),
                    fetch_next_job_by_mode=_fetch_next_job_by_mode,
                    get_job_folder_name=lambda j: j.custom_folder_name,
                    keep_alive=True,
                )
            except Exception as exc:
                self.ui_queue.put(("log", f"Lỗi không mong muốn trong hàng đợi: {exc}"))
            finally:
                self.ui_queue.put(("finished", None))

        self.worker_thread = threading.Thread(target=_queue_worker, daemon=True)
        self.worker_thread.start()

    def _on_job_project_created(self, job: QueueJob, path: Path) -> None:
        with self.job_lock:
            job.project_dir = path
        self.ui_queue.put(("project", path))
        self.ui_queue.put(("queue_refresh", None))

    def _on_mode_changed(self) -> None:
        if self.job_mode_var.get() == "image":
            self.provider_row.pack_forget()
            if not self.image_input_row.winfo_ismapped():
                self.image_input_row.pack(fill="x")
        else:
            self.image_input_row.pack_forget()
            if not self.provider_row.winfo_ismapped():
                self.provider_row.pack(fill="x")

    def _grab_clipboard_image_to_png(self, out_path: Path) -> Optional[tuple[int, int]]:
        """Save clipboard image (bitmap or copied image file) to out_path; works with or without Pillow."""
        if PIL_AVAILABLE:
            try:
                clip_obj = ImageGrab.grabclipboard()
                pil_img: Optional[Any] = None
                if isinstance(clip_obj, Image.Image):
                    pil_img = clip_obj
                elif isinstance(clip_obj, list):
                    for item in clip_obj:
                        p = Path(str(item))
                        if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
                            pil_img = Image.open(p)
                            break
                if pil_img is not None:
                    pil_img.save(out_path, format="PNG")
                    return (pil_img.width, pil_img.height)
            except Exception:
                pass

        # Fallback: Windows PowerShell .NET Clipboard (no third-party packages required)
        ps_script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            f"$out = '{str(out_path)}'; "
            "if ([System.Windows.Forms.Clipboard]::ContainsImage()) { "
            "  $img = [System.Windows.Forms.Clipboard]::GetImage(); "
            "  $img.Save($out, [System.Drawing.Imaging.ImageFormat]::Png); "
            "  Write-Output \"$($img.Width)x$($img.Height)\"; "
            "} elseif ([System.Windows.Forms.Clipboard]::ContainsFileDropList()) { "
            "  $files = [System.Windows.Forms.Clipboard]::GetFileDropList(); "
            "  foreach ($f in $files) { "
            "    if ($f -match '\\.(png|jpe?g|webp|bmp)$') { "
            "      $bmp = [System.Drawing.Image]::FromFile($f); "
            "      $bmp.Save($out, [System.Drawing.Imaging.ImageFormat]::Png); "
            "      Write-Output \"$($bmp.Width)x$($bmp.Height)\"; "
            "      $bmp.Dispose(); break; "
            "    } "
            "  } "
            "}"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            dims = (proc.stdout or "").strip()
            if out_path.is_file() and "x" in dims:
                w_str, h_str = dims.splitlines()[-1].split("x", 1)
                return (int(w_str), int(h_str))
        except Exception:
            pass
        return None

    def _on_global_ctrl_v(self, _event: tk.Event) -> Optional[str]:
        if self.job_mode_var.get() != "image":
            return None
        # If clipboard has plain text and focus is in story_text, let normal text paste run.
        try:
            clip_text = self.root.clipboard_get()
            if clip_text and clip_text.strip() and self.root.focus_get() is self.story_text:
                return None
        except tk.TclError:
            pass
        cache_dir = main.APP_ROOT / "clipboard_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        out_path = cache_dir / f"clip_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.png"
        dims = self._grab_clipboard_image_to_png(out_path)
        if dims is not None:
            self._apply_pasted_image(out_path, dims)
            return "break"
        return None

    def _apply_pasted_image(self, out_path: Path, dims: tuple[int, int]) -> None:
        self.pasted_image_path = out_path
        self.pasted_image_label.configure(
            text=f"Đã dán ảnh ({dims[0]}x{dims[1]}) — bấm vào ảnh hoặc 'Xem ảnh lớn' để phóng to",
            fg="#166534",
        )
        try:
            if PIL_AVAILABLE:
                with Image.open(out_path) as im:
                    thumb = im.copy()
                    thumb.thumbnail((110, 110))
                    self.pasted_preview_photo = ImageTk.PhotoImage(thumb)
            else:
                photo = tk.PhotoImage(file=str(out_path))
                factor = max(1, photo.width() // 110, photo.height() // 110)
                self.pasted_preview_photo = photo.subsample(factor, factor)
            self.pasted_image_preview.configure(
                image=self.pasted_preview_photo,
                text="",
                width=0,
                height=0,
            )
        except Exception:
            pass
        self._append_log(f"Đã dán ảnh đầu vào từ Clipboard: {out_path.name}")

    def _open_pasted_image_full(self) -> None:
        if self.pasted_image_path is not None and self.pasted_image_path.is_file():
            os.startfile(str(self.pasted_image_path))  # type: ignore[attr-defined]

    def _paste_image_from_clipboard(self) -> None:
        cache_dir = main.APP_ROOT / "clipboard_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        out_path = cache_dir / f"clip_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.png"
        dims = self._grab_clipboard_image_to_png(out_path)
        if dims is None:
            messagebox.showinfo(
                "Clipboard không có ảnh",
                "Clipboard hiện không có hình ảnh. Hãy chuột phải vào ảnh chọn 'Copy image' (hoặc copy file ảnh) rồi bấm Ctrl+V.",
            )
            return
        self._apply_pasted_image(out_path, dims)

    def _clear_pasted_image(self) -> None:
        self.pasted_image_path = None
        self.pasted_preview_photo = None
        self.pasted_image_label.configure(
            text="Copy ảnh rồi bấm Ctrl+V (ảnh sẽ hiện ngay bên trái để kiểm tra)",
            fg=TEXT_SECONDARY,
        )
        self.pasted_image_preview.configure(image="", text="Chưa có\nảnh", width=14, height=6)

    def _save_onepublish_creds(self) -> None:
        user = self.onepublish_user_var.get().strip()
        pw = self.onepublish_pass_var.get()
        if not user or not pw:
            messagebox.showwarning("Thiếu thông tin", "Vui lòng nhập đầy đủ Tên đăng nhập và Mật khẩu TheHub24.")
            return
        saved_path = main.save_onepublish_creds(user, pw)
        self._append_log(f"Đã lưu tài khoản TheHub24 vào {saved_path}")

    def _on_provider_changed(self, provider: Optional[str] = None) -> None:
        step6_lbl = self.step_title_labels.get("step6")
        if step6_lbl is None:
            return
        active = provider or self.video_provider_var.get()
        if active == "flow":
            step6_lbl.configure(text="Bước 6: Tạo 2 video từ 2 ảnh (Google Flow)")
        else:
            step6_lbl.configure(text="Bước 6: Tạo 2 video 10s từ 2 ảnh (Grok)")

    def _handle_worker_pause(self, reason: str, hint: str) -> str:
        """Block worker thread cleanly until the user clicks an action button in the GUI."""
        self.pause_event.clear()
        self.pause_decision = "continue"
        self.ui_queue.put(("pause", (reason, hint)))
        self.pause_event.wait()
        return self.pause_decision

    def _handle_wait_before_close(self, project_dir: Path) -> None:
        """Keep Chrome open after completion until the user clicks Close in the GUI."""
        self.close_browser_event.clear()
        self.ui_queue.put(("wait_close", project_dir))
        self.close_browser_event.wait()

    def _resolve_pause(self, decision: str) -> None:
        self.pause_decision = decision
        self.action_banner.grid_forget()
        if decision == "continue" and self.active_step_id:
            self._set_badge(self.active_step_id, "running")
        self.pause_event.set()

    def _resolve_close_browser(self) -> None:
        self.action_banner.grid_forget()
        self.close_browser_event.set()

    def _reset_run_ui(self, clear_log: bool = True) -> None:
        self.active_step_id = None
        for step_id in self.step_badges:
            self._set_badge(step_id, "pending")
        self.action_banner.grid_forget()
        if clear_log:
            self.log_box.configure(state="normal")
            self.log_box.delete("1.0", "end")
            self.log_box.configure(state="disabled")

    def _set_badge(self, step_id: str, status: str) -> None:
        badge = self.step_badges.get(step_id)
        if badge is None:
            return
        self.step_states[step_id] = status
        if status == "running":
            self.active_step_id = step_id
        text, bg, fg = STATUS_STYLES.get(status, STATUS_STYLES["pending"])
        badge.configure(text=text, bg=bg, fg=fg)

    @staticmethod
    def _is_error_log_line(line: str) -> bool:
        low = (line or "").lower()
        return any(
            kw in low
            for kw in (
                "lỗi",
                "error",
                "cảnh báo",
                "warning",
                "vi phạm",
                "thất bại",
                "hết thời gian",
                "timeout",
                "pause",
                "tạm dừng",
                "không tìm thấy",
                "không thể",
                "không lấy được",
                "chưa đạt",
                "exception",
                "traceback",
                "failed",
            )
        )

    def _append_log(self, line: str) -> None:
        if self.only_errors_log_var.get() and not self._is_error_log_line(line):
            return
        self.log_box.configure(state="normal")
        self.log_box.insert("end", line + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _show_pause_banner(self, reason: str, hint: str) -> None:
        if self.active_step_id and self.step_states.get(self.active_step_id) == "running":
            self._set_badge(self.active_step_id, "paused")
        self.banner_title.configure(text=f"Tạm dừng — Cần thao tác trên Chrome: {reason}")
        self.banner_hint.configure(
            text=hint or "Hãy xử lý trên cửa sổ Chrome đang mở, sau đó chọn hành động bên dưới."
        )
        for child in self.banner_buttons.winfo_children():
            child.destroy()

        tk.Button(
            self.banner_buttons,
            text="Tiếp tục / Thử lại",
            font=("Segoe UI", 9, "bold"),
            fg="#FFFFFF",
            bg=PRIMARY,
            activebackground=PRIMARY_HOVER,
            relief="flat",
            padx=12,
            pady=6,
            cursor="hand2",
            command=lambda: self._resolve_pause("continue"),
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            self.banner_buttons,
            text="Bỏ qua bước",
            font=("Segoe UI", 9, "bold"),
            fg="#FFFFFF",
            bg=ACCENT,
            relief="flat",
            padx=12,
            pady=6,
            cursor="hand2",
            command=lambda: self._resolve_pause("skip"),
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            self.banner_buttons,
            text="Dừng hẳn",
            font=("Segoe UI", 9, "bold"),
            fg="#FFFFFF",
            bg=DANGER,
            relief="flat",
            padx=12,
            pady=6,
            cursor="hand2",
            command=lambda: self._resolve_pause("quit"),
        ).pack(side="left")

        self.action_banner.grid(row=2, column=0, sticky="ew", pady=(0, 10))

    def _show_wait_close_banner(self, project_dir: Path) -> None:
        self.banner_title.configure(text="Đã hoàn tất toàn bộ quy trình!")
        self.banner_hint.configure(
            text=f"Kết quả đã lưu tại: {project_dir}\nBạn có thể kiểm tra trình duyệt trước khi đóng Chrome."
        )
        for child in self.banner_buttons.winfo_children():
            child.destroy()

        tk.Button(
            self.banner_buttons,
            text="Đóng Chrome & Hoàn tất",
            font=("Segoe UI", 9, "bold"),
            fg="#FFFFFF",
            bg=PRIMARY,
            activebackground=PRIMARY_HOVER,
            relief="flat",
            padx=14,
            pady=6,
            cursor="hand2",
            command=self._resolve_close_browser,
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            self.banner_buttons,
            text="Mở thư mục kết quả",
            font=("Segoe UI", 9, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_SUBTLE,
            relief="flat",
            padx=12,
            pady=6,
            cursor="hand2",
            command=self._open_project_folder,
        ).pack(side="left")

        self.action_banner.grid(row=2, column=0, sticky="ew", pady=(0, 10))

    def _poll_events(self) -> None:
        while True:
            try:
                kind, payload = self.ui_queue.get_nowait()
            except queue.Empty:
                break

            if kind == "log":
                self._append_log(str(payload))
            elif kind == "job_start":
                if isinstance(payload, QueueJob):
                    self._reset_run_ui(clear_log=False)
                    self._on_provider_changed(payload.video_provider)
                    self._refresh_queue_ui()
                    self._append_log(f"\n>>> BẮT ĐẦU BÀI #{payload.job_id}: {payload.label} <<<")
            elif kind == "queue_refresh":
                self._refresh_queue_ui()
            elif kind == "step":
                step_id, status = payload  # type: ignore[misc]
                self._set_badge(step_id, status)
            elif kind == "project":
                if isinstance(payload, Path):
                    self.current_project_dir = payload
                    self.project_path_label.configure(text=f"Thư mục xuất: {payload}")
                    self.open_folder_btn.configure(state="normal")
            elif kind == "pause":
                reason, hint = payload  # type: ignore[misc]
                self._show_pause_banner(reason, hint)
            elif kind == "wait_close":
                if isinstance(payload, Path):
                    self._show_wait_close_banner(payload)
            elif kind == "login_closed":
                self.login_btn.configure(text="Mở Chrome đăng nhập tài khoản", state="normal")
                self.start_btn.configure(state="normal")
            elif kind == "finished":
                self.login_btn.configure(state="normal")
                self.action_banner.grid_forget()
                self._refresh_queue_ui()
                self._append_log("=== Đã xử lý xong toàn bộ hàng đợi! ===")

        self.root.after(100, self._poll_events)

    def _on_window_close(self) -> None:
        if self.worker_thread and self.worker_thread.is_alive():
            if not messagebox.askyesno(
                "Đang chạy",
                "Hàng đợi đang chạy. Bạn có muốn dừng và thoát không? (Dữ liệu các bài/bước đã xong vẫn được giữ lại.)",
            ):
                return
            self.queue_stop_requested = True
            self.pause_decision = "quit"
            self.pause_event.set()
            self.close_browser_event.set()

        if self.login_stop_event is not None:
            self.login_stop_event.set()
        self.root.destroy()


def launch_gui() -> None:
    """Start the Story2Video desktop application."""
    main.configure_console_encoding()
    root = tk.Tk()
    Story2VideoApp(root)
    root.mainloop()


if __name__ == "__main__":
    launch_gui()
