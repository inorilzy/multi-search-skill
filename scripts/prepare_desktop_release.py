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
import tomllib
import urllib.request

from build_inputs import load_lock, lock_target, sha256_file, verify_file

ROOT = Path(__file__).resolve().parents[1]
VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
TAG_RE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
CHECKSUM_LINE_RE = re.compile(r"^([0-9a-f]{64})  ([A-Za-z0-9._-]+)$")
SIGN_CERT_ENV = "WINDOWS_SIGN_CERT_BASE64"
SIGN_REQUIRED_ENV = "WINDOWS_SIGN_REQUIRED"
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


def _repo_version(root: Path) -> str:
    version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise SystemExit(f"invalid project version in pyproject.toml: {version!r}")
    for rel in ("desktop/package.json", "desktop/src-tauri/tauri.conf.json"):
        actual = json.loads((root / rel).read_text(encoding="utf-8"))["version"]
        if actual != version:
            raise SystemExit(f"version mismatch in {rel}")
    cargo_version = tomllib.loads(
        (root / "desktop/src-tauri/Cargo.toml").read_text(encoding="utf-8")
    )["package"]["version"]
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
    runner(command, cwd=root, check=True)
    launcher = root / LAUNCHER_REL[target]
    result = runner([str(launcher), "--version"], cwd=archive.parent, check=True,
                    capture_output=True, text=True)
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


def verify_staged_artifacts(target: str, *, root: Path = ROOT) -> tuple[list[Path], Path]:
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
        report_path = staging / SIGNATURE_REPORT_NAME
        if not report_path.is_file():
            raise SystemExit(f"missing Windows signature verification report: {report_path}")
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise SystemExit(f"unreadable Windows signature verification report: {report_path}") from None
        if (not isinstance(report, dict) or report.get("schema") != 1
                or report.get("target") != "windows"):
            raise SystemExit("invalid Windows signature verification report")
        if report.get("required") and not report.get("verified"):
            raise SystemExit("Windows signature verification report indicates required signature is unverified")
        if report.get("verified"):
            if report.get("status") != "verified":
                raise SystemExit("Windows signature verification report has inconsistent status")
            verified_installers = {
                entry["file"]: entry.get("sha256")
                for entry in report.get("files", [])
                if isinstance(entry, dict) and entry.get("role") == "installer" and entry.get("verified") is True
            }
            for asset in assets:
                if verified_installers.get(asset.name) != hashes[asset.name]:
                    raise SystemExit(f"Windows signature verification missing or mismatched for {asset.name}")
    return assets, checksums


def publish_release(version: str, *, root: Path = ROOT, runner=subprocess.run) -> None:
    """Verify every target's staged artifact before uploading to the draft release and publishing."""
    tag = f"v{version}"
    verified = {target: verify_staged_artifacts(target, root=root) for target in TARGETS}
    for target in TARGETS:
        assets, checksums = verified[target]
        runner(
            ["gh", "release", "upload", tag, *map(str, assets), str(checksums), "--clobber"],
            cwd=root,
            check=True,
        )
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
        choices=("all", "validate", "inputs", "bundle", "package-artifacts", "publish"),
        default="all",
    )
    parser.add_argument("--require-signing", action="store_true")
    parser.add_argument("--require-signature", action="store_true")
    args = parser.parse_args(argv)
    version = resolve_release_version()
    if args.phase == "validate":
        print(version)
        return
    if args.phase == "publish":
        publish_release(version)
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
