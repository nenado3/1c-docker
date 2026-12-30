"""Общие проверки имён, UUID и лимитов памяти."""
import re

NAME_RE = re.compile(r"^(?!\.{1,2}$)[A-Za-z0-9_.-]{1,64}$")
UUID_RE = re.compile(r"^[0-9a-fA-F-]{36}$")
MEM_RE = re.compile(r"^(0|[0-9]{1,6}[bkmg]?)$")
