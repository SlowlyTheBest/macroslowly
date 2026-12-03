"""Генерує графіку для інсталятора SlowlyMacroV1.

Запуск:
    python build_installer_assets.py

Потрібен Pillow. Логотип береться з assets/logo.png (його, у свою чергу,
можна перегенерувати з assets/logo.html через Chrome --headless).
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "assets"

BG = (10, 10, 12)
BG_BOTTOM = (20, 11, 34)
ACCENT = (139, 92, 246)
ACCENT_LIGHT = (196, 181, 253)
ACCENT_DARK = (109, 40, 217)
TEXT = (244, 244, 245)
DIM = (113, 113, 122)
BORDER = (42, 27, 69)

FONT_BOLD = Path(r"C:\Windows\Fonts\segoeuib.ttf")
FONT_SEMIBOLD = Path(r"C:\Windows\Fonts\seguisb.ttf")
FONT_REGULAR = Path(r"C:\Windows\Fonts\segoeui.ttf")


def font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(path), size)


def vertical_gradient(size: tuple[int, int]) -> Image.Image:
    width, height = size
    image = Image.new("RGB", size, BG)
    draw = ImageDraw.Draw(image)
    for y in range(height):
        t = y / max(1, height - 1)
        color = tuple(
            round(BG[i] + (BG_BOTTOM[i] - BG[i]) * t) for i in range(3)
        )
        draw.line([(0, y), (width, y)], fill=color)
    return image


def add_glow(image: Image.Image, center: tuple[int, int], radius: tuple[int, int]) -> None:
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    cx, cy = center
    rx, ry = radius
    draw.ellipse(
        [cx - rx, cy - ry, cx + rx, cy + ry],
        fill=(*ACCENT, 46),
    )
    overlay = overlay.filter(ImageFilter.GaussianBlur(70))
    if image.mode != "RGBA":
        image = image.convert("RGBA")
    image.alpha_composite(overlay)


def load_logo(size: int) -> Image.Image:
    logo = Image.open(ASSETS / "logo.png").convert("RGBA")
    bbox = logo.getbbox()
    if bbox:
        logo = logo.crop(bbox)
    side = max(logo.size)
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.alpha_composite(logo, ((side - logo.width) // 2, (side - logo.height) // 2))
    return canvas.resize((size, size), Image.LANCZOS)


def paste_logo(image: Image.Image, size: int, center: tuple[int, int]) -> None:
    logo = load_logo(size)
    x = center[0] - size // 2
    y = center[1] - size // 2

    # Світіння малюємо на більшому полотні, інакше розмиття обрізається
    # по краях логотипа й утворює помітний прямокутник.
    pad = max(12, size // 4)
    padded = Image.new("RGBA", (size + pad * 2, size + pad * 2), (0, 0, 0, 0))
    padded.alpha_composite(logo, (pad, pad))
    alpha = padded.split()[-1].filter(ImageFilter.GaussianBlur(max(6, size // 10)))
    violet = Image.new("RGBA", padded.size, (*ACCENT, 150))
    violet.putalpha(alpha.point(lambda value: int(value * 0.75)))

    glow = Image.new("RGBA", image.size, (0, 0, 0, 0))
    glow.alpha_composite(violet, (x - pad, y - pad))
    image.alpha_composite(glow)
    image.alpha_composite(logo, (x, y))


def draw_tracked_text(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    font_obj: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int],
    tracking: int = 0,
    anchor_center: bool = True,
) -> None:
    widths = [draw.textlength(char, font=font_obj) for char in text]
    total = sum(widths) + tracking * max(0, len(text) - 1)
    x, y = xy
    if anchor_center:
        x -= total / 2
    for char, width in zip(text, widths):
        draw.text((x, y), char, font=font_obj, fill=fill)
        x += width + tracking


def rounded_rect(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    radius: int,
    fill: tuple[int, int, int] | None = None,
    outline: tuple[int, int, int] | None = None,
    width: int = 1,
) -> None:
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def make_splash() -> None:
    width, height = 600, 360
    image = vertical_gradient((width, height)).convert("RGBA")
    add_glow(image, (width // 2, 128), (250, 150))

    # Тонка рамка, щоб безрамкове вікно читалося на будь-якому фоні.
    draw = ImageDraw.Draw(image)
    rounded_rect(draw, (0, 0, width - 1, height - 1), 18, outline=BORDER, width=1)

    paste_logo(image, 132, (width // 2, 108))

    draw = ImageDraw.Draw(image)
    title_font = font(FONT_BOLD, 30)
    slowly_w = draw.textlength("Slowly", font=title_font)
    macro_w = draw.textlength("MacroV1", font=title_font)
    title_x = (width - slowly_w - macro_w) / 2
    draw.text((title_x, 188), "Slowly", font=title_font, fill=TEXT)
    draw.text((title_x + slowly_w, 188), "MacroV1", font=title_font, fill=ACCENT_LIGHT)

    draw_tracked_text(
        draw,
        (width // 2, 231),
        "ВСТАНОВЛЕННЯ",
        font(FONT_SEMIBOLD, 10),
        DIM,
        tracking=4,
    )

    # Прогрес-бар.
    track = (180, 270, 420, 274)
    rounded_rect(draw, track, 2, fill=(38, 38, 44))
    fill_box = (180, 270, 180 + int(240 * 0.64), 274)
    rounded_rect(draw, fill_box, 2, fill=ACCENT)

    draw_tracked_text(
        draw,
        (width // 2, 287),
        "ПІДГОТОВКА…",
        font(FONT_SEMIBOLD, 9),
        ACCENT_LIGHT,
        tracking=2,
    )

    draw.text(
        (width - 24, height - 28),
        "v1.0.2",
        font=font(FONT_REGULAR, 10),
        fill=DIM,
        anchor="ra",
    )
    draw.text((24, height - 28), "SLOWLYTHEBEST", font=font(FONT_REGULAR, 8), fill=DIM)

    image.convert("RGB").save(ASSETS / "splash.bmp", format="BMP")


def make_wizard_large() -> None:
    width, height = 164, 314
    image = vertical_gradient((width, height)).convert("RGBA")
    add_glow(image, (width // 2, 92), (90, 90))

    draw = ImageDraw.Draw(image)
    rounded_rect(draw, (0, 0, width - 1, height - 1), 0, outline=BORDER, width=1)

    paste_logo(image, 86, (width // 2, 74))

    draw = ImageDraw.Draw(image)
    title_font = font(FONT_BOLD, 15)
    draw.text((width // 2, 136), "Slowly", font=title_font, fill=TEXT, anchor="ma")
    draw.text((width // 2, 154), "MacroV1", font=title_font, fill=ACCENT_LIGHT, anchor="ma")

    draw.line([(52, 188), (112, 188)], fill=ACCENT, width=1)

    draw_tracked_text(
        draw,
        (width // 2, 203),
        "KEYBOARD",
        font(FONT_SEMIBOLD, 7),
        DIM,
        tracking=2,
    )
    draw_tracked_text(
        draw,
        (width // 2, 216),
        "MACROS",
        font(FONT_SEMIBOLD, 7),
        DIM,
        tracking=2,
    )

    draw.text((width // 2, height - 24), "v1.0.2", font=font(FONT_REGULAR, 8), fill=DIM, anchor="ma")

    image.convert("RGB").save(ASSETS / "wizard-large.bmp", format="BMP")


def make_wizard_small() -> None:
    size = 55
    image = Image.new("RGBA", (size, size), (*BG, 255))
    paste_logo(image, 47, (size // 2, size // 2))
    image.convert("RGB").save(ASSETS / "wizard-small.bmp", format="BMP")


def make_wizard_back() -> None:
    width, height = 596, 432
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))

    # Дуже делікатне фіолетове світіння у правому нижньому куті.
    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(glow)
    draw.ellipse([width - 360, height - 300, width + 120, height + 120], fill=(*ACCENT, 26))
    glow = glow.filter(ImageFilter.GaussianBlur(80))
    image.alpha_composite(glow)

    watermark = load_logo(250)
    alpha = watermark.split()[-1].point(lambda value: int(value * 0.075))
    watermark.putalpha(alpha)
    image.alpha_composite(watermark, (width - 300, height - 290))

    image.save(ASSETS / "wizard-back.png", format="PNG")


def make_icon() -> None:
    logo = Image.open(ASSETS / "logo.png").convert("RGBA")
    bbox = logo.getbbox()
    if bbox:
        logo = logo.crop(bbox)
    side = max(logo.size)
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.alpha_composite(logo, ((side - logo.width) // 2, (side - logo.height) // 2))
    icon = canvas.resize((256, 256), Image.LANCZOS)
    icon.save(
        ASSETS / "app.ico",
        format="ICO",
        sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (128, 128), (256, 256)],
    )


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    if not (ASSETS / "logo.png").is_file():
        raise SystemExit("Не знайдено assets/logo.png")
    make_icon()
    make_splash()
    make_wizard_large()
    make_wizard_small()
    make_wizard_back()
    print("Готово: app.ico, splash.bmp, wizard-large.bmp, wizard-small.bmp, wizard-back.png")


if __name__ == "__main__":
    main()
