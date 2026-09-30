"""Shared command-line output folder option for collection scripts."""

import argparse
from pathlib import Path


def output_subfolder(value):
    """Resolve a relative folder beneath the project's output directory."""
    folder = Path(value)
    if not value.strip() or folder.is_absolute() or ".." in folder.parts:
        raise argparse.ArgumentTypeError("use a relative folder name under output (no '..')")
    return Path("output") / folder


def add_output_argument(parser, default_folder=None):
    default = Path("output")
    if default_folder:
        default /= default_folder
    parser.add_argument(
        "--out",
        metavar="FOLDER",
        type=output_subfolder,
        default=default,
        help="Save files under output/FOLDER (default: %(default)s)",
    )
