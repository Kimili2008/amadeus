#!/usr/bin/env python3
"""Build the macOS AppIcon master (1024x1024) for Amadeus from the Astar logo PNG.

Big Sur+ icon grid: 1024 canvas, 824x824 rounded-square body centred (100 px = 9.8%
transparent margin), continuous-corner (squircle) outline. The logo (transparent
background) is placed on a dark plate matching the logo artwork's black backdrop.
"""
import sys
from PIL import Image, ImageDraw, ImageFilter

src_path = sys.argv[1]
out_path = sys.argv[2]

SS = 4                      # supersampling
CANVAS = 1024 * SS
BODY = 824 * SS
MARGIN = (CANVAS - BODY) // 2
N = 5.0                     # superellipse exponent ~ Apple continuous corner

# squircle mask
mask = Image.new("L", (CANVAS, CANVAS), 0)
px = mask.load()
a = BODY / 2.0
cx = cy = CANVAS / 2.0
for y in range(MARGIN, MARGIN + BODY):
    yy = abs((y + 0.5 - cy) / a) ** N
    if yy >= 1:
        continue
    xw = a * (1 - yy) ** (1 / N)
    x0 = int(round(cx - xw)); x1 = int(round(cx + xw))
    for x in range(x0, x1):
        px[x, y] = 255
# antialias edges by drawing at SS and downsampling later

# dark plate with a very subtle vertical gradient
plate = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
grad = Image.new("RGBA", (CANVAS, CANVAS))
gp = grad.load()
top = (26, 22, 19)
bot = (8, 7, 6)
for y in range(CANVAS):
    t = y / (CANVAS - 1)
    col = tuple(int(round(top[i] * (1 - t) + bot[i] * t)) for i in range(3)) + (255,)
    for x in range(CANVAS):
        gp[x, y] = col
plate.paste(grad, (0, 0), mask)

# soft shadow under the body (native macOS icons carry a light drop shadow)
shadow = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
sh_mask = mask.filter(ImageFilter.GaussianBlur(12 * SS))
black = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 90))
shadow.paste(black, (0, 10 * SS), sh_mask)

icon = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
icon.alpha_composite(shadow)
icon.alpha_composite(plate)

# logo
logo = Image.open(src_path).convert("RGBA")
bbox = logo.getchannel("A").point(lambda v: 255 if v > 8 else 0).getbbox()
logo = logo.crop(bbox)
lw, lh = logo.size
target = int(BODY * 0.66)          # logo occupies ~66% of the body
scale = target / max(lw, lh)
logo = logo.resize((max(1, round(lw * scale)), max(1, round(lh * scale))), Image.LANCZOS)
lx = (CANVAS - logo.size[0]) // 2
ly = (CANVAS - logo.size[1]) // 2
icon.alpha_composite(logo, (lx, ly))

icon = icon.resize((1024, 1024), Image.LANCZOS)
icon.save(out_path)
print("wrote", out_path, "logo bbox", bbox, "placed", logo.size)
