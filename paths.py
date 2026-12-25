"""Where the finding viewer's code and its runtime data live, resolved once at import.

CODE is the folder of these modules: the page templates, and the scripts the detached children run. DATA holds all the
tool writes: the review pages and their state (out/), the cached clones and worktrees, the hooks' state files, the
settings, the optional config.json (config.py) and the log. DATA is FINDING_VIEWER_DATA when set, else
CLAUDE_PLUGIN_DATA (set by Claude Code for a plugin's hooks), else ~/.local/share/a-bit-human-review.
"""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
from typing import Callable

CODE = Path(__file__).resolve().parent
DATA = Path(os.environ.get('FINDING_VIEWER_DATA') or os.environ.get('CLAUDE_PLUGIN_DATA')
            or Path.home() / '.local' / 'share' / 'a-bit-human-review').expanduser().absolute()
OUT = DATA / 'out'
CLONES = DATA / 'clones'
WORKTREES = DATA / 'worktrees'
LOG = DATA / 'viewer.log'
STATE = DATA / 'state.json'
INJECT_STATE = DATA / 'inject_state.json'
SETTINGS = DATA / 'settings.json'
CONFIG = DATA / 'config.json'
CHAT_BUTTONS = DATA / 'chat-buttons.json'

try:
    DATA.mkdir(parents=True, exist_ok=True)
except OSError:
    pass


def log(prefix: str = '') -> Callable[[str], None]:
    """A function that appends one timestamped line, ``prefix`` first, to LOG. It never raises."""
    def write(msg: str) -> None:
        try:
            with LOG.open('a', encoding='utf-8') as fh:
                fh.write(f'{dt.datetime.now().isoformat(timespec="seconds")} {prefix}{msg}\n')
        except OSError:
            pass
    return write
