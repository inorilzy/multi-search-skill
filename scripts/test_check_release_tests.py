"""Offline regression contracts for the desktop publication gate."""
import unittest
from pathlib import Path
from unittest.mock import patch

import check_release_tests as gate


SHA = "a" * 40
TAG = "v0.4.3"
SUCCESS = {"status": "completed", "conclusion": "success"}
RUN = dict(SUCCESS, id=13, run_attempt=1, event="push", head_sha=SHA, head_branch=TAG)


def evidence():
    jobs = [dict(SUCCESS, name=name, head_sha=SHA, run_id=13,
                 steps=[dict(SUCCESS, name=step) for step in steps])
            for name, steps in gate.REQUIRED.items()]
    return {"jobs": jobs, "total_count": len(jobs)}


class ReleaseChecks(unittest.TestCase):
    def check(self, *responses, wait_seconds=0):
        with patch.object(gate, "api", side_effect=responses) as api:
            gate.check("org/repo", SHA, TAG, wait_seconds=wait_seconds)
        return [c.args[0] for c in api.call_args_list]

    def test_reuses_exact_sha_push_and_current_attempt_only(self):
        with patch.object(gate.time, "sleep") as sleep:
            calls = self.check({"workflow_runs": [dict(RUN, status="in_progress")]},
                               {"workflow_runs": [RUN]}, evidence(), RUN, {"sha": SHA},
                               wait_seconds=30)
        sleep.assert_called_once_with(15)
        self.assertIn("workflows/test.yml/runs?event=push&head_sha=" + SHA, calls[0])
        self.assertIn("/13/jobs?filter=latest", calls[2])
        self.assertTrue(calls[-1].endswith("commits/" + TAG))

    def test_wrong_or_incomplete_runs_never_fall_back_to_green(self):
        for runs in ([], [dict(RUN, head_sha="b" * 40)], [dict(RUN, event="pull_request")],
                     [dict(RUN, status="queued")], [RUN, dict(RUN, id=14, conclusion="failure")],
                     [dict(RUN, head_branch="main"), dict(RUN, id=10, conclusion="cancelled")]):
            with self.subTest(runs=runs), self.assertRaises(SystemExit):
                self.check({"workflow_runs": runs})

    def test_missing_or_skipped_jobs_and_steps_are_not_successes(self):
        for change in ("missing", "skipped", "wrong_sha", "step", "no_steps", "incomplete", "duplicate"):
            response = evidence()
            row = response["jobs"][0]
            if change == "missing":
                response["jobs"].pop()
                response["total_count"] -= 1
            elif change == "skipped":
                row["conclusion"] = "skipped"
            elif change == "wrong_sha":
                row["head_sha"] = "b" * 40
            elif change == "step":
                row["steps"][0]["conclusion"] = "skipped"
            elif change == "no_steps":
                row.pop("steps")
            elif change == "incomplete":
                response["total_count"] += 1
            else:
                response["jobs"].append(row)
                response["total_count"] += 1
            with self.subTest(change=change), self.assertRaises(SystemExit):
                self.check({"workflow_runs": [RUN]}, response)

    def test_changed_tag_or_rerun_keeps_the_draft(self):
        with self.assertRaises(SystemExit):
            self.check({"workflow_runs": [RUN]}, evidence(), RUN, {"sha": "b" * 40})
        with self.assertRaises(SystemExit):
            self.check({"workflow_runs": [RUN]}, evidence(), dict(RUN, run_attempt=2))

    def test_checks_run_after_build_before_publication_and_track_real_step_names(self):
        workflows = Path(__file__).resolve().parents[1] / ".github/workflows"
        publish = (workflows / "desktop-release.yml").read_text(encoding="utf-8").split("  publish:", 1)[1]
        self.assertIn("needs: build", publish)
        self.assertIn("actions: read", publish)
        self.assertLess(publish.index("scripts/check_release_tests.py"), publish.index("--draft=false"))
        tests = (workflows / "test.yml").read_text(encoding="utf-8")
        self.assertEqual(len(gate.REQUIRED), 17)
        for steps in gate.REQUIRED.values():
            for step in steps:
                self.assertIn("name: " + step + "\n", tests)
