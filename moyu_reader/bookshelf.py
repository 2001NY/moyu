"""Persistent bookshelf storage for imported TXT books."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path


def default_bookshelf_path() -> Path:
    """Return the per-user bookshelf data file."""
    base = os.environ.get("APPDATA")
    data_root = Path(base) / "MoyuReader" if base else Path.home() / ".moyu-reader"
    return data_root / "bookshelf.json"


@dataclass(slots=True)
class ShelfBook:
    path: str
    title: str
    chapter_index: int = 0
    chapter_total: int = 0
    last_opened: str = ""
    added_at: str = ""


class Bookshelf:
    """Store imported TXT books and their reading progress."""

    VERSION = 1

    def __init__(self, filepath: str | os.PathLike[str] | None = None):
        self.path = Path(filepath) if filepath is not None else default_bookshelf_path()
        self._books: dict[str, ShelfBook] = {}
        self.reload()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    @staticmethod
    def _absolute(path: str | os.PathLike[str]) -> str:
        return os.path.abspath(os.path.expanduser(os.fspath(path)))

    @staticmethod
    def _key(path: str | os.PathLike[str]) -> str:
        return os.path.normcase(os.path.abspath(os.path.expanduser(os.fspath(path))))

    def reload(self):
        self._books.clear()
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, TypeError):
            return

        entries = payload.get("books", []) if isinstance(payload, dict) else []
        if not isinstance(entries, list):
            return
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            raw_path = entry.get("path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                continue
            absolute = self._absolute(raw_path)
            title = str(entry.get("title") or Path(absolute).stem).strip()
            try:
                chapter_index = max(0, int(entry.get("chapter_index", 0)))
                chapter_total = max(0, int(entry.get("chapter_total", 0)))
            except (TypeError, ValueError):
                chapter_index = chapter_total = 0
            if chapter_total and chapter_index >= chapter_total:
                chapter_index = chapter_total - 1
            self._books[self._key(absolute)] = ShelfBook(
                path=absolute,
                title=title or Path(absolute).stem,
                chapter_index=chapter_index,
                chapter_total=chapter_total,
                last_opened=str(entry.get("last_opened") or ""),
                added_at=str(entry.get("added_at") or ""),
            )

    def list_books(self) -> list[ShelfBook]:
        return sorted(
            self._books.values(),
            key=lambda book: (book.last_opened, book.added_at, book.title.casefold()),
            reverse=True,
        )

    def get(self, path: str | os.PathLike[str]) -> ShelfBook | None:
        return self._books.get(self._key(path))

    def add(
        self,
        path: str | os.PathLike[str],
        title: str | None = None,
    ) -> ShelfBook:
        absolute = self._absolute(path)
        key = self._key(absolute)
        now = self._now()
        book = self._books.get(key)
        if book is None:
            clean_title = (title or "").strip() or Path(absolute).stem or "未命名书籍"
            book = ShelfBook(
                path=absolute,
                title=clean_title,
                last_opened=now,
                added_at=now,
            )
            self._books[key] = book
        else:
            book.path = absolute
            if title and title.strip():
                book.title = title.strip()
            book.last_opened = now
        self._save()
        return book

    def update_progress(
        self,
        path: str | os.PathLike[str],
        chapter_index: int,
        chapter_total: int,
    ) -> ShelfBook | None:
        book = self._books.get(self._key(path))
        if book is None:
            return None
        index = max(0, int(chapter_index))
        total = max(0, int(chapter_total))
        if total and index >= total:
            index = total - 1
        if (book.chapter_index == index
                and book.chapter_total == total):
            return book
        book.chapter_index = index
        book.chapter_total = total
        book.last_opened = self._now()
        self._save()
        return book

    def remove(self, path: str | os.PathLike[str]) -> bool:
        key = self._key(path)
        if key not in self._books:
            return False
        del self._books[key]
        self._save()
        return True

    def remove_missing(self) -> list[ShelfBook]:
        missing = [
            book for book in self._books.values()
            if not Path(book.path).is_file()
        ]
        if not missing:
            return []
        for book in missing:
            self._books.pop(self._key(book.path), None)
        self._save()
        return missing

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": self.VERSION,
            "books": [asdict(book) for book in self.list_books()],
        }
        temporary = self.path.with_name(self.path.name + ".tmp")
        try:
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(temporary, self.path)
        except Exception:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise