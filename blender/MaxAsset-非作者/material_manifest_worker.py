# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Isolated Blender worker for indexing entries inside MAT libraries."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys


def _arguments():
    values = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--addon-root", required=True)
    parser.add_argument("--job", required=True)
    parser.add_argument("--output", required=True)
    return parser.parse_args(values)


def main() -> int:
    options = _arguments()
    addon_root = Path(options.addon_root).resolve()
    if str(addon_root) not in sys.path:
        sys.path.insert(0, str(addon_root))
    from MaxAsset import import_max

    sources = json.loads(Path(options.job).read_text(encoding="utf-8"))
    result = {}
    errors = {}
    for value in sources:
        source = Path(str(value)).resolve()
        key = os.path.normcase(os.path.abspath(str(source)))
        try:
            result[key] = list(import_max.inspect_mat_library(source))
        except Exception as exc:
            errors[key] = f"{type(exc).__name__}: {exc}"
    payload = {"materials": result, "errors": errors}
    output = Path(options.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + f".{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    os.replace(temporary, output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
