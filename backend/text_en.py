"""The server's English wording, one entry per whole sentence or message. ``{part}`` marks a value filled in
when the entry is read. No HTML here: a page adds its own markup around an entry.

Entries are kept in two files by subject and joined here; a name may be used once only.
"""
from .text_en_access import ACCESS
from .text_en_desk import DESK

EN: dict[str, str] = {**DESK, **ACCESS}
