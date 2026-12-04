# PDF Merger GUI

A simple drag-and-click desktop app for merging PDF files. Built with Python and Tkinter.

## 🔧 Features

- Merge multiple PDFs into one (bookmarks are preserved)
- Add files in batches, remove individual files, or clear the list
- Re-order files before merging: drag and drop, Up/Down/Top/Bottom buttons, Alt+↑/↓, or Sort A–Z
- Page size options: scale every page to match the most common size (default), the first page, US Letter, US Legal or A4, or keep the original sizes
- Shows the page count for each file and the total
- Skips unreadable or password-protected PDFs with a clear warning
- Option to open the merged PDF right after saving

## 🖥️ How to Use

### Option 1: Download `.exe` (no Python required)

1. [Download latest release here](https://github.com/michaeljthacker/pdf-merger-gui/releases)
2. Double-click to run. No install needed.

### Option 2: Run with Python

```bash
pip install -r requirements.txt
python src/main.py
```

## 🛠️ Build It Yourself (Optional)

See `buildinstructions.md`.

## License

MIT