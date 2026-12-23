"""Prepare verified inputs, offline uv cache, signing overlays, and staged release artifacts."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import urllib.request

if sys.version_info >= (3, 11):
    import tomllib

from build_inputs import load_lock, lock_target, sha256_file, strip_signing_env, verify_file

ROOT = Path(__file__).resolve().parents[1]
VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
TAG_RE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
HEX64_RE = re.compile(r"[0-9a-f]{64}")
CHECKSUM_LINE_RE = re.compile(r"^([0-9a-f]{64})  ([A-Za-z0-9._-]+)$")
REF_TYPE_ENV = "RELEASE_REF_TYPE"
SIGN_CERT_ENV = "WINDOWS_SIGN_CERT_BASE64"
SIGN_PASSWORD_ENV = "WINDOWS_SIGN_CERT_PASSWORD"
SIGN_REQUIRED_ENV = "WINDOWS_SIGN_REQUIRED"
SIGN_CERT_CONFIGURED_ENV = "WINDOWS_SIGN_CERT_CONFIGURED"
SIGN_PASSWORD_CONFIGURED_ENV = "WINDOWS_SIGN_PASSWORD_CONFIGURED"
TARGETS = ("macos", "windows", "linux")
PACKAGE_PATTERNS = {
    "macos": ("dist/*.dmg",),
    "windows": ("desktop/src-tauri/target/release/bundle/nsis/*.exe",),
    "linux": (
        "desktop/src-tauri/target/release/bundle/deb/*.deb",
        "desktop/src-tauri/target/release/bundle/appimage/*.AppImage",
    ),
}
REQUIRED_EXTENSIONS = {
    "macos": (".dmg",),
    "windows": (".exe",),
    "linux": (".deb", ".AppImage"),
}
LAUNCHER_REL = {
    "macos": "desktop/src-tauri/resources/cli-bundle/bin/multi-search",
    "windows": "desktop/src-tauri/resources/cli-bundle/bin/multi-search.exe",
    "linux": "desktop/src-tauri/resources/cli-bundle/bin/multi-search",
}
SIGNATURE_REPORT_NAME = "signature-verification-windows.json"
SIGNATURE_TOOL_NAME = "signtool verify /pa"


def _parse_bool_flag(environ, name: str) -> bool:
    raw = environ.get(name)
    if raw == "true":
        return True
    if raw == "false":
        return False
    raise SystemExit(f"invalid or missing {name}: {raw!r} (expected 'true' or 'false')")


def resolve_windows_signature_requirement(environ=None, *, cli_required: bool | None = None) -> bool:
    """Resolve expected Windows signature state from independent boolean CI flags."""
    environ = os.environ if environ is None else environ
    has_cert_flag = SIGN_CERT_CONFIGURED_ENV in environ
    has_pass_flag = SIGN_PASSWORD_CONFIGURED_ENV in environ
    if has_pass_flag:
        pass_configured = _parse_bool_flag(environ, SIGN_PASSWORD_CONFIGURED_ENV)
    else:
        pass_configured = False
    if has_cert_flag:
        cert_configured = _parse_bool_flag(environ, SIGN_CERT_CONFIGURED_ENV)
        if pass_configured and not cert_configured:
            raise SystemExit(f"{SIGN_PASSWORD_ENV} is configured without {SIGN_CERT_ENV}")
        if cli_required is not None and cli_required is not cert_configured:
            raise SystemExit(
                f"signing requirement mismatch: CLI requested {cli_required} but "
                f"{SIGN_CERT_CONFIGURED_ENV} is {str(cert_configured).lower()}"
            )
        return cert_configured
    if pass_configured:
        raise SystemExit(f"{SIGN_PASSWORD_ENV} is configured without {SIGN_CERT_ENV}")
    if cli_required is not None:
        return cli_required
    raise SystemExit(
        f"set {SIGN_CERT_CONFIGURED_ENV} to 'true' or 'false' to verify Windows signature requirement"
    )


def _manifest_version(path: Path, section: str) -> str:
    text = path.read_text(encoding="utf-8")
    if sys.version_info >= (3, 11):
        return tomllib.loads(text)[section]["version"]
    # Python 3.10 has no tomllib. Accept only the literal version declarations
    # used by our two manifests, never a dependency's version.
    active = False
    versions = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            active = line == f"[{section}]"
        elif active and (match := re.fullmatch(r'version\s*=\s*"([0-9.]+)"', line)):
            versions.append(match[1])
    if len(versions) != 1:
        raise SystemExit(f"missing or ambiguous version in {path.name}")
    return versions[0]


def _repo_version(root: Path) -> str:
    version = _manifest_version(root / "pyproject.toml", "project")
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise SystemExit(f"invalid project version in pyproject.toml: {version!r}")
    for rel in ("desktop/package.json", "desktop/src-tauri/tauri.conf.json"):
        actual = json.loads((root / rel).read_text(encoding="utf-8"))["version"]
        if actual != version:
            raise SystemExit(f"version mismatch in {rel}")
    cargo_version = _manifest_version(root / "desktop/src-tauri/Cargo.toml", "package")
    if cargo_version != version:
        raise SystemExit("Cargo package version differs from project version")
    return version


def resolve_release_version(environ=None, *, root: Path = ROOT) -> str:
    """Validate RELEASE_VERSION and/or RELEASE_TAG against strict format and repo manifests."""
    environ = os.environ if environ is None else environ
    version = _repo_version(root)
    has_version = "RELEASE_VERSION" in environ
    has_tag = "RELEASE_TAG" in environ
    if not has_version and not has_tag:
        raise SystemExit(f"set RELEASE_VERSION or RELEASE_TAG to match project version {version}")
    if has_version:
        raw_version = environ["RELEASE_VERSION"]
        if not VERSION_RE.fullmatch(raw_version):
            raise SystemExit(f"invalid release version format: {raw_version!r} (expected X.Y.Z)")
        if raw_version != version:
            raise SystemExit(f"release version {raw_version!r} must match project version {version}")
    if has_tag:
        raw_tag = environ["RELEASE_TAG"]
        if not TAG_RE.fullmatch(raw_tag):
            raise SystemExit(f"invalid release tag format: {raw_tag!r} (expected vX.Y.Z)")
        if raw_tag != f"v{version}":
            raise SystemExit(f"release tag {raw_tag!r} must match project version v{version}")
        ref_type = environ.get(REF_TYPE_ENV)
        if ref_type != "tag":
            raise SystemExit(
                f"desktop release requires {REF_TYPE_ENV}='tag' (got {ref_type!r})"
            )
    elif REF_TYPE_ENV in environ and environ[REF_TYPE_ENV] != "tag":
        raise SystemExit(
            f"desktop release requires {REF_TYPE_ENV}='tag' (got {environ[REF_TYPE_ENV]!r})"
        )
    if has_version and has_tag and environ["RELEASE_TAG"] != f"v{environ['RELEASE_VERSION']}":
        raise SystemExit("RELEASE_TAG and RELEASE_VERSION disagree")
    return version


def _safe_rel_path(root: Path, rel: str, what: str) -> Path:
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel or ".." in Path(rel).parts:
        raise SystemExit(f"invalid {what} path in prepared metadata: {rel!r}")
    resolved_root = root.resolve()
    resolved = (resolved_root / rel).resolve()
    try:
        resolved.relative_to(resolved_root)
    except ValueError:
        raise SystemExit(f"{what} escapes repository root: {rel!r}") from None
    return resolved


def write_windows_bundle_config(
    root: Path = ROOT,
    *,
    require_signing: bool = False,
    environ=None,
) -> Path:
    """Write dist/windows-bundle.conf.json without inline quoted Python commands."""
    environ = os.environ if environ is None else environ
    required = require_signing or environ.get(SIGN_REQUIRED_ENV) == "1"
    has_cert = bool(environ.get(SIGN_CERT_ENV, "").strip())
    if required and not has_cert:
        raise SystemExit(f"signing is required but {SIGN_CERT_ENV} is not set")
    # NSIS embeds this command inside !uninstfinalize. Inline Python containing
    # quotes breaks its grammar; pass a script path as an ordinary argument.
    # Without a certificate (optional builds only), omit the hook instead of a no-op signer.
    sign_command = None
    if has_cert:
        sign_command = {"cmd": "python", "args": [str(root / "scripts/sign_windows.py"), "%1"]}
    overlay = {"bundle": {"windows": {"signCommand": sign_command}}}
    out = root / "dist/windows-bundle.conf.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(overlay, indent=2) + "\n", encoding="utf-8")
    return out


def prepare_inputs(
    target: str,
    version: str,
    *,
    root: Path = ROOT,
    downloader=urllib.request.urlretrieve,
    runner=subprocess.run,
) -> dict:
    """Download/verify locked CPython, build wheel via sdist, warm uv cache, record metadata."""
    spec = lock_target(load_lock(root / "scripts/build-inputs.lock.json"), target)
    inputs = root / "dist" / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    archive = inputs / spec["python"]["archive"]
    downloader(spec["python"]["url"], archive)
    archive_hash = verify_file(archive, spec["python"]["sha256"], "CPython archive")
    wheel_dir = root / "dist" / "wheel" / version
    if wheel_dir.exists():
        shutil.rmtree(wheel_dir)
    # Build through a fresh sdist so an old build/lib tree cannot reintroduce deleted modules.
    runner([sys.executable, "-m", "build", "--outdir", str(wheel_dir)], cwd=root, check=True)
    wheels = sorted(wheel_dir.glob("*.whl"))
    if len(wheels) != 1:
        raise SystemExit("expected exactly one freshly built project wheel")
    wheel = wheels[0]
    wheel_hash = sha256_file(wheel)
    # The release builder deliberately installs offline. Populate that same uv cache first
    # using the exact platform, Python version and hashed dependency lock it will consume.
    cache_site = root / "dist" / "cache-site"
    common = [
        "uv", "pip", "install", "--no-deps", "--target", str(cache_site),
        "--python-platform", spec["rust_target"], "--python-version", "3.12",
    ]
    runner(
        [*common, "--require-hashes", "-r", str(root / "scripts/cli-bundle-requirements.txt")],
        cwd=root,
        check=True,
    )
    runner([*common, str(wheel)], cwd=root, check=True)
    metadata = {
        "schema": 1,
        "target": target,
        "version": version,
        "archive": archive.resolve().relative_to(root.resolve()).as_posix(),
        "archive_sha256": archive_hash,
        "wheel": wheel.resolve().relative_to(root.resolve()).as_posix(),
        "wheel_sha256": wheel_hash,
    }
    (inputs / f"prepared-{target}.json").write_text(
        json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
    )
    return metadata


def _load_prepared_inputs(target: str, version: str, root: Path) -> dict:
    path = root / "dist" / "inputs" / f"prepared-{target}.json"
    if not path.is_file():
        raise SystemExit(f"prepared inputs missing: {path} (run --phase inputs first)")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SystemExit(f"prepared inputs unreadable: {path}") from None
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise SystemExit(f"invalid prepared inputs schema: {path}")
    if data.get("target") != target or data.get("version") != version:
        raise SystemExit(f"prepared inputs mismatch for {target} {version}")
    return data


def build_bundle(
    target: str,
    version: str,
    prepared: dict | None = None,
    *,
    root: Path = ROOT,
    require_signing: bool = False,
    environ=None,
    runner=subprocess.run,
) -> None:
    """Build and verify the offline CLI bundle, plus Windows NSIS signing overlay."""
    environ = os.environ if environ is None else environ
    effective_require_signing = require_signing or (
        target == "windows" and environ.get(SIGN_REQUIRED_ENV) == "1"
    )
    if effective_require_signing and target != "windows":
        raise SystemExit("--require-signing is only supported for --target windows")
    if effective_require_signing and not environ.get(SIGN_CERT_ENV, "").strip():
        raise SystemExit(f"signing is required but {SIGN_CERT_ENV} is not set")
    metadata = _load_prepared_inputs(target, version, root) if prepared is None else prepared
    archive = _safe_rel_path(root, metadata.get("archive", ""), "archive")
    wheel = _safe_rel_path(root, metadata.get("wheel", ""), "wheel")
    verify_file(archive, metadata.get("archive_sha256", ""), "CPython archive")
    wheel_hash = verify_file(wheel, metadata.get("wheel_sha256", ""), "project wheel")
    command = [
        sys.executable, "scripts/build_cli_release.py",
        "--target", target,
        "--python-archive", str(archive),
        "--wheel", str(wheel),
        "--wheel-sha256", wheel_hash,
        "--version", version,
    ]
    if effective_require_signing:
        command.append("--require-signing")
    build_env = dict(environ) if (target == "windows" and effective_require_signing) else strip_signing_env(environ)
    runner(command, cwd=root, check=True, env=build_env)
    launcher = root / LAUNCHER_REL[target]
    probe_env = strip_signing_env(environ)
    result = runner([str(launcher), "--version"], cwd=archive.parent, check=True,
                    capture_output=True, text=True, env=probe_env)
    if not result.stdout.strip().endswith(version):
        raise SystemExit(f"bundled CLI version mismatch: {result.stdout!r}")
    print(result.stdout.strip())
    if target == "windows":
        write_windows_bundle_config(root, require_signing=effective_require_signing, environ=environ)


def verify_windows_signatures(
    items: list[tuple[str, Path]],
    version: str,
    *,
    require_signature: bool = False,
    runner=subprocess.run,
    signtool: str | None = None,
) -> dict:
    """Verify Authenticode signatures with signtool and return a secret-free report."""
    if not require_signature:
        return {
            "schema": 1,
            "target": "windows",
            "version": version,
            "required": False,
            "verified": False,
            "status": "skipped_unsigned",
            "tool": None,
            "files": [],
        }
    tool = signtool or shutil.which("signtool") or shutil.which("signtool.exe")
    if not tool:
        raise SystemExit("signtool.exe not found; cannot verify Windows signatures")
    records = []
    for role, path in items:
        if not path.is_file():
            raise SystemExit(f"missing Windows file to verify: {path}")
        result = runner([tool, "verify", "/pa", str(path)], capture_output=True, text=True)
        if result.returncode != 0:
            raise SystemExit(
                f"Windows signature verification failed for {path.name} (exit {result.returncode})"
            )
        records.append({
            "role": role,
            "file": path.name,
            "sha256": sha256_file(path),
            "returncode": result.returncode,
            "verified": True,
        })
    return {
        "schema": 1,
        "target": "windows",
        "version": version,
        "required": True,
        "verified": True,
        "status": "verified",
        "tool": "signtool verify /pa",
        "files": records,
    }


def stage_release_artifacts(
    target: str,
    version: str,
    *,
    root: Path = ROOT,
    require_signature: bool = False,
    runner=subprocess.run,
    signtool: str | None = None,
) -> Path:
    """Collect expected packages, write SHA-256 checksums and Windows signature report."""
    if target not in PACKAGE_PATTERNS:
        raise SystemExit(f"unknown release target: {target!r}")
    if require_signature and target != "windows":
        raise SystemExit("--require-signature is only supported for --target windows")
    assets = []
    for pattern in PACKAGE_PATTERNS[target]:
        matches = sorted(root.glob(pattern))
        if not matches:
            raise SystemExit(f"missing release package: {pattern}")
        for match in matches:
            if not match.is_file() or match.stat().st_size == 0:
                raise SystemExit(f"invalid or empty release package: {match}")
        assets.extend(matches)
    staging = root / "dist/release-assets" / target
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    normalized = []
    names = set()
    for asset in assets:
        # GitHub replaces spaces and special characters in asset names. Normalize before
        # hashing/naming the checksum entries so the downloaded files remain verifiable.
        name = re.sub(r"[^A-Za-z0-9._-]", ".", asset.name)
        if name in names:
            raise SystemExit(f"duplicate normalized asset name: {name}")
        names.add(name)
        destination = staging / name
        shutil.copy2(asset, destination)
        normalized.append(destination)
    checksums = staging / f"SHA256SUMS-{target}.txt"
    checksums.write_text(
        "".join(f"{sha256_file(asset)}  {asset.name}\n" for asset in normalized),
        encoding="utf-8",
        newline="\n",
    )
    if target == "windows":
        verify_items = [("installer", asset) for asset in normalized]
        if require_signature:
            verify_items.append(("cli_launcher", root / LAUNCHER_REL["windows"]))
        report = verify_windows_signatures(
            verify_items,
            version,
            require_signature=require_signature,
            runner=runner,
            signtool=signtool,
        )
        (staging / SIGNATURE_REPORT_NAME).write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8"
        )
    return staging


def _validate_windows_signature_report(
    report: object,
    *,
    version: str,
    require_signature: bool,
    hashes: dict[str, str],
) -> None:
    if not isinstance(report, dict):
        raise SystemExit("invalid Windows signature verification report: expected JSON object")
    if type(report.get("schema")) is not int or report["schema"] != 1:
        raise SystemExit("invalid Windows signature verification report schema")
    if report.get("target") != "windows":
        raise SystemExit("invalid Windows signature verification report target")
    report_version = report.get("version")
    if not isinstance(report_version, str) or report_version != version:
        raise SystemExit(
            f"Windows signature verification report version mismatch: expected {version!r}, got {report_version!r}"
        )
    required = report.get("required")
    verified = report.get("verified")
    status = report.get("status")
    files = report.get("files")
    if not isinstance(required, bool) or not isinstance(verified, bool):
        raise SystemExit("invalid Windows signature verification report: required and verified must be booleans")
    if not isinstance(status, str) or not isinstance(files, list) or "tool" not in report:
        raise SystemExit("invalid Windows signature verification report: missing status, tool, or files")
    if required is not require_signature:
        if require_signature:
            raise SystemExit("Windows signature verification report indicates required signature is unverified")
        raise SystemExit("Windows signature verification report requirement does not match expected unsigned build")
    if not require_signature:
        if verified is not False or status != "skipped_unsigned" or report.get("tool") is not None or files != []:
            raise SystemExit("invalid unsigned Windows signature verification report state")
        return
    if verified is not True:
        raise SystemExit("Windows signature verification report indicates required signature is unverified")
    if status != "verified":
        raise SystemExit("Windows signature verification report has inconsistent status")
    if report.get("tool") != SIGNATURE_TOOL_NAME:
        raise SystemExit("Windows signature verification report has unexpected tool")
    expected_launcher = Path(LAUNCHER_REL["windows"]).name
    verified_installers: dict[str, str] = {}
    verified_launchers: list[str] = []
    for entry in files:
        if not isinstance(entry, dict):
            raise SystemExit("invalid entry in Windows signature verification report")
        role = entry.get("role")
        name = entry.get("file")
        digest = entry.get("sha256")
        if role not in ("installer", "cli_launcher"):
            raise SystemExit(f"unexpected role in Windows signature verification report: {role!r}")
        if (
            not isinstance(name, str)
            or not name
            or "/" in name
            or "\\" in name
            or ".." in Path(name).parts
        ):
            raise SystemExit(f"invalid file name in Windows signature verification report: {name!r}")
        if not isinstance(digest, str) or not HEX64_RE.fullmatch(digest):
            raise SystemExit(f"invalid sha256 in Windows signature verification report for {name}")
        if type(entry.get("returncode")) is not int or entry["returncode"] != 0:
            raise SystemExit(f"Windows signature verification did not succeed for {name}")
        if entry.get("verified") is not True:
            raise SystemExit(f"Windows signature verification entry not verified for {name}")
        if role == "installer":
            if name in verified_installers:
                raise SystemExit(f"duplicate installer entry in Windows signature verification report: {name}")
            verified_installers[name] = digest
        else:
            verified_launchers.append(name)
    if set(verified_installers.keys()) != set(hashes.keys()):
        raise SystemExit("Windows signature verification installer set does not match staged assets")
    for name, expected_hash in hashes.items():
        if verified_installers.get(name) != expected_hash:
            raise SystemExit(f"Windows signature verification missing or mismatched for {name}")
    if verified_launchers != [expected_launcher]:
        raise SystemExit(
            f"Windows signature verification must include exactly one {expected_launcher} cli_launcher record"
        )


def verify_staged_artifacts(
    target: str,
    *,
    root: Path = ROOT,
    version: str | None = None,
    require_signature: bool = True,
) -> tuple[list[Path], Path]:
    """Verify staged checksums, required installer formats, and Windows signature report."""
    staging = root / "dist/release-assets" / target
    checksums = staging / f"SHA256SUMS-{target}.txt"
    if not checksums.is_file():
        raise SystemExit(f"missing checksum file: {checksums}")
    lines = [line for line in checksums.read_text(encoding="utf-8").splitlines() if line]
    if not lines:
        raise SystemExit(f"empty checksum file: {checksums}")
    seen: set[str] = set()
    assets: list[Path] = []
    hashes: dict[str, str] = {}
    for line in lines:
        match = CHECKSUM_LINE_RE.fullmatch(line)
        if not match:
            raise SystemExit(f"malformed checksum entry in {checksums}: {line!r}")
        expected_hash, name = match.groups()
        if name in seen or ".." in Path(name).parts:
            raise SystemExit(f"duplicate or unsafe asset name in {checksums}: {name!r}")
        seen.add(name)
        asset = staging / name
        if not asset.is_file() or asset.stat().st_size == 0:
            raise SystemExit(f"missing or empty staged asset: {asset}")
        actual_hash = sha256_file(asset)
        if actual_hash != expected_hash:
            raise SystemExit(f"checksum mismatch for {asset.name}: expected {expected_hash}, got {actual_hash}")
        assets.append(asset)
        hashes[name] = actual_hash
    for ext in REQUIRED_EXTENSIONS[target]:
        if not any(asset.name.endswith(ext) for asset in assets):
            raise SystemExit(f"missing required {target} package with extension {ext}")
    if target == "windows":
        if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
            raise SystemExit("expected release version is required to verify Windows artifacts")
        if not isinstance(require_signature, bool):
            raise SystemExit("require_signature must be a boolean")
        report_path = staging / SIGNATURE_REPORT_NAME
        if not report_path.is_file():
            raise SystemExit(f"missing Windows signature verification report: {report_path}")
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise SystemExit(f"unreadable Windows signature verification report: {report_path}") from None
        _validate_windows_signature_report(
            report,
            version=version,
            require_signature=require_signature,
            hashes=hashes,
        )
    return assets, checksums


def _fetch_draft_release(tag: str, *, root: Path, runner) -> dict[str, str | None]:
    """Verify ``tag`` is still a draft release and return its existing asset digests."""
    result = runner(
        ["gh", "release", "view", tag, "--json", "tagName,isDraft,assets"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise SystemExit(f"failed to inspect release {tag} (exit {result.returncode})")
    try:
        data = json.loads(result.stdout)
    except ValueError:
        raise SystemExit(f"invalid release metadata returned for {tag}") from None
    if not isinstance(data, dict) or data.get("tagName") != tag:
        raise SystemExit(f"release metadata tag mismatch for {tag}")
    if data.get("isDraft") is not True:
        raise SystemExit(f"refusing to modify non-draft or published release {tag}")
    raw_assets = data.get("assets")
    if not isinstance(raw_assets, list):
        raise SystemExit(f"invalid assets list in release metadata for {tag}")
    existing: dict[str, str | None] = {}
    for entry in raw_assets:
        if not isinstance(entry, dict):
            raise SystemExit(f"invalid asset entry in release metadata for {tag}")
        name = entry.get("name")
        if not isinstance(name, str) or not name or name in existing:
            raise SystemExit(f"invalid or duplicate asset name in release metadata for {tag}")
        digest = entry.get("digest")
        if digest is not None and not isinstance(digest, str):
            raise SystemExit(f"invalid asset digest in release metadata for {name}")
        existing[name] = digest
    return existing


def _plan_draft_uploads(tag: str, files: list[Path], existing_assets: dict[str, str | None]) -> list[Path]:
    """Skip already-uploaded identical draft assets; refuse any conflicting or unverifiable overwrite."""
    to_upload: list[Path] = []
    for path in files:
        if path.name not in existing_assets:
            to_upload.append(path)
            continue
        expected_digest = f"sha256:{sha256_file(path)}"
        if existing_assets[path.name] == expected_digest:
            continue
        raise SystemExit(
            f"refusing to overwrite existing draft asset {path.name} on {tag} "
            f"(digest mismatch or unavailable)"
        )
    return to_upload


def prepare_draft_release(version: str, *, root: Path = ROOT, runner=subprocess.run) -> None:
    """Reuse an existing draft release for ``v<version>`` or create one verified against the tag."""
    tag = f"v{version}"
    result = runner(
        ["gh", "release", "view", tag, "--json", "tagName,isDraft"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        try:
            data = json.loads(result.stdout)
        except ValueError:
            raise SystemExit(f"invalid release metadata returned for {tag}") from None
        if not isinstance(data, dict) or data.get("tagName") != tag or data.get("isDraft") is not True:
            raise SystemExit(f"refusing to reuse non-draft or mismatched release {tag}")
        return
    if "release not found" not in (result.stderr or "").lower():
        raise SystemExit(f"failed to inspect release {tag} (exit {result.returncode})")
    notes = root / f"docs/desktop-release-{version}.md"
    if not notes.is_file():
        raise SystemExit(f"missing release notes file: {notes}")
    runner(
        [
            "gh", "release", "create", tag,
            "--verify-tag", "--draft",
            "--title", f"Multi Search {tag}",
            "--notes-file", notes.relative_to(root).as_posix(),
        ],
        cwd=root,
        check=True,
    )


def publish_release(
    version: str,
    *,
    root: Path = ROOT,
    require_windows_signature: bool = True,
    runner=subprocess.run,
) -> None:
    """Verify every target's staged artifact and draft status before uploading and publishing."""
    tag = f"v{version}"
    verified = {
        target: verify_staged_artifacts(
            target,
            root=root,
            version=version,
            require_signature=require_windows_signature,
        )
        for target in TARGETS
    }
    all_files = [path for target in TARGETS for path in (*verified[target][0], verified[target][1])]
    existing = _fetch_draft_release(tag, root=root, runner=runner)
    _plan_draft_uploads(tag, all_files, existing)
    for target in TARGETS:
        assets, checksums = verified[target]
        existing = _fetch_draft_release(tag, root=root, runner=runner)
        to_upload = _plan_draft_uploads(tag, [*assets, checksums], existing)
        if to_upload:
            runner(
                ["gh", "release", "upload", tag, *map(str, to_upload)],
                cwd=root,
                check=True,
            )
    final_existing = _fetch_draft_release(tag, root=root, runner=runner)
    for path in all_files:
        if path.name not in final_existing:
            raise SystemExit(f"expected draft asset missing before publish: {path.name}")
        actual_digest = final_existing[path.name]
        if actual_digest is not None and actual_digest != f"sha256:{sha256_file(path)}":
            raise SystemExit(f"draft asset digest mismatch before publish: {path.name}")
    runner(["gh", "release", "edit", tag, "--draft=false"], cwd=root, check=True)


def _resolve_target(cli_target: str | None, environ=None) -> str:
    environ = os.environ if environ is None else environ
    target = cli_target or environ.get("RELEASE_TARGET", "")
    if target not in TARGETS:
        raise SystemExit(f"target must be one of {', '.join(TARGETS)} (got {target!r})")
    return target


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=TARGETS)
    parser.add_argument(
        "--phase",
        choices=("all", "validate", "prepare-draft", "inputs", "bundle", "package-artifacts", "publish"),
        default="all",
    )
    parser.add_argument("--require-signing", action="store_true")
    parser.add_argument("--require-signature", action="store_true")
    args = parser.parse_args(argv)
    version = resolve_release_version()
    if args.phase == "validate":
        print(version)
        return
    if args.phase == "prepare-draft":
        prepare_draft_release(version)
        return
    if args.phase == "publish":
        cli_req = True if args.require_signature else None
        require_sig = resolve_windows_signature_requirement(os.environ, cli_required=cli_req)
        publish_release(version, require_windows_signature=require_sig)
        return
    target = _resolve_target(args.target)
    if args.phase == "inputs":
        prepare_inputs(target, version)
    elif args.phase == "bundle":
        build_bundle(target, version, require_signing=args.require_signing)
    elif args.phase == "package-artifacts":
        stage_release_artifacts(target, version, require_signature=args.require_signature)
    else:
        prepared = prepare_inputs(target, version)
        build_bundle(target, version, prepared=prepared, require_signing=args.require_signing)


if __name__ == "__main__":
    main()
