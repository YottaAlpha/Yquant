# yquant/__main__.py
# Copyright 2026 YottaAlpha
# Licensed under the Apache License, Version 2.0

"""Allow invoking Yquant CLI via ``python -m yquant``."""

from yquant.interfaces.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
