"""Unit tests for Story2Video prompt rendering, parsing, and recovery helpers."""

from __future__ import annotations

import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import main
import prompts_config
import gui


class TestPromptsConfig(unittest.TestCase):
    def test_prompt_placeholders_and_safe_rendering(self) -> None:
        tricky_story = "She opened the box containing {keys} and 100% cash.\nThen she ran."
        p1 = prompts_config.render_prompt_1(tricky_story)
        p2 = prompts_config.render_prompt_2(tricky_story)
        p3 = prompts_config.render_prompt_3(tricky_story)

        self.assertIn("[STORY START]\n" + tricky_story + "\n[STORY END]", p1)
        self.assertIn("[STORY START]\n" + tricky_story + "\n[STORY END]", p2)
        self.assertTrue(p3.startswith("Read the complete story below carefully."))
        self.assertTrue(p3.endswith("Remember to leave a blank line between points.\n\n" + tricky_story))
        self.assertNotIn("[ORIGINAL STORY START]", p3)
        self.assertNotIn("[ORIGINAL STORY END]", p3)

        self.assertNotIn("{input_story}", p1)
        self.assertNotIn("{input_story}", p2)
        self.assertNotIn("{rewritten_story}", p3)
        self.assertIn("{input_story}", prompts_config.PROMPT_2)
        self.assertNotIn("{rewritten_story}", prompts_config.PROMPT_2)
        self.assertIn("{rewritten_story}", prompts_config.PROMPT_3)

    def test_prompt_exact_sections_preserved(self) -> None:
        self.assertTrue(prompts_config.PROMPT_1.startswith("Rewrite the English content below"))
        self.assertIn("VIDEO PROMPT 2 (10s)", prompts_config.PROMPT_2)
        self.assertIn("leave one blank line aand then continue", prompts_config.PROMPT_3)
        self.assertTrue(prompts_config.PROMPT_3.endswith("Remember to leave a blank line between points.\n\n{rewritten_story}"))


class TestParsingAndStorage(unittest.TestCase):
    def test_parse_media_prompts_plain_format(self) -> None:
        raw = """
IMAGE PROMPT 1

Ultra-realistic 8K shot of a trembling woman in a dim hallway.

IMAGE PROMPT 2

Same woman standing tall holding an envelope under warm doorway light.

VIDEO PROMPT 1 (10s)

Scene 1 (0–2s) — HOOK: She freezes at the footsteps.
Scene 2 (2–4s) — BUILD-UP: Camera pushes in.

VIDEO PROMPT 2 (10s)

Scene 1 (0–2s) — HOOK: She slides the envelope across the oak table.
Scene 5 (8–10s) — PAYOFF: "You lied to all of them."
"""
        parsed = main.parse_media_prompts(raw)
        self.assertIn("trembling woman", parsed["image_prompt_1"])
        self.assertIn("holding an envelope", parsed["image_prompt_2"])
        self.assertIn("freezes at the footsteps", parsed["video_prompt_1"])
        self.assertIn("You lied to all of them", parsed["video_prompt_2"])

    def test_parse_media_prompts_markdown_and_fences(self) -> None:
        raw = """
### **IMAGE PROMPT 1:**
```text
Prompt one body
with two lines.
```
---
## IMAGE PROMPT 2
**Prompt two body.**

### **VIDEO PROMPT 1 (10s):**
```
Video one body.
```

### **VIDEO PROMPT 2**
Video two body without (10s) label.
"""
        parsed = main.parse_media_prompts(raw)
        self.assertEqual(parsed["image_prompt_1"], "Prompt one body\nwith two lines.")
        self.assertEqual(parsed["image_prompt_2"], "**Prompt two body.**")
        self.assertEqual(parsed["video_prompt_1"], "Video one body.")
        self.assertEqual(parsed["video_prompt_2"], "Video two body without (10s) label.")

    def test_parse_media_prompts_raises_on_missing_section(self) -> None:
        raw = "IMAGE PROMPT 1\nOnly one prompt here."
        with self.assertRaises(ValueError):
            main.parse_media_prompts(raw)

    def test_load_or_parse_media_prompts_writes_4_files(self) -> None:
        raw = """
IMAGE PROMPT 1
Img 1 details

IMAGE PROMPT 2
Img 2 details

VIDEO PROMPT 1 (10s)
Vid 1 details

VIDEO PROMPT 2 (10s)
Vid 2 details
"""
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp)
            parsed = main.load_or_parse_media_prompts(pdir, raw)
            self.assertEqual(parsed["video_prompt_1"], "Vid 1 details")
            self.assertEqual(parsed["video_prompt_2"], "Vid 2 details")
            for name in (
                "image_prompt_1.txt",
                "image_prompt_2.txt",
                "video_prompt_1.txt",
                "video_prompt_2.txt",
            ):
                self.assertTrue((pdir / name).is_file())

    def test_create_project_dir_format_and_collision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            dir1 = main.create_project_dir(base)
            dir2 = main.create_project_dir(base)
            self.assertRegex(dir1.name, r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_Video_1$")
            self.assertRegex(dir2.name, r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_Video_2$")
            self.assertTrue((dir1 / "browser_downloads").is_dir())
            self.assertNotEqual(dir1, dir2)
            self.assertTrue(dir2.is_dir())
            self.assertEqual(main.PROJECTS_DIR.name, "Projects")
            self.assertEqual(main.PROJECTS_IMAGES_DIR.name, "projects_images")

    def test_guess_extension_and_find_newest_media(self) -> None:
        self.assertEqual(main._guess_extension("image/jpeg", "", ".png"), ".jpg")
        self.assertEqual(main._guess_extension("video/webm; codecs=vp9", "", ".mp4"), ".webm")
        self.assertEqual(main._guess_extension("", "render_final.webp", ".png"), ".webp")

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            old_file = folder / "old.png"
            new_file = folder / "new.jpg"
            too_small = folder / "tiny.png"

            old_file.write_bytes(b"x" * 6000)
            new_file.write_bytes(b"y" * 6000)
            too_small.write_bytes(b"z" * 100)

            now = time.time()
            os.utime(old_file, (now - 100, now - 100))
            os.utime(new_file, (now + 10, now + 10))
            os.utime(too_small, (now + 20, now + 20))

            found = main.find_newest_media_file(
                [folder], main.IMAGE_EXTENSIONS, min_mtime=now, min_bytes=4096
            )
            self.assertEqual(found, new_file)


class TestRecoveryAndInput(unittest.TestCase):
    def test_run_step_with_recovery_retry_and_skip_and_quit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp)
            attempts = {"n": 0}

            def flaky() -> str:
                attempts["n"] += 1
                if attempts["n"] == 1:
                    raise RuntimeError("transient error")
                return "ok"

            with patch.object(main, "pause_for_user", return_value="continue"):
                self.assertEqual(main.run_step_with_recovery("test", flaky, pdir), "ok")
                self.assertEqual(attempts["n"], 2)

            with patch.object(main, "pause_for_user", return_value="skip"):
                res = main.run_step_with_recovery(
                    "test-skip", lambda: (_ for _ in ()).throw(RuntimeError("fail")), pdir
                )
                self.assertIsNone(res)

            with patch.object(main, "pause_for_user", return_value="quit"):
                with self.assertRaises(main.UserAbortError):
                    main.run_step_with_recovery(
                        "test-quit", lambda: (_ for _ in ()).throw(RuntimeError("fail")), pdir
                    )

    def test_run_step_with_recovery_manual_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp)
            manual_file = pdir / "image_1.png"

            def fail_once() -> Path:
                raise TimeoutError("timed out")

            def fake_pause(*args, **kwargs) -> str:
                manual_file.write_bytes(b"pngbytes" * 1000)
                return "continue"

            with patch.object(main, "pause_for_user", side_effect=fake_pause):
                result = main.run_step_with_recovery(
                    "test-fallback",
                    fail_once,
                    pdir,
                    manual_fallback=lambda: manual_file if manual_file.is_file() else None,
                )
                self.assertEqual(result, manual_file)

    def test_read_input_story_from_console_and_txt_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            story_file = Path(tmp) / "story.txt"
            story_file.write_text("Line A\n\nLine B", encoding="utf-8")

            with patch("builtins.input", side_effect=[f'"{story_file}"']):
                self.assertEqual(main.read_input_story(), "Line A\n\nLine B")

            with patch("builtins.input", side_effect=["First paragraph", "", "Second paragraph", "END"]):
                self.assertEqual(main.read_input_story(), "First paragraph\n\nSecond paragraph")

    def test_pipeline_hooks_log_and_pause_without_console_input(self) -> None:
        logs: list[str] = []
        paused: list[tuple[str, str]] = []

        def fake_pause(reason: str, hint: str) -> str:
            paused.append((reason, hint))
            return "skip"

        hooks = main.PipelineHooks(
            on_log=logs.append,
            on_pause=fake_pause,
        )
        main._thread_hooks.current = hooks
        try:
            main.log("GUI hook test message")
            decision = main.pause_for_user("Need CAPTCHA", "Solve it in Chrome")
        finally:
            main._thread_hooks.current = None

        self.assertEqual(decision, "skip")
        self.assertEqual(paused, [("Need CAPTCHA", "Solve it in Chrome")])
        self.assertTrue(any("GUI hook test message" in entry for entry in logs))

    def test_gui_initializes_and_renders_states(self) -> None:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        try:
            app = gui.Story2VideoApp(root)
            self.assertEqual(app._get_story_content(), "")
            app._set_story_content("Once upon a time in Seattle.")
            self.assertEqual(app._get_story_content(), "Once upon a time in Seattle.")
            self.assertEqual(app.counter_label.cget("text"), "6 từ | 28 ký tự")
            app._show_pause_banner("Login required", "Sign in on Chrome")
            self.assertEqual(app.action_banner.winfo_manager(), "grid")
            app._resolve_pause("continue")
            self.assertEqual(app.action_banner.winfo_manager(), "")

            job1 = app._add_job_to_queue("Story one text", "grok")
            job2 = app._add_job_to_queue("Story two text", "flow")
            self.assertEqual(len(app.job_queue), 2)
            self.assertEqual(app.queue_listbox.size(), 2)
            self.assertEqual(job1.video_provider, "grok")
            self.assertEqual(job2.video_provider, "flow")
            app.queue_listbox.selection_set(1)
            app._remove_selected_pending_job()
            self.assertEqual(len(app.job_queue), 1)
            self.assertEqual(app.job_queue[0].job_id, job1.job_id)

            app.video_provider_var.set("flow")
            app._on_provider_changed()
            self.assertIn("Google Flow", app.step_title_labels["step6"].cget("text"))
            self.assertEqual(app.max_parallel_var.get(), 3)
            app.max_parallel_var.set(2)
            self.assertEqual(app.max_parallel_var.get(), 2)
            app.video_provider_var.set("grok")
            app._on_provider_changed()
            self.assertIn("Grok", app.step_title_labels["step6"].cget("text"))
        finally:
            root.destroy()

    def test_read_video_provider_cli_choice(self) -> None:
        with patch("builtins.input", return_value="2"):
            self.assertEqual(main.read_video_provider(), "flow")
        with patch("builtins.input", return_value=""):
            self.assertEqual(main.read_video_provider(), "grok")

    def test_looks_like_ai_clarification_detects_questions_not_full_stories(self) -> None:
        clarification = (
            'The provided story, "mẹ chồng nàng dâu", contains only a title, not an actual storyline.\n'
            "Please provide the complete story so I can create exactly 2 prompts."
        )
        self.assertTrue(main.looks_like_ai_clarification(clarification))
        self.assertTrue(main.looks_like_ai_clarification("Would you like me to expand the plot first?"))
        self.assertFalse(
            main.looks_like_ai_clarification(
                "IMAGE PROMPT 1\nA dramatic 8K wide shot of a trembling woman.\n\n"
                "IMAGE PROMPT 2\nShe holds the envelope steady.\n" * 5
            )
        )

    def test_coop_sleep_prevents_reentrant_tick(self) -> None:
        calls = {"n": 0}

        def tick() -> None:
            calls["n"] += 1
            # Calling _coop_sleep inside tick must not recurse into tick again.
            main._coop_sleep(0.0)

        hooks = main.PipelineHooks(coop_tick=tick)
        main._thread_hooks.current = hooks
        try:
            main._coop_sleep(0.0)
        finally:
            main._thread_hooks.current = None
        self.assertEqual(calls["n"], 1)

    def test_find_system_chrome_executable_returns_existing_path_or_none(self) -> None:
        chrome_path = main.find_system_chrome_executable()
        if chrome_path is not None:
            self.assertTrue(chrome_path.is_file())
            self.assertEqual(chrome_path.name.lower(), "chrome.exe")

    def test_extract_latest_chatgpt_reply_passes_anchors_and_normalizes(self) -> None:
        captured: dict[str, object] = {}

        class FakePage:
            def evaluate(self, script: str, arg: object = None) -> str:
                captured["script"] = script
                captured["arg"] = arg
                return "Line 1\r\n\r\n\r\n\r\nLine 2  "

        prompt = "Rewrite the English content below...\n\n[STORY START]\nCat\n[STORY END]"
        reply = main._extract_latest_chatgpt_reply(FakePage(), prompt)
        self.assertEqual(reply, "Line 1\n\nLine 2")
        self.assertEqual(
            captured["arg"],
            {"head": "Rewrite the English content below...", "tail": "[STORY END]"},
        )

    def test_sanitize_extracted_reply_rejects_thinking_and_prompt_echo(self) -> None:
        self.assertEqual(main._sanitize_extracted_reply("Thinking"), "")
        self.assertEqual(main._sanitize_extracted_reply("...Thinking…"), "")
        self.assertEqual(main._sanitize_extracted_reply("VIDEO PROMPT 2 (10s)…ThinkingThinking"), "")
        self.assertEqual(
            main._sanitize_extracted_reply(
                "[STORY START]\nhello\n[STORY END]\nCreate EXACTLY 2 IMAGE PROMPTS and 2 VIDEO PROMPTS"
            ),
            "",
        )
        self.assertEqual(
            main._sanitize_extracted_reply("The rain fell softly over the porch."),
            "The rain fell softly over the porch.",
        )

    def test_parse_media_prompts_numbered_and_subtitled_headers(self) -> None:
        raw = """
### **1. IMAGE PROMPT 1 — Fear in the Hallway:**
Shot 1 text.

2. IMAGE PROMPT 2 (Turning Point)
Shot 2 text.

**3. VIDEO PROMPT 1 (10s) - Hook:**
Video 1 text.

4) VIDEO PROMPT 2 (10s)
Video 2 text.
"""
        parsed = main.parse_media_prompts(raw)
        self.assertEqual(parsed["image_prompt_1"], "Shot 1 text.")
        self.assertEqual(parsed["image_prompt_2"], "Shot 2 text.")
        self.assertEqual(parsed["video_prompt_1"], "Video 1 text.")
        self.assertEqual(parsed["video_prompt_2"], "Video 2 text.")

    def test_prepare_onepublish_story_strips_part_lines_and_formats_chapters(self) -> None:
        ch1_words = " ".join(["word"] * 3050)
        ch2_words = " ".join(["story"] * 3100)
        raw = (
            "**The Hidden Will**\n\n"
            "Part 1 - Opening\n"
            "Chapter 1: The Silence\n"
            f"{ch1_words}\n\n"
            "Part 2\n"
            "## Chapter 2 - The Truth\n"
            f"{ch2_words}\n"
        )
        parsed = main.prepare_onepublish_story(raw)
        self.assertEqual(parsed["title"], "The Hidden Will")
        self.assertEqual(parsed["ch1_heading"], "Chapter 1 - The Hidden Will 123")
        self.assertEqual(parsed["ch2_heading"], "Chapter 2 - The Hidden Will 123")
        self.assertNotIn("Part 1", parsed["ch1_body"])
        self.assertNotIn("Part 2", parsed["ch1_body"])
        self.assertNotIn("Part 2", parsed["ch2_body"])
        self.assertEqual(parsed["ch1_words"], 3050)
        self.assertEqual(parsed["ch2_words"], 3100)

        ok, w1, w2 = main.validate_chapters_min_words(raw, min_words=3001)
        self.assertTrue(ok)
        self.assertEqual((w1, w2), (3050, 3100))

    def test_validate_chapters_min_words_detects_short_chapters(self) -> None:
        raw = "My Story\n\nChapter 1\nshort text here.\n\nChapter 2\nanother short text."
        ok, w1, w2 = main.validate_chapters_min_words(raw, min_words=3001)
        self.assertFalse(ok)
        self.assertLess(w1, 10)
        self.assertLess(w2, 10)

    def test_generate_random_slug_and_onepublish_creds_roundtrip(self) -> None:
        slug = main.generate_random_slug(4)
        self.assertEqual(len(slug), 4)
        self.assertTrue(slug.isalpha() and slug.islower())

        with tempfile.TemporaryDirectory() as tmp:
            creds_file = Path(tmp) / "onepublish_creds.json"
            main.save_onepublish_creds("tester", "secret_pw", creds_file=creds_file)
            user, pw = main.load_onepublish_creds(creds_file=creds_file)
            self.assertEqual((user, pw), ("tester", "secret_pw"))

    def test_create_image_project_dir_increments_hinh_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            d1 = main.create_image_project_dir(base_projects_dir=base)
            d2 = main.create_image_project_dir(base_projects_dir=base)
            self.assertTrue(d1.name.endswith("_Hinh_1"))
            self.assertTrue(d2.name.endswith("_Hinh_2"))
            self.assertTrue((d1 / "browser_downloads").is_dir())
            self.assertTrue((d2 / "browser_downloads").is_dir())

    def test_create_project_dir_with_custom_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            d1 = main.create_project_dir(base_projects_dir=base, custom_name="a")
            d2 = main.create_project_dir(base_projects_dir=base, custom_name="a")
            self.assertRegex(d1.name, r"^\d{4}-\d{2}-\d{2}_a$")
            self.assertRegex(d2.name, r"^\d{4}-\d{2}-\d{2}_a_2$")

    def test_save_video_and_image_stems(self) -> None:
        self.assertEqual(main.SAVE_VIDEO_DIR.name, "SaveVideo")
        self.assertEqual(main.SAVE_IMAGE_DIR.name, "SaveImage")
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            s1 = main.build_media_output_stem(out_dir, "a", "2026-12-02_a", 1)
            s2 = main.build_media_output_stem(out_dir, "a", "2026-12-02_a", 2)
            self.assertEqual(s1.name, "a_1")
            self.assertEqual(s2.name, "a_2")
            (out_dir / "a_1.mp4").write_bytes(b"test")
            s1_dup = main.build_media_output_stem(out_dir, "a", "2026-12-02_a", 1)
            self.assertEqual(s1_dup.name, "a_1_2")

    def test_append_onepublish_note_appends_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            note_file = Path(tmp) / "note.txt"
            main.append_onepublish_note("https://stories.vongtronluonggiac.com/stories/abcd", "a", note_file=note_file)
            main.append_onepublish_note("https://stories.vongtronluonggiac.com/stories/efgh", "b", note_file=note_file)
            lines = note_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(
                lines,
                [
                    "https://stories.vongtronluonggiac.com/stories/abcd - a",
                    "https://stories.vongtronluonggiac.com/stories/efgh - b",
                ],
            )

    def test_paste_featured_image_onepublish_retries_on_error(self) -> None:
        from unittest.mock import MagicMock, patch

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp)
            img = pdir / "image_1.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\nfake")

            fake_page = MagicMock()
            fake_fc = MagicMock()
            fake_fc_cm = MagicMock()
            fake_fc_cm.__enter__.return_value = MagicMock(value=fake_fc)
            fake_fc_cm.__exit__.return_value = False
            fake_page.expect_file_chooser.return_value = fake_fc_cm

            upload_btn = MagicMock()
            choose_btn = MagicMock()
            use_btn = MagicMock()
            use_btn.is_enabled.return_value = True

            # Call sequence for find_first_visible across attempts:
            # Attempt 1: upload_btn(None), choose_btn, upload_btn, cancel_btn (on error)
            # Attempt 2: upload_btn(None), choose_btn, upload_btn, use_btn, upload_btn(None -> modal closed)
            visible_seq = iter(
                [
                    None,
                    choose_btn,
                    upload_btn,
                    MagicMock(),  # cancel_btn on error
                    None,
                    choose_btn,
                    upload_btn,
                    use_btn,
                    None,  # modal closed check
                ]
            )
            states = iter(
                [
                    {"hasPreview": False, "hasError": True},
                    {"hasPreview": False, "hasError": False},
                    {"hasPreview": True, "hasError": False},
                    {"hasPreview": True, "hasError": False},
                ]
            )

            with (
                patch.object(main, "find_first_visible", side_effect=lambda *_a, **_kw: next(visible_seq, None)),
                patch.object(main, "_inspect_onepublish_featured_image_state", side_effect=lambda _p: next(states)),
                patch.object(main.time, "sleep", return_value=None),
            ):
                ok = main._paste_featured_image_onepublish(fake_page, img, pdir, max_attempts=3)

            self.assertTrue(ok)
            self.assertEqual(fake_fc.set_files.call_count, 2)
            use_btn.click.assert_called_once()

    def test_onepublish_stops_before_draft_if_featured_image_fails(self) -> None:
        from unittest.mock import MagicMock, patch

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp)
            img = pdir / "image_1.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
            parsed = {
                "title": "Test Title",
                "ch1_heading": "Ch 1",
                "ch1_body": "Body 1",
                "ch2_heading": "Ch 2",
                "ch2_body": "Body 2",
            }
            draft_mock = MagicMock()

            with (
                patch.object(main, "_paste_featured_image_onepublish", return_value=False),
                patch.object(main, "_fill_onepublish_draft_editor", draft_mock),
            ):
                with self.assertRaises(RuntimeError):
                    main._onepublish_fill_rest_and_slug(MagicMock(), parsed, img, pdir)

            draft_mock.assert_not_called()

    def test_fix_prompt_via_chatgpt_with_retry_opens_fresh_tab_on_timeout(self) -> None:
        from unittest.mock import MagicMock, patch

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp)
            tab1 = MagicMock()
            tab1.is_closed.return_value = False
            tab2 = MagicMock()
            tab2.is_closed.return_value = False
            ctx = MagicMock()
            ctx.new_page.side_effect = [tab1, tab2]

            calls: list[tuple[object, int]] = []

            def fake_send(page, prompt_text, step_name, project_dir, timeout_seconds=600):
                calls.append((page, timeout_seconds))
                if len(calls) == 1:
                    raise TimeoutError("timed out")
                return "  fixed clean prompt  "

            with patch.object(main, "send_chatgpt_prompt_and_wait", side_effect=fake_send):
                res = main._fix_prompt_via_chatgpt_with_retry(
                    context=ctx,
                    prompt_text="old prompt",
                    step_name="Sửa Video Prompt 2",
                    project_dir=pdir,
                    timeout_seconds=300,
                )

            self.assertEqual(res, "fixed clean prompt")
            self.assertEqual(calls, [(tab1, 300), (tab2, 300)])
            tab1.close.assert_called_once()
            tab2.close.assert_called_once()

    def test_looks_like_failed_image_reply_detects_no_image_produced(self) -> None:
        reply = (
            "The image generation did not complete. No image was produced.\n\n"
            "Your prompt is complete, and no reference image is necessary because this is the master image."
        )
        self.assertTrue(main.looks_like_failed_image_reply(reply))
        self.assertTrue(
            main.looks_like_failed_image_reply(
                "Please upload the reference image so I can preserve the exact character identities."
            )
        )
        self.assertFalse(main.looks_like_failed_image_reply("Chapter 1.\nShe opened the door slowly."))

    def test_build_final_video_path_avoids_collision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            p1 = main.build_final_video_path(out_dir, "my story", "2026-12-07_my_story")
            self.assertEqual(p1.name, "my story.mp4")
            p1.write_bytes(b"video")
            p2 = main.build_final_video_path(out_dir, "my story", "2026-12-07_my_story")
            self.assertEqual(p2.name, "my story_2.mp4")

    def test_format_rewritten_story_for_file_appends_footer_with_two_blank_lines(self) -> None:
        raw = "She walked into the room."
        formatted = main.format_rewritten_story_for_file(raw)
        self.assertTrue(formatted.startswith(raw + "\n\n\nThank you for your understanding and support!"))
        self.assertIn("𝐚 𝐥𝐢𝐧𝐞 𝐨𝐟 𝐛𝐥𝐮𝐞 𝐭𝐞𝐱𝐭—𝐭𝐚𝐩 𝐢𝐭", formatted)


if __name__ == "__main__":
    unittest.main()
