"""Simple PDF Merger - a small Tkinter app for combining PDF files."""

import os
import sys
import tempfile
import threading
import tkinter as tk
from collections import Counter
from tkinter import filedialog, messagebox, ttk

from pypdf import PdfReader, PdfWriter, Transformation
from pypdf.generic import ContentStream, FloatObject, NameObject, RectangleObject

APP_TITLE = "Simple PDF Merger"


def _same_path(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def open_pdf(path):
    """Open a PDF, unlocking it if it only has an empty user password."""
    reader = PdfReader(path)
    if reader.is_encrypted and not reader.decrypt(""):
        raise ValueError("this PDF is password-protected")
    return reader


# Page-size options shown in the UI. Fixed sizes are (short side, long side)
# in PDF points (1/72 inch).
SIZE_KEEP = "Keep original page sizes"
SIZE_COMMON = "Match the most common page size"
SIZE_FIRST = "Match the first page"
FIXED_SIZES = {
    "US Letter (8.5 × 11 in)": (612, 792),
    "US Legal (8.5 × 14 in)": (612, 1008),
    "A4 (210 × 297 mm)": (595.28, 841.89),
}
SIZE_OPTIONS = [SIZE_COMMON, SIZE_FIRST, *FIXED_SIZES, SIZE_KEEP]
SIZE_DEFAULT = SIZE_COMMON
SIZE_TOLERANCE = 1.0  # points; pages this close to the target are left alone


def _visible_size(page):
    """Width/height of a page as displayed (crop box, after /Rotate)."""
    box = page.cropbox
    w, h = float(box.width), float(box.height)
    if page.rotation % 180:
        w, h = h, w
    return w, h


def _short_long(w, h):
    return (min(w, h), max(w, h))


def _target_size(pages, mode):
    """Return (short, long) target size for `mode`, or None to keep sizes."""
    if mode in FIXED_SIZES:
        return FIXED_SIZES[mode]
    if mode == SIZE_FIRST:
        return _short_long(*_visible_size(pages[0]))
    if mode == SIZE_COMMON:
        # Most common size wins; ties go to whichever appears first.
        counts = Counter(
            tuple(round(v) for v in _short_long(*_visible_size(p))) for p in pages
        )
        return counts.most_common(1)[0][0]
    return None


def _fit_page(page, short, long_):
    """Scale `page` (keeping its aspect ratio and orientation) to fit, centred,
    on a page of the target size. Returns True if the page was changed."""
    w, h = _visible_size(page)
    tw, th = (long_, short) if w > h else (short, long_)
    if abs(w - tw) <= SIZE_TOLERANCE and abs(h - th) <= SIZE_TOLERANCE:
        return False

    if page.rotation % 360:
        page.transfer_rotation_to_content()
    box = page.cropbox
    x0, y0 = float(box.left), float(box.bottom)
    w, h = float(box.width), float(box.height)
    scale = min(tw / w, th / h)
    dx, dy = (tw - w * scale) / 2, (th - h * scale) / 2
    ctm = Transformation().translate(-x0, -y0).scale(scale, scale).translate(dx, dy)

    contents = page.get_contents()
    if contents is not None:
        stream = ContentStream(contents, page.pdf)
        # Clip to the original visible area so nothing hidden outside the old
        # crop box shows up in the new margins.
        stream.operations = [
            ([], b"q"),
            ([FloatObject(v) for v in ctm.ctm], b"cm"),
            ([FloatObject(v) for v in (x0, y0, w, h)], b"re"),
            ([], b"W"),
            ([], b"n"),
            *stream.operations,
            ([], b"Q"),
        ]
        page.replace_contents(stream)

    # Keep links / form fields lined up with the scaled content.
    for annot in page.get("/Annots") or []:
        annot = annot.get_object()
        if "/Rect" in annot:
            r = RectangleObject(annot["/Rect"])
            (ax, ay) = ctm.apply_on((float(r.left), float(r.bottom)))
            (bx, by) = ctm.apply_on((float(r.right), float(r.top)))
            annot[NameObject("/Rect")] = RectangleObject((ax, ay, bx, by))

    new_box = RectangleObject((0, 0, tw, th))
    page.mediabox = new_box
    page.cropbox = new_box
    for name in ("/TrimBox", "/BleedBox", "/ArtBox"):
        if name in page:
            page[NameObject(name)] = new_box
    return True


def normalize_page_sizes(writer, mode):
    """Resize pages per `mode`. Returns (pages_resized, target_or_None)."""
    pages = list(writer.pages)
    target = _target_size(pages, mode) if pages else None
    if target is None:
        return 0, None
    resized = sum(_fit_page(page, *target) for page in pages)
    return resized, target


def describe_size(short, long_):
    for name, (s, l) in FIXED_SIZES.items():
        if abs(s - short) <= SIZE_TOLERANCE and abs(l - long_) <= SIZE_TOLERANCE:
            return name
    return f"{short / 72:.2f} × {long_ / 72:.2f} in"


def merge_files(paths, output_path, size_mode=SIZE_KEEP):
    """Merge `paths` (in order) into `output_path`, writing atomically.

    Returns (pages_resized, target_size_or_None)."""
    writer = PdfWriter()
    try:
        for path in paths:
            # append() keeps bookmarks/links, unlike copying pages one by one.
            writer.append(open_pdf(path))

        size_result = normalize_page_sizes(writer, size_mode)

        out_dir = os.path.dirname(os.path.abspath(output_path))
        fd, tmp_path = tempfile.mkstemp(suffix=".pdf", dir=out_dir)
        try:
            with os.fdopen(fd, "wb") as fh:
                writer.write(fh)
            os.replace(tmp_path, output_path)
        except BaseException:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise
    finally:
        writer.close()
    return size_result


class PdfMergerApp:
    def __init__(self, root):
        self.root = root
        self.files = {}  # tree item id -> {"path": str, "pages": int}
        self.last_dir = os.path.expanduser("~")
        self._drag_item = None
        self._busy = False

        root.title(APP_TITLE)
        root.geometry("720x440")
        root.minsize(560, 320)

        self._build_ui()
        self._bind_keys()
        self._refresh()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        outer = ttk.Frame(self.root, padding=10)
        outer.pack(fill=tk.BOTH, expand=True)

        toolbar = ttk.Frame(outer)
        toolbar.pack(fill=tk.X)

        self.btn_add = ttk.Button(toolbar, text="Add PDFs…", command=self.add_files)
        self.btn_remove = ttk.Button(toolbar, text="Remove", command=self.remove_selected)
        self.btn_clear = ttk.Button(toolbar, text="Clear", command=self.clear_all)
        self.btn_sort = ttk.Button(toolbar, text="Sort A–Z", command=self.sort_by_name)
        self.btn_add.pack(side=tk.LEFT)
        self.btn_remove.pack(side=tk.LEFT, padx=(6, 0))
        self.btn_clear.pack(side=tk.LEFT, padx=(6, 0))
        self.btn_sort.pack(side=tk.LEFT, padx=(6, 0))

        self.btn_bottom = ttk.Button(toolbar, text="Bottom", width=7, command=lambda: self.move_selected("bottom"))
        self.btn_down = ttk.Button(toolbar, text="▼ Down", width=8, command=lambda: self.move_selected(1))
        self.btn_up = ttk.Button(toolbar, text="▲ Up", width=8, command=lambda: self.move_selected(-1))
        self.btn_top = ttk.Button(toolbar, text="Top", width=7, command=lambda: self.move_selected("top"))
        for btn in (self.btn_bottom, self.btn_down, self.btn_up, self.btn_top):
            btn.pack(side=tk.RIGHT, padx=(6, 0))

        list_frame = ttk.Frame(outer)
        list_frame.pack(fill=tk.BOTH, expand=True, pady=(8, 4))

        columns = ("order", "name", "pages", "folder")
        self.tree = ttk.Treeview(list_frame, columns=columns, show="headings", selectmode="extended")
        self.tree.heading("order", text="#")
        self.tree.heading("name", text="File")
        self.tree.heading("pages", text="Pages")
        self.tree.heading("folder", text="Folder")
        self.tree.column("order", width=40, anchor=tk.CENTER, stretch=False)
        self.tree.column("name", width=240)
        self.tree.column("pages", width=60, anchor=tk.CENTER, stretch=False)
        self.tree.column("folder", width=320)

        scroll = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree.bind("<<TreeviewSelect>>", lambda e: self._refresh())
        self.tree.bind("<ButtonPress-1>", self._on_drag_start, add="+")
        self.tree.bind("<B1-Motion>", self._on_drag_motion, add="+")
        self.tree.bind("<ButtonRelease-1>", self._on_drag_end, add="+")

        hint = ttk.Label(
            outer,
            text="Tip: drag files to reorder, or use the buttons / Alt+↑ Alt+↓. Delete removes.",
            foreground="gray",
        )
        hint.pack(fill=tk.X)

        size_row = ttk.Frame(outer)
        size_row.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(size_row, text="Page size:").pack(side=tk.LEFT)
        self.size_mode = tk.StringVar(value=SIZE_DEFAULT)
        self.size_combo = ttk.Combobox(
            size_row, textvariable=self.size_mode, values=SIZE_OPTIONS,
            state="readonly", width=34,
        )
        self.size_combo.pack(side=tk.LEFT, padx=(6, 0))
        ttk.Label(
            size_row,
            text="Pages are scaled to fit without stretching; landscape pages stay landscape.",
            foreground="gray",
        ).pack(side=tk.LEFT, padx=(8, 0))

        bottom = ttk.Frame(outer)
        bottom.pack(fill=tk.X, pady=(8, 0))
        self.status = ttk.Label(bottom, text="")
        self.status.pack(side=tk.LEFT)
        self.btn_merge = ttk.Button(bottom, text="Merge PDFs…", command=self.merge)
        self.btn_merge.pack(side=tk.RIGHT)

    def _bind_keys(self):
        self.tree.bind("<Delete>", lambda e: self.remove_selected())
        self.tree.bind("<BackSpace>", lambda e: self.remove_selected())
        self.tree.bind("<Alt-Up>", lambda e: (self.move_selected(-1), "break")[1])
        self.tree.bind("<Alt-Down>", lambda e: (self.move_selected(1), "break")[1])
        self.tree.bind("<Control-a>", lambda e: (self.tree.selection_set(self.tree.get_children()), "break")[1])
        self.root.bind("<Control-o>", lambda e: self.add_files())

    def _refresh(self):
        """Renumber rows and update button states / status line."""
        items = self.tree.get_children()
        for i, item in enumerate(items, start=1):
            self.tree.set(item, "order", i)

        count = len(items)
        pages = sum(self.files[i]["pages"] for i in items)
        if count:
            self.status.config(text=f"{count} file{'s' if count != 1 else ''}, {pages} page{'s' if pages != 1 else ''} total")
        else:
            self.status.config(text="Add two or more PDFs to get started.")

        has_sel = bool(self.tree.selection())
        idle = not self._busy
        self._set_state(self.btn_add, idle)
        self._set_state(self.btn_remove, idle and has_sel)
        self._set_state(self.btn_clear, idle and count > 0)
        self._set_state(self.btn_sort, idle and count > 1)
        for btn in (self.btn_top, self.btn_up, self.btn_down, self.btn_bottom):
            self._set_state(btn, idle and has_sel and count > 1)
        self._set_state(self.btn_merge, idle and count >= 2)
        self.size_combo.state(["readonly", "!disabled"] if idle else ["disabled"])

    @staticmethod
    def _set_state(widget, enabled):
        widget.state(["!disabled"] if enabled else ["disabled"])

    # ------------------------------------------------------------- actions
    def add_files(self, paths=None):
        if self._busy:
            return
        if paths is None:
            paths = filedialog.askopenfilenames(
                title="Select PDF files to merge",
                initialdir=self.last_dir,
                filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")],
            )
        if not paths:
            return
        self.last_dir = os.path.dirname(paths[0])

        problems = []
        added = []
        self.root.config(cursor="watch")
        self.root.update_idletasks()
        try:
            for path in paths:
                try:
                    pages = len(open_pdf(path).pages)
                except Exception as exc:
                    problems.append(f"{os.path.basename(path)}: {exc}")
                    continue
                item = self.tree.insert(
                    "", tk.END,
                    values=("", os.path.basename(path), pages, os.path.dirname(path)),
                )
                self.files[item] = {"path": path, "pages": pages}
                added.append(item)
        finally:
            self.root.config(cursor="")

        if added:
            self.tree.selection_set(added)
            self.tree.see(added[-1])
        self._refresh()

        if problems:
            messagebox.showwarning(
                "Some files were skipped",
                "These files couldn't be read and were not added:\n\n" + "\n".join(problems),
            )

    def remove_selected(self):
        if self._busy:
            return
        selected = self.tree.selection()
        if not selected:
            return
        # Keep a sensible selection after deleting.
        items = self.tree.get_children()
        next_index = min(items.index(i) for i in selected)
        for item in selected:
            self.tree.delete(item)
            self.files.pop(item, None)
        remaining = self.tree.get_children()
        if remaining:
            item = remaining[min(next_index, len(remaining) - 1)]
            self.tree.selection_set(item)
            self.tree.focus(item)
        self._refresh()

    def clear_all(self):
        if self._busy:
            return
        self.tree.delete(*self.tree.get_children())
        self.files.clear()
        self._refresh()

    def sort_by_name(self):
        if self._busy:
            return
        items = sorted(self.tree.get_children(), key=lambda i: os.path.basename(self.files[i]["path"]).lower())
        for index, item in enumerate(items):
            self.tree.move(item, "", index)
        self._refresh()

    def move_selected(self, where):
        """Move the selected rows. `where` is -1, +1, "top" or "bottom"."""
        if self._busy:
            return
        items = list(self.tree.get_children())
        selected = [i for i in items if i in set(self.tree.selection())]
        if not selected:
            return

        if where == "top":
            new_order = selected + [i for i in items if i not in selected]
        elif where == "bottom":
            new_order = [i for i in items if i not in selected] + selected
        else:
            new_order = items[:]
            sel = set(selected)
            indices = range(len(new_order)) if where < 0 else range(len(new_order) - 1, -1, -1)
            for idx in indices:
                swap = idx + where
                # Only swap with a neighbour that isn't itself selected, so a
                # block of selected rows moves together and stops at the edge.
                if new_order[idx] in sel and 0 <= swap < len(new_order) and new_order[swap] not in sel:
                    new_order[idx], new_order[swap] = new_order[swap], new_order[idx]

        for index, item in enumerate(new_order):
            self.tree.move(item, "", index)
        self.tree.see(selected[0] if where in (-1, "top") else selected[-1])
        self._refresh()

    # -------------------------------------------------------- drag & drop
    def _on_drag_start(self, event):
        if self._busy or self.tree.identify_region(event.x, event.y) != "cell":
            self._drag_item = None
            return
        self._drag_item = self.tree.identify_row(event.y) or None

    def _on_drag_motion(self, event):
        if not self._drag_item:
            return
        target = self.tree.identify_row(event.y)
        if not target:
            # Dragged above/below the rows: snap to the ends.
            items = self.tree.get_children()
            if not items:
                return
            target = items[0] if event.y < 5 else items[-1]
        if target != self._drag_item:
            self.tree.move(self._drag_item, "", self.tree.index(target))
            self.tree.selection_set(self._drag_item)
            self.tree.see(self._drag_item)
            self.root.config(cursor="sb_v_double_arrow")
            self._refresh()

    def _on_drag_end(self, _event):
        if self._drag_item:
            self.root.config(cursor="")
        self._drag_item = None

    # --------------------------------------------------------------- merge
    def merge(self):
        if self._busy:
            return
        paths = [self.files[i]["path"] for i in self.tree.get_children()]
        if len(paths) < 2:
            messagebox.showwarning("Not enough files", "Please add at least two PDF files to merge.")
            return

        output_path = filedialog.asksaveasfilename(
            title="Save Merged PDF As",
            initialdir=self.last_dir,
            initialfile="merged.pdf",
            defaultextension=".pdf",
            filetypes=[("PDF files", "*.pdf")],
        )
        if not output_path:
            return
        if any(_same_path(output_path, p) for p in paths):
            messagebox.showerror(
                "Choose a different file",
                "The output file can't be one of the PDFs being merged.\nPlease pick a new file name.",
            )
            return

        self._busy = True
        self.root.config(cursor="watch")
        self.status.config(text="Merging…")
        self._refresh_buttons_only()

        result = {}
        size_mode = self.size_mode.get()

        def worker():
            try:
                result["resized"] = merge_files(paths, output_path, size_mode)
            except Exception as exc:  # reported back on the UI thread
                result["error"] = exc

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        self._wait_for_merge(thread, result, output_path)

    def _refresh_buttons_only(self):
        status = self.status.cget("text")
        self._refresh()
        self.status.config(text=status)

    def _wait_for_merge(self, thread, result, output_path):
        if thread.is_alive():
            self.root.after(100, self._wait_for_merge, thread, result, output_path)
            return
        self._busy = False
        self.root.config(cursor="")
        self._refresh()
        if "error" in result:
            messagebox.showerror("Merge failed", f"Couldn't merge the PDFs:\n\n{result['error']}")
            return
        self.last_dir = os.path.dirname(output_path)
        message = f"Merged PDF saved to:\n{output_path}"
        resized, target = result["resized"]
        if resized:
            message += (
                f"\n\n{resized} page{'s were' if resized != 1 else ' was'} scaled to "
                f"{describe_size(*target)}."
            )
        if messagebox.askyesno("Success", message + "\n\nOpen it now?"):
            self._open_file(output_path)

    @staticmethod
    def _open_file(path):
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # noqa: S606 - opening a user-chosen file
            elif sys.platform == "darwin":
                import subprocess
                subprocess.Popen(["open", path])
            else:
                import subprocess
                subprocess.Popen(["xdg-open", path])
        except Exception as exc:
            messagebox.showerror("Couldn't open file", str(exc))


def main():
    root = tk.Tk()
    app = PdfMergerApp(root)
    # Files passed on the command line (e.g. dropped onto the .exe) are pre-loaded.
    initial = [p for p in sys.argv[1:] if os.path.isfile(p)]
    if initial:
        root.after(0, app.add_files, initial)
    root.mainloop()


if __name__ == "__main__":
    main()
