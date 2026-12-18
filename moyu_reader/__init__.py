"""Moyu Reader package."""

from .app import ReaderApp
from .bookshelf import Bookshelf, ShelfBook
from .txt import TxtBook
from .web import WebFetcher

__all__ = ["Bookshelf", "ReaderApp", "ShelfBook", "TxtBook", "WebFetcher", "main"]


def main():
    ReaderApp().run()
