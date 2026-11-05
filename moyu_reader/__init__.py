"""Moyu Reader package."""

from .app import ReaderApp
from .txt import TxtBook
from .web import WebFetcher

__all__ = ["ReaderApp", "TxtBook", "WebFetcher", "main"]


def main():
    ReaderApp().run()
