"""Build and package a Microsoft Store-ready Windows x64 MSIX for Poppy."""

import argparse
import hashlib
import json
import os
import platform
import runpy
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.sax.saxutils import escape

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter

PACKAGING_DIR = Path(__file__).resolve().parent
if str(PACKAGING_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGING_DIR))

from build import AVATAR, RESOURCES, ROOT, make_icon, write_notices

DEFAULT_IDENTITY_NAME = "Antarip.PoppyDynamicNotch"
DEFAULT_PUBLISHER = "CN=057CC21C-B2A3-4E0B-9301-0FC8254129F1"
DEFAULT_PUBLISHER_DISPLAY = "Antarip"
DEFAULT_DISPLAY_NAME = "Poppy Dynamic Notch"
NUGET_SDK_BUILDTOOLS_URL = "https://www.nuget.org/api/v2/package/Microsoft.Windows.SDK.BuildTools"

MSIX_TILE_SPECS = (
    ("StoreLogo.png", 50, 50),
    ("Square44x44Logo.png", 44, 44),
    ("Square150x150Logo.png", 150, 150),
    ("Wide310x150Logo.png", 310, 150),
)


def _xml_attr(value: str) -> str:
    return escape(value, {'"': "&quot;", "'": "&apos;"})


def _find_x64_makeappx(folder: Path) -> Path | None:
    if not folder.is_dir():
        return None
    matches = sorted(
        (p for p in folder.rglob("makeappx.exe") if p.parent.name.lower() == "x64"),
        reverse=True,
    )
    return matches[0] if matches else None


def find_or_fetch_makeappx(explicit_path: Path | None) -> Path:
    if explicit_path is not None:
        return explicit_path.resolve(strict=True)

    which_path = shutil.which("makeappx.exe")
    if which_path:
        return Path(which_path).resolve(strict=True)

    kits_bin = Path(r"C:\Program Files (x86)\Windows Kits\10\bin")
    found = _find_x64_makeappx(kits_bin)
    if found:
        return found

    sdk_tools = ROOT / "build" / "sdk-tools"
    found = _find_x64_makeappx(sdk_tools)
    if found:
        return found

    sdk_tools.mkdir(parents=True, exist_ok=True)
    nupkg = sdk_tools / "Microsoft.Windows.SDK.BuildTools.nupkg"
    req = urllib.request.Request(
        NUGET_SDK_BUILDTOOLS_URL,
        headers={"User-Agent": "Poppy-MSIX-Builder/1.0"},
    )
    with urllib.request.urlopen(req, timeout=120) as resp, nupkg.open("wb") as out:
        shutil.copyfileobj(resp, out)

    with zipfile.ZipFile(nupkg, "r") as zf:
        zf.extractall(sdk_tools)
    nupkg.unlink(missing_ok=True)

    found = _find_x64_makeappx(sdk_tools)
    if not found:
        raise FileNotFoundError("makeappx.exe (x64) was not found in Microsoft.Windows.SDK.BuildTools.")
    return found


def make_msix_assets(assets_dir: Path) -> None:
    avatar = QImage(str(ROOT / AVATAR))
    if avatar.isNull():
        raise ValueError("Poppy's avatar could not be decoded.")
    assets_dir.mkdir(parents=True, exist_ok=True)
    for filename, width, height in MSIX_TILE_SPECS:
        canvas = QImage(width, height, QImage.Format.Format_ARGB32)
        canvas.fill(Qt.GlobalColor.transparent)
        side = min(width, height)
        scaled = avatar.scaled(
            side,
            side,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        painter = QPainter(canvas)
        painter.drawImage((width - scaled.width()) // 2, (height - scaled.height()) // 2, scaled)
        painter.end()
        if not canvas.save(str(assets_dir / filename), "PNG"):
            raise OSError(f"Could not save MSIX asset {filename}.")


def build_manifest(
    identity_name: str,
    publisher: str,
    msix_version: str,
    display_name: str,
    publisher_display_name: str,
) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<Package\n"
        '  xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"\n'
        '  xmlns:uap="http://schemas.microsoft.com/appx/manifest/uap/windows10"\n'
        '  xmlns:rescap="http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities"\n'
        '  xmlns:desktop="http://schemas.microsoft.com/appx/manifest/desktop/windows10"\n'
        '  IgnorableNamespaces="uap rescap desktop">\n'
        f'  <Identity Name="{_xml_attr(identity_name)}" Publisher="{_xml_attr(publisher)}" '
        f'Version="{_xml_attr(msix_version)}" ProcessorArchitecture="x64" />\n'
        "  <Properties>\n"
        f"    <DisplayName>{escape(display_name)}</DisplayName>\n"
        f"    <PublisherDisplayName>{escape(publisher_display_name)}</PublisherDisplayName>\n"
        "    <Logo>Assets\\StoreLogo.png</Logo>\n"
        "  </Properties>\n"
        "  <Dependencies>\n"
        '    <TargetDeviceFamily Name="Windows.Desktop" MinVersion="10.0.17763.0" MaxVersionTested="10.0.26100.0" />\n'
        "  </Dependencies>\n"
        "  <Resources>\n"
        '    <Resource Language="en-us" />\n'
        "  </Resources>\n"
        "  <Applications>\n"
        '    <Application Id="Poppy" Executable="Poppy.exe" EntryPoint="Windows.FullTrustApplication">\n'
        "      <uap:VisualElements\n"
        f'        DisplayName="{_xml_attr(display_name)}"\n'
        '        Description="Dynamic Notch &amp; Productivity Island for Windows"\n'
        '        BackgroundColor="transparent"\n'
        '        Square150x150Logo="Assets\\Square150x150Logo.png"\n'
        '        Square44x44Logo="Assets\\Square44x44Logo.png">\n'
        '        <uap:DefaultTile Wide310x150Logo="Assets\\Wide310x150Logo.png" />\n'
        "      </uap:VisualElements>\n"
        "      <Extensions>\n"
        '        <desktop:Extension Category="windows.startupTask" Executable="Poppy.exe" EntryPoint="Windows.FullTrustApplication">\n'
        f'          <desktop:StartupTask TaskId="PoppyStartup" Enabled="false" DisplayName="{_xml_attr(display_name)}" />\n'
        "        </desktop:Extension>\n"
        "      </Extensions>\n"
        "    </Application>\n"
        "  </Applications>\n"
        "  <Capabilities>\n"
        '    <rescap:Capability Name="runFullTrust" />\n'
        "  </Capabilities>\n"
        "</Package>\n"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--makeappx", type=Path, help="Path to makeappx.exe (x64)")
    parser.add_argument("--identity-name", default=DEFAULT_IDENTITY_NAME)
    parser.add_argument("--publisher", default=DEFAULT_PUBLISHER)
    parser.add_argument("--publisher-display-name", default=DEFAULT_PUBLISHER_DISPLAY)
    parser.add_argument("--display-name", default=DEFAULT_DISPLAY_NAME)
    args = parser.parse_args()

    if sys.platform != "win32" or sys.version_info[:2] != (3, 11) or platform.machine() != "AMD64" or sys.maxsize <= 2**32:
        parser.error("Build with 64-bit Python 3.11 on Windows x64.")

    version = runpy.run_path(str(ROOT / "core" / "__init__.py"))["APP_VERSION"]
    msix_version = f"{version}.0"

    defaults = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    media = defaults.get("media", {})
    if media.get("spotify_sp_dc") or media.get("spotify_sp_dc_protected"):
        raise ValueError("The bundled defaults contain a Spotify credential.")
    dictation = defaults.get("dictation", {})
    if set(dictation) - {
        "enabled", "cleanup", "auto_paste", "streaming", "speech_languages", "output_script",
        "style", "vocabulary", "snippets", "hold_to_talk", "voice_editing", "continuation_context",
    } or dictation.get("enabled"):
        raise ValueError("The bundled defaults must keep voice typing disabled and omit credentials.")

    build_dir = ROOT / "build"
    dist = ROOT / "dist"
    for directory in (build_dir, dist):
        if directory.resolve().parent != ROOT:
            raise ValueError(f"Build path is outside the checkout: {directory}")
        directory.mkdir(exist_ok=True)

    makeappx = find_or_fetch_makeappx(args.makeappx)

    with TemporaryDirectory(prefix="msix-", dir=build_dir) as temporary:
        work = Path(temporary)
        package = work / "source" / "poppy"
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
        shutil.copyfile(ROOT / "main.py", package / "main.py")
        for name in ("core", "ui"):
            shutil.copytree(ROOT / name, package / name, ignore=shutil.ignore_patterns("__pycache__"))

        icon = work / "poppy.ico"
        make_icon(icon)
        command = [
            sys.executable, "-m", "PyInstaller", "--clean", "--noconfirm", "--noupx",
            "--onedir", "--windowed", "--name", "Poppy", "--log-level", "WARN",
            "--icon", str(icon), "--paths", str(package.parent),
            "--distpath", str(work / "bundle"), "--workpath", str(work / "freeze"),
            "--specpath", str(work),
        ]
        for name in RESOURCES:
            target = (Path("poppy") / name).parent.as_posix()
            command.extend(("--add-data", f"{ROOT / name}:{target}"))

        # Dependency discovery must not pick up DLLs from developer tools on PATH.
        windows = Path(os.environ["SystemRoot"])
        build_env = dict(
            os.environ,
            PATH=os.pathsep.join(map(str, (Path(sys.executable).parent, windows / "System32", windows))),
        )
        subprocess.run([*command, str(package / "main.py")], check=True, cwd=work, env=build_env)

        bundle = work / "bundle" / "Poppy"
        write_notices(bundle / "Third-party")
        shutil.copyfile(ROOT / "LICENSE", bundle / "LICENSE")
        shutil.copyfile(ROOT / "PRIVACY.md", bundle / "PRIVACY.md")
        shutil.copyfile(ROOT / "README.md", bundle / "README.md")
        subprocess.run([str(bundle / "Poppy.exe"), "--check-install"], check=True, timeout=30, cwd=work)

        make_msix_assets(bundle / "Assets")
        manifest = build_manifest(
            identity_name=args.identity_name,
            publisher=args.publisher,
            msix_version=msix_version,
            display_name=args.display_name,
            publisher_display_name=args.publisher_display_name,
        )
        (bundle / "AppxManifest.xml").write_text(manifest, encoding="utf-8")

        msix_path = work / f"Poppy-{version}-x64.msix"
        subprocess.run([str(makeappx), "pack", "/v", "/o", "/d", str(bundle), "/p", str(msix_path)], check=True)

        with msix_path.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        digest_path = msix_path.with_suffix(".msix.sha256")
        digest_path.write_text(f"{checksum}  {msix_path.name}\n", encoding="ascii")

        os.replace(msix_path, dist / msix_path.name)
        os.replace(digest_path, dist / digest_path.name)

    print(dist / f"Poppy-{version}-x64.msix")
    print(f"SHA-256 {checksum}")


if __name__ == "__main__":
    main()
