"""Allow ``python -m frostline`` as an alias for the console script."""

from frostline.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
