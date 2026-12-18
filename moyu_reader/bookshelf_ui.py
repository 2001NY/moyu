"""Bookshelf management window."""

from pathlib import Path
import tkinter as tk
from tkinter import messagebox

import ttkbootstrap as ttk
from ttkbootstrap.constants import BOTH, LEFT, RIGHT, W, X

from .bookshelf import ShelfBook


class BookshelfUIMixin:
    """Bookshelf window and management actions for ReaderApp."""

    def _open_bookshelf(self, _event=None):
        win = getattr(self, "_bookshelf_win", None)
        try:
            if win is not None and win.winfo_exists():
                self._refresh_bookshelf()
                self._raise_reader_panel()
                win.focus_set()
                return "break"
        except tk.TclError:
            pass

        self._close_opacity_window()
        win = tk.Toplevel(self.root)
        win.withdraw()
        win.title("我的书架")
        win.transient(self.root)
        win.configure(bg=self.WINDOW_BG)
        win.resizable(True, True)
        win.minsize(540, 360)
        if self._transparent_bg or self.var_topmost.get():
            win.attributes("-topmost", True)
        win.protocol("WM_DELETE_WINDOW", self._close_bookshelf_window)
        self._bookshelf_win = win

        header = tk.Frame(win, bg=self.WINDOW_BG, padx=20, pady=16)
        header.pack(fill=X)
        tk.Label(
            header, text="我的书架", bg=self.WINDOW_BG, fg=self.LIGHT_FG,
            font=("Microsoft YaHei", 13, "bold"),
        ).pack(side=LEFT)
        self._shelf_count_var = tk.StringVar(value="")
        self._shelf_count_label = tk.Label(
            header, textvariable=self._shelf_count_var,
            bg=self.WINDOW_BG, fg=self.MUTED_FG,
            font=("Microsoft YaHei", 9),
        )
        self._shelf_count_label.pack(side=RIGHT)

        card = tk.Frame(
            win, bg=self.LIGHT_BG,
            highlightthickness=1, highlightbackground=self.BORDER,
            highlightcolor=self.BORDER,
        )
        card.pack(fill=BOTH, expand=True, padx=20, pady=(0, 12))

        list_frame = tk.Frame(card, bg=self.LIGHT_BG)
        list_frame.pack(fill=BOTH, expand=True)

        self._shelf_list = tk.Listbox(
            list_frame,
            selectmode=tk.BROWSE,
            activestyle="none",
            exportselection=False,
            bg=self.LIGHT_BG,
            fg=self.LIGHT_FG,
            selectbackground=self.ACCENT,
            selectforeground="#FFFFFF",
            relief=tk.FLAT,
            bd=0,
            highlightthickness=0,
            font=("Microsoft YaHei", 10),
            height=12,
        )
        shelf_scrollbar = ttk.Scrollbar(
            list_frame, bootstyle="thin", command=self._shelf_list.yview,
        )
        self._shelf_list.configure(yscrollcommand=shelf_scrollbar.set)
        shelf_scrollbar.pack(side=RIGHT, fill="y", padx=(0, 3), pady=4)
        self._shelf_list.pack(side=LEFT, fill=BOTH, expand=True, padx=(4, 2), pady=4)

        self._shelf_path_var = tk.StringVar(value="")
        tk.Label(
            card, textvariable=self._shelf_path_var,
            bg=self.LIGHT_BG, fg=self.MUTED_FG,
            anchor=W, justify=LEFT, wraplength=540,
            font=("Microsoft YaHei", 8),
        ).pack(fill=X, padx=14, pady=(6, 12))

        footer = tk.Frame(win, bg=self.WINDOW_BG, padx=20, pady=0)
        footer.pack(fill=X, pady=(0, 16))
        self._shelf_cleanup_button = self._make_shelf_button(
            footer, "清理失效", self._cleanup_missing_books,
        )
        self._shelf_cleanup_button.pack(side=LEFT)
        self._shelf_open_button = self._make_shelf_button(
            footer, "打开", self._open_bookshelf_selected, accent=True,
        )
        self._shelf_open_button.pack(side=RIGHT)
        self._shelf_remove_button = self._make_shelf_button(
            footer, "移出", self._remove_bookshelf_selected,
        )
        self._shelf_remove_button.pack(side=RIGHT, padx=(0, 10))

        self._shelf_list.bind("<<ListboxSelect>>", self._update_shelf_selection)
        self._shelf_list.bind("<Double-Button-1>", self._open_bookshelf_selected)
        win.bind("<Return>", self._open_bookshelf_selected)
        win.bind("<Delete>", self._remove_bookshelf_selected)
        win.bind("<Escape>", lambda _event: self._close_bookshelf_window())
        win.bind("<FocusIn>", lambda _event: self._raise_reader_panel(), add="+")

        self._refresh_bookshelf()
        self._present_dialog(win, size=(620, 460))
        self._shelf_list.focus_set()
        return "break"

    def _make_shelf_button(self, parent, text, command, accent=False):
        if accent:
            background, foreground = self.ACCENT, "#FFFFFF"
            hover, active_foreground = self.ACCENT_HOVER, "#FFFFFF"
            highlight, border = 0, 0
            font = ("Microsoft YaHei", 9, "bold")
        else:
            background, foreground = self.TOOLBAR_BG, self.LIGHT_FG
            hover, active_foreground = self.SOFT_HOVER, self.LIGHT_FG
            highlight, border = 1, 0
            font = ("Microsoft YaHei", 9)
        button = tk.Button(
            parent, text=text, command=command,
            width=9, padx=10, pady=6,
            bg=background, fg=foreground,
            activebackground=hover, activeforeground=active_foreground,
            disabledforeground="#B6BFC5", relief=tk.FLAT, bd=0,
            highlightthickness=highlight, highlightbackground=self.BORDER,
            highlightcolor=self.BORDER, cursor="hand2", takefocus=0,
            font=font,
        )
        self._bind_button_hover(button, background, hover)
        return button

    def _refresh_bookshelf(self, select_path=None):
        win = getattr(self, "_bookshelf_win", None)
        if win is None:
            return
        try:
            if not win.winfo_exists():
                return
        except tk.TclError:
            return

        listbox = self._shelf_list
        current = self._selected_shelf_book()
        target_path = select_path or (current.path if current else None)
        listbox.delete(0, tk.END)
        books = self.bookshelf.list_books()
        self._shelf_books = books
        self._shelf_count_var.set(f"{len(books)} 本")

        selected_index = None
        missing_count = 0
        for index, book in enumerate(books):
            missing = not Path(book.path).is_file()
            missing_count += int(missing)
            if missing:
                label = f"  {book.title}    [文件缺失]"
            elif book.chapter_total > 0:
                page = min(book.chapter_index + 1, book.chapter_total)
                label = f"  {book.title}    {page} / {book.chapter_total}"
            else:
                label = f"  {book.title}"
            listbox.insert(tk.END, label)
            listbox.itemconfig(
                index, foreground=self.MUTED_FG if missing else self.LIGHT_FG,
            )
            if target_path and self.bookshelf._key(book.path) == self.bookshelf._key(target_path):
                selected_index = index

        if not books:
            listbox.insert(tk.END, "  书架为空")
            listbox.itemconfig(0, foreground=self.MUTED_FG)
            self._shelf_path_var.set("")
        elif selected_index is None:
            selected_index = 0
        if books and selected_index is not None:
            listbox.selection_set(selected_index)
            listbox.activate(selected_index)
            listbox.see(selected_index)

        self._shelf_cleanup_button.config(
            state=tk.NORMAL if missing_count else tk.DISABLED,
        )
        self._update_shelf_selection()

    def _selected_shelf_book(self) -> ShelfBook | None:
        win = getattr(self, "_bookshelf_win", None)
        if win is None:
            return None
        try:
            if not win.winfo_exists():
                return None
        except tk.TclError:
            return None
        if not self._shelf_books:
            return None
        selection = self._shelf_list.curselection()
        if not selection:
            return None
        index = selection[0]
        if 0 <= index < len(self._shelf_books):
            return self._shelf_books[index]
        return None

    def _update_shelf_selection(self, _event=None):
        book = self._selected_shelf_book()
        state = tk.NORMAL if book is not None else tk.DISABLED
        self._shelf_open_button.config(state=state)
        self._shelf_remove_button.config(state=state)
        self._shelf_path_var.set(book.path if book is not None else "")

    def _open_bookshelf_selected(self, _event=None):
        if self._loading_txt:
            return "break"
        book = self._selected_shelf_book()
        if book is None:
            return "break"
        if not Path(book.path).is_file():
            try:
                self.bookshelf.remove(book.path)
            except OSError as err:
                messagebox.showerror("书架", f"无法保存书架数据：\n{err}")
                return "break"
            self._refresh_bookshelf()
            messagebox.showwarning("文件不存在", f"“{book.title}”已从书架移出。")
            return "break"

        self._close_bookshelf_window()
        self._load_txt_path(book.path, resume_index=book.chapter_index)
        return "break"

    def _remove_bookshelf_selected(self, _event=None):
        book = self._selected_shelf_book()
        if book is None:
            return "break"
        if not messagebox.askyesno("移出书架", f"确定将“{book.title}”移出书架吗？"):
            return "break"
        try:
            self.bookshelf.remove(book.path)
        except OSError as err:
            messagebox.showerror("书架", f"无法保存书架数据：\n{err}")
            return "break"
        self._refresh_bookshelf()
        return "break"

    def _cleanup_missing_books(self, _event=None):
        try:
            removed = self.bookshelf.remove_missing()
        except OSError as err:
            messagebox.showerror("书架", f"无法保存书架数据：\n{err}")
            return "break"
        if removed:
            self._refresh_bookshelf()
        return "break"

    def _close_bookshelf_window(self):
        win = getattr(self, "_bookshelf_win", None)
        self._bookshelf_win = None
        if win is not None:
            try:
                if win.winfo_exists():
                    win.destroy()
            except tk.TclError:
                pass

    def _on_bookshelf_key(self, _event=None):
        return self._open_bookshelf()