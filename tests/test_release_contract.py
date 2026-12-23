"""Offline regression tests for release contract hardening (audit findings 1–5)."""
from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
TESTS_DIR = ROOT / "tests"
for _dir in (SCRIPTS_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

import build_cli_release as cli_release  # noqa: E402
import build_inputs  # noqa: E402
import prepare_desktop_release as prep  # noqa: E402
from test_release_workflows import (  # noqa: E402
    DESKTOP_RELEASE_WF,
    RELEASE_WF,
    SIGN_SECRETS,
    _make_synthetic_repo,
    _parse_workflow,
)

MARKER_CERT = "SYNTHETIC-CERT-MARKER-DO-NOT-LEAK"
MARKER_PASS = "SYNTHETIC-PASS-MARKER-DO-NOT-LEAK"
MARKER_TS = "https://timestamp.invalid/synthetic"
SYNTHETIC_SIGN_ENV = {
    "WINDOWS_SIGN_CERT_BASE64": MARKER_CERT,
    "WINDOWS_SIGN_CERT_PASSWORD": MARKER_PASS,
    "WINDOWS_SIGN_TIMESTAMP_URL": MARKER_TS,
    "WINDOWS_SIGN_REQUIRED": "1",
    "WINDOWS_SIGN_CERT_CONFIGURED": "true",
    "WINDOWS_SIGN_PASSWORD_CONFIGURED": "true",
    "MULTI_SEARCH_SIGN_SCRIPT": "/tmp/synthetic-sign.py",
    "UV_CACHE_DIR": "/tmp/synthetic-uv-cache",
    "PATH": "/usr/bin:/bin",
}


def _assert_no_signing_env(test: unittest.TestCase, env: dict | None, label: str) -> None:
    test.assertIsNotNone(env, f"{label} must pass explicit filtered env")
    leaked = [
        key for key in env
        if key.startswith("WINDOWS_SIGN_") or key == "MULTI_SEARCH_SIGN_SCRIPT"
    ]
    test.assertEqual(leaked, [], f"{label} leaked signing env vars: {leaked}")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class SignatureReportContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        _make_synthetic_repo(self.root, "0.4.3")
        installer = self.root / "desktop/src-tauri/target/release/bundle/nsis/Multi Search_0.4.3_x64-setup.exe"
        installer.parent.mkdir(parents=True)
        installer.write_bytes(b"MZ-synthetic-installer")
        launcher = self.root / "desktop/src-tauri/resources/cli-bundle/bin/multi-search.exe"
        launcher.write_bytes(b"MZ-synthetic-launcher")
        ok = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", "")
        self.staging = prep.stage_release_artifacts(
            "windows", "0.4.3", root=self.root, require_signature=True, runner=ok, signtool="signtool"
        )
        self.report_path = self.staging / prep.SIGNATURE_REPORT_NAME
        self.valid_report = json.loads(self.report_path.read_text(encoding="utf-8"))

    def _write_report(self, report: dict) -> None:
        self.report_path.write_text(json.dumps(report), encoding="utf-8")

    def test_rejects_missing_or_wrongly_typed_fields_and_downgrade(self):
        # Missing required / verified / status / tool / version / files
        for field in ("required", "verified", "status", "tool", "version", "files"):
            bad = copy.deepcopy(self.valid_report)
            bad.pop(field)
            self._write_report(bad)
            with self.subTest(missing=field), self.assertRaises(SystemExit):
                prep.verify_staged_artifacts("windows", root=self.root, version="0.4.3", require_signature=True)

        # Wrong types (schema bool, required string, verified int, returncode bool)
        mutations = [
            ("schema_bool", lambda r: r.__setitem__("schema", True)),
            ("required_str", lambda r: r.__setitem__("required", "true")),
            ("verified_int", lambda r: r.__setitem__("verified", 1)),
            ("wrong_version", lambda r: r.__setitem__("version", "0.4.2")),
            ("wrong_tool", lambda r: r.__setitem__("tool", "other")),
            ("bad_status", lambda r: r.__setitem__("status", "skipped_unsigned")),
            ("unsigned_downgrade", lambda r: r.update({"required": False, "verified": False, "status": "skipped_unsigned", "tool": None, "files": []})),
            ("missing_launcher", lambda r: r.__setitem__("files", [e for e in r["files"] if e["role"] != "cli_launcher"])),
            ("wrong_launcher_name", lambda r: [e.__setitem__("file", "other.exe") for e in r["files"] if e["role"] == "cli_launcher"]),
            ("extra_launcher", lambda r: r["files"].append(copy.deepcopy(r["files"][1]))),
            ("nonzero_rc", lambda r: r["files"][0].__setitem__("returncode", 1)),
            ("bool_rc", lambda r: r["files"][0].__setitem__("returncode", False)),
            ("entry_unverified", lambda r: r["files"][0].__setitem__("verified", False)),
            ("bad_sha_len", lambda r: r["files"][0].__setitem__("sha256", "abcd")),
            ("installer_sha_mismatch", lambda r: r["files"][0].__setitem__("sha256", "0" * 64)),
            ("unknown_role", lambda r: r["files"].append({"role": "other", "file": "x.exe", "sha256": "0" * 64, "returncode": 0, "verified": True})),
            ("extra_installer", lambda r: r["files"].append({"role": "installer", "file": "extra.exe", "sha256": "0" * 64, "returncode": 0, "verified": True})),
            ("duplicate_installer", lambda r: r["files"].append(copy.deepcopy(r["files"][0]))),
        ]
        for name, mutate in mutations:
            bad = copy.deepcopy(self.valid_report)
            mutate(bad)
            self._write_report(bad)
            with self.subTest(case=name), self.assertRaises(SystemExit):
                prep.verify_staged_artifacts("windows", root=self.root, version="0.4.3", require_signature=True)

        # Unsigned report with tampered inconsistent fields must fail even when require_signature=False.
        for bad_unsigned in (
            {"schema": 1, "target": "windows", "version": "0.4.3", "required": False, "verified": True, "status": "verified", "tool": "signtool verify /pa", "files": []},
            {"schema": 1, "target": "windows", "version": "0.4.3", "required": False, "verified": False, "status": "verified", "tool": None, "files": []},
            {"schema": 1, "target": "windows", "version": "0.4.3", "required": False, "verified": False, "status": "skipped_unsigned", "tool": "signtool verify /pa", "files": []},
            {"schema": 1, "target": "windows", "version": "0.4.3", "required": False, "verified": False, "status": "skipped_unsigned", "tool": None, "files": [{"role": "installer"}]},
            copy.deepcopy(self.valid_report),
        ):
            self._write_report(bad_unsigned)
            with self.subTest(unsigned=bad_unsigned), self.assertRaises(SystemExit):
                prep.verify_staged_artifacts("windows", root=self.root, version="0.4.3", require_signature=False)

    def test_resolve_windows_signature_requirement_flags(self):
        self.assertTrue(
            prep.resolve_windows_signature_requirement(
                {"WINDOWS_SIGN_CERT_CONFIGURED": "true", "WINDOWS_SIGN_PASSWORD_CONFIGURED": "false"}
            )
        )
        self.assertFalse(
            prep.resolve_windows_signature_requirement(
                {"WINDOWS_SIGN_CERT_CONFIGURED": "false", "WINDOWS_SIGN_PASSWORD_CONFIGURED": "false"}
            )
        )
        for bad_env in (
            {},
            {"WINDOWS_SIGN_CERT_CONFIGURED": ""},
            {"WINDOWS_SIGN_CERT_CONFIGURED": "1"},
            {"WINDOWS_SIGN_CERT_CONFIGURED": "True"},
            {"WINDOWS_SIGN_CERT_CONFIGURED": "false", "WINDOWS_SIGN_PASSWORD_CONFIGURED": "true"},
            {"WINDOWS_SIGN_CERT_CONFIGURED": "true", "WINDOWS_SIGN_PASSWORD_CONFIGURED": "maybe"},
            {"WINDOWS_SIGN_PASSWORD_CONFIGURED": "true"},
        ):
            with self.subTest(env=bad_env), self.assertRaises(SystemExit):
                prep.resolve_windows_signature_requirement(bad_env)

    def test_publish_refuses_missing_version_or_unsigned_downgrade(self):
        with self.assertRaises(SystemExit):
            prep.verify_staged_artifacts("windows", root=self.root, version=None, require_signature=True)


class DraftProtectionAndRerunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        _make_synthetic_repo(self.root, "0.4.3")
        installer = self.root / "desktop/src-tauri/target/release/bundle/nsis/Multi Search_0.4.3_x64-setup.exe"
        installer.parent.mkdir(parents=True)
        installer.write_bytes(b"MZ-synthetic-installer")
        launcher = self.root / "desktop/src-tauri/resources/cli-bundle/bin/multi-search.exe"
        launcher.write_bytes(b"MZ-synthetic-launcher")
        dmg = self.root / "dist/Multi.Search_0.4.3_aarch64.dmg"
        dmg.parent.mkdir(parents=True, exist_ok=True)
        dmg.write_bytes(b"synthetic-dmg")
        deb = self.root / "desktop/src-tauri/target/release/bundle/deb/Multi Search_0.4.3_amd64.deb"
        deb.parent.mkdir(parents=True)
        deb.write_bytes(b"synthetic-deb")
        appimage = self.root / "desktop/src-tauri/target/release/bundle/appimage/Multi Search_0.4.3_amd64.AppImage"
        appimage.parent.mkdir(parents=True)
        appimage.write_bytes(b"synthetic-appimage")
        notes = self.root / "docs/desktop-release-0.4.3.md"
        notes.parent.mkdir(parents=True, exist_ok=True)
        notes.write_text("# 0.4.3\n", encoding="utf-8")

        ok = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", "")
        prep.stage_release_artifacts("macos", "0.4.3", root=self.root)
        prep.stage_release_artifacts(
            "windows", "0.4.3", root=self.root, require_signature=True, runner=ok, signtool="signtool"
        )
        prep.stage_release_artifacts("linux", "0.4.3", root=self.root)

    def test_prepare_draft_release_handles_reuse_published_and_errors(self):
        calls: list[list[str]] = []

        def not_found_runner(cmd, **kw):
            calls.append(list(cmd))
            if cmd[:3] == ["gh", "release", "view"]:
                return subprocess.CompletedProcess(cmd, 1, "", "release not found")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        prep.prepare_draft_release("0.4.3", root=self.root, runner=not_found_runner)
        self.assertEqual(calls[1][:4], ["gh", "release", "create", "v0.4.3"])
        self.assertIn("--verify-tag", calls[1])
        self.assertIn("--draft", calls[1])

        calls.clear()

        def draft_runner(cmd, **kw):
            calls.append(list(cmd))
            return subprocess.CompletedProcess(
                cmd, 0, json.dumps({"tagName": "v0.4.3", "isDraft": True}), ""
            )

        prep.prepare_draft_release("0.4.3", root=self.root, runner=draft_runner)
        self.assertEqual(len(calls), 1)

        for label, proc in (
            ("published", subprocess.CompletedProcess([], 0, json.dumps({"tagName": "v0.4.3", "isDraft": False}), "")),
            ("string_draft", subprocess.CompletedProcess([], 0, json.dumps({"tagName": "v0.4.3", "isDraft": "true"}), "")),
            ("wrong_tag", subprocess.CompletedProcess([], 0, json.dumps({"tagName": "v0.4.2", "isDraft": True}), "")),
            ("bad_json", subprocess.CompletedProcess([], 0, "{not-json", "")),
            ("api_error", subprocess.CompletedProcess([], 1, "", "HTTP 502 Bad Gateway")),
        ):
            called_create = []

            def bad_runner(cmd, **kw):
                if cmd[:3] == ["gh", "release", "create"]:
                    called_create.append(cmd)
                return proc

            with self.subTest(case=label), self.assertRaises(SystemExit):
                prep.prepare_draft_release("0.4.3", root=self.root, runner=bad_runner)
            self.assertEqual(called_create, [])

    def test_publish_stops_if_release_becomes_published_mid_upload(self):
        uploaded: dict[str, str] = {}
        view_count = 0
        calls: list[list[str]] = []

        def runner(cmd, **kw):
            nonlocal view_count
            calls.append(list(cmd))
            if cmd[:3] == ["gh", "release", "view"]:
                view_count += 1
                # Initial check (1) and macOS check (2) see draft; Windows check (3) sees published.
                is_draft = view_count <= 2
                payload = {
                    "tagName": "v0.4.3",
                    "isDraft": is_draft,
                    "assets": [{"name": k, "digest": v} for k, v in uploaded.items()],
                }
                return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")
            if cmd[:3] == ["gh", "release", "upload"]:
                self.assertNotIn("--clobber", cmd)
                for item in cmd[4:]:
                    path = Path(item)
                    uploaded[path.name] = f"sha256:{_sha256_file(path)}"
                return subprocess.CompletedProcess(cmd, 0, "", "")
            raise AssertionError(f"unexpected command: {cmd}")

        with self.assertRaisesRegex(SystemExit, "non-draft"):
            prep.publish_release("0.4.3", root=self.root, require_windows_signature=True, runner=runner)
        upload_calls = [c for c in calls if c[:3] == ["gh", "release", "upload"]]
        self.assertEqual(len(upload_calls), 1)
        self.assertFalse(any(c[:3] == ["gh", "release", "edit"] for c in calls))

    def test_publish_stops_if_view_fails_before_edit(self):
        uploaded: dict[str, str] = {}
        view_count = 0
        calls: list[list[str]] = []

        def runner(cmd, **kw):
            nonlocal view_count
            calls.append(list(cmd))
            if cmd[:3] == ["gh", "release", "view"]:
                view_count += 1
                if view_count == 5:
                    return subprocess.CompletedProcess(cmd, 1, "", "network timeout")
                payload = {
                    "tagName": "v0.4.3",
                    "isDraft": True,
                    "assets": [{"name": k, "digest": v} for k, v in uploaded.items()],
                }
                return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")
            if cmd[:3] == ["gh", "release", "upload"]:
                for item in cmd[4:]:
                    path = Path(item)
                    uploaded[path.name] = f"sha256:{_sha256_file(path)}"
                return subprocess.CompletedProcess(cmd, 0, "", "")
            raise AssertionError(f"unexpected command: {cmd}")

        with self.assertRaisesRegex(SystemExit, "failed to inspect"):
            prep.publish_release("0.4.3", root=self.root, require_windows_signature=True, runner=runner)
        self.assertFalse(any(c[:3] == ["gh", "release", "edit"] for c in calls))

    def test_publish_rerun_skips_identical_assets_and_refuses_conflicts(self):
        macos_dmg = self.root / "dist/release-assets/macos/Multi.Search_0.4.3_aarch64.dmg"
        macos_sums = self.root / "dist/release-assets/macos/SHA256SUMS-macos.txt"
        uploaded: dict[str, str | None] = {
            macos_dmg.name: f"sha256:{_sha256_file(macos_dmg)}",
            macos_sums.name: f"sha256:{_sha256_file(macos_sums)}",
        }
        calls: list[list[str]] = []

        def rerun_runner(cmd, **kw):
            calls.append(list(cmd))
            if cmd[:3] == ["gh", "release", "view"]:
                payload = {
                    "tagName": "v0.4.3",
                    "isDraft": True,
                    "assets": [{"name": k, "digest": v} for k, v in uploaded.items()],
                }
                return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")
            if cmd[:3] == ["gh", "release", "upload"]:
                self.assertNotIn("--clobber", cmd)
                for item in cmd[4:]:
                    path = Path(item)
                    uploaded[path.name] = f"sha256:{_sha256_file(path)}"
            return subprocess.CompletedProcess(cmd, 0, "", "")

        prep.publish_release("0.4.3", root=self.root, require_windows_signature=True, runner=rerun_runner)
        upload_calls = [c for c in calls if c[:3] == ["gh", "release", "upload"]]
        self.assertEqual(len(upload_calls), 2, "identical macOS assets should be skipped on rerun")
        self.assertFalse(any(macos_dmg.name in arg for c in upload_calls for arg in c[4:]))
        self.assertEqual([c for c in calls if c[:3] == ["gh", "release", "edit"]], [["gh", "release", "edit", "v0.4.3", "--draft=false"]])

        # Conflicting digest or missing digest must refuse before any upload.
        for bad_digest in ("sha256:" + "0" * 64, None):
            conflict_calls: list[list[str]] = []

            def conflict_runner(cmd, **kw):
                conflict_calls.append(list(cmd))
                payload = {
                    "tagName": "v0.4.3",
                    "isDraft": True,
                    "assets": [{"name": macos_dmg.name, "digest": bad_digest}],
                }
                return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")

            with self.subTest(digest=bad_digest), self.assertRaisesRegex(SystemExit, "refusing to overwrite"):
                prep.publish_release("0.4.3", root=self.root, require_windows_signature=True, runner=conflict_runner)
            self.assertFalse(any(c[:3] in (["gh", "release", "upload"], ["gh", "release", "edit"]) for c in conflict_calls))


class TagRefAndWorkflowHardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        _make_synthetic_repo(self.root, "0.4.3")

    def test_release_tag_requires_tag_ref_type(self):
        for bad_env in (
            {"RELEASE_TAG": "v0.4.3"},
            {"RELEASE_TAG": "v0.4.3", "RELEASE_REF_TYPE": ""},
            {"RELEASE_TAG": "v0.4.3", "RELEASE_REF_TYPE": "branch"},
            {"RELEASE_TAG": "v0.4.3", "RELEASE_REF_TYPE": "Tag"},
            {"RELEASE_VERSION": "0.4.3", "RELEASE_REF_TYPE": "branch"},
        ):
            with self.subTest(env=bad_env), self.assertRaisesRegex(SystemExit, "RELEASE_REF_TYPE"):
                prep.resolve_release_version(bad_env, root=self.root)
        self.assertEqual(
            prep.resolve_release_version({"RELEASE_TAG": "v0.4.3", "RELEASE_REF_TYPE": "tag"}, root=self.root),
            "0.4.3",
        )

    def test_workflows_enforce_tag_ref_boolean_locate_and_split_cargo_build(self):
        desktop_text = DESKTOP_RELEASE_WF.read_text(encoding="utf-8")
        desktop = _parse_workflow(DESKTOP_RELEASE_WF)
        release = _parse_workflow(RELEASE_WF)

        self.assertEqual(desktop["env"].get("RELEASE_REF_TYPE"), "${{ github.ref_type }}")
        self.assertEqual(desktop_text.count("    if: github.ref_type == 'tag'"), 2)
        # Ensure both build and publish jobs are individually guarded by github.ref_type == 'tag'.
        build_block = desktop_text.split("\n  build:\n", 1)[1].split("\n  publish:\n", 1)[0]
        publish_block = desktop_text.split("\n  publish:\n", 1)[1]
        self.assertIn("\n    if: github.ref_type == 'tag'\n", "\n" + build_block)
        self.assertIn("\n    if: github.ref_type == 'tag'\n", "\n" + publish_block)
        prepare_step = next(
            s for s in desktop["jobs"]["prepare"]["steps"] if s["name"] == "Validate tag and create draft release"
        )
        self.assertIn("--phase prepare-draft", prepare_step["run"])

        locate_step = next(
            s for s in desktop["jobs"]["build"]["steps"] if s["name"] == "Locate Windows signing tools when configured"
        )
        self.assertFalse(SIGN_SECRETS & set(locate_step["env"]))
        self.assertEqual(
            locate_step["env"].get("WINDOWS_SIGN_CERT_CONFIGURED"),
            "${{ secrets.WINDOWS_SIGN_CERT_BASE64 != '' }}",
        )
        self.assertEqual(
            locate_step["env"].get("WINDOWS_SIGN_PASSWORD_CONFIGURED"),
            "${{ secrets.WINDOWS_SIGN_CERT_PASSWORD != '' }}",
        )
        self.assertIn("WINDOWS_SIGN_CERT_PASSWORD is configured without WINDOWS_SIGN_CERT_BASE64", locate_step["run"])

        unsigned_cli = next(
            s for s in desktop["jobs"]["build"]["steps"] if s["name"] == "Build and verify bundled CLI (Windows, unsigned)"
        )
        self.assertIn("configured == 'false'", unsigned_cli["if"])
        self.assertFalse(SIGN_SECRETS & set(unsigned_cli["env"]))
        signed_cli = next(
            s for s in desktop["jobs"]["build"]["steps"] if s["name"] == "Build, verify and sign bundled CLI (Windows)"
        )
        self.assertIn("--require-signing", signed_cli["run"])
        self.assertEqual(signed_cli["env"].get("WINDOWS_SIGN_REQUIRED"), "1")

        unsigned_stage = next(
            s for s in desktop["jobs"]["build"]["steps"] if s["name"] == "Stage Windows installer, checksums and signature status"
        )
        self.assertIn("configured == 'false'", unsigned_stage["if"])
        self.assertNotIn("!= 'true'", unsigned_stage["if"])

        publish_step = next(
            s for s in desktop["jobs"]["publish"]["steps"] if s["name"] == "Verify artifacts and publish the completed release"
        )
        self.assertFalse(SIGN_SECRETS & set(publish_step["env"]))
        self.assertEqual(
            publish_step["env"].get("WINDOWS_SIGN_CERT_CONFIGURED"),
            "${{ secrets.WINDOWS_SIGN_CERT_BASE64 != '' }}",
        )
        self.assertEqual(
            publish_step["env"].get("WINDOWS_SIGN_PASSWORD_CONFIGURED"),
            "${{ secrets.WINDOWS_SIGN_CERT_PASSWORD != '' }}",
        )

        # Both workflows must separate Cargo compilation (--no-bundle --no-sign) from signing (tauri bundle).
        for wf_name, steps in (
            ("release.yml", release["jobs"]["release"]["steps"]),
            ("desktop-release.yml", desktop["jobs"]["build"]["steps"]),
        ):
            with self.subTest(workflow=wf_name):
                compile_step = next(s for s in steps if s["name"] == "Build Windows desktop binary")
                self.assertFalse(SIGN_SECRETS & set(compile_step["env"]))
                self.assertIn("--no-bundle --no-sign", compile_step["run"])
                bundle_step = next(s for s in steps if s["name"] == "Bundle and sign Windows installer")
                self.assertIn("tauri -- bundle", bundle_step["run"])
                self.assertIn("--bundles nsis", bundle_step["run"])
                self.assertEqual(bundle_step["env"].get("WINDOWS_SIGN_REQUIRED"), "1")


class SubprocessSecretIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        _make_synthetic_repo(self.root, "0.4.3")

    def test_strip_signing_env_removes_all_signing_vars_and_keeps_cache_vars(self):
        filtered = build_inputs.strip_signing_env(SYNTHETIC_SIGN_ENV)
        _assert_no_signing_env(self, filtered, "strip_signing_env")
        self.assertEqual(filtered["UV_CACHE_DIR"], "/tmp/synthetic-uv-cache")
        self.assertEqual(filtered["PATH"], "/usr/bin:/bin")

    def test_check_rustc_strips_signing_env(self):
        seen_env: list[dict | None] = []

        def runner(command, **kwargs):
            seen_env.append(kwargs.get("env"))
            return subprocess.CompletedProcess(command, 0, "rustc 1.99.1 (abc 2026-10-13)\n", "")

        build_inputs.check_rustc("1.99.1", runner=runner, environ=SYNTHETIC_SIGN_ENV)
        self.assertEqual(len(seen_env), 1)
        _assert_no_signing_env(self, seen_env[0], "check_rustc")

    def test_compile_launcher_and_uv_install_strip_signing_env(self):
        src = self.root / "main.rs"
        src.write_text("fn main() {}\n", encoding="utf-8")
        out = self.root / "bin/multi-search.exe"
        seen: list[tuple[list[str], dict | None]] = []

        def runner(command, **kwargs):
            seen.append((list(command), kwargs.get("env")))
            if command[0] == "rustc":
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(b"MZ")
            return subprocess.CompletedProcess(command, 0, "", "")

        cli_release.compile_launcher(src, out, "x86_64-pc-windows-msvc", environ=SYNTHETIC_SIGN_ENV, runner=runner)
        wheel = self.root / "multi_search_mcp-0.4.3-py3-none-any.whl"
        wheel.write_bytes(b"wheel")
        cli_release.install_runtime(
            self.root / "runtime",
            self.root / "scripts/cli-bundle-requirements.txt",
            wheel,
            target="windows",
            environ=SYNTHETIC_SIGN_ENV,
            runner=runner,
        )
        self.assertEqual(len(seen), 3)
        for cmd, env in seen:
            with self.subTest(cmd=cmd[0]):
                _assert_no_signing_env(self, env, cmd[0])
                self.assertEqual(env["UV_CACHE_DIR"], "/tmp/synthetic-uv-cache")

    def test_build_cli_release_main_keeps_signing_after_compile_and_before_manifest(self):
        order: list[str] = []
        archive = self.root / "python-3.12.10-embed-amd64.zip"
        archive.write_bytes(b"zip")
        wheel = self.root / "multi_search_mcp-0.4.3-py3-none-any.whl"
        wheel.write_bytes(b"wheel")
        wheel_sha = _sha256_file(wheel)
        fake_lock = {"schema": 1, "targets": {"windows": {"python": {"archive": archive.name, "sha256": _sha256_file(archive), "url": "https://example.invalid/p.zip"}, "rust_target": "x86_64-pc-windows-msvc"}}}

        def fake_compile(src, out, rust_target=None, **kw):
            order.append("compile")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"MZ")
            return out

        def fake_sign(path, *, required=False):
            order.append(f"sign:{required}")
            return True

        def fake_extract(arch, runtime, lock, target="windows"):
            order.append("extract")
            (runtime / "Lib" / "site-packages").mkdir(parents=True, exist_ok=True)

        def fake_install(runtime, reqs, whl, target="windows", **kw):
            order.append("uv")

        def fake_build(runtime, launcher, version, out, anchor, target="windows"):
            order.append("manifest")
            return "0" * 64

        with mock.patch.object(cli_release, "load_lock", return_value=fake_lock), \
             mock.patch.object(cli_release, "check_rustc", side_effect=lambda: order.append("rustc")), \
             mock.patch.object(cli_release, "compile_launcher", side_effect=fake_compile), \
             mock.patch.object(cli_release, "sign_file", side_effect=fake_sign), \
             mock.patch.object(cli_release, "extract_python", side_effect=fake_extract), \
             mock.patch.object(cli_release, "install_runtime", side_effect=fake_install), \
             mock.patch.object(cli_release, "build", side_effect=fake_build):
            rc = cli_release.main([
                "--target", "windows",
                "--python-archive", str(archive),
                "--wheel", str(wheel),
                "--wheel-sha256", wheel_sha,
                "--version", "0.4.3",
                "--work", str(self.root / "work"),
                "--require-signing",
            ])
        self.assertEqual(rc, 0)
        self.assertEqual(order, ["rustc", "compile", "sign:True", "extract", "uv", "manifest"])

    def test_build_bundle_strips_signing_env_for_cli_probe_and_rejects_blank_cert(self):
        archive_bytes = b"synthetic-cpython"
        archive_sha = hashlib.sha256(archive_bytes).hexdigest()
        lock = {
            "schema": 1,
            "targets": {
                "windows": {
                    "python": {
                        "archive": "python-3.12.10-embed-amd64.zip",
                        "sha256": archive_sha,
                        "url": "https://example.invalid/python.zip",
                    },
                    "rust_target": "x86_64-pc-windows-msvc",
                    "strip_symlinks": [],
                }
            },
        }
        (self.root / "scripts" / "build-inputs.lock.json").write_text(json.dumps(lock), encoding="utf-8")

        def downloader(url, dest):
            Path(dest).write_bytes(archive_bytes)

        def prep_runner(command, **kwargs):
            if "-m" in command and "build" in command:
                outdir = Path(command[command.index("--outdir") + 1])
                outdir.mkdir(parents=True, exist_ok=True)
                (outdir / "multi_search_mcp-0.4.3-py3-none-any.whl").write_bytes(b"synthetic-wheel")
            return subprocess.CompletedProcess(command, 0, "", "")

        prep.prepare_inputs("windows", "0.4.3", root=self.root, downloader=downloader, runner=prep_runner)

        # Whitespace-only cert must fail fast when signing is required.
        with self.assertRaisesRegex(SystemExit, "WINDOWS_SIGN_CERT_BASE64"):
            prep.build_bundle(
                "windows", "0.4.3", root=self.root, require_signing=True,
                environ={"WINDOWS_SIGN_CERT_BASE64": "   \t\n  "}, runner=prep_runner,
            )

        observed: list[tuple[list[str], dict | None]] = []

        def probe_runner(command, **kwargs):
            observed.append((list(command), kwargs.get("env")))
            return subprocess.CompletedProcess(command, 0, "multi-search 0.4.3\n", "")

        prep.build_bundle(
            "windows", "0.4.3", root=self.root, require_signing=True,
            environ=SYNTHETIC_SIGN_ENV, runner=probe_runner,
        )
        self.assertEqual(len(observed), 2)
        build_cmd, build_env = observed[0]
        probe_cmd, probe_env = observed[1]
        self.assertIn("scripts/build_cli_release.py", build_cmd)
        self.assertEqual(build_env["WINDOWS_SIGN_CERT_BASE64"], MARKER_CERT)
        self.assertTrue(probe_cmd[0].endswith("multi-search.exe"))
        _assert_no_signing_env(self, probe_env, "CLI --version probe")
        self.assertEqual(probe_env["UV_CACHE_DIR"], "/tmp/synthetic-uv-cache")

        # Unsigned bundle build must strip signing env for both build_cli_release.py and CLI probe.
        unsigned_env = {k: v for k, v in SYNTHETIC_SIGN_ENV.items() if k != "WINDOWS_SIGN_REQUIRED"}
        observed.clear()
        prep.build_bundle(
            "windows", "0.4.3", root=self.root, require_signing=False,
            environ=unsigned_env, runner=probe_runner,
        )
        self.assertEqual(len(observed), 2)
        for cmd, env in observed:
            _assert_no_signing_env(self, env, " ".join(cmd))


if __name__ == "__main__":
    unittest.main()
