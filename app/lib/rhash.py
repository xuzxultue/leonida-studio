"""Game name hashes: joaat (32-bit) and the 64-bit model hash (MurmurHash3
x64-128, seed 0, low 64 bits, of the lower-case name, '\' read as '/')."""
M = (1 << 64) - 1


def _lower(s: str) -> bytes:
    """UTF-8 with only A-Z made lower case, as the game and VISE fold names."""
    return bytes(c + 32 if 65 <= c <= 90 else c for c in s.encode())


def joaat(s: str) -> int:
    h = 0
    for c in _lower(s):
        h = (h + c) & 0xFFFFFFFF
        h = (h + (h << 10)) & 0xFFFFFFFF
        h ^= h >> 6
    h = (h + (h << 3)) & 0xFFFFFFFF
    h ^= h >> 11
    return (h + (h << 15)) & 0xFFFFFFFF


def _rotl(x, r):
    return ((x << r) | (x >> (64 - r))) & M


def _fmix(k):
    k ^= k >> 33
    k = (k * 0xFF51AFD7ED558CCD) & M
    k ^= k >> 33
    k = (k * 0xC4CEB9FE1A85EC53) & M
    return k ^ (k >> 33)


def mm3_64(s: str) -> int:
    data = _lower(s.replace(chr(92), '/'))
    c1, c2 = 0x87C37B91114253D5, 0x4CF5AD432745937F
    h1 = h2 = 0
    n = len(data) // 16
    for i in range(n):
        k1 = int.from_bytes(data[i * 16:i * 16 + 8], 'little')
        k2 = int.from_bytes(data[i * 16 + 8:i * 16 + 16], 'little')
        k1 = (k1 * c1) & M; k1 = _rotl(k1, 31); k1 = (k1 * c2) & M; h1 ^= k1
        h1 = _rotl(h1, 27); h1 = (h1 + h2) & M; h1 = (h1 * 5 + 0x52DCE729) & M
        k2 = (k2 * c2) & M; k2 = _rotl(k2, 33); k2 = (k2 * c1) & M; h2 ^= k2
        h2 = _rotl(h2, 31); h2 = (h2 + h1) & M; h2 = (h2 * 5 + 0x38495AB5) & M
    tail = data[n * 16:]
    k1 = int.from_bytes(tail[:8], 'little') if tail else 0
    k2 = int.from_bytes(tail[8:16], 'little') if len(tail) > 8 else 0
    if len(tail) > 8:
        k2 = (k2 * c2) & M; k2 = _rotl(k2, 33); k2 = (k2 * c1) & M; h2 ^= k2
    if tail:
        k1 = (k1 * c1) & M; k1 = _rotl(k1, 31); k1 = (k1 * c2) & M; h1 ^= k1
    h1 ^= len(data); h2 ^= len(data)
    h1 = (h1 + h2) & M; h2 = (h2 + h1) & M
    h1 = _fmix(h1); h2 = _fmix(h2)
    h1 = (h1 + h2) & M
    return h1


if __name__ == '__main__':
    import sys
    for a in sys.argv[1:]:
        print(f'{a}: joaat {joaat(a):08X} mm3_64 {mm3_64(a):016X}')
