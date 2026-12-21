#!/usr/bin/env python3
"""
Build a Blender 4.2+ Extension static repository (index.json + .zip packages)
from all Blender add-ons in the `blender/` directory.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


# Deterministic ASCII IDs for add-ons with non-ASCII folder/bl_info names
FOLDER_ID_MAP = {
    "H键切换显示隐藏": "toggle_hide_by_h",
    "Phong 断开选择": "phong_angle_select",
    "合成器文件名变量": "compositor_filename_vars",
    "集合便捷开关": "collection_quick_toggle",
    "视图层渲染开关": "view_layer_render_toggle",
    "一键跳转文件夹": "open_folder_one_click",
    "一键渲染工作台": "one_click_render_studio",
    "隐藏状态管理面板": "hide_state_manager",
    "comfyui控制图输出": "comfy_camera_capture",
    "侧栏插件导航面板": "sidebar_plugin_navigator",
    "程序化灯光纹理": "procedural_light_texture",
    "简易工程多标签页": "simple_project_tabs",
    "模型快速分件": "codex_cabinet_tools",
    "视口截图": "viewport_clipboard",
    "相机画面截图": "viewport_clipboard",
    "小样渲染预设": "one_click_preview",
}

SKIP_FILENAMES = {"__pycache__"}
SKIP_SUFFIXES = {".pyc", ".pyo"}
SCREENSHOT_PREFIXES = ("Snipaste_", "屏幕截图", "微信图片_")


def parse_version_tuple(ver) -> tuple[int, int, int]:
    if isinstance(ver, (list, tuple)):
        nums = [int(x) for x in ver[:3]]
    elif isinstance(ver, str):
        nums = [int(x) for x in re.findall(r"\d+", ver)[:3]]
    else:
        nums = [1, 0, 0]
    while len(nums) < 3:
        nums.append(0)
    return (nums[0], nums[1], nums[2])


def format_version(ver_tuple: tuple[int, int, int]) -> str:
    return f"{ver_tuple[0]}.{ver_tuple[1]}.{ver_tuple[2]}"


def extract_bl_info(py_path: Path) -> dict:
    try:
        source = py_path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source, filename=str(py_path))
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "bl_info":
                        val = ast.literal_eval(node.value)
                        if isinstance(val, dict):
                            return val
    except Exception as exc:
        print(f"[WARN] Failed to parse bl_info from {py_path}: {exc}")
    return {}


def sanitize_id(raw: str, folder_name: str) -> str:
    if folder_name in FOLDER_ID_MAP:
        return FOLDER_ID_MAP[folder_name]
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", raw).strip("_").lower()
    if not cleaned or not re.match(r"^[a-z]", cleaned):
        digest = hashlib.sha1(folder_name.encode("utf-8")).hexdigest()[:8]
        cleaned = f"addon_{cleaned}_{digest}" if cleaned else f"addon_{digest}"
    return cleaned[:64]


def toml_escape(text: str) -> str:
    text = re.sub(r"[\r\n]+", " ", str(text)).strip()
    text = text.replace("\\", "\\\\").replace('"', '\\"')
    return text


def read_manifest_id_version(manifest_path: Path) -> tuple[str, tuple[int, int, int]]:
    content = manifest_path.read_text(encoding="utf-8", errors="replace")
    id_match = re.search(r'^id\s*=\s*["\']([^"\']+)["\']', content, re.MULTILINE)
    ver_match = re.search(r'^version\s*=\s*["\']([^"\']+)["\']', content, re.MULTILINE)
    ext_id = id_match.group(1).strip() if id_match else manifest_path.parent.name
    ver = parse_version_tuple(ver_match.group(1)) if ver_match else (1, 0, 0)
    return ext_id, ver


def write_manifest(target_dir: Path, folder_name: str, bl_info: dict) -> tuple[str, tuple[int, int, int]]:
    ext_id = sanitize_id(bl_info.get("name", folder_name), folder_name)
    ver_tuple = parse_version_tuple(bl_info.get("version", (1, 0, 0)))
    version_str = format_version(ver_tuple)

    name = str(bl_info.get("name") or folder_name).strip()
    desc = str(bl_info.get("description") or "").strip()
    tagline = desc if desc else f"{name} Blender add-on"
    if len(tagline) > 64:
        tagline = tagline[:64].rstrip()
    # Blender requires tagline not to end with punctuation
    tagline = tagline.rstrip(".,;:!?。，；：！？…()（）[]【】\"' -–—~")
    if not tagline:
        tagline = "Blender add-on"
    maintainer = str(bl_info.get("author") or "yuedog").strip() or "yuedog"

    bl_min = parse_version_tuple(bl_info.get("blender", (4, 2, 0)))
    if bl_min < (4, 2, 0):
        bl_min = (4, 2, 0)
    bl_min_str = format_version(bl_min)

    manifest_text = (
        'schema_version = "1.0.0"\n'
        f'id = "{toml_escape(ext_id)}"\n'
        f'version = "{version_str}"\n'
        f'name = "{toml_escape(name)}"\n'
        f'tagline = "{toml_escape(tagline)}"\n'
        f'maintainer = "{toml_escape(maintainer)}"\n'
        'type = "add-on"\n'
        f'blender_version_min = "{bl_min_str}"\n'
        'license = ["SPDX:GPL-3.0-or-later"]\n'
        'website = "https://github.com/yuedog/CG_Scritp"\n'
    )
    (target_dir / "blender_manifest.toml").write_text(manifest_text, encoding="utf-8")
    return ext_id, ver_tuple


def clean_dir_tree(path: Path) -> None:
    for root, dirs, files in os.walk(path, topdown=True):
        dirs[:] = [d for d in dirs if d not in SKIP_FILENAMES]
        is_top = Path(root) == path
        for f in files:
            fp = Path(root) / f
            if fp.suffix.lower() in SKIP_SUFFIXES:
                fp.unlink(missing_ok=True)
            elif is_top and f.startswith(SCREENSHOT_PREFIXES):
                fp.unlink(missing_ok=True)


def unwrap_single_subdir(staging_dir: Path) -> None:
    entries = [e for e in staging_dir.iterdir() if e.name != "__MACOSX"]
    if len(entries) == 1 and entries[0].is_dir():
        inner = entries[0]
        for item in list(inner.iterdir()):
            shutil.move(str(item), str(staging_dir / item.name))
        inner.rmdir()
    macosx = staging_dir / "__MACOSX"
    if macosx.exists():
        shutil.rmtree(macosx, ignore_errors=True)


def stage_addon(folder: Path, staging_root: Path) -> tuple[str, tuple[int, int, int], Path] | None:
    zips = sorted(folder.glob("*.zip"))
    pys = sorted(folder.glob("*.py"))

    if not zips and not pys:
        print(f"[SKIP] {folder.name}: no .py or .zip found")
        return None

    stage_dir = staging_root / folder.name
    stage_dir.mkdir(parents=True, exist_ok=True)

    if zips:
        zip_path = zips[-1]
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(stage_dir)
        unwrap_single_subdir(stage_dir)
        clean_dir_tree(stage_dir)
    elif (folder / "__init__.py").exists():
        shutil.copytree(folder, stage_dir, dirs_exist_ok=True)
        clean_dir_tree(stage_dir)
    else:
        # Single .py add-on file -> copy as __init__.py
        shutil.copy2(pys[0], stage_dir / "__init__.py")

    manifest_path = stage_dir / "blender_manifest.toml"
    if manifest_path.exists():
        ext_id, ver_tuple = read_manifest_id_version(manifest_path)
    else:
        init_py = stage_dir / "__init__.py"
        if not init_py.exists():
            print(f"[SKIP] {folder.name}: missing __init__.py and blender_manifest.toml")
            return None
        bl_info = extract_bl_info(init_py)
        ext_id, ver_tuple = write_manifest(stage_dir, folder.name, bl_info)

    return ext_id, ver_tuple, stage_dir


def write_landing_page(output_dir: Path, built_items: list[tuple[str, str]]) -> None:
    rows = "\n".join(
        f"      <li><code>{ext_id}</code> (v{ver})</li>"
        for ext_id, ver in sorted(built_items)
    )
    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>CG_Scritp - Blender Extensions Repository</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; max-width: 760px; margin: 48px auto; padding: 0 20px; line-height: 1.6; color: #222; }}
    code, pre {{ background: #f4f4f6; padding: 2px 6px; border-radius: 4px; }}
    pre {{ padding: 12px 16px; overflow-x: auto; }}
  </style>
</head>
<body>
  <h1>CG_Scritp Blender 扩展远程仓库</h1>
  <p>在 <strong>Blender 4.2+</strong> 中打开：<code>编辑 → 偏好设置 → 获取扩展 → 仓库 (+) → 添加远程仓库</code>，填入下方 URL：</p>
  <pre>https://yuedog.github.io/CG_Scritp/index.json</pre>
  <h2>已收录扩展 ({len(built_items)} 个)</h2>
  <ul>
{rows}
  </ul>
  <p>源码仓库：<a href="https://github.com/yuedog/CG_Scritp">github.com/yuedog/CG_Scritp</a></p>
</body>
</html>
"""
    (output_dir / "index.html").write_text(html, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--blender", default="blender", help="Path to blender executable")
    parser.add_argument("--source", default="blender", help="Directory containing add-on folders")
    parser.add_argument("--output", default="public", help="Output directory for built extensions and index.json")
    args = parser.parse_args()

    source_root = Path(args.source).resolve()
    output_dir = Path(args.output).resolve()
    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        staging_root = Path(tmp)
        selected: dict[str, tuple[tuple[int, int, int], Path, str]] = {}

        for entry in sorted(source_root.iterdir(), key=lambda p: p.name):
            if not entry.is_dir():
                continue
            res = stage_addon(entry, staging_root)
            if not res:
                continue
            ext_id, ver_tuple, stage_dir = res
            if ext_id in selected:
                prev_ver, _, prev_folder = selected[ext_id]
                if ver_tuple <= prev_ver:
                    print(f"[DEDUP] Skipping {entry.name} ({ext_id} v{format_version(ver_tuple)} <= v{format_version(prev_ver)} from {prev_folder})")
                    continue
                print(f"[DEDUP] Replacing {prev_folder} with {entry.name} ({ext_id} v{format_version(ver_tuple)})")
            selected[ext_id] = (ver_tuple, stage_dir, entry.name)

        built_items: list[tuple[str, str]] = []
        failed: list[str] = []

        for ext_id, (ver_tuple, stage_dir, folder_name) in sorted(selected.items()):
            print(f"[BUILD] {ext_id} v{format_version(ver_tuple)} (from {folder_name})")
            cmd = [
                args.blender,
                "--factory-startup",
                "--command",
                "extension",
                "build",
                "--source-dir",
                str(stage_dir),
                "--output-dir",
                str(output_dir),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                print(f"[ERROR] Failed to build {ext_id}:\n{proc.stdout}\n{proc.stderr}")
                failed.append(ext_id)
            else:
                built_items.append((ext_id, format_version(ver_tuple)))

        if not built_items:
            print("[FATAL] No extensions were built successfully.")
            return 1

        print(f"[INDEX] Generating index.json in {output_dir}")
        gen_cmd = [
            args.blender,
            "--factory-startup",
            "--command",
            "extension",
            "server-generate",
            "--repo-dir",
            str(output_dir),
        ]
        gen_proc = subprocess.run(gen_cmd, capture_output=True, text=True)
        if gen_proc.returncode != 0:
            print(f"[ERROR] server-generate failed:\n{gen_proc.stdout}\n{gen_proc.stderr}")
            return 1

        write_landing_page(output_dir, built_items)
        print(f"[DONE] Built {len(built_items)} extensions. Failed: {len(failed)}")
        if failed:
            print(f"[WARN] Failed extensions: {', '.join(failed)}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
