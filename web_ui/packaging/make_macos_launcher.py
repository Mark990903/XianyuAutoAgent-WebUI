"""Generate a native windowless macOS '启动闲鱼助手.app' launcher bundle."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw


def _render_fish_icon(size: int) -> Image.Image:
    hi = max(size * 4, 512)
    img = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    s = lambda v: int(round(v * hi / 256.0))

    draw.rounded_rectangle(
        [s(12), s(12), s(244), s(244)],
        radius=s(62),
        fill=(255, 225, 36, 255),
        outline=(230, 196, 16, 255),
        width=max(2, s(6)),
    )
    ink = (30, 30, 26, 255)
    draw.polygon([(s(46), s(86)), (s(102), s(128)), (s(46), s(170))], fill=ink)
    draw.ellipse([s(78), s(68), s(212), s(188)], fill=ink)
    draw.polygon([(s(126), s(74)), (s(156), s(52)), (s(168), s(76))], fill=ink)
    draw.ellipse([s(162), s(102), s(184), s(124)], fill=(255, 225, 36, 255))

    resample = getattr(Image, "Resampling", Image).LANCZOS
    return img.resize((size, size), resample=resample)


def _build_icns(dest_icns: Path) -> None:
    tmp_dir = Path(tempfile.mkdtemp(prefix="xy_icns_"))
    iconset = tmp_dir / "AppIcon.iconset"
    iconset.mkdir(parents=True, exist_ok=True)
    try:
        for sz in (16, 32, 128, 256, 512):
            _render_fish_icon(sz).save(iconset / f"icon_{sz}x{sz}.png")
            _render_fish_icon(sz * 2).save(iconset / f"icon_{sz}x{sz}@2x.png")
        subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(dest_icns)],
            check=True,
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def create_launcher_app(target_dir: Path) -> Path:
    app_path = target_dir / "启动闲鱼助手.app"
    if app_path.exists():
        shutil.rmtree(app_path)

    applescript = (
        'set appPath to POSIX path of (path to me)\n'
        'set parentDir to do shell script "dirname " & quoted form of appPath\n'
        'do shell script "cd " & quoted form of parentDir & '
        '" && chmod +x ./XianyuAutoAgent 2>/dev/null || true; '
        'nohup ./XianyuAutoAgent >/dev/null 2>&1 &"\n'
    )
    subprocess.run(
        ["osacompile", "-o", str(app_path), "-e", applescript],
        check=True,
    )

    plist_path = app_path / "Contents" / "Info.plist"
    subprocess.run(
        ["/usr/libexec/PlistBuddy", "-c", "Add :LSUIElement bool true", str(plist_path)],
        check=False,
    )
    subprocess.run(
        ["/usr/libexec/PlistBuddy", "-c", "Set :LSUIElement true", str(plist_path)],
        check=False,
    )
    subprocess.run(
        ["/usr/libexec/PlistBuddy", "-c", "Set :CFBundleIconFile AppIcon", str(plist_path)],
        check=False,
    )

    res_dir = app_path / "Contents" / "Resources"
    for old_icns in res_dir.glob("*.icns"):
        old_icns.unlink()
    _build_icns(res_dir / "AppIcon.icns")

    subprocess.run(
        ["codesign", "--force", "--deep", "--sign", "-", str(app_path)],
        check=False,
    )
    return app_path


if __name__ == "__main__":
    out_dir = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()
    created = create_launcher_app(out_dir)
    print(f"Created macOS launcher app: {created}")
