"""Generate the SentinelFace app icon at multiple resolutions."""
from PIL import Image, ImageDraw, ImageFilter
from pathlib import Path

S = 1024
BG = (13, 20, 33, 255)          # deep navy
GREEN = (34, 197, 130, 255)     # accent green
BLUE = (59, 130, 246, 255)      # accent blue
WHITE = (245, 248, 252, 255)
DIM = (148, 163, 184, 255)

img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)

# Rounded-square backdrop
d.rounded_rectangle([24, 24, S - 24, S - 24], radius=190, fill=BG)
# Subtle inner sheen
d.rounded_rectangle([44, 44, S - 44, S - 44], radius=170,
                    outline=(38, 52, 74, 255), width=8)

# Glow behind shield
glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
gd = ImageDraw.Draw(glow)
shield = [(512, 170), (812, 290), (782, 620), (512, 856), (242, 620), (212, 290)]
gd.polygon(shield, fill=(34, 197, 130, 120))
glow = glow.filter(ImageFilter.GaussianBlur(46))
img.alpha_composite(glow)
d = ImageDraw.Draw(img)

# Shield with blue→green multi-stop feel (two polygons for depth)
d.polygon(shield, fill=(24, 55, 62, 255))
d.polygon([(512, 212), (760, 314), (734, 600), (512, 800), (290, 600), (264, 314)],
          fill=(17, 40, 48, 255))
# Shield rim
d.line(shield + [shield[0]], fill=GREEN, width=22, joint="curve")
d.line([(512, 212), (760, 314), (734, 600), (512, 800), (290, 600), (264, 314), (512, 212)],
       fill=BLUE, width=8, joint="curve")

# Face silhouette
d.ellipse([386, 330, 638, 582], fill=WHITE)             # head
d.ellipse([300, 600, 724, 812], fill=WHITE)             # shoulders
d.polygon([(386, 560), (638, 560), (660, 640), (364, 640)], fill=WHITE)
# Eyes
d.ellipse([438, 418, 478, 458], fill=(17, 40, 48, 255))
d.ellipse([548, 418, 588, 458], fill=(17, 40, 48, 255))
# Scan line across the face
d.rectangle([350, 500, 674, 516], fill=GREEN)
# Recognition corner brackets
for box in [(340, 320, 430, 350), (570, 320, 670, 350),
            (340, 560, 430, 590), (570, 560, 670, 590)]:
    x0, y0, x1, y1 = box
    d.line([(x0, y0), (x1, y0)], fill=BLUE, width=12)
    d.line([(x0, y0), (x0, y1)], fill=BLUE, width=12)
    d.line([(x1, y0), (x1, y1)], fill=BLUE, width=12)
    d.line([(x0, y1), (x1, y1)], fill=BLUE, width=12)

# Recording indicator in the corner of the backdrop
d.ellipse([760, 120, 856, 216], fill=BG, outline=GREEN, width=14)
d.ellipse([792, 152, 824, 184], fill=(239, 68, 68, 255))

out = Path(__file__).parent / "gui" / "icon.ico"
sizes = [(s, s) for s in (256, 128, 64, 48, 32, 16)]
img.resize(sizes[0], Image.LANCZOS).save(out, format="ICO", sizes=sizes)
print("saved", out, out.stat().st_size, "bytes")
