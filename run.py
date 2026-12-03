#!/usr/bin/env python3
"""Start Claude Manager from anywhere: ``python run.py [--port 8765] [--claude-dir PATH]``."""
import os
import sys

if sys.version_info < (3, 8):
    sys.exit("Claude Manager requires Python 3.8+")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from claude_manager.server import main  # noqa: E402

main()
