"""PyInstaller entry point for the EVAQ desktop build (see packaging/windows/evaq.spec)."""
import multiprocessing
import sys

from evaq.desktop import safe_main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(safe_main())
