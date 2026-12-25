"""Kerzen-CSV-Prüfer: Lücken, Duplikate und fehlerhafte Kerzendaten."""

__version__ = "0.1.0"

from .checks import FileResult, analyze
from .intervals import Interval, format_interval, infer_interval, parse_interval
from .parser import (
    Finding,
    ParseResult,
    ParsedRow,
    parse_bytes,
    parse_file,
    parse_timestamp,
)
from .report import render_json, render_text

__all__ = [
    "__version__",
    "FileResult",
    "Finding",
    "Interval",
    "ParseResult",
    "ParsedRow",
    "analyze",
    "format_interval",
    "infer_interval",
    "parse_bytes",
    "parse_file",
    "parse_interval",
    "parse_timestamp",
    "render_json",
    "render_text",
]
