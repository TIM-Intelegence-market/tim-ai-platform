"""Command-line interface."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .checks import analyze
from .intervals import Interval, parse_interval
from .parser import parse_bytes
from .report import render_json, render_text


def _delimiter_arg(value: str) -> str:
    if value in ("tab", "\\t"):
        return "\t"
    if len(value) == 1 and value not in "\r\n":
        return value
    raise argparse.ArgumentTypeError(
        "Trennzeichen muss ein einzelnes Zeichen, 'tab' oder '\\t' sein"
    )


def _interval_arg(value: str) -> Interval:
    try:
        return parse_interval(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _max_examples_arg(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "Anzahl muss eine nicht-negative ganze Zahl sein"
        ) from exc
    if number < 0:
        raise argparse.ArgumentTypeError(
            "Anzahl muss eine nicht-negative ganze Zahl sein"
        )
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.quality.candle_csv",
        description=(
            "Prüft Marktdaten-Kerzen-CSVs auf Lücken, Duplikate, "
            "falsche Zeitstempel und ungültige Werte."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"candle_csv {__version__}",
    )
    parser.add_argument(
        "--interval",
        type=_interval_arg,
        default=None,
        metavar="INTERVAL",
        help="Kerzenintervall, z.B. 30s, 5m, 1h, 1d, 1w (Standard: erkannt)",
    )
    parser.add_argument(
        "--format",
        dest="output_format",
        choices=("text", "json"),
        default="text",
        help="Ausgabeformat (Standard: text)",
    )
    parser.add_argument(
        "--delimiter",
        type=_delimiter_arg,
        default=",",
        metavar="CHAR",
        help="Spaltentrennzeichen, z.B. ';', tab oder \\t (Standard: ,)",
    )
    parser.add_argument(
        "--max-examples",
        type=_max_examples_arg,
        default=10,
        metavar="N",
        help="Maximale Befunde pro Schweregrad im Textbericht (Standard: 10)",
    )
    parser.add_argument(
        "files",
        nargs="+",
        metavar="FILE",
        help="Eine oder mehrere CSV-Dateien",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    results = []
    io_error = False
    for path in args.files:
        try:
            data = Path(path).read_bytes()
        except OSError as exc:
            reason = exc.strerror or str(exc)
            print(
                f"Fehler: Datei '{path}' kann nicht gelesen werden: {reason}",
                file=sys.stderr,
            )
            io_error = True
            continue
        parse_result = parse_bytes(path, data, args.delimiter)
        results.append(analyze(parse_result, args.interval))

    if args.output_format == "json":
        output = render_json(results)
    else:
        output = render_text(results, args.max_examples)
    if output:
        sys.stdout.write(output + "\n")

    if io_error:
        return 2
    if any(not result.ok for result in results):
        return 1
    return 0
