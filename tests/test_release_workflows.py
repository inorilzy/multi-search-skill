"""Tests for release workflows, strict version validation, NSIS signing overlay, and artifacts."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import prepare_desktop_release as prep  # noqa: E402

WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE_WF = WORKFLOWS / "release.yml"
DESKTOP_RELEASE_WF = WORKFLOWS / "desktop-release.yml"
PINNED_USE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}(?:\s+#\s*v\d[\w.-]*)?$")
SIGN_SECRETS = {
    "WINDOWS_SIGN_CERT_BASE64",
    "WINDOWS_SIGN_CERT_PASSWORD",
    "WINDOWS_SIGN_TIMESTAMP_URL",
    "WINDOWS_SIGN_REQUIRED",
}


def _strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    return value


def _parse_kv_block(lines: list[str], indent: int) -> dict[str, str]:
    """Parse a flat `key: value` mapping at exact indentation."""
    result: dict[str, str] = {}
    prefix = " " * indent
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(prefix) or line.startswith(prefix + " "):
            continue
        content = line[indent:]
        if ":" not in content:
            continue
        key, raw = content.split(":", 1)
        result[key.strip()] = _strip_quotes(raw)
    return result


def _parse_steps(job_lines: list[str]) -> list[dict]:
    steps: list[dict] = []
    start = None
    for idx, line in enumerate(job_lines):
        if line == "    steps:":
            start = idx + 1
            break
    if start is None:
        return steps
    raw_steps: list[list[str]] = []
    for line in job_lines[start:]:
        if line.startswith("      - "):
            raw_steps.append([line])
        elif raw_steps:
            raw_steps[-1].append(line)
    for block in raw_steps:
        step: dict = {"name": "", "if": "", "uses": "", "with": {}, "env": {}, "run": ""}
        normalized = ["        " + block[0][8:]] + block[1:]
        idx = 0
        while idx < len(normalized):
            line = normalized[idx]
            if not line.strip() or line.lstrip().startswith("#"):
                idx += 1
                continue
            if line.startswith("        ") and not line.startswith("         "):
                key, _, raw = line.strip().partition(":")
                raw = raw.strip()
                if key in ("name", "if", "uses"):
                    step[key] = _strip_quotes(raw)
                    idx += 1
                elif key in ("with", "env"):
                    sub: list[str] = []
                    idx += 1
                    while idx < len(normalized) and (
                        not normalized[idx].strip()
                        or normalized[idx].lstrip().startswith("#")
                        or normalized[idx].startswith("          ")
                    ):
                        sub.append(normalized[idx])
                        idx += 1
                    step[key] = _parse_kv_block(sub, 10)
                elif key == "run":
                    if raw in ("|", ">", "|-", ">-"):
                        body: list[str] = []
                        idx += 1
                        while idx < len(normalized) and (
                            not normalized[idx].strip()
                            or normalized[idx].startswith("          ")
                        ):
                            body.append(normalized[idx][10:] if normalized[idx].startswith("          ") else "")
                            idx += 1
                        step["run"] = "\n".join(body).strip()
                    else:
                        step["run"] = _strip_quotes(raw)
                        idx += 1
                else:
                    idx += 1
            else:
                idx += 1
        steps.append(step)
    return steps


def _parse_workflow(path: Path) -> dict:
    lines = path.read_text(encoding="utf-8").splitlines()
    jobs_idx = lines.index("jobs:")
    top_lines = lines[:jobs_idx]
    top_permissions: dict[str, str] = {}
    top_env: dict[str, str] = {}
    idx = 0
    while idx < len(top_lines):
        line = top_lines[idx]
        if line in ("permissions:", "env:"):
            sub: list[str] = []
            idx += 1
            while idx < len(top_lines) and (
                not top_lines[idx].strip()
                or top_lines[idx].lstrip().startswith("#")
                or top_lines[idx].startswith("  ")
            ):
                sub.append(top_lines[idx])
                idx += 1
            parsed = _parse_kv_block(sub, 2)
            if line == "permissions:":
                top_permissions = parsed
            else:
                top_env = parsed
        else:
            idx += 1
    jobs: dict[str, dict] = {}
    current_name = None
    current_lines: list[str] = []
    for line in lines[jobs_idx + 1:]:
        match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if match:
            if current_name is not None:
                jobs[current_name] = _parse_job(current_lines)
            current_name = match.group(1)
            current_lines = []
        elif current_name is not None:
            current_lines.append(line)
    if current_name is not None:
        jobs[current_name] = _parse_job(current_lines)
    return {"permissions": top_permissions, "env": top_env, "jobs": jobs}


def _parse_job(job_lines: list[str]) -> dict:
    permissions: dict[str, str] = {}
    env: dict[str, str] = {}
    needs = ""
    idx = 0
    while idx < len(job_lines):
        line = job_lines[idx]
        if line in ("    permissions:", "    env:"):
            sub: list[str] = []
            idx += 1
            while idx < len(job_lines) and (
                not job_lines[idx].strip()
                or job_lines[idx].lstrip().startswith("#")
                or job_lines[idx].startswith("      ")
            ):
                sub.append(job_lines[idx])
                idx += 1
            parsed = _parse_kv_block(sub, 6)
            if line == "    permissions:":
                permissions = parsed
            else:
                env = parsed
        elif line.startswith("    needs:"):
            needs = line.split(":", 1)[1].strip()
            idx += 1
        else:
            idx += 1
    return {
        "permissions": permissions,
        "env": env,
        "needs": needs,
        "steps": _parse_steps(job_lines),
    }


def _make_synthetic_repo(root: Path, version: str = "0.4.3") -> None:
    (root / "desktop" / "src-tauri" / "resources" / "cli-bundle" / "bin").mkdir(parents=True)
    (root / "scripts").mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "multi-search-mcp"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    (root / "desktop" / "package.json").write_text(
        json.dumps({"name": "multi-search-desktop", "version": version}),
        encoding="utf-8",
    )
    (root / "desktop" / "src-tauri" / "tauri.conf.json").write_text(
        json.dumps({"productName": "Multi Search", "version": version}),
        encoding="utf-8",
    )
    (root / "desktop" / "src-tauri" / "Cargo.toml").write_text(
        f'[package]\nname = "multi-search-desktop"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    (root / "scripts" / "cli-bundle-requirements.txt").write_text("", encoding="utf-8")


class WorkflowStructureTests(unittest.TestCase):
    def setUp(self):
        self.release = _parse_workflow(RELEASE_WF)
        self.desktop = _parse_workflow(DESKTOP_RELEASE_WF)

    def test_default_read_only_permissions_and_minimal_write_jobs(self):
        self.assertEqual(self.release["permissions"], {"contents": "read"})
        for job_name, job in self.release["jobs"].items():
            with self.subTest(workflow="release.yml", job=job_name):
                self.assertNotIn("write", job["permissions"].values())
        self.assertEqual(self.desktop["permissions"], {"contents": "read"})
        self.assertEqual(self.desktop["jobs"]["prepare"]["permissions"], {"contents": "write"})
        self.assertEqual(self.desktop["jobs"]["build"]["permissions"], {"contents": "read"})
        self.assertEqual(self.desktop["jobs"]["publish"]["permissions"], {"contents": "write"})
        self.assertIn("prepare", self.desktop["jobs"]["publish"]["needs"])
        self.assertIn("build", self.desktop["jobs"]["publish"]["needs"])

    def test_all_checkouts_disable_persist_credentials_and_actions_are_pinned(self):
        for wf_name, wf in (("release.yml", self.release), ("desktop-release.yml", self.desktop)):
            checkouts = 0
            for job_name, job in wf["jobs"].items():
                for step in job["steps"]:
                    if step["uses"]:
                        with self.subTest(workflow=wf_name, job=job_name, uses=step["uses"]):
                            self.assertRegex(step["uses"], PINNED_USE)
                    if step["uses"].startswith("actions/checkout@"):
                        checkouts += 1
                        self.assertEqual(step["with"].get("persist-credentials"), "false")
            self.assertGreater(checkouts, 0, wf_name)

    def test_no_expression_interpolation_in_run_scripts_and_manual_version_uses_env(self):
        for wf_name, wf in (("release.yml", self.release), ("desktop-release.yml", self.desktop)):
            for job_name, job in wf["jobs"].items():
                for step in job["steps"]:
                    with self.subTest(workflow=wf_name, job=job_name, step=step["name"]):
                        self.assertNotIn("${{", step["run"], "avoid expression injection in script source")
        rel_job = self.release["jobs"]["release"]
        self.assertEqual(rel_job["env"].get("RELEASE_VERSION"), "${{ inputs.version }}")
        self.assertTrue(any("--phase validate" in s["run"] for s in rel_job["steps"]))

    def test_signing_secrets_are_scoped_only_to_windows_signing_steps(self):
        for wf_name, wf in (("release.yml", self.release), ("desktop-release.yml", self.desktop)):
            self.assertFalse(SIGN_SECRETS & set(wf["env"]), f"{wf_name} workflow env leaks secrets")
            for job_name, job in wf["jobs"].items():
                self.assertFalse(SIGN_SECRETS & set(job["env"]), f"{wf_name}:{job_name} job env leaks secrets")
                for step in job["steps"]:
                    leaked = SIGN_SECRETS & set(step["env"])
                    if not leaked:
                        continue
                    with self.subTest(workflow=wf_name, job=job_name, step=step["name"]):
                        if wf_name == "desktop-release.yml":
                            self.assertEqual(job_name, "build")
                            self.assertIn("matrix.target == 'windows'", step["if"])
                            self.assertIn("steps.windows-signing.outputs.configured == 'true'", step["if"])
                        self.assertIn(
                            step["name"],
                            {
                                "Build, verify and sign the CLI bundle",
                                "Bundle and sign Windows installer",
                                "Build, verify and sign bundled CLI (Windows)",
                            },
                        )

    def test_tool_preparation_and_shared_nsis_config_are_unified(self):
        rel_steps = self.release["jobs"]["release"]["steps"]
        desk_steps = self.desktop["jobs"]["build"]["steps"]
        for name, steps in (("release.yml", rel_steps), ("desktop-release.yml", desk_steps)):
            uses_prefixes = [s["uses"].split("@", 1)[0] for s in steps if s["uses"]]
            with self.subTest(workflow=name):
                self.assertIn("actions/setup-python", uses_prefixes)
                self.assertIn("actions/setup-node", uses_prefixes)
                self.assertIn("astral-sh/setup-uv", uses_prefixes)
                self.assertIn("actions/upload-artifact", uses_prefixes)
                node_step = next(s for s in steps if s["uses"].startswith("actions/setup-node@"))
                self.assertEqual(node_step["with"].get("node-version"), "24")
                self.assertEqual(node_step["with"].get("cache"), "npm")
                self.assertEqual(node_step["with"].get("cache-dependency-path"), "desktop/package-lock.json")
                self.assertTrue(any("prepare_desktop_release.py --phase inputs" in s["run"] for s in steps))
                self.assertTrue(any("prepare_desktop_release.py --phase bundle" in s["run"] for s in steps))
                self.assertTrue(any("dist/windows-bundle.conf.json" in s["run"] for s in steps))
                self.assertFalse(any(re.search(r"\bnpm run build\b", s["run"]) for s in steps))
                self.assertFalse(any("MULTI_SEARCH_SIGN_SCRIPT" in s["run"] for s in steps))
                upload_step = next(s for s in steps if s["uses"].startswith("actions/upload-artifact@"))
                self.assertEqual(upload_step["with"].get("if-no-files-found"), "error")
        self.assertTrue(any("--phase package-artifacts --require-signature" in s["run"] for s in rel_steps))
        publish_steps = self.desktop["jobs"]["publish"]["steps"]
        downloaded = [
            s["with"].get("name")
            for s in publish_steps
            if s["uses"].startswith("actions/download-artifact@")
        ]
        self.assertEqual(
            downloaded,
            ["desktop-release-macos", "desktop-release-windows", "desktop-release-linux"],
        )
        self.assertTrue(any("prepare_desktop_release.py --phase publish" in s["run"] for s in publish_steps))


class PrepareDesktopReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        _make_synthetic_repo(self.root, "0.4.3")

    def test_resolve_release_version_accepts_valid_inputs_and_rejects_bad_ones(self):
        self.assertEqual(prep.resolve_release_version({"RELEASE_VERSION": "0.4.3"}, root=self.root), "0.4.3")
        self.assertEqual(
            prep.resolve_release_version({"RELEASE_TAG": "v0.4.3", "RELEASE_REF_TYPE": "tag"}, root=self.root),
            "0.4.3",
        )
        self.assertEqual(
            prep.resolve_release_version(
                {"RELEASE_VERSION": "0.4.3", "RELEASE_TAG": "v0.4.3", "RELEASE_REF_TYPE": "tag"},
                root=self.root,
            ),
            "0.4.3",
        )
        for bad_env in (
            {},
            {"RELEASE_VERSION": ""},
            {"RELEASE_VERSION": '0.4.3"; Write-Host injected; #'},
            {"RELEASE_VERSION": "0.4.3$(id)"},
            {"RELEASE_VERSION": "v0.4.3"},
            {"RELEASE_VERSION": "0.4.2"},
            {"RELEASE_VERSION": "٠.٤.٣"},
            {"RELEASE_TAG": "0.4.3"},
            {"RELEASE_TAG": "v0.4.3;echo"},
            {"RELEASE_TAG": "v0.4.2"},
            {"RELEASE_VERSION": "0.4.3", "RELEASE_TAG": "v0.4.2"},
        ):
            with self.subTest(env=bad_env), self.assertRaises(SystemExit):
                prep.resolve_release_version(bad_env, root=self.root)

    def test_resolve_release_version_rejects_manifest_mismatch(self):
        (self.root / "desktop" / "package.json").write_text(json.dumps({"version": "0.4.2"}), encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "package.json"):
            prep.resolve_release_version({"RELEASE_VERSION": "0.4.3"}, root=self.root)

    def test_write_windows_bundle_config_avoids_inline_quotes_and_requires_cert(self):
        with self.assertRaisesRegex(SystemExit, "WINDOWS_SIGN_CERT_BASE64"):
            prep.write_windows_bundle_config(self.root, require_signing=True, environ={})
        with self.assertRaisesRegex(SystemExit, "WINDOWS_SIGN_CERT_BASE64"):
            prep.write_windows_bundle_config(self.root, environ={"WINDOWS_SIGN_REQUIRED": "1"})
        unsigned = prep.write_windows_bundle_config(self.root, require_signing=False, environ={})
        self.assertIsNone(json.loads(unsigned.read_text(encoding="utf-8"))["bundle"]["windows"]["signCommand"])
        signed = prep.write_windows_bundle_config(
            self.root,
            require_signing=True,
            environ={"WINDOWS_SIGN_CERT_BASE64": "c3ludGhldGlj"},
        )
        command = json.loads(signed.read_text(encoding="utf-8"))["bundle"]["windows"]["signCommand"]
        self.assertEqual(command["cmd"], "python")
        self.assertEqual(command["args"], [str(self.root / "scripts/sign_windows.py"), "%1"])
        self.assertNotIn("-c", command["args"])
        self.assertNotIn("c3ludGhldGlj", signed.read_text(encoding="utf-8"))

    def test_prepare_inputs_and_build_bundle_offline_contract(self):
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
        calls: list[list[str]] = []

        def downloader(url, dest):
            Path(dest).write_bytes(archive_bytes)

        def runner(command, **kwargs):
            calls.append(list(command))
            if "-m" in command and "build" in command:
                outdir = Path(command[command.index("--outdir") + 1])
                outdir.mkdir(parents=True, exist_ok=True)
                (outdir / "multi_search_mcp-0.4.3-py3-none-any.whl").write_bytes(b"synthetic-wheel")
            if len(command) >= 2 and command[1].endswith("multi-search.exe"):
                return subprocess.CompletedProcess(command, 0, "multi-search 0.4.3\n", "")
            return subprocess.CompletedProcess(command, 0, "multi-search 0.4.3\n", "")

        metadata = prep.prepare_inputs("windows", "0.4.3", root=self.root, downloader=downloader, runner=runner)
        self.assertEqual(metadata["target"], "windows")
        self.assertEqual(metadata["archive_sha256"], archive_sha)
        uv_calls = [cmd for cmd in calls if cmd[0] == "uv"]
        self.assertEqual(len(uv_calls), 2)
        self.assertIn("--require-hashes", uv_calls[0])
        self.assertIn("x86_64-pc-windows-msvc", uv_calls[0])

        calls.clear()
        with self.assertRaisesRegex(SystemExit, "WINDOWS_SIGN_CERT_BASE64"):
            prep.build_bundle("windows", "0.4.3", root=self.root, require_signing=True, environ={}, runner=runner)
        self.assertEqual(calls, [])

        with self.assertRaisesRegex(SystemExit, "only supported for --target windows"):
            prep.build_bundle("macos", "0.4.3", root=self.root, require_signing=True, environ={}, runner=runner)

        prep.build_bundle(
            "windows",
            "0.4.3",
            root=self.root,
            require_signing=True,
            environ={"WINDOWS_SIGN_CERT_BASE64": "c3ludGhldGlj"},
            runner=runner,
        )
        build_call = calls[0]
        self.assertIn("scripts/build_cli_release.py", build_call)
        self.assertIn("--require-signing", build_call)
        overlay = json.loads((self.root / "dist/windows-bundle.conf.json").read_text(encoding="utf-8"))
        self.assertEqual(
            overlay["bundle"]["windows"]["signCommand"]["args"],
            [str(self.root / "scripts/sign_windows.py"), "%1"],
        )

        # Tampered wheel must be refused before invoking build_cli_release.py.
        wheel = self.root / metadata["wheel"]
        wheel.write_bytes(b"tampered-wheel")
        calls.clear()
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            prep.build_bundle(
                "windows",
                "0.4.3",
                root=self.root,
                require_signing=True,
                environ={"WINDOWS_SIGN_CERT_BASE64": "c3ludGhldGlj"},
                runner=runner,
            )
        self.assertEqual(calls, [])


class ReleaseArtifactContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        _make_synthetic_repo(self.root, "0.4.3")

    def _create_windows_outputs(self) -> tuple[Path, Path]:
        installer = self.root / "desktop/src-tauri/target/release/bundle/nsis/Multi Search_0.4.3_x64-setup.exe"
        installer.parent.mkdir(parents=True)
        installer.write_bytes(b"MZ-synthetic-installer")
        launcher = self.root / "desktop/src-tauri/resources/cli-bundle/bin/multi-search.exe"
        launcher.write_bytes(b"MZ-synthetic-launcher")
        return installer, launcher

    def test_windows_signed_artifacts_stage_checksums_and_signature_report(self):
        installer, launcher = self._create_windows_outputs()
        verify_calls: list[list[str]] = []

        def runner(command, **kwargs):
            verify_calls.append(list(command))
            return subprocess.CompletedProcess(command, 0, "ok", "")

        staging = prep.stage_release_artifacts(
            "windows", "0.4.3", root=self.root, require_signature=True, runner=runner, signtool="signtool"
        )
        self.assertEqual(len(verify_calls), 2)
        self.assertEqual(verify_calls[0][:3], ["signtool", "verify", "/pa"])
        self.assertEqual(verify_calls[1][:3], ["signtool", "verify", "/pa"])
        report = json.loads((staging / prep.SIGNATURE_REPORT_NAME).read_text(encoding="utf-8"))
        self.assertTrue(report["required"])
        self.assertTrue(report["verified"])
        self.assertEqual(report["status"], "verified")
        self.assertEqual([item["role"] for item in report["files"]], ["installer", "cli_launcher"])
        self.assertEqual(report["files"][0]["sha256"], hashlib.sha256(installer.read_bytes()).hexdigest())
        self.assertEqual(report["files"][1]["sha256"], hashlib.sha256(launcher.read_bytes()).hexdigest())
        assets, checksums = prep.verify_staged_artifacts(
            "windows", root=self.root, version="0.4.3", require_signature=True
        )
        self.assertEqual([p.name for p in assets], ["Multi.Search_0.4.3_x64-setup.exe"])
        self.assertIn(assets[0].name, checksums.read_text(encoding="utf-8"))

    def test_windows_artifact_failures_are_explicit(self):
        with self.assertRaisesRegex(SystemExit, "missing release package"):
            prep.stage_release_artifacts("windows", "0.4.3", root=self.root, require_signature=True, signtool="signtool")
        installer, launcher = self._create_windows_outputs()
        launcher.unlink()
        ok_runner = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", "")
        with self.assertRaisesRegex(SystemExit, "missing Windows file to verify"):
            prep.stage_release_artifacts(
                "windows", "0.4.3", root=self.root, require_signature=True, runner=ok_runner, signtool="signtool"
            )
        launcher.write_bytes(b"MZ-synthetic-launcher")
        fail_runner = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "synthetic-secret-output")
        with self.assertRaises(SystemExit) as ctx:
            prep.stage_release_artifacts(
                "windows", "0.4.3", root=self.root, require_signature=True, runner=fail_runner, signtool="signtool"
            )
        self.assertIn("exit 1", str(ctx.exception))
        self.assertNotIn("synthetic-secret-output", str(ctx.exception))
        # Optional unsigned build never fakes verification.
        staging = prep.stage_release_artifacts("windows", "0.4.3", root=self.root, require_signature=False)
        report = json.loads((staging / prep.SIGNATURE_REPORT_NAME).read_text(encoding="utf-8"))
        self.assertFalse(report["required"])
        self.assertFalse(report["verified"])
        self.assertEqual(report["status"], "skipped_unsigned")
        prep.verify_staged_artifacts("windows", root=self.root, version="0.4.3", require_signature=False)
        # Tampered checksum or unverified required report must fail verification.
        report["required"] = True
        (staging / prep.SIGNATURE_REPORT_NAME).write_text(json.dumps(report), encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "unverified"):
            prep.verify_staged_artifacts("windows", root=self.root, version="0.4.3", require_signature=True)
        (staging / "Multi.Search_0.4.3_x64-setup.exe").write_bytes(b"tampered")
        with self.assertRaisesRegex(SystemExit, "checksum mismatch"):
            prep.verify_staged_artifacts("windows", root=self.root, version="0.4.3", require_signature=True)

    def test_publish_verifies_all_targets_before_calling_gh(self):
        self._create_windows_outputs()
        dmg = self.root / "dist/Multi.Search_0.4.3_aarch64.dmg"
        dmg.parent.mkdir(parents=True, exist_ok=True)
        dmg.write_bytes(b"synthetic-dmg")
        deb = self.root / "desktop/src-tauri/target/release/bundle/deb/Multi Search_0.4.3_amd64.deb"
        deb.parent.mkdir(parents=True)
        deb.write_bytes(b"synthetic-deb")
        appimage = self.root / "desktop/src-tauri/target/release/bundle/appimage/Multi Search_0.4.3_amd64.AppImage"
        appimage.parent.mkdir(parents=True)
        appimage.write_bytes(b"synthetic-appimage")

        ok_runner = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", "")
        prep.stage_release_artifacts("macos", "0.4.3", root=self.root)
        prep.stage_release_artifacts(
            "windows", "0.4.3", root=self.root, require_signature=True, runner=ok_runner, signtool="signtool"
        )
        # Missing Linux staged artifact must block all uploads.
        gh_calls: list[list[str]] = []
        uploaded: dict[str, str] = {}

        def gh_runner(cmd, **kw):
            gh_calls.append(list(cmd))
            if cmd[:3] == ["gh", "release", "view"]:
                payload = {
                    "tagName": cmd[3],
                    "isDraft": True,
                    "assets": [{"name": name, "digest": digest} for name, digest in uploaded.items()],
                }
                return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")
            if cmd[:3] == ["gh", "release", "upload"]:
                for item in cmd[4:]:
                    path = Path(item)
                    uploaded[path.name] = f"sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}"
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with self.assertRaisesRegex(SystemExit, "missing checksum file"):
            prep.publish_release("0.4.3", root=self.root, require_windows_signature=True, runner=gh_runner)
        self.assertEqual(gh_calls, [])

        prep.stage_release_artifacts("linux", "0.4.3", root=self.root)
        prep.publish_release("0.4.3", root=self.root, require_windows_signature=True, runner=gh_runner)
        upload_calls = [cmd for cmd in gh_calls if cmd[:3] == ["gh", "release", "upload"]]
        edit_calls = [cmd for cmd in gh_calls if cmd[:3] == ["gh", "release", "edit"]]
        self.assertEqual([cmd[:4] for cmd in upload_calls], [
            ["gh", "release", "upload", "v0.4.3"],
            ["gh", "release", "upload", "v0.4.3"],
            ["gh", "release", "upload", "v0.4.3"],
        ])
        for cmd in upload_calls:
            self.assertNotIn("--clobber", cmd)
        self.assertEqual(edit_calls, [["gh", "release", "edit", "v0.4.3", "--draft=false"]])


if __name__ == "__main__":
    unittest.main()
