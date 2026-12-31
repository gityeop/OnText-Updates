"""Tests for update_ai_models.py, on copies of the three deprecation pages saved on 2026-12-12, and of
the Google page saved on 2026-12-31, after its tables became HTML."""

import datetime
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

import update_ai_models as updater

HERE = pathlib.Path(__file__).parent
FIXTURES = HERE / "fixtures"
TODAY = datetime.date(2026, 12, 12)
OLD_DEFAULTS = {
    "schema": 1,
    "updated": "2026-01-01",
    "defaults": {"chatgpt": "gpt-5-nano", "claude": "claude-haiku-4-5-20251001", "gemini": "gemini-3.5-flash"},
    "retired": {},
}


def pages():
    return {
        "chatgpt": (FIXTURES / "openai.md").read_text(encoding="utf-8"),
        "claude": (FIXTURES / "anthropic.md").read_text(encoding="utf-8"),
        "gemini": (FIXTURES / "google.md").read_text(encoding="utf-8"),
    }


class BuildTests(unittest.TestCase):
    def test_moves_retired_defaults_to_the_named_replacement(self):
        result = updater.build(OLD_DEFAULTS, pages(), TODAY)
        self.assertEqual(
            result["defaults"],
            {"chatgpt": "gpt-6-luna", "claude": "claude-haiku-4-5-20251001", "gemini": "gemini-3.6-flash"},
        )
        self.assertEqual(result["updated"], "2026-12-12")

    def test_lists_models_past_their_shutdown_date_as_retired(self):
        retired = updater.build(OLD_DEFAULTS, pages(), TODAY)["retired"]
        for model in ["gpt-5-nano", "gpt-5-nano-2025-08-07", "gpt-5-mini", "gpt-5-mini-2025-08-07", "gpt-5",
                      "gpt-5-2025-08-07", "gpt-4-turbo-preview"]:
            self.assertIn(model, retired["chatgpt"])
        for model in ["claude-sonnet-4-5-20250929", "claude-sonnet-4-5", "claude-3-haiku-20240307"]:
            self.assertIn(model, retired["claude"])
        self.assertIn("gemini-3-pro-preview", retired["gemini"])

    def test_leaves_working_models_out_of_the_retired_list(self):
        retired = updater.build(OLD_DEFAULTS, pages(), TODAY)["retired"]
        # Shutdown dates still ahead.
        self.assertNotIn("gpt-5.4-nano", retired["chatgpt"])
        self.assertNotIn("claude-opus-4-5-20251101", retired["claude"])
        # Google routes these to their replacement, so requests still succeed.
        self.assertNotIn("gemini-2.5-pro", retired["gemini"])
        self.assertNotIn("gemini-3.5-flash", retired["gemini"])
        # Other providers' and other kinds of names stay out.
        self.assertNotIn("/v1/edits", retired["chatgpt"])
        self.assertFalse([name for name in retired["gemini"] if not name.startswith("gemini-")])

    def test_moves_a_default_that_is_retiring_before_its_shutdown_date(self):
        result = updater.build(OLD_DEFAULTS, pages(), datetime.date(2026, 12, 10))
        self.assertEqual(result["defaults"]["chatgpt"], "gpt-6-luna")
        self.assertNotIn("gpt-5-nano", result["retired"]["chatgpt"])

    def test_follows_replacements_until_a_model_that_is_not_retiring(self):
        current = json.loads(json.dumps(OLD_DEFAULTS))
        current["defaults"]["chatgpt"] = "gpt-4-0314"  # Its listed replacement, gpt-5, has retired too.
        self.assertEqual(updater.build(current, pages(), TODAY)["defaults"]["chatgpt"], "gpt-6.2-sol")

    def test_is_unchanged_when_run_again(self):
        first = updater.build(OLD_DEFAULTS, pages(), TODAY)
        self.assertEqual(updater.build(first, pages(), datetime.date(2026, 12, 13)), first)

    def test_rejects_a_page_that_no_longer_parses(self):
        for provider in updater.SOURCES:
            broken = pages()
            broken[provider] = "<html><body>Just a moment...</body></html>"
            with self.assertRaisesRegex(updater.UpdateError, provider):
                updater.build(OLD_DEFAULTS, broken, TODAY)

    def test_rejects_a_retiring_default_with_no_replacement(self):
        broken = pages()
        broken["chatgpt"] = broken["chatgpt"].replace("| `gpt-6-luna` ", "| No one-to-one replacement ")
        with self.assertRaisesRegex(updater.UpdateError, "names no replacement"):
            updater.build(OLD_DEFAULTS, broken, TODAY)

    def test_rejects_a_current_file_without_a_default(self):
        current = json.loads(json.dumps(OLD_DEFAULTS))
        current["defaults"]["gemini"] = ""
        with self.assertRaisesRegex(updater.UpdateError, "gemini"):
            updater.build(current, pages(), TODAY)


class GoogleHTMLTests(unittest.TestCase):
    """The Google page with HTML tables (google_html.md)."""

    def setUp(self):
        self.text = (FIXTURES / "google_html.md").read_text(encoding="utf-8")

    def parse(self, today="2026-12-31"):
        return updater.parse_google(self.text, datetime.date.fromisoformat(today))

    def test_reads_the_same_models_as_the_old_layout(self):
        old = updater.parse_google(pages()["gemini"], TODAY)
        self.assertGreater(len(old), 90)
        self.assertEqual(old.keys() - self.parse().keys(), set())

    def test_reads_first_rows_with_th_cells_and_later_rows_with_td_cells(self):
        models = self.parse()
        self.assertEqual(models["gemini-3-pro-preview"], updater.Model(True, True, "gemini-3.1-pro-preview"))
        self.assertEqual(models["gemini-3.1-flash-lite-preview"], updater.Model(True, True, "gemini-3.1-flash-lite"))

    def test_retires_a_model_from_its_shutdown_date_on(self):
        name = "gemini-3.1-flash-tts-preview"  # Shuts down on January 30, 2027.
        replacement = "gemini-3.8-flash-tts"
        self.assertEqual(self.parse("2027-01-29")[name], updater.Model(False, True, replacement))
        self.assertEqual(self.parse("2027-01-30")[name], updater.Model(True, True, replacement))

    def test_keeps_a_model_without_a_shutdown_date(self):
        models = self.parse("2099-01-01")
        self.assertEqual(models["gemini-helium"], updater.Model(False, False, None))
        self.assertEqual(models["gemini-3.1-pro-preview"], updater.Model(False, False, None))
        self.assertEqual(models["gemini-3-flash-preview"], updater.Model(False, False, "gemini-3.6-flash"))

    def test_does_not_retire_a_model_routed_to_its_replacement(self):
        self.assertEqual(self.parse()["gemini-4-argon"], updater.Model(False, True, "gemini-4-carbon"))

    def test_builds_the_same_gemini_result_as_the_old_layout(self):
        new = {**pages(), "gemini": self.text}
        self.assertEqual(updater.build(OLD_DEFAULTS, new, TODAY), updater.build(OLD_DEFAULTS, pages(), TODAY))

    def test_rejects_html_tables_with_too_few_models(self):
        broken = {**pages(), "gemini": self.text[:self.text.index("## Gemini 3 models")]}
        with self.assertRaisesRegex(updater.UpdateError, "gemini: parsed 7 models"):
            updater.build(OLD_DEFAULTS, broken, TODAY)


class ValidateTests(unittest.TestCase):
    def valid(self):
        return updater.build(OLD_DEFAULTS, pages(), TODAY)

    def test_accepts_the_built_result(self):
        updater.validate(self.valid())

    def test_rejects_an_empty_default(self):
        result = self.valid()
        result["defaults"]["claude"] = ""
        with self.assertRaises(updater.UpdateError):
            updater.validate(result)

    def test_rejects_a_default_in_the_retired_list(self):
        result = self.valid()
        result["retired"]["chatgpt"].append("gpt-6-luna")
        with self.assertRaises(updater.UpdateError):
            updater.validate(result)

    def test_rejects_a_default_that_is_not_a_model_name(self):
        result = self.valid()
        result["defaults"]["gemini"] = "None"
        with self.assertRaises(updater.UpdateError):
            updater.validate(result)


class CommandTests(unittest.TestCase):
    def run_updater(self, pages_dir, contents):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "ai-models.json"
            path.write_text(contents, encoding="utf-8")
            done = subprocess.run(
                [sys.executable, str(HERE / "update_ai_models.py"), "--file", str(path),
                 "--pages-dir", str(pages_dir), "--today", "2026-12-12"],
                capture_output=True, text=True,
            )
            return done, path.read_text(encoding="utf-8")

    def test_writes_the_file_when_it_changed(self):
        done, written = self.run_updater(FIXTURES, json.dumps(OLD_DEFAULTS))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(written)["defaults"]["chatgpt"], "gpt-6-luna")

    def test_leaves_the_file_alone_when_a_page_is_missing(self):
        before = json.dumps(OLD_DEFAULTS)
        with tempfile.TemporaryDirectory() as empty:
            done, after = self.run_updater(empty, before)
        self.assertEqual(done.returncode, 1)
        self.assertIn("left unchanged", done.stderr)
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
