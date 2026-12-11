"""Module entrypoint for `python -m vault_mcp`."""

from .server import main

if __name__ == "__main__":
    raise SystemExit(main())
