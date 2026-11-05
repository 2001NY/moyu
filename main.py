"""Compatibility entry point for running ``python main.py``."""

from moyu_reader import ReaderApp, TxtBook, WebFetcher, main

__all__ = ["ReaderApp", "TxtBook", "WebFetcher", "main"]


if __name__ == "__main__":
    main()
