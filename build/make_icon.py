"""앱 아이콘(build/app.ico)을 표준 라이브러리만으로 만든다: 네이비 둥근 사각형 + 막대그래프(출입 현황).
ICO 안에 PNG 이미지(256/48/32/16)를 넣는 형식(Windows Vista 이상 지원)."""
import struct
import sys
import zlib
from pathlib import Path

NAVY, TEAL, WHITE, CLEAR = (31, 63, 104, 255), (64, 178, 165, 255), (255, 255, 255, 255), (0, 0, 0, 0)


def draw(n):
    px = [[CLEAR] * n for _ in range(n)]
    r = max(2, n // 6)  # 모서리 반경
    for y in range(n):
        for x in range(n):
            cx = min(x, n - 1 - x)
            cy = min(y, n - 1 - y)
            if cx < r and cy < r and (r - cx - 0.5) ** 2 + (r - cy - 0.5) ** 2 > r * r:
                continue
            px[y][x] = NAVY
    base = int(n * 0.78)
    bw = max(1, int(n * 0.14))
    gap = max(1, int(n * 0.08))
    left = (n - (3 * bw + 2 * gap)) // 2
    for i, h in enumerate((0.30, 0.48, 0.62)):
        top = base - int(n * h)
        for y in range(top, base):
            for x in range(left + i * (bw + gap), left + i * (bw + gap) + bw):
                px[y][x] = TEAL if i < 2 else WHITE
    lw = max(1, n // 32)
    for y in range(base, min(n, base + lw)):
        for x in range(int(n * 0.16), int(n * 0.84)):
            px[y][x] = WHITE
    return px


def png(px):
    n = len(px)
    raw = b''.join(b'\x00' + b''.join(bytes(c) for c in row) for row in px)
    chunk = lambda t, d: struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', n, n, 8, 6, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b'')


def ico(sizes=(256, 48, 32, 16)):
    imgs = [png(draw(s)) for s in sizes]
    head = struct.pack('<HHH', 0, 1, len(imgs))
    off = 6 + 16 * len(imgs)
    dirs = b''
    for s, data in zip(sizes, imgs):
        dirs += struct.pack('<BBBBHHII', s % 256, s % 256, 0, 0, 1, 32, len(data), off)
        off += len(data)
    return head + dirs + b''.join(imgs)


if __name__ == '__main__':
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name('app.ico')
    out.write_bytes(ico())
    print('icon:', out, out.stat().st_size, 'bytes')
