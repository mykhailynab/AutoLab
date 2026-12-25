#!/usr/bin/env python3
"""Entry point of the lab: the website and its command line. See ``lab.py --help``."""

import os
import sys

if sys.version_info < (3, 9):
    sys.exit("The lab needs Python 3.9 or later.")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from autolab.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
