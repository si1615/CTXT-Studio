import bz2
import ctypes
import heapq
import lzma
import re
import sys
import tkinter as tk
import zlib
from tkinter import filedialog, messagebox

MAX_UNICODE = 0x10FFFF  # 1,114,111
MAX_SEQ_TOKENS = 255

COMMON_BASE = (
    " etaoinsrhldcumfpgwyb,.vkp'\"-!?;:()0123456789\n\t\r"
    "ETAOINSRHLDCUMFPGWYBVKXJQZvkxjqz"
    "/@#$%&*+=<>[]{}|\\~^`"
)


def build_1500_charset() -> list[str]:
    seen: set[str] = set()
    chars: list[str] = []

    def add_char(ch: str) -> bool:
        if len(chars) >= 1500:
            return False
        if ch not in seen:
            seen.add(ch)
            chars.append(ch)
            return True
        return False

    for ch in COMMON_BASE:
        add_char(ch)

    for cp in list(range(0x0000, 0x0020)) + [0x007F] + list(range(0x0080, 0x00A0)):
        add_char(chr(cp))

    for cp in [
        0x00AD, 0x0300, 0x0301, 0x0302, 0x0303, 0x0304, 0x0308, 0x0323, 0x0327, 0x0336,
        0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
        0x2060, 0x2066, 0x2067, 0x2068, 0x2069, 0xFE0E, 0xFE0F, 0xFEFF,
    ]:
        add_char(chr(cp))

    extra_ranges = [
        range(0x00A0, 0x0250),
        range(0x0370, 0x0530),
        range(0x0590, 0x0600),
        range(0x0600, 0x0670),
        range(0x2190, 0x2200),
        range(0x2200, 0x2300),
        range(0x2500, 0x25A0),
        range(0x3040, 0x30A0),
        range(0x30A0, 0x3100),
        range(0x1F300, 0x1F650),
        range(0x1F1E6, 0x1F200),
        range(0x4E00, 0x5200),
        range(0xAC00, 0xAE00),
    ]
    for r in extra_ranges:
        for cp in r:
            if len(chars) >= 1500:
                break
            ch = chr(cp)
            if ch.isprintable() or (0x1F1E6 <= cp <= 0x1F1FF):
                add_char(ch)
        if len(chars) >= 1500:
            break

    for cp in range(0x0020, MAX_UNICODE + 1):
        if len(chars) >= 1500:
            break
        add_char(chr(cp))

    return chars[:1500]


CHARSET = build_1500_charset()
CHAR_TO_ID = {ch: i for i, ch in enumerate(CHARSET)}


def build_huffman_from_weights(weights: dict[int, float]) -> tuple[dict[int, str], dict[str, int]]:
    if not weights:
        return {}, {}
    if len(weights) == 1:
        only_sym = next(iter(weights))
        return {only_sym: "0"}, {"0": only_sym}

    heap = []
    for sym, w in weights.items():
        heap.append((max(1e-9, w), sym, (sym,)))
    heapq.heapify(heap)

    while len(heap) > 1:
        w1, s1, left = heapq.heappop(heap)
        w2, s2, right = heapq.heappop(heap)
        heapq.heappush(heap, (w1 + w2, min(s1, s2), (left, right)))

    lengths: dict[int, int] = {}

    def walk(node, depth):
        if len(node) == 1:
            lengths[node[0]] = max(1, depth)
            return
        walk(node[0], depth + 1)
        walk(node[1], depth + 1)

    walk(heap[0][2], 0)

    ordered = sorted(lengths.items(), key=lambda x: (x[1], x[0]))
    encode_map: dict[int, str] = {}
    decode_map: dict[str, int] = {}
    code = 0
    prev_len = 0

    for sym, bit_len in ordered:
        code <<= (bit_len - prev_len)
        bits = format(code, f"0{bit_len}b")
        encode_map[sym] = bits
        decode_map[bits] = sym
        code += 1
        prev_len = bit_len

    return encode_map, decode_map


BASE_ESCAPE_ID = len(CHARSET)
BASE_EOF_ID = len(CHARSET) + 1
BASE_WEIGHTS = {
    **{i: 1.0 / ((i + 2.7) ** 1.15) for i in range(len(CHARSET))},
    BASE_ESCAPE_ID: 0.004,
    BASE_EOF_ID: 0.0005,
}
BASE_ENCODE_MAP, BASE_DECODE_MAP = build_huffman_from_weights(BASE_WEIGHTS)


def encode_codepoint_bits(cp: int) -> str:
    if cp < 128:
        return "0" + format(cp, "07b")
    if cp < 128 + (1 << 14):
        return "10" + format(cp - 128, "014b")
    return "11" + format(cp - (128 + (1 << 14)), "021b")


def decode_codepoint_from_iter(bit_iter) -> int | None:
    try:
        b0 = next(bit_iter)
        if b0 == "0":
            payload = "".join(next(bit_iter) for _ in range(7))
            return int(payload, 2)
        b1 = next(bit_iter)
        if b1 == "0":
            payload = "".join(next(bit_iter) for _ in range(14))
            return 128 + int(payload, 2)
        payload = "".join(next(bit_iter) for _ in range(21))
        return 128 + (1 << 14) + int(payload, 2)
    except StopIteration:
        return None


def bits_to_bytes(bitstream: str) -> bytes:
    pad = (8 - (len(bitstream) % 8)) % 8
    padded = bitstream + ("0" * pad)
    out = bytearray()
    for i in range(0, len(padded), 8):
        out.append(int(padded[i:i + 8], 2))
    return bytes(out)


def encode_mode0_static(text: str) -> tuple[bytes, int]:
    """Header '00': Static 1,500-char Huffman + Unicode escape + EOF."""
    chunks = ["00"]
    escaped = 0
    for ch in text:
        rank = CHAR_TO_ID.get(ch)
        if rank is not None:
            chunks.append(BASE_ENCODE_MAP[rank])
        else:
            escaped += 1
            chunks.append(BASE_ENCODE_MAP[BASE_ESCAPE_ID])
            chunks.append(encode_codepoint_bits(ord(ch)))
    chunks.append(BASE_ENCODE_MAP[BASE_EOF_ID])
    return bits_to_bytes("".join(chunks)), escaped


def _find_beneficial_sequences(text: str, max_tokens: int = MAX_SEQ_TOKENS) -> list[str]:
    n = len(text)
    if n < 8:
        return []

    counts: dict[str, int] = {}
    for length in range(3, 15):
        if length >= n:
            break
        sub_counts: dict[str, int] = {}
        for i in range(n - length + 1):
            sub = text[i:i + length]
            sub_counts[sub] = sub_counts.get(sub, 0) + 1
        for sub, c in sub_counts.items():
            if c >= 2 and (c - 1) * length >= 10:
                counts[sub] = c

    if not counts:
        return []

    candidates = sorted(
        counts.items(),
        key=lambda item: (-((item[1] - 1) * (len(item[0]) - 1)), -len(item[0]), item[0]),
    )

    selected: list[str] = []
    for seq, _ in candidates:
        if len(selected) >= max_tokens:
            break
        if any(seq in prev for prev in selected):
            continue
        selected.append(seq)
    return selected


def _tokenize_with_sequences(text: str, seqs: list[str]) -> list[tuple[str, str]]:
    if not seqs:
        return [("char", ch) for ch in text]

    by_len = sorted(seqs, key=len, reverse=True)
    max_len = len(by_len[0])
    seq_set = set(by_len)

    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(text)
    while i < n:
        matched = None
        for L in range(min(max_len, n - i), 1, -1):
            cand = text[i:i + L]
            if cand in seq_set:
                matched = cand
                break
        if matched is not None:
            tokens.append(("seq", matched))
            i += len(matched)
        else:
            tokens.append(("char", text[i]))
            i += 1
    return tokens


def _mode1_weights(active_seqs: list[str]) -> dict[int, float]:
    K = len(active_seqs)
    esc_id = len(CHARSET) + K
    eof_id = len(CHARSET) + K + 1
    weights: dict[int, float] = {
        i: 1.0 / ((i + 2.7) ** 1.15) for i in range(len(CHARSET))
    }
    for idx, s in enumerate(active_seqs):
        weights[len(CHARSET) + idx] = float(max(2, len(s)) * 3)
    weights[esc_id] = 0.004
    weights[eof_id] = 0.0005
    return weights


def encode_mode1_dict(text: str) -> tuple[bytes, int, int]:
    """Header '01': Sequence dictionary + deterministic Huffman tree."""
    seqs = _find_beneficial_sequences(text)
    if not seqs:
        return b"\xff" * 4096, 0, 0

    active_seqs = list(seqs)
    for _ in range(3):
        tokens = _tokenize_with_sequences(text, active_seqs)
        seq_usage: dict[str, int] = {}
        for kind, val in tokens:
            if kind == "seq":
                seq_usage[val] = seq_usage.get(val, 0) + 1
        pruned = [s for s in active_seqs if seq_usage.get(s, 0) >= 2]
        if pruned == active_seqs:
            break
        active_seqs = pruned

    if not active_seqs:
        return b"\xff" * 4096, 0, 0

    active_seqs.sort(key=lambda s: (-(seq_usage[s] - 1) * (len(s) - 1), -len(s), s))
    active_seqs = active_seqs[:MAX_SEQ_TOKENS]
    tokens = _tokenize_with_sequences(text, active_seqs)

    K = len(active_seqs)
    esc_id = len(CHARSET) + K
    eof_id = len(CHARSET) + K + 1
    seq_to_sym = {s: len(CHARSET) + idx for idx, s in enumerate(active_seqs)}

    enc_map, _ = build_huffman_from_weights(_mode1_weights(active_seqs))

    dict_bits = ["01", format(K - 1, "08b")]
    for seq in active_seqs:
        dict_bits.append(format(min(15, len(seq) - 2), "04b"))
        for ch in seq[:17]:
            dict_bits.append(encode_codepoint_bits(ord(ch)))

    body_bits = []
    escaped = 0
    for kind, val in tokens:
        if kind == "seq":
            body_bits.append(enc_map[seq_to_sym[val]])
        else:
            rank = CHAR_TO_ID.get(val)
            if rank is not None:
                body_bits.append(enc_map[rank])
            else:
                escaped += 1
                body_bits.append(enc_map[esc_id])
                body_bits.append(encode_codepoint_bits(ord(val)))
    body_bits.append(enc_map[eof_id])

    return bits_to_bytes("".join(dict_bits) + "".join(body_bits)), escaped, K


def encode_mode2_doc_ranks(text: str) -> tuple[bytes, int, int]:
    """Header '10': Document-ordered char ranks at start + Huffman codes."""
    if len(text) < 24:
        return b"\xff" * 4096, 0, 0

    freq_map: dict[str, int] = {}
    for ch in text:
        freq_map[ch] = freq_map.get(ch, 0) + 1

    ordered = sorted(freq_map.items(), key=lambda item: (-item[1], ord(item[0])))
    doc_chars = [ch for ch, _ in ordered[:1500]]
    if len(doc_chars) < 2:
        return b"\xff" * 4096, 0, 0

    doc_to_rank = {ch: idx for idx, ch in enumerate(doc_chars)}
    m = len(doc_chars)
    esc_id = m
    eof_id = m + 1
    weights: dict[int, float] = {
        rank: 1.0 / ((rank + 2.0) ** 1.1) for rank in range(m)
    }
    weights[esc_id] = 0.004
    weights[eof_id] = 0.0005
    enc_map, _ = build_huffman_from_weights(weights)

    header_bits = ["10", format(m - 1, "011b")]
    for ch in doc_chars:
        header_bits.append(encode_codepoint_bits(ord(ch)))

    body_bits = []
    escaped = 0
    for ch in text:
        rank = doc_to_rank.get(ch)
        if rank is not None:
            body_bits.append(enc_map[rank])
        else:
            escaped += 1
            body_bits.append(enc_map[esc_id])
            body_bits.append(encode_codepoint_bits(ord(ch)))
    body_bits.append(enc_map[eof_id])

    return bits_to_bytes("".join(header_bits) + "".join(body_bits)), escaped, m


def encode_mode3_zlib(text: str) -> bytes:
    """Header 0xC0: Deflate stream (level 9)."""
    raw_utf8 = text.encode("utf-8", errors="surrogatepass")
    return b"\xc0" + zlib.compress(raw_utf8, level=9)


def encode_mode4_lzma(text: str) -> bytes:
    """Header 0xD0: Extreme LZMA stream."""
    raw_utf8 = text.encode("utf-8", errors="surrogatepass")
    return b"\xd0" + lzma.compress(raw_utf8, preset=9 | lzma.PRESET_EXTREME)


def encode_mode5_bz2(text: str) -> bytes:
    """Header 0xE0: BWT + Huffman stream."""
    raw_utf8 = text.encode("utf-8", errors="surrogatepass")
    return b"\xe0" + bz2.compress(raw_utf8, compresslevel=9)


def encode_mode6_lzma_raw(text: str) -> bytes:
    """Header 0xF0: Raw LZMA2 stream without container framing overhead."""
    raw_utf8 = text.encode("utf-8", errors="surrogatepass")
    filters = [{"id": lzma.FILTER_LZMA2, "preset": 9 | lzma.PRESET_EXTREME}]
    return b"\xf0" + lzma.compress(raw_utf8, format=lzma.FORMAT_RAW, filters=filters)


def all_ctxt_candidates(text: str) -> list[tuple[bytes, int, int, int, str]]:
    raw0, esc0 = encode_mode0_static(text)
    raw1, esc1, seq_count = encode_mode1_dict(text)
    raw2, esc2, rank_count = encode_mode2_doc_ranks(text)
    raw3 = encode_mode3_zlib(text)
    raw4 = encode_mode4_lzma(text)
    raw5 = encode_mode5_bz2(text)
    raw6 = encode_mode6_lzma_raw(text)

    out = [
        (raw0, esc0, 0, 0, "static"),
        (raw3, 0, 0, 0, "zlib-9"),
        (raw4, 0, 0, 0, "lzma-max"),
        (raw5, 0, 0, 0, "bz2-9"),
        (raw6, 0, 0, 0, "lzma2-raw"),
    ]
    if seq_count > 0:
        out.append((raw1, esc1, seq_count, 0, "dict+huff"))
    if rank_count > 0:
        out.append((raw2, esc2, 0, rank_count, "doc-rank"))
    return out


def encode_ctxt(text: str) -> tuple[bytes, int, int, int, str]:
    candidates = all_ctxt_candidates(text)
    return min(candidates, key=lambda item: len(item[0]))


def decode_ctxt(data: bytes) -> str:
    if not data:
        return ""

    first_byte = data[0]
    if first_byte == 0xF0:
        try:
            filters = [{"id": lzma.FILTER_LZMA2}]
            raw_utf8 = lzma.decompress(data[1:], format=lzma.FORMAT_RAW, filters=filters)
            return raw_utf8.decode("utf-8", errors="surrogatepass")
        except Exception:
            return ""
    if first_byte == 0xE0:
        try:
            raw_utf8 = bz2.decompress(data[1:])
            return raw_utf8.decode("utf-8", errors="surrogatepass")
        except Exception:
            return ""
    if first_byte == 0xD0:
        try:
            raw_utf8 = lzma.decompress(data[1:])
            return raw_utf8.decode("utf-8", errors="surrogatepass")
        except Exception:
            return ""
    if first_byte == 0xC0:
        try:
            raw_utf8 = zlib.decompress(data[1:])
            return raw_utf8.decode("utf-8", errors="surrogatepass")
        except Exception:
            return ""

    bitstream = "".join(f"{byte:08b}" for byte in data)
    bit_iter = iter(bitstream)

    try:
        m0 = next(bit_iter)
        m1 = next(bit_iter)
    except StopIteration:
        return ""

    seq_lookup: dict[int, str] = {}
    doc_chars: list[str] = []
    use_doc_ranks = False

    if m0 == "0" and m1 == "0":
        dec_map = BASE_DECODE_MAP
        esc_id = BASE_ESCAPE_ID
        eof_id = BASE_EOF_ID
    elif m0 == "0" and m1 == "1":
        try:
            k_minus_1 = int("".join(next(bit_iter) for _ in range(8)), 2)
        except StopIteration:
            return ""
        K = k_minus_1 + 1
        active_seqs: list[str] = []
        for _ in range(K):
            try:
                seq_len = int("".join(next(bit_iter) for _ in range(4)), 2) + 2
            except StopIteration:
                return ""
            seq_chars: list[str] = []
            for _ in range(seq_len):
                cp = decode_codepoint_from_iter(bit_iter)
                if cp is None or cp > MAX_UNICODE:
                    return ""
                seq_chars.append(chr(cp))
            active_seqs.append("".join(seq_chars))

        esc_id = len(CHARSET) + K
        eof_id = len(CHARSET) + K + 1
        seq_lookup = {len(CHARSET) + idx: s for idx, s in enumerate(active_seqs)}
        _, dec_map = build_huffman_from_weights(_mode1_weights(active_seqs))
    else:
        use_doc_ranks = True
        try:
            m_minus_1 = int("".join(next(bit_iter) for _ in range(11)), 2)
        except StopIteration:
            return ""
        M = m_minus_1 + 1
        for _ in range(M):
            cp = decode_codepoint_from_iter(bit_iter)
            if cp is None or cp > MAX_UNICODE:
                return ""
            doc_chars.append(chr(cp))

        esc_id = len(doc_chars)
        eof_id = len(doc_chars) + 1
        weights: dict[int, float] = {
            rank: 1.0 / ((rank + 2.0) ** 1.1) for rank in range(len(doc_chars))
        }
        weights[esc_id] = 0.004
        weights[eof_id] = 0.0005
        _, dec_map = build_huffman_from_weights(weights)

    out: list[str] = []
    acc = ""
    for bit in bit_iter:
        acc += bit
        sym = dec_map.get(acc)
        if sym is not None:
            acc = ""
            if sym == eof_id:
                break
            if sym == esc_id:
                cp = decode_codepoint_from_iter(bit_iter)
                if cp is not None and 0 <= cp <= MAX_UNICODE:
                    out.append(chr(cp))
            elif use_doc_ranks:
                if 0 <= sym < len(doc_chars):
                    out.append(doc_chars[sym])
            elif sym in seq_lookup:
                out.append(seq_lookup[sym])
            elif 0 <= sym < len(CHARSET):
                out.append(CHARSET[sym])

    return "".join(out)


def encode_rtf(text: str, font_size_pt: int = 13) -> str:
    fs_half_pt = font_size_pt * 2
    parts = [f"{{\\rtf1\\ansi\\deff0{{\\fonttbl{{\\f0 Cascadia Code;}}}}\\f0\\fs{fs_half_pt} "]
    for ch in text:
        if ch == "\\":
            parts.append("\\\\")
        elif ch == "{":
            parts.append("\\{")
        elif ch == "}":
            parts.append("\\}")
        elif ch == "\n":
            parts.append("\\par\n")
        elif ch == "\t":
            parts.append("\\tab ")
        elif ord(ch) < 128 and ch.isprintable():
            parts.append(ch)
        else:
            cp = ord(ch)
            signed = cp - 65536 if cp > 32767 else cp
            parts.append(f"\\u{signed}?")
    parts.append("}")
    return "".join(parts)


def decode_rtf(rtf_str: str) -> str:
    text = re.sub(r"\{\\(?:fonttbl|colortbl|stylesheet|info)[^}]*\}", "", rtf_str)

    out = []
    i = 0
    n = len(text)
    brace_depth = 0
    started_body = False

    while i < n:
        ch = text[i]
        if ch == "{":
            brace_depth += 1
            i += 1
        elif ch == "}":
            brace_depth = max(0, brace_depth - 1)
            i += 1
        elif ch == "\\":
            i += 1
            if i >= n:
                break
            nxt = text[i]
            if nxt in ("\\", "{", "}"):
                if started_body:
                    out.append(nxt)
                i += 1
            elif nxt in ("\n", "\r"):
                i += 1
            else:
                m = re.match(r"([a-zA-Z]+)(-?\d+)? ?", text[i:])
                if m:
                    word = m.group(1)
                    num = int(m.group(2)) if m.group(2) is not None else None
                    i += len(m.group(0))
                    if word == "rtf":
                        continue
                    if word in ("ansi", "deff", "f", "fs"):
                        if word == "fs":
                            started_body = True
                        continue
                    started_body = True
                    if word in ("par", "line"):
                        out.append("\n")
                    elif word == "tab":
                        out.append("\t")
                    elif word == "u" and num is not None:
                        cp = num + 65536 if num < 0 else num
                        if 0 <= cp <= MAX_UNICODE:
                            out.append(chr(cp))
                        if i < n and text[i] not in ("\\", "{", "}"):
                            i += 1
                else:
                    i += 1
        else:
            if ch in ("\r", "\n"):
                i += 1
                continue
            if not started_body and ch == " " and brace_depth <= 1:
                started_body = True
                i += 1
                continue
            started_body = True
            out.append(ch)
            i += 1

    return "".join(out)


THEMES = {
    "dark": {
        "bg": "#12161f",
        "surface": "#252d3d",
        "btn_hover": "#323d52",
        "text_bg": "#0d1118",
        "text_fg": "#f1f5fc",
        "muted": "#9aa7bd",
        "accent": "#3b82f6",
        "accent_hover": "#2563eb",
        "accent_fg": "#ffffff",
        "border": "#364156",
        "select_bg": "#2b4c7e",
        "find_bg": "#594300",
    },
    "light": {
        "bg": "#eef2f6",
        "surface": "#ffffff",
        "btn_hover": "#e2e8f0",
        "text_bg": "#ffffff",
        "text_fg": "#0f172a",
        "muted": "#475569",
        "accent": "#1d4ed8",
        "accent_hover": "#1e40af",
        "accent_fg": "#ffffff",
        "border": "#cbd5e1",
        "select_bg": "#bfdbfe",
        "find_bg": "#fef08a",
    },
}


class PillButton(tk.Canvas):
    def __init__(self, parent, text: str, command, primary: bool = False):
        font = ("Segoe UI", 9, "bold" if primary else "normal")
        dummy = tk.Label(parent, text=text, font=font)
        w = dummy.winfo_reqwidth() + 20
        h = dummy.winfo_reqheight() + 8
        dummy.destroy()

        super().__init__(
            parent,
            width=w,
            height=h,
            borderwidth=0,
            highlightthickness=0,
            cursor="hand2",
        )
        self.text = text
        self.command = command
        self.primary = primary
        self.font = font
        self.bg_normal = "#252d3d"
        self.bg_hover = "#323d52"
        self.fg_color = "#ffffff"
        self.border_color = "#364156"
        self._hovered = False

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonRelease-1>", self._on_click)
        self.redraw()

    def set_palette(self, parent_bg: str, bg: str, hover_bg: str, fg: str, border: str):
        self.configure(bg=parent_bg)
        self.bg_normal = bg
        self.bg_hover = hover_bg
        self.fg_color = fg
        self.border_color = border
        self.redraw()

    def set_text(self, text: str):
        self.text = text
        self.redraw()

    def redraw(self):
        self.delete("all")
        w = int(self["width"])
        h = int(self["height"])
        fill = self.bg_hover if self._hovered else self.bg_normal
        r = 6

        pts = [
            r, 0,
            w - r, 0,
            w, 0,
            w, r,
            w, h - r,
            w, h,
            w - r, h,
            r, h,
            0, h,
            0, h - r,
            0, r,
            0, 0,
        ]
        self.create_polygon(pts, smooth=True, fill=fill, outline=self.border_color, width=1)
        self.create_text(w // 2, h // 2, text=self.text, fill=self.fg_color, font=self.font)

    def _on_enter(self, _event=None):
        self._hovered = True
        self.redraw()

    def _on_leave(self, _event=None):
        self._hovered = False
        self.redraw()

    def _on_click(self, event=None):
        if event is None or (0 <= event.x <= int(self["width"]) and 0 <= event.y <= int(self["height"])):
            if callable(self.command):
                self.command()


def set_windows_titlebar_dark(window: tk.Misc, dark: bool):
    if sys.platform != "win32":
        return
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        if not hwnd:
            hwnd = window.winfo_id()
        dwmwa_use_immersive_dark_mode = 20
        val = ctypes.c_int(1 if dark else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, dwmwa_use_immersive_dark_mode, ctypes.byref(val), ctypes.sizeof(val)
        )
    except Exception:
        pass


class CtxtStudio:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("CTXT Studio — Full Unicode (.ctxt / .txt / .rtf)")
        self.root.geometry("1040x640")
        self.root.minsize(720, 440)

        self.theme_name = "dark"
        self.current_path = None
        self.dirty = False
        self.font_size = 13
        self.wrap_enabled = True
        self.find_win = None
        self.inspector_win = None

        self._build_menu()
        self._build_toolbar()
        self._build_editor()
        self._build_statusbar()
        self._bind_shortcuts()
        self.apply_theme()
        self.update_stats()

    def _build_menu(self):
        menubar = tk.Menu(self.root, tearoff=0)

        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="New", command=self.new_file, accelerator="Ctrl+N")
        file_menu.add_command(label="Open (.ctxt, .txt, .rtf)...", command=self.open_file, accelerator="Ctrl+O")
        file_menu.add_separator()
        file_menu.add_command(label="Save", command=self.save_file, accelerator="Ctrl+S")
        file_menu.add_command(label="Save As .ctxt...", command=lambda: self.save_as("ctxt"))
        file_menu.add_command(label="Save As .txt...", command=lambda: self.save_as("txt"))
        file_menu.add_command(label="Save As .rtf...", command=lambda: self.save_as("rtf"))
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self.exit_app)
        menubar.add_cascade(label="File", menu=file_menu)

        edit_menu = tk.Menu(menubar, tearoff=0)
        edit_menu.add_command(label="Undo", command=lambda: self.text.edit_undo(), accelerator="Ctrl+Z")
        edit_menu.add_command(label="Copy All Text", command=self.copy_all_text)
        edit_menu.add_command(label="Clear Document", command=self.clear_doc)
        edit_menu.add_command(label="Find & Replace...", command=self.open_find_replace, accelerator="Ctrl+F")
        menubar.add_cascade(label="Edit", menu=edit_menu)

        view_menu = tk.Menu(menubar, tearoff=0)
        view_menu.add_command(label="Compression Inspector...", command=self.open_inspector, accelerator="Ctrl+I")
        view_menu.add_command(label="Toggle Dark / Light Theme", command=self.toggle_theme)
        view_menu.add_command(label="Toggle Word Wrap", command=self.toggle_wrap)
        view_menu.add_command(label="Zoom In", command=lambda: self.change_zoom(1), accelerator="Ctrl++")
        view_menu.add_command(label="Zoom Out", command=lambda: self.change_zoom(-1), accelerator="Ctrl+-")
        view_menu.add_command(label="Reset Zoom", command=lambda: self.change_zoom(0), accelerator="Ctrl+0")
        menubar.add_cascade(label="View", menu=view_menu)

        self.root.config(menu=menubar)

    def _build_toolbar(self):
        self.toolbar = tk.Frame(self.root, padx=10, pady=8)
        self.toolbar.pack(fill="x")

        self.btn_new = PillButton(self.toolbar, "New", self.new_file)
        self.btn_open = PillButton(self.toolbar, "Open", self.open_file)
        self.btn_save = PillButton(self.toolbar, "Save", self.save_file, primary=True)
        self.btn_ctxt = PillButton(self.toolbar, "Export .ctxt", lambda: self.save_as("ctxt"))
        self.btn_txt = PillButton(self.toolbar, "Export .txt", lambda: self.save_as("txt"))
        self.btn_rtf = PillButton(self.toolbar, "Export .rtf", lambda: self.save_as("rtf"))
        self.btn_find = PillButton(self.toolbar, "Find / Replace", self.open_find_replace)
        self.btn_stats = PillButton(self.toolbar, "Size Breakdown", self.open_inspector)
        self.btn_wrap = PillButton(self.toolbar, "Wrap: ON", self.toggle_wrap)
        self.btn_theme = PillButton(self.toolbar, "Light Mode", self.toggle_theme)

        for b in (
            self.btn_new, self.btn_open, self.btn_save,
            self.btn_ctxt, self.btn_txt, self.btn_rtf,
            self.btn_find, self.btn_stats, self.btn_wrap, self.btn_theme,
        ):
            b.pack(side="left", padx=(0, 6))

        self.format_badge = tk.Label(self.toolbar, text="FORMAT: CTXT", font=("Segoe UI", 9, "bold"), padx=8, pady=4)
        self.format_badge.pack(side="right")

    def _build_editor(self):
        self.editor_frame = tk.Frame(self.root, padx=10, pady=4)
        self.editor_frame.pack(fill="both", expand=True)

        self.scrollbar = tk.Scrollbar(self.editor_frame)
        self.scrollbar.pack(side="right", fill="y")

        self.text = tk.Text(
            self.editor_frame,
            wrap="word",
            font=("Cascadia Code", self.font_size),
            undo=True,
            borderwidth=0,
            highlightthickness=1,
            padx=14,
            pady=12,
            yscrollcommand=self.scrollbar.set,
        )
        self.text.pack(side="left", fill="both", expand=True)
        self.scrollbar.config(command=self.text.yview)

    def _build_statusbar(self):
        self.status_bar = tk.Frame(self.root, padx=12, pady=6)
        self.status_bar.pack(fill="x")

        self.lbl_counts = tk.Label(self.status_bar, text="", font=("Segoe UI", 9))
        self.lbl_counts.pack(side="left")

        self.lbl_sizes = tk.Label(self.status_bar, text="", font=("Segoe UI", 9))
        self.lbl_sizes.pack(side="right")

    def _bind_shortcuts(self):
        self.root.bind("<Control-n>", lambda e: self.new_file())
        self.root.bind("<Control-o>", lambda e: self.open_file())
        self.root.bind("<Control-s>", lambda e: self.save_file())
        self.root.bind("<Control-f>", lambda e: self.open_find_replace())
        self.root.bind("<Control-i>", lambda e: self.open_inspector())
        self.root.bind("<Control-plus>", lambda e: self.change_zoom(1))
        self.root.bind("<Control-equal>", lambda e: self.change_zoom(1))
        self.root.bind("<Control-minus>", lambda e: self.change_zoom(-1))
        self.root.bind("<Control-0>", lambda e: self.change_zoom(0))
        self.root.protocol("WM_DELETE_WINDOW", self.exit_app)

        self.text.bind("<<Modified>>", self._on_text_modified)
        self.text.bind("<KeyRelease>", lambda e: self.update_stats())

    def apply_theme(self):
        t = THEMES[self.theme_name]
        is_dark = self.theme_name == "dark"
        set_windows_titlebar_dark(self.root, is_dark)

        self.root.configure(bg=t["bg"])
        self.toolbar.configure(bg=t["bg"])
        self.editor_frame.configure(bg=t["bg"])
        self.status_bar.configure(bg=t["surface"])

        secondary_btns = [
            self.btn_new, self.btn_open, self.btn_ctxt,
            self.btn_txt, self.btn_rtf, self.btn_find,
            self.btn_stats, self.btn_wrap, self.btn_theme,
        ]
        for b in secondary_btns:
            b.set_palette(
                parent_bg=t["bg"],
                bg=t["surface"],
                hover_bg=t["btn_hover"],
                fg=t["text_fg"],
                border=t["border"],
            )

        self.btn_save.set_palette(
            parent_bg=t["bg"],
            bg=t["accent"],
            hover_bg=t["accent_hover"],
            fg=t["accent_fg"],
            border=t["accent"],
        )

        self.btn_theme.set_text("Light Mode" if is_dark else "Dark Mode")
        self.format_badge.configure(bg=t["surface"], fg=t["accent"])
        self.lbl_counts.configure(bg=t["surface"], fg=t["muted"])
        self.lbl_sizes.configure(bg=t["surface"], fg=t["muted"])

        self.text.configure(
            bg=t["text_bg"],
            fg=t["text_fg"],
            insertbackground=t["accent"],
            selectbackground=t["select_bg"],
            highlightbackground=t["border"],
            highlightcolor=t["accent"],
        )
        self.text.tag_configure("find_match", background=t["find_bg"])

        if self.find_win and self.find_win.winfo_exists():
            set_windows_titlebar_dark(self.find_win, is_dark)
            self.find_win.configure(bg=t["surface"])
        if self.inspector_win and self.inspector_win.winfo_exists():
            set_windows_titlebar_dark(self.inspector_win, is_dark)
            self.inspector_win.configure(bg=t["surface"])

    def toggle_theme(self):
        self.theme_name = "light" if self.theme_name == "dark" else "dark"
        self.apply_theme()

    def toggle_wrap(self):
        self.wrap_enabled = not self.wrap_enabled
        self.text.configure(wrap="word" if self.wrap_enabled else "none")
        self.btn_wrap.set_text(f"Wrap: {'ON' if self.wrap_enabled else 'OFF'}")

    def change_zoom(self, delta: int):
        if delta == 0:
            self.font_size = 13
        else:
            self.font_size = max(9, min(28, self.font_size + delta))
        self.text.configure(font=("Cascadia Code", self.font_size))

    def _get_text(self) -> str:
        return self.text.get("1.0", "end-1c")

    def copy_all_text(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self._get_text())

    def clear_doc(self):
        self.text.delete("1.0", "end")
        self.dirty = True
        self._update_title()
        self.update_stats()

    def _on_text_modified(self, event=None):
        if self.text.edit_modified():
            self.dirty = True
            self.text.edit_modified(False)
            self._update_title()
            self.update_stats()

    def _update_title(self):
        name = self.current_path if self.current_path else "Untitled.ctxt"
        mark = " •" if self.dirty else ""
        self.root.title(f"CTXT Studio — {name}{mark}")

    def update_stats(self):
        content = self._get_text()
        chars = len(content)
        words = len(content.split()) if content.strip() else 0
        lines = content.count("\n") + 1 if chars > 0 else 1

        ctxt_bytes, escaped, seq_count, rank_count, mode_label = encode_ctxt(content)
        utf8_bytes = content.encode("utf-8", errors="surrogatepass")
        rtf_bytes = encode_rtf(content, self.font_size).encode("ascii")

        ext = "CTXT"
        if self.current_path and "." in self.current_path:
            ext = self.current_path.rsplit(".", 1)[-1].upper()
        self.format_badge.configure(text=f"FORMAT: {ext}")

        notes = [f"mode:{mode_label}"]
        if rank_count > 0:
            notes.append(f"{rank_count} doc-ranked")
        if seq_count > 0:
            notes.append(f"{seq_count} dict seq(s)")
        if escaped > 0:
            notes.append(f"{escaped} extended cp(s)")

        self.lbl_counts.configure(text=f"{chars} chars  ·  {words} words  ·  {lines} lines  |  {' · '.join(notes)}")
        self.lbl_sizes.configure(
            text=f".ctxt: {len(ctxt_bytes)} B   |   .txt: {len(utf8_bytes)} B   |   .rtf: {len(rtf_bytes)} B"
        )

        if self.inspector_win and self.inspector_win.winfo_exists():
            self._refresh_inspector(content, ctxt_bytes, utf8_bytes, rtf_bytes, mode_label)

    def open_inspector(self):
        if self.inspector_win and self.inspector_win.winfo_exists():
            self.inspector_win.lift()
            self.update_stats()
            return

        t = THEMES[self.theme_name]
        win = tk.Toplevel(self.root)
        win.title("CTXT Compression Inspector")
        win.geometry("460x300")
        win.configure(bg=t["surface"])
        set_windows_titlebar_dark(win, self.theme_name == "dark")
        self.inspector_win = win

        self.inspector_box = tk.Text(
            win,
            font=("Cascadia Code", 10),
            bg=t["text_bg"],
            fg=t["text_fg"],
            borderwidth=0,
            padx=12,
            pady=10,
            state="disabled",
        )
        self.inspector_box.pack(fill="both", expand=True, padx=10, pady=10)
        self.update_stats()

    def _refresh_inspector(self, content: str, ctxt_bytes: bytes, utf8_bytes: bytes, rtf_bytes: bytes, mode_label: str):
        t = THEMES[self.theme_name]
        self.inspector_box.configure(bg=t["text_bg"], fg=t["text_fg"], state="normal")
        self.inspector_box.delete("1.0", "end")

        txt_len = len(utf8_bytes)
        ctxt_len = len(ctxt_bytes)
        rtf_len = len(rtf_bytes)
        saved_vs_txt = txt_len - ctxt_len
        pct_vs_txt = (saved_vs_txt / txt_len * 100.0) if txt_len > 0 else 0.0

        lines_out = [
            f"Winner Mode : {mode_label}",
            f".ctxt Size  : {ctxt_len} bytes",
            f".txt Size   : {txt_len} bytes",
            f".rtf Size   : {rtf_len} bytes",
            f"Saved vs TXT: {saved_vs_txt:+d} bytes ({pct_vs_txt:+.1f}%)",
            "-" * 42,
            "All candidate sizes:",
        ]
        for raw, _, _, _, label in sorted(all_ctxt_candidates(content), key=lambda x: len(x[0])):
            mark = " <-- BEST" if label == mode_label else ""
            lines_out.append(f"  {label:<12}: {len(raw):>5} B{mark}")

        self.inspector_box.insert("1.0", "\n".join(lines_out))
        self.inspector_box.configure(state="disabled")

    def _confirm_discard_if_dirty(self) -> bool:
        if not self.dirty:
            return True
        res = messagebox.askyesnocancel("Unsaved Changes", "Save your changes before continuing?")
        if res is None:
            return False
        if res:
            return self.save_file()
        return True

    def new_file(self):
        if not self._confirm_discard_if_dirty():
            return
        self.text.delete("1.0", "end")
        self.current_path = None
        self.dirty = False
        self._update_title()
        self.update_stats()

    def open_file(self):
        if not self._confirm_discard_if_dirty():
            return
        path = filedialog.askopenfilename(
            filetypes=[
                ("Supported Text Files", "*.ctxt *.txt *.rtf"),
                ("Compressed Text (.ctxt)", "*.ctxt"),
                ("Plain Text (.txt)", "*.txt"),
                ("Rich Text Format (.rtf)", "*.rtf"),
                ("All Files", "*.*"),
            ]
        )
        if not path:
            return

        lower = path.lower()
        if lower.endswith(".rtf"):
            with open(path, "r", encoding="utf-8", errors="surrogatepass") as f:
                content = decode_rtf(f.read())
        elif lower.endswith(".txt"):
            with open(path, "r", encoding="utf-8", errors="surrogatepass") as f:
                content = f.read()
        else:
            with open(path, "rb") as f:
                content = decode_ctxt(f.read())

        self.text.delete("1.0", "end")
        self.text.insert("1.0", content)
        self.text.edit_reset()
        self.current_path = path
        self.dirty = False
        self._update_title()
        self.update_stats()

    def _write_format(self, path: str, fmt: str):
        content = self._get_text()
        if fmt == "rtf":
            rtf_doc = encode_rtf(content, self.font_size)
            with open(path, "w", encoding="ascii") as f:
                f.write(rtf_doc)
        elif fmt == "txt":
            with open(path, "w", encoding="utf-8", errors="surrogatepass") as f:
                f.write(content)
        else:
            data, _, _, _, _ = encode_ctxt(content)
            with open(path, "wb") as f:
                f.write(data)

    def _detect_format(self, path: str) -> str:
        lower = path.lower()
        if lower.endswith(".rtf"):
            return "rtf"
        if lower.endswith(".txt"):
            return "txt"
        return "ctxt"

    def save_file(self) -> bool:
        if not self.current_path:
            return self.save_as("ctxt")
        fmt = self._detect_format(self.current_path)
        self._write_format(self.current_path, fmt)
        self.dirty = False
        self._update_title()
        self.update_stats()
        return True

    def save_as(self, fmt: str = "ctxt") -> bool:
        ext_map = {
            "ctxt": ("Compressed Text (*.ctxt)", ".ctxt"),
            "txt": ("Plain Text (*.txt)", ".txt"),
            "rtf": ("Rich Text Format (*.rtf)", ".rtf"),
        }
        label, ext = ext_map.get(fmt, ext_map["ctxt"])
        path = filedialog.asksaveasfilename(
            defaultextension=ext,
            filetypes=[
                (label, f"*{ext}"),
                ("Compressed Text (*.ctxt)", "*.ctxt"),
                ("Plain Text (*.txt)", "*.txt"),
                ("Rich Text Format (*.rtf)", "*.rtf"),
            ],
        )
        if not path:
            return False

        actual_fmt = self._detect_format(path)
        self._write_format(path, actual_fmt)
        self.current_path = path
        self.dirty = False
        self._update_title()
        self.update_stats()
        return True

    def open_find_replace(self):
        if self.find_win and self.find_win.winfo_exists():
            self.find_win.lift()
            return

        t = THEMES[self.theme_name]
        win = tk.Toplevel(self.root)
        win.title("Find & Replace")
        win.geometry("420x150")
        win.resizable(False, False)
        win.configure(bg=t["surface"])
        set_windows_titlebar_dark(win, self.theme_name == "dark")
        self.find_win = win

        tk.Label(win, text="Find:", bg=t["surface"], fg=t["text_fg"], font=("Segoe UI", 9)).grid(row=0, column=0, padx=10, pady=(14, 6), sticky="e")
        find_entry = tk.Entry(win, width=32, bg=t["text_bg"], fg=t["text_fg"], insertbackground=t["accent"])
        find_entry.grid(row=0, column=1, columnspan=2, pady=(14, 6), sticky="w")
        find_entry.focus_set()

        tk.Label(win, text="Replace:", bg=t["surface"], fg=t["text_fg"], font=("Segoe UI", 9)).grid(row=1, column=0, padx=10, pady=6, sticky="e")
        rep_entry = tk.Entry(win, width=32, bg=t["text_bg"], fg=t["text_fg"], insertbackground=t["accent"])
        rep_entry.grid(row=1, column=1, columnspan=2, pady=6, sticky="w")

        def highlight_all():
            self.text.tag_remove("find_match", "1.0", "end")
            needle = find_entry.get()
            if not needle:
                return
            idx = "1.0"
            while True:
                idx = self.text.search(needle, idx, stopindex="end")
                if not idx:
                    break
                end_idx = f"{idx}+{len(needle)}c"
                self.text.tag_add("find_match", idx, end_idx)
                idx = end_idx

        def replace_one():
            needle = find_entry.get()
            replacement = rep_entry.get()
            if not needle:
                return
            idx = self.text.search(needle, "1.0", stopindex="end")
            if idx:
                end_idx = f"{idx}+{len(needle)}c"
                self.text.delete(idx, end_idx)
                self.text.insert(idx, replacement)
                self.text.tag_add("sel", idx, f"{idx}+{len(replacement)}c")
                self.text.see(idx)
                highlight_all()
                self.update_stats()

        def replace_all():
            needle = find_entry.get()
            replacement = rep_entry.get()
            if not needle:
                return
            content = self._get_text()
            updated = content.replace(needle, replacement)
            if updated != content:
                self.text.delete("1.0", "end")
                self.text.insert("1.0", updated)
                self.text.tag_remove("find_match", "1.0", "end")
                self.update_stats()

        find_entry.bind("<KeyRelease>", lambda e: highlight_all())

        btn_hl = PillButton(win, "Highlight", highlight_all)
        btn_hl.set_palette(t["surface"], t["bg"], t["btn_hover"], t["text_fg"], t["border"])
        btn_hl.grid(row=2, column=1, pady=10, sticky="w")

        btn_rn = PillButton(win, "Replace Next", replace_one, primary=True)
        btn_rn.set_palette(t["surface"], t["accent"], t["accent_hover"], t["accent_fg"], t["accent"])
        btn_rn.grid(row=2, column=1, pady=10, padx=(84, 0), sticky="w")

        btn_ra = PillButton(win, "Replace All", replace_all)
        btn_ra.set_palette(t["surface"], t["bg"], t["btn_hover"], t["text_fg"], t["border"])
        btn_ra.grid(row=2, column=2, pady=10, sticky="e")

        def on_close():
            self.text.tag_remove("find_match", "1.0", "end")
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", on_close)

    def exit_app(self):
        if self._confirm_discard_if_dirty():
            self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    CtxtStudio(root)
    root.mainloop()
