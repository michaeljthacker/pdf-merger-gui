"""Simple PDF Merger - a small Tkinter app for combining PDF files."""

import os
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from pypdf import PdfReader, PdfWriter

APP_TITLE = "Simple PDF Merger"


def _same_path(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def open_pdf(path):
    """Open a PDF, unlocking it if it only has an empty user password."""
    reader = PdfReader(path)
    if reader.is_encrypted and not reader.decrypt(""):
        raise ValueError("this PDF is password-protected")
    return reader


def merge_files(paths, output_path):
    """Merge `paths` (in order) into `output_path`, writing atomically."""
    writer = PdfWriter()
    try:
        for path in paths:
            # append() keeps bookmarks/links, unlike copying pages one by one.
            writer.append(open_pdf(path))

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

        def worker():
            try:
                merge_files(paths, output_path)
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
        if messagebox.askyesno("Success", f"Merged PDF saved to:\n{output_path}\n\nOpen it now?"):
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
