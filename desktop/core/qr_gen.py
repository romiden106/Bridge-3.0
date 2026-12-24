"""Zero-dependency QR Code SVG generator (Byte mode, ECC-L, versions 1-10, up to 271 bytes)."""
from functools import lru_cache

# version -> (total_cw, ec_cw_per_block, group1_blocks, group1_data_cw, group2_blocks, group2_data_cw, alignment)
_VERSIONS_L = {
    1:  (26,  7,  1, 19,  0, 0,  []),
    2:  (44,  10, 1, 34,  0, 0,  [6, 18]),
    3:  (70,  15, 1, 55,  0, 0,  [6, 22]),
    4:  (100, 20, 1, 80,  0, 0,  [6, 26]),
    5:  (134, 26, 1, 108, 0, 0,  [6, 30]),
    6:  (172, 18, 2, 68,  0, 0,  [6, 34]),
    7:  (196, 20, 2, 78,  0, 0,  [6, 22, 38]),
    8:  (242, 24, 2, 97,  0, 0,  [6, 24, 42]),
    9:  (292, 30, 2, 116, 0, 0,  [6, 26, 46]),
    10: (346, 18, 2, 68,  2, 69, [6, 28, 50]),
}

_VERSION_INFO = {
    7:  0x07C94,
    8:  0x085BC,
    9:  0x09A99,
    10: 0x0A4D3,
}


def _gf_mul(a: int, b: int) -> int:
    res = 0
    while b:
        if b & 1:
            res ^= a
        a <<= 1
        if a & 0x100:
            a ^= 0x11D
        b >>= 1
    return res


def _rs_gen_poly(degree: int) -> list[int]:
    poly = [1]
    root = 1
    for _ in range(degree):
        nxt = [0] * (len(poly) + 1)
        for i, c in enumerate(poly):
            nxt[i] ^= c
            nxt[i + 1] ^= _gf_mul(c, root)
        poly = nxt
        root = _gf_mul(root, 2)
    return poly[1:]


def _rs_remainder(data: list[int], ec_len: int) -> list[int]:
    gen = _rs_gen_poly(ec_len)
    rem = [0] * ec_len
    for b in data:
        factor = b ^ rem.pop(0)
        rem.append(0)
        for i in range(ec_len):
            rem[i] ^= _gf_mul(gen[i], factor)
    return rem


def encode_qr(text: str) -> list[list[bool]]:
    payload = text.encode("utf-8")
    ver = None
    for v, (_, _, g1b, g1d, g2b, g2d, _) in _VERSIONS_L.items():
        data_cap = g1b * g1d + g2b * g2d
        header_bytes = 2 if v <= 9 else 3  # 4-bit mode + 8/16-bit length
        if len(payload) + header_bytes <= data_cap:
            ver = v
            break
    if ver is None:
        raise ValueError(f"QR payload too long ({len(payload)} bytes, max 271)")

    _, ec_per, g1b, g1d, g2b, g2d, align = _VERSIONS_L[ver]
    data_cw = g1b * g1d + g2b * g2d
    size = 17 + 4 * ver

    bits: list[int] = []

    def append_bits(val: int, length: int) -> None:
        for i in range(length - 1, -1, -1):
            bits.append((val >> i) & 1)

    append_bits(0b0100, 4)
    append_bits(len(payload), 8 if ver <= 9 else 16)
    for b in payload:
        append_bits(b, 8)
    cap_bits = data_cw * 8
    append_bits(0, min(4, cap_bits - len(bits)))
    while len(bits) % 8 != 0:
        bits.append(0)
    cw = [sum(bits[i + j] << (7 - j) for j in range(8)) for i in range(0, len(bits), 8)]
    pad_bytes = (0xEC, 0x11)
    pi = 0
    while len(cw) < data_cw:
        cw.append(pad_bytes[pi])
        pi ^= 1

    data_blocks: list[list[int]] = []
    pos = 0
    for _ in range(g1b):
        data_blocks.append(cw[pos:pos + g1d])
        pos += g1d
    for _ in range(g2b):
        data_blocks.append(cw[pos:pos + g2d])
        pos += g2d
    ec_blocks = [_rs_remainder(b, ec_per) for b in data_blocks]

    final_cw: list[int] = []
    max_d = max(len(b) for b in data_blocks)
    for i in range(max_d):
        for b in data_blocks:
            if i < len(b):
                final_cw.append(b[i])
    for i in range(ec_per):
        for e in ec_blocks:
            final_cw.append(e[i])

    grid = [[False] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def set_func(r: int, c: int, val: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = val
            func[r][c] = True

    def draw_finder(tr: int, tc: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = tr + dr, tc + dc
                if 0 <= r < size and 0 <= c < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    on_border = dr in (0, 6) or dc in (0, 6)
                    in_center = 2 <= dr <= 4 and 2 <= dc <= 4
                    set_func(r, c, in_outer and (on_border or in_center))

    draw_finder(0, 0)
    draw_finder(0, size - 7)
    draw_finder(size - 7, 0)

    for i in range(8, size - 8):
        set_func(6, i, i % 2 == 0)
        set_func(i, 6, i % 2 == 0)

    # Versions 7+ have alignment patterns across timing rows/columns.
    # Draw them after timing, skipping only the three finder corners.
    for ar in align:
        for ac in align:
            if (ar,ac) in ((6,6),(6,size-7),(size-7,6)):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    set_func(ar + dr, ac + dc, max(abs(dr), abs(dc)) != 1)

    for i in range(9):
        if i != 6:
            set_func(8, i, False)
            set_func(i, 8, False)
    for i in range(8):
        set_func(8, size - 1 - i, False)
        set_func(size - 1 - i, 8, False)
    set_func(size - 8, 8, True)

    # Version information blocks for v >= 7
    if ver in _VERSION_INFO:
        vbits = _VERSION_INFO[ver]
        for i in range(18):
            bit = bool((vbits >> i) & 1)
            a = size - 11 + (i % 3)
            b = i // 3
            set_func(a, b, bit)
            set_func(b, a, bit)

    data_bits = [(byte >> i) & 1 for byte in final_cw for i in range(7, -1, -1)]
    bi = 0
    up = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if up else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not func[r][c]:
                    grid[r][c] = bool(data_bits[bi]) if bi < len(data_bits) else False
                    bi += 1
        up = not up
        col -= 2

    mask_id = 0
    for r in range(size):
        for c in range(size):
            if not func[r][c] and (r + c) % 2 == 0:
                grid[r][c] = not grid[r][c]

    fmt_data = (0b01 << 3) | mask_id
    rem = fmt_data << 10
    for i in range(4, -1, -1):
        if rem & (1 << (i + 10)):
            rem ^= 0x537 << i
    fmt = ((fmt_data << 10) | rem) ^ 0x5412

    for i in range(6):
        set_func(i, 8, bool((fmt >> i) & 1))
    set_func(7, 8, bool((fmt >> 6) & 1))
    set_func(8, 8, bool((fmt >> 7) & 1))
    set_func(8, 7, bool((fmt >> 8) & 1))
    for i in range(9, 15):
        set_func(8, 14 - i, bool((fmt >> i) & 1))
    for i in range(8):
        set_func(8, size - 1 - i, bool((fmt >> i) & 1))
    for i in range(8, 15):
        set_func(size - 15 + i, 8, bool((fmt >> i) & 1))

    return grid


@lru_cache(maxsize=16)
def qr_to_svg(text: str, fg: str = "#0b0e17", bg: str = "#ffffff") -> str:
    m = encode_qr(text)
    n = len(m)
    quiet = 4
    total = n + quiet * 2
    rects = [f'<rect width="{total}" height="{total}" fill="{bg}"/>']
    for r in range(n):
        for c in range(n):
            if m[r][c]:
                rects.append(f'<rect x="{c + quiet}" y="{r + quiet}" width="1" height="1" fill="{fg}"/>')
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'shape-rendering="crispEdges">{"".join(rects)}</svg>'
    )
