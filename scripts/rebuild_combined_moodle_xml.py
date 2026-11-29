"""Rebuild hierarchical combined Moodle XML for an output tree."""

import argparse
from pathlib import Path

from mirrored_path_utils import rebuild_mirrored_combined_xml, resolve_subtree


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Rebuild hierarchical combined Moodle XML from existing question XML files."
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        required=True,
        help="Root directory containing Moodle XML outputs.",
    )
    parser.add_argument(
        "--subtree",
        type=Path,
        help="Only rebuild this existing directory relative to --output-root.",
    )
    args = parser.parse_args(argv)
    output_root = args.output_root.expanduser().resolve()
    if not output_root.is_dir():
        raise NotADirectoryError(
            f"Output root does not exist or is not a directory: {output_root}"
        )
    try:
        rebuild_root = resolve_subtree(output_root, args.subtree)
    except ValueError as exc:
        parser.error(str(exc))
    rebuild_mirrored_combined_xml(rebuild_root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
