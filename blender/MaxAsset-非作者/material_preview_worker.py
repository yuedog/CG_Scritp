# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Hidden Blender worker for native MAT Material Preview generation."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time

import bpy


def _arguments():
    values = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--addon-root", required=True)
    parser.add_argument("--source")
    parser.add_argument("--output")
    parser.add_argument("--material-index", type=int, default=-1)
    parser.add_argument("--queue-dir")
    parser.add_argument("--idle-timeout", type=float, default=900.0)
    return parser.parse_args(values)


def _warm_native_material_preview() -> None:
    """Pay Blender's one-time preview initialization cost in the background."""

    material = bpy.data.materials.new("MaxAsset Material Preview Warmup")
    try:
        material.diffuse_color = (0.42, 0.42, 0.42, 1.0)
        material.preview_ensure()
        bpy.ops.wm.previews_ensure()
    finally:
        try:
            bpy.data.materials.remove(material)
        except (ReferenceError, RuntimeError, ValueError):
            pass


def _atomic_marker(path: Path, value: str = "") -> None:
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    temporary.write_text(value, encoding="utf-8")
    os.replace(temporary, path)


def _render_request(render, request: Path) -> None:
    staging = None
    error_path = request.with_suffix(".error")
    try:
        payload = json.loads(request.read_text(encoding="utf-8"))
        source = Path(str(payload["source"])).resolve()
        output = Path(str(payload["output"])).resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        staging = output.with_name(
            f".{output.stem}.{os.getpid()}.preview.png")
        try:
            staging.unlink()
        except FileNotFoundError:
            pass
        material_index = int(payload.get("material_index", -1))
        if (not render(source, staging, material_index)
                or not staging.is_file()):
            raise RuntimeError("Material Preview generation failed")
        os.replace(staging, output)
        try:
            error_path.unlink()
        except FileNotFoundError:
            pass
    except Exception as exc:
        try:
            _atomic_marker(error_path, f"{type(exc).__name__}: {exc}")
        except OSError:
            pass
    finally:
        if staging is not None:
            try:
                staging.unlink()
            except (FileNotFoundError, OSError):
                pass
        try:
            request.unlink()
        except (FileNotFoundError, OSError):
            pass


def _serve(queue_dir: Path, render, idle_timeout: float) -> int:
    queue_dir.mkdir(parents=True, exist_ok=True)
    _warm_native_material_preview()
    _atomic_marker(queue_dir / "ready", str(time.time_ns()))
    last_activity = time.monotonic()
    timeout = max(30.0, float(idle_timeout))
    while time.monotonic() - last_activity < timeout:
        requests = sorted(queue_dir.glob("*.request.json"))
        if not requests:
            time.sleep(0.05)
            continue
        for request in requests:
            _render_request(render, request)
            last_activity = time.monotonic()
    return 0


def main() -> int:
    options = _arguments()
    addon_root = Path(options.addon_root).resolve()
    if str(addon_root) not in sys.path:
        sys.path.insert(0, str(addon_root))

    # Keep the worker deliberately inexpensive. Blender's Material Preview is
    # already a GPU preview renderer; the coarse preview pixel size further
    # reduces intermediate work without changing the final 128 px ID preview.
    try:
        bpy.context.scene.render.preview_pixel_size = '4'
    except (AttributeError, TypeError, ValueError):
        pass

    from MaxAsset.asset_browser import _render_material_preview

    if options.queue_dir:
        return _serve(
            Path(options.queue_dir).resolve(),
            _render_material_preview,
            options.idle_timeout,
        )
    if not options.source or not options.output:
        raise SystemExit("--source and --output are required without --queue-dir")
    output = Path(options.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    return 0 if _render_material_preview(
        Path(options.source).resolve(), output,
        options.material_index) else 1


if __name__ == "__main__":
    raise SystemExit(main())
