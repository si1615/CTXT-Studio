# CTXT Studio

A lightweight Tkinter desktop text editor that supports **full Unicode (`U+0000`–`U+10FFFF`)** across **`.ctxt`**, **`.txt`**, and **`.rtf`** files, while automatically picking the smallest lossless encoding for `.ctxt` and displaying live byte comparisons in the status bar.

## Features

* **Full Unicode Support:** Handles accented Latin, Cyrillic, Greek, Arabic, Hebrew, CJK, math symbols, and multi-codepoint/ZWJ emoji without data loss.
* **Best-of-Smallest `.ctxt` Encoder:** Evaluates multiple lossless strategies for the current document and writes whichever produces the fewest bytes:
  * **Static 1,500-char Huffman + Unicode escape (`static`)**
  * **Repeated-sequence dictionary + Huffman (`dict+huff`)**
  * **Document-ordered character ranks + Huffman (`doc-rank`)**
  * **Deflate (`zlib-9`)**, **Extreme LZMA (`lzma-max`)**, **BWT + Huffman (`bz2-9`)**, and **Raw LZMA2 (`lzma2-raw`)**
* **Live Size & Mode Telemetry:** Shows character, word, and line counts, the winning `.ctxt` mode, and live byte sizes for `.ctxt`, `.txt` (UTF-8), and `.rtf` (ASCII + `\u...` escapes).
* **Compression Inspector (`Ctrl+I`):** Displays byte counts and savings vs. `.txt` across all candidate modes for the active text.
* **Editor Tools:** Dark and Light themes (including Windows dark titlebar support), word wrap toggle, zoom (`Ctrl++` / `Ctrl+-` / `Ctrl+0`), Find & Replace (`Ctrl+F`), Copy All, and Clear.

## Requirements

* **Python 3.10+** with standard library modules (`tkinter`, `zlib`, `lzma`, `bz2`, `heapq`, `re`, `sys`, `ctypes`). No third-party packages required.

## Running the App

```bash
python ctxt_studio.py
```

## File Formats

* **`.ctxt`:** Binary lossless format with a mode header byte/bits followed by the encoded payload. Decodes back to the exact original Unicode string.
* **`.txt`:** Plain UTF-8 text (`errors="surrogatepass"`).
* **`.rtf`:** Rich Text Format encoded with `\par`, `\tab`, escaped `\` / `{` / `}`, and `\u<signed16>?` for non-ASCII characters.

## Keyboard Shortcuts

| Shortcut | Action |
| --- | --- |
| `Ctrl+N` | New file |
| `Ctrl+O` | Open `.ctxt`, `.txt`, or `.rtf` |
| `Ctrl+S` | Save current file |
| `Ctrl+F` | Open Find & Replace |
| `Ctrl+I` | Open Compression Inspector |
| `Ctrl++` / `Ctrl+-` / `Ctrl+0` | Zoom in, zoom out, or reset font size |