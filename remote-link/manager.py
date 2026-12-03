"""Remote Link plugin for LEDMatrix Remote.

Shows a QR code (plus a short text fallback) pointing at this device's own
remote settings page, so whoever is standing in front of the panel can scan
it with a phone and open it -- the same "the panel itself tells you how to
connect" idea already used for Wi-Fi setup on the ESP32 side, just for the
ongoing remote-settings link instead of the one-time pairing step.
"""

import logging
import math
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

import qrcode
from PIL import Image, ImageDraw, ImageFont

from src.plugin_system.base_plugin import BasePlugin

logger = logging.getLogger(__name__)

_FONT_DIR = Path(__file__).resolve().parent.parent.parent / "assets" / "fonts" / "linux-compat"


class RemoteLinkPlugin(BasePlugin):
    def __init__(self, plugin_id: str, config: Dict[str, Any],
                 display_manager, cache_manager, plugin_manager):
        super().__init__(plugin_id, config, display_manager, cache_manager, plugin_manager)
        self._label_font_path = self._font_path("DejaVuSans-Bold.ttf")
        self._code_font_path = self._font_path("DejaVuSansMono-Bold.ttf")

        self._qr_cache_key: Optional[Tuple[str, int, int, Tuple[int, int, int]]] = None
        self._qr_image: Optional[Image.Image] = None

    def _font_path(self, name: str) -> Optional[str]:
        path = _FONT_DIR / name
        return str(path) if path.exists() else None

    def _fit_text(self, draw: ImageDraw.ImageDraw, text: str, font_path: Optional[str],
                   max_width: int, start_size: int, min_size: int) -> Tuple[ImageFont.FreeTypeFont, int]:
        """Largest font size (within [min_size, start_size]) that fits text in max_width."""
        if not font_path:
            return ImageFont.load_default(), 0
        for size in range(start_size, min_size - 1, -1):
            font = ImageFont.truetype(font_path, size)
            bbox = draw.textbbox((0, 0), text, font=font)
            width = bbox[2] - bbox[0]
            if width <= max_width or size == min_size:
                return font, width
        return ImageFont.truetype(font_path, min_size), max_width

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
                font, _ = self._fit_text(draw, msg, self._label_font_path, width - 4, 6, 4)
                bbox = draw.textbbox((0, 0), msg, font=font)
                x = max(0, (width - (bbox[2] - bbox[0])) // 2)
                y = max(0, (height - (bbox[3] - bbox[1])) // 2)
                draw.text((x, y), msg, font=font, fill=(90, 90, 90))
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
                label_font, _ = self._fit_text(draw, label, self._label_font_path, text_max_w, 7, 5)
                draw.text((text_x, 1), label, font=label_font, fill=accent)

            if code:
                code_font, _ = self._fit_text(draw, code, self._code_font_path, text_max_w, 13, 8)
                draw.text((text_x, 10), code, font=code_font, fill=(255, 255, 255))

            domain = (urlparse(public_url).hostname or "").upper()
            if domain:
                domain_font, _ = self._fit_text(draw, domain, self._label_font_path, text_max_w, 6, 4)
                draw.text((text_x, height - 8), domain, font=domain_font, fill=tuple(int(c * 0.55) for c in accent))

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
