from __future__ import annotations

import sys
import threading
import webbrowser
from typing import Callable


def _hide_macos_dock_icon() -> None:
    """Make macOS treat the process as a pure menu-bar accessory (no Dock Python icon)."""
    if sys.platform != "darwin":
        return
    try:
        from AppKit import NSApplication, NSApplicationActivationPolicyAccessory  # type: ignore

        NSApplication.sharedApplication().setActivationPolicy_(
            NSApplicationActivationPolicyAccessory
        )
    except Exception:
        pass


def _create_fish_icon_image():
    """Render a crisp anti-aliased brand fish icon via 4x supersampling + LANCZOS."""
    from PIL import Image, ImageDraw

    # Draw at 256x256 (4x supersampling) then LANCZOS-downsample for razor-sharp edges
    hi = 256
    target = 64
    img = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded yellow badge (#ffe124) with subtle border
    draw.rounded_rectangle(
        [12, 12, 244, 244],
        radius=62,
        fill=(255, 225, 36, 255),
        outline=(230, 196, 16, 255),
        width=6,
    )

    # Dark fish silhouette (#1e1e1a)
    ink = (30, 30, 26, 255)
    # Tail
    draw.polygon([(46, 86), (102, 128), (46, 170)], fill=ink)
    # Body
    draw.ellipse([78, 68, 212, 188], fill=ink)
    # Dorsal fin accent
    draw.polygon([(126, 74), (156, 52), (168, 76)], fill=ink)
    # Eye (bright yellow dot)
    draw.ellipse([162, 102, 184, 124], fill=(255, 225, 36, 255))

    resample = getattr(Image, "Resampling", Image).LANCZOS
    return img.resize((target, target), resample=resample)


class TrayController:
    """Runs a native macOS menu-bar / Windows system-tray icon on the main thread."""

    def __init__(
        self,
        url: str,
        on_restart_bot: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        self._url = url
        self._on_restart_bot = on_restart_bot
        self._on_quit = on_quit
        self._icon = None

    def stop(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass

    def run_blocking(self) -> None:
        _hide_macos_dock_icon()
        import pystray

        def _open_ui(_icon, _item) -> None:
            try:
                webbrowser.open(self._url)
            except Exception:
                pass

        def _restart(_icon, _item) -> None:
            threading.Thread(target=self._on_restart_bot, daemon=True).start()

        def _quit(_icon, _item) -> None:
            self.stop()
            self._on_quit()

        menu = pystray.Menu(
            pystray.MenuItem("打开控制台", _open_ui, default=True),
            pystray.MenuItem("重启机器人", _restart),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出软件", _quit),
        )
        self._icon = pystray.Icon(
            name="XianyuAutoAgent",
            icon=_create_fish_icon_image(),
            title="XianyuAutoAgent 闲鱼 AI 客服",
            menu=menu,
        )

        def _setup(icon) -> None:
            icon.visible = True
            if sys.platform == "darwin":
                try:
                    import io
                    import AppKit  # type: ignore
                    import Foundation  # type: ignore

                    buf = io.BytesIO()
                    _create_fish_icon_image().save(buf, format="PNG")
                    ns_data = Foundation.NSData.dataWithBytes_length_(buf.getvalue(), len(buf.getvalue()))
                    ns_img = AppKit.NSImage.alloc().initWithData_(ns_data)
                    ns_img.setSize_(Foundation.NSMakeSize(19, 19))
                    icon._icon_image = ns_img
                    icon._status_item.button().setImage_(ns_img)
                except Exception:
                    pass

        self._icon.run(setup=_setup)
