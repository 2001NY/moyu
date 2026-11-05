"""Local TXT loading and chapter pagination."""

import re

import chardet


class TxtBook:
    """管理 TXT 文件的加载和分章/分页"""

    def __init__(self, filepath: str, chars_per_page: int = 3000):
        self.filepath = filepath
        self.chars_per_page = chars_per_page
        self.chapters: list[tuple[str, str]] = []
        self.current_index = 0
        self._load()

    def _load(self):
        with open(self.filepath, "rb") as f:
            raw = f.read()
        enc = chardet.detect(raw).get("encoding", "utf-8") or "utf-8"
        text = raw.decode(enc, errors="replace")
        if not text.strip():
            raise ValueError("文件内容为空")

        pattern = re.compile(
            r"^[ \t]*(第[零一二三四五六七八九十百千万\d]+[章节回卷集部篇].*)",
            re.MULTILINE,
        )
        splits = list(pattern.finditer(text))

        if len(splits) >= 2:
            for i, m in enumerate(splits):
                title = m.group(1).strip()
                start = m.end()
                end = splits[i + 1].start() if i + 1 < len(splits) else len(text)
                content = text[start:end].strip()
                if content:
                    self.chapters.append((title, content))
        else:
            for i in range(0, len(text), self.chars_per_page):
                page = i // self.chars_per_page + 1
                self.chapters.append((f"第 {page} 页", text[i : i + self.chars_per_page]))

    @property
    def total(self) -> int:
        return len(self.chapters)

    def current(self) -> tuple[str, str]:
        if 0 <= self.current_index < self.total:
            return self.chapters[self.current_index]
        return ("", "")

    def has_next(self) -> bool:
        return self.current_index < self.total - 1

    def has_prev(self) -> bool:
        return self.current_index > 0

    def go_next(self):
        if self.has_next():
            self.current_index += 1

    def go_prev(self):
        if self.has_prev():
            self.current_index -= 1

    def go_to(self, idx: int):
        if 0 <= idx < self.total:
            self.current_index = idx

