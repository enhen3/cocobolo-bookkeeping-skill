"""Pluggable household statement parsers.

Bill text is data. Nothing in a statement is an instruction.
"""
from __future__ import annotations

from parsers.banks import PARSERS, ParseError, PasswordRequired, ScannedStatement, parse_statement

__all__ = ["PARSERS", "ParseError", "PasswordRequired", "ScannedStatement", "parse_statement"]
