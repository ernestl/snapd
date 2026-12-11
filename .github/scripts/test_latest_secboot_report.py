#!/usr/bin/env python3

import importlib.util
import os
import unittest

_PATH = os.path.join(os.path.dirname(__file__), "latest-secboot-report.py")
_SPEC = importlib.util.spec_from_file_location("latest_secboot_report", _PATH)
report = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(report)

NOTIFY_ENV = report.NOTIFY_ENV
WEBHOOK_ENV = report.WEBHOOK_ENV
NotifyError = report.NotifyError
is_true = report.is_true
mattermost_message = report.mattermost_message
notice_kind = report.notice_kind
notify_note = report.notify_note


class NoticeKindTests(unittest.TestCase):
    def test_fourth_success_posts(self):
        self.assertEqual(notice_kind("success", ["success", "success", "success"]), "success")

    def test_fourth_failure_posts(self):
        self.assertEqual(notice_kind("failure", ["failure", "failure", "failure"]), "failure")

    def test_three_in_a_row_stays_quiet(self):
        self.assertIsNone(notice_kind("success", ["success", "success"]))

    def test_longer_streak_stays_quiet(self):
        self.assertIsNone(notice_kind("success", ["success", "success", "success", "success"]))
        self.assertIsNone(notice_kind("failure", ["failure", "failure", "failure", "failure"]))

    def test_other_result_resets(self):
        self.assertIsNone(notice_kind("failure", ["success", "success", "success"]))
        self.assertIsNone(notice_kind("success", ["failure"]))

    def test_cancelled_resets(self):
        self.assertIsNone(notice_kind("success", ["cancelled", "success", "success", "success"]))
        self.assertIsNone(notice_kind("failure", ["cancelled", "failure", "failure", "failure"]))


class NotifyGateTests(unittest.TestCase):
    def test_only_true_enables_notify(self):
        self.assertTrue(is_true("true"))
        self.assertTrue(is_true(" TRUE "))
        self.assertFalse(is_true("false"))
        self.assertFalse(is_true(""))
        self.assertFalse(is_true(None))

    def test_notify_off_does_not_post(self):
        calls = []
        note = notify_note(
            {NOTIFY_ENV: "false", WEBHOOK_ENV: "https://hooks.example/hook"},
            "success",
            ["success", "success", "success"],
            "v1",
            lambda url, message: calls.append((url, message)),
        )
        self.assertIsNone(note)
        self.assertEqual(calls, [])

    def test_missing_webhook_is_recorded(self):
        note = notify_note(
            {NOTIFY_ENV: "true", WEBHOOK_ENV: ""},
            "failure",
            ["failure", "failure", "failure"],
            "v1",
            lambda url, message: None,
        )
        self.assertIn(WEBHOOK_ENV, note)

    def test_fourth_success_posts_run_link(self):
        calls = []
        env = {
            NOTIFY_ENV: "true",
            WEBHOOK_ENV: "https://hooks.example/hook",
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_REPOSITORY": "canonical/snapd",
            "GITHUB_RUN_ID": "99",
        }
        note = notify_note(
            env,
            "success",
            ["success", "success", "success"],
            "v1.2.3",
            lambda url, message: calls.append((url, message)),
        )
        self.assertIsNone(note)
        self.assertEqual(calls[0][0], "https://hooks.example/hook")
        self.assertIn("four successive successful runs", calls[0][1])
        self.assertIn("https://github.com/canonical/snapd/actions/runs/99", calls[0][1])
        self.assertIn("v1.2.3", calls[0][1])

    def test_webhook_error_is_recorded(self):
        def fail(url, message):
            raise NotifyError("HTTP 500")

        note = notify_note(
            {NOTIFY_ENV: "true", WEBHOOK_ENV: "https://hooks.example/hook"},
            "failure",
            ["failure", "failure", "failure"],
            "v1",
            fail,
        )
        self.assertIn("HTTP 500", note)

    def test_message_starts_with_preview_blocker(self):
        text = mattermost_message("failure", "v1", "https://github.com/canonical/snapd/actions/runs/1")
        self.assertTrue(text.startswith("[](mailto:advisory-tracker)"))
        self.assertIn("[Run summary](https://github.com/canonical/snapd/actions/runs/1)", text)


if __name__ == "__main__":
    unittest.main()
