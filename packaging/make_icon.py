"""Draws the plumbob app icon (packaging/s4mp.ico) at every Windows size."""

import os

from PIL import Image, ImageDraw

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "s4mp.ico")


def plumbob(size):
    s = size * 4  # draw large, then shrink for smooth edges
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx, top, mid, bot, half = s / 2, s * 0.04, s * 0.44, s * 0.96, s * 0.30
    d.polygon([(cx, top), (cx + half, mid), (cx - half, mid)], fill=(94, 240, 142))
    d.polygon([(cx - half, mid), (cx + half, mid), (cx, bot)], fill=(37, 169, 87))
    d.polygon([(cx, top), (cx + half, mid), (cx, bot)], fill=(47, 209, 106))
    return img.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    sizes = [16, 24, 32, 48, 64, 128, 256]
    plumbob(256).save(OUT, sizes=[(n, n) for n in sizes])
    print("icon:", OUT)
