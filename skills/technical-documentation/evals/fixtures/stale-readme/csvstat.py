#!/usr/bin/env python3
"""Print simple column statistics for a CSV file."""
import argparse
import csv
import statistics
import sys


def build_parser():
    p = argparse.ArgumentParser(prog="csvstat", description="Column statistics for CSV files.")
    p.add_argument("path", help="CSV file to read")
    p.add_argument("--column", "-c", required=True, help="Column name to summarize")
    p.add_argument("--delimiter", "-d", default=",", help="Field delimiter (default: ',')")
    p.add_argument("--precision", type=int, default=2, help="Decimal places in output (default: 2)")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    with open(args.path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh, delimiter=args.delimiter)
        if args.column not in (reader.fieldnames or []):
            print(f"error: column {args.column!r} not found", file=sys.stderr)
            return 2
        values = [float(row[args.column]) for row in reader if row[args.column].strip()]
    if not values:
        print("error: no numeric values", file=sys.stderr)
        return 1
    fmt = f"{{:.{args.precision}f}}"
    print("count", len(values))
    print("mean", fmt.format(statistics.mean(values)))
    print("min", fmt.format(min(values)))
    print("max", fmt.format(max(values)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
