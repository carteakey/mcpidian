"""Module entrypoint for `python -m mcpidian`."""

from .server import main

if __name__ == "__main__":
    raise SystemExit(main())
