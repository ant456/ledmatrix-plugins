"""Remote Link plugin for LEDMatrix Remote.

Shows a QR code (plus a short text fallback) pointing at this device's own
remote settings page, so whoever is standing in front of the panel can scan
it with a phone and open it -- the same "the panel tells you how to
connect" idea already used for ESP32 Wi-Fi provisioning, applied to the
ongoing remote-access link instead of the one-time pairing step.

Text is drawn with the project's own BDF pixel fonts (via
``src.common.bdf_font``), not antialiased TrueType: a few bundled TrueType
faces exist for larger headline-style text, but antialiasing's soft grey
edges turn to mush at the tiny sizes this tile needs, where other plugins
already lean on crisp, pixel-aligned BDF strikes instead.
"""

import logging
import math
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import qrcode
from PIL import Image, ImageDraw

from src.common.bdf_font import draw_bdf_text, load_bdf_face
from src.common.font_layout import resolve_asset_path
from src.plugin_system.base_plugin import BasePlugin

logger = logging.getLogger(__name__)

#: (filename, pixel size) ladders, largest/widest first -- the first one a
#: string fits in at its own cell width is used. Entries in one ladder share
#: a pixel height, so a fallback never shifts where the line sits vertically.
_LABEL_FONTS: List[Tuple[str, int]] = [("5x7.bdf", 7), ("4x6.bdf", 6)]
_CODE_FONTS: List[Tuple[str, int]] = [("8x13B.bdf", 13), ("7x13B.bdf", 13), ("6x13B.bdf", 13)]
_DOMAIN_FONTS: List[Tuple[str, int]] = [("4x6.bdf", 6)]


class RemoteLinkPlugin(BasePlugin):
    def __init__(self, plugin_id: str, config: Dict[str, Any],
                 display_manager, cache_manager, plugin_manager):
        super().__init__(plugin_id, config, display_manager, cache_manager, plugin_manager)
        self._qr_cache_key: Optional[Tuple[str, int, int, Tuple[int, int, int]]] = None
        self._qr_image: Optional[Image.Image] = None

    def _measure(self, draw: ImageDraw.ImageDraw, face, text: str) -> int:
        scratch = Image.new("RGB", (max(1, len(text) * 16), 24), (0, 0, 0))
        scratch_draw = ImageDraw.Draw(scratch)
        return draw_bdf_text(scratch_draw, text, 0, 0, face, (0, 0, 0), clip=scratch.size)

    def _fit_bdf(self, draw: ImageDraw.ImageDraw, text: str, ladder: List[Tuple[str, int]],
                 max_width: int):
        """The first (face, width) in ``ladder`` that fits ``text``, else the narrowest one."""
        best = None
        for filename, size in ladder:
            path = resolve_asset_path(f"assets/fonts/{filename}")
            try:
                face, _ = load_bdf_face(path, size)
            except Exception as e:
                logger.debug("Could not load BDF font %s: %s", filename, e)
                continue
            width = self._measure(draw, face, text)
            if width <= max_width:
                return face, width
            best = (face, width)
        return best

    def _derive_code(self, public_url: str) -> str:
        configured = str(self.config.get("code", "") or "").strip()
        if configured:
            return configured.upper()
        host = urlparse(public_url).hostname or ""
        return (host.split(".")[0] if host else "").upper()

    def _get_qr_image(self, public_url: str, box_size: int, border: int,
                       color: Tuple[int, int, int]) -> Optional[Image.Image]:
        cache_key = (public_url, box_size, border, color)
        if self._qr_cache_key == cache_key and self._qr_image is not None:
            return self._qr_image
        try:
            qr = qrcode.QRCode(
                error_correction=qrcode.constants.ERROR_CORRECT_L,
                box_size=box_size,
                border=border,
            )
            qr.add_data(public_url)
            qr.make(fit=True)
            img = qr.make_image(fill_color=color, back_color=(0, 0, 0)).convert("RGB")
        except Exception as e:
            logger.error("Could not render QR code: %s", e)
            return None
        self._qr_cache_key = cache_key
        self._qr_image = img
        return img

    def update(self) -> None:
        """Nothing to refresh -- display() reads config live and caches the QR render itself."""

    def display(self, force_clear: bool = False) -> None:
        try:
            width = self.display_manager.matrix.width
            height = self.display_manager.matrix.height

            public_url = str(self.config.get("public_url", "") or "").strip()
            img = Image.new("RGB", (width, height), (0, 0, 0))
            draw = ImageDraw.Draw(img)

            if not public_url:
                msg = "Remote link not set up yet"
                fit = self._fit_bdf(draw, msg, _LABEL_FONTS, width - 4)
                if fit:
                    face, msg_w = fit
                    x = max(0, (width - msg_w) // 2)
                    y = max(0, (height - 7) // 2)
                    draw_bdf_text(draw, msg, x, y, face, (90, 90, 90), clip=(width, height))
                self.display_manager.image = img
                self.display_manager.update_display()
                return

            accent = self.config.get("accent_color", [80, 170, 255])
            accent = tuple(int(c) for c in accent[:3]) if isinstance(accent, (list, tuple)) and len(accent) == 3 else (80, 170, 255)
            label = str(self.config.get("label", "SCAN FOR SETTINGS") or "")
            code = self._derive_code(public_url)

            # QR code, sized to fit the panel height with a 1-module quiet zone.
            qr = self._get_qr_image(public_url, box_size=1, border=1, color=(235, 235, 235))
            qr_w = qr_h = 0
            if qr is not None:
                qr_w, qr_h = qr.size
                qr_x = 2
                qr_y = (height - qr_h) // 2
                img.paste(qr, (qr_x, qr_y))
            else:
                qr_x, qr_w = 2, 0

            # Thin divider between the QR and the text column.
            div_x = qr_x + qr_w + 4
            draw.line([(div_x, 2), (div_x, height - 3)], fill=tuple(int(c * 0.2) for c in accent))

            text_x = div_x + 4
            text_max_w = max(10, width - text_x - 3)

            if label:
                fit = self._fit_bdf(draw, label, _LABEL_FONTS, text_max_w)
                if fit:
                    face, _ = fit
                    draw_bdf_text(draw, label, text_x, 1, face, accent, clip=(width, height))

            if code:
                fit = self._fit_bdf(draw, code, _CODE_FONTS, text_max_w)
                if fit:
                    face, _ = fit
                    draw_bdf_text(draw, code, text_x, 10, face, (255, 255, 255), clip=(width, height))

            domain = (urlparse(public_url).hostname or "").upper()
            if domain:
                fit = self._fit_bdf(draw, domain, _DOMAIN_FONTS, text_max_w)
                if fit:
                    face, domain_w = fit
                    if domain_w <= text_max_w:
                        draw_bdf_text(draw, domain, text_x, height - 7, face,
                                      tuple(int(c * 0.55) for c in accent), clip=(width, height))

            # Thin pulsing accent border around the whole tile -- a quiet "this is live" cue,
            # kept off the QR itself so scanning contrast is never affected.
            phase = (time.time() % 3.0) / 3.0
            pulse = 0.55 + 0.45 * math.sin(phase * 2 * math.pi)
            border_color = tuple(max(0, min(255, int(c * pulse))) for c in accent)
            draw.rectangle([0, 0, width - 1, height - 1], outline=border_color)

            self.display_manager.image = img
            self.display_manager.update_display()
        except Exception as e:
            logger.error("Error displaying remote link: %s", e)

    def get_display_duration(self) -> float:
        return self.config.get("display_duration", 12.0)

    def validate_config(self) -> bool:
        return super().validate_config()
