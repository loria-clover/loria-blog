#!/usr/bin/env python3
"""统一图标图源：从现有 icon-512 提取四叶草，底色统一 #faf6ee。
生成 favicon.svg（内嵌同一图源 PNG）+ PWA PNG + maskable（满幅不透明、安全区内）。"""
import base64, io
from pathlib import Path
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
ICONS = ROOT / "static" / "icons"
BG = (250, 246, 238, 255)  # #faf6ee
SRC_BG = (252, 249, 243)

src = Image.open(ICONS / "icon-512.png").convert("RGBA")
# 提取四叶草：与原底色距离 + 绿色饱和
w, h = src.size
clover = Image.new("RGBA", (w, h), (0, 0, 0, 0))
px, cp = src.load(), clover.load()
for y in range(h):
    for x in range(w):
        r, g, b, a = px[x, y]
        dist = abs(r-SRC_BG[0]) + abs(g-SRC_BG[1]) + abs(b-SRC_BG[2])
        alpha = max(0, min(255, (dist - 45) * 8)) if a else 0
        if alpha:
            cp[x, y] = (r, g, b, alpha)
# 只保留最大连通域，去源图噪点
from collections import deque
alpha = clover.getchannel("A"); ap = alpha.load()
seen = [[False]*w for _ in range(h)]; best = []
for sy in range(h):
    for sx in range(w):
        if ap[sx, sy] > 0 and not seen[sy][sx]:
            q = deque([(sx, sy)]); seen[sy][sx] = True; comp = []
            while q:
                x, y = q.popleft(); comp.append((x, y))
                for dx, dy in ((1,0),(-1,0),(0,1),(0,-1)):
                    nx, ny = x+dx, y+dy
                    if 0 <= nx < w and 0 <= ny < h and not seen[ny][nx] and ap[nx, ny] > 0:
                        seen[ny][nx] = True; q.append((nx, ny))
            if len(comp) > len(best): best = comp
keep = set(best)
for y in range(h):
    for x in range(w):
        if (x, y) not in keep: cp[x, y] = (0, 0, 0, 0)
bbox = clover.getchannel("A").getbbox()
clover = clover.crop(bbox)

def compose(size, scale):
    """scale: 四叶草占画布比例（maskable 用 0.62 留安全区，其余 0.72）"""
    canvas = Image.new("RGBA", (size, size), BG)
    target = int(size * scale)
    ratio = target / max(clover.size)
    art = clover.resize((int(clover.size[0]*ratio), int(clover.size[1]*ratio)), Image.LANCZOS)
    canvas.alpha_composite(art, ((size-art.size[0])//2, (size-art.size[1])//2))
    return canvas

for name, size, scale in [("icon-192.png",192,0.72),("icon-512.png",512,0.72),
                          ("icon-maskable-512.png",512,0.62),("apple-touch-icon.png",180,0.72)]:
    compose(size, scale).convert("RGB").save(ICONS/name, optimize=True)
    print(name, size)

# favicon.svg 内嵌同一图源（256 PNG）
buf = io.BytesIO(); compose(256, 0.72).convert("RGB").save(buf, "PNG", optimize=True)
b64 = base64.b64encode(buf.getvalue()).decode()
(ROOT/"static"/"favicon.svg").write_text(
    f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">'
    f'<rect width="256" height="256" fill="#faf6ee"/>'
    f'<image width="256" height="256" href="data:image/png;base64,{b64}"/></svg>\n')
print("favicon.svg", len(b64))
