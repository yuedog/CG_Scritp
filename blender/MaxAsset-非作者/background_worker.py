# SPDX-FileCopyrightText: 2026 Interior Blender
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Entry point run by a separate, factory-startup Blender process.

Do not import this module from the foreground Add-on.  It is intentionally a
plain script so Blender can execute it with ``--python`` even though factory
startup has no enabled third-party Add-ons.
"""

from __future__ import annotations

from pathlib import Path
import contextlib
import importlib
import io
import math
import os
import sys
import traceback


SCRIPT_DIRECTORY = Path(__file__).resolve().parent
if str(SCRIPT_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIRECTORY))

from background_protocol import (  # noqa: E402
    BackgroundProtocolError,
    atomic_write_json,
    read_json,
    validate_manifest,
    write_status,
)


class WorkerCancelled(RuntimeError):
    pass


class _Tee(io.TextIOBase):
    """Mirror importer output while retaining a copy for partial detection."""

    def __init__(self, destination, capture):
        self.destination = destination
        self.capture = capture

    def write(self, value):
        self.capture.write(value)
        return self.destination.write(value)

    def flush(self):
        self.capture.flush()
        return self.destination.flush()


class _ReportCollector:
    def __init__(self):
        self.messages = []

    def report(self, levels, message):
        self.messages.append({
            "levels": sorted(str(item) for item in levels),
            "message": str(message),
        })


def _manifest_argument() -> Path:
    try:
        separator = sys.argv.index("--")
        value = sys.argv[separator + 1]
    except (ValueError, IndexError):
        raise BackgroundProtocolError(
            "background_worker.py requires '-- manifest.json'")
    return Path(value).expanduser().resolve()


def _cancel_if_requested(manifest):
    if Path(manifest["cancel_path"]).exists():
        raise WorkerCancelled("Background import was cancelled")


def _activate_root_collection(bpy, root_name):
    root = bpy.data.collections.new(root_name)
    bpy.context.scene.collection.children.link(root)
    layer = bpy.context.view_layer.layer_collection.children.get(root.name)
    if layer is None:
        raise RuntimeError("Could not activate the background root collection")
    bpy.context.view_layer.active_layer_collection = layer
    return root


def _nest_new_collections(bpy, root, collections_before):
    """Make importer-created collections dependencies of the transfer root."""

    scene_root = bpy.context.scene.collection
    new_collections = tuple(
        collection for collection in bpy.data.collections
        if collection != root and collection.name not in collections_before)
    # The foreground importer already nests child MAX groups below their
    # parent group.  Linking every new collection to the transfer root as well
    # flattened that hierarchy and displayed nested groups multiple times.
    nested_pointers = {
        child.as_pointer()
        for collection in new_collections
        for child in collection.children
        if child in new_collections
    }
    for collection in new_collections:
        if (collection.as_pointer() not in nested_pointers and
                root.children.get(collection.name) is None):
            try:
                root.children.link(collection)
            except RuntimeError:
                continue
        if scene_root.children.get(collection.name) is not None:
            scene_root.children.unlink(collection)


def _custom_property(obj, key, default=None):
    try:
        return obj.get(key, default)
    except (AttributeError, TypeError):
        return default


def _partial_reasons(bpy, imported_objects, output_text):
    reasons = []
    ignored_objects = []
    placeholders = []
    for obj in imported_objects:
        ignored = _custom_property(obj, "max_ignored_modifiers", "")
        if ignored:
            ignored_objects.append(f"{obj.name}: {ignored}")
        backend = str(_custom_property(obj, "max_conversion_backend", ""))
        if "unsupported" in backend.casefold():
            placeholders.append(obj.name)
    if ignored_objects:
        reasons.append(
            f"Unsupported modifiers were preserved on {len(ignored_objects)} object(s)")
    if placeholders:
        reasons.append(
            f"Unsupported geometry placeholders: {len(placeholders)}")

    missing_images = 0
    for material in bpy.data.materials:
        tree = getattr(material, "node_tree", None)
        if tree is None:
            continue
        for node in tree.nodes:
            if getattr(node, "bl_idname", "") != "ShaderNodeTexImage":
                continue
            tagged_missing = (
                _custom_property(node, "io_scene_max_missing_bitmap")
                or _custom_property(node, "io_scene_max_missing_path")
                or _custom_property(node, "io_scene_max_missing_key")
            )
            if tagged_missing and getattr(node, "image", None) is None:
                missing_images += 1
    if missing_images:
        reasons.append(f"Missing image textures: {missing_images}")

    procedural_status = str(
        _custom_property(
            bpy.context.scene, "io_scene_max_procedural_library_status", "")
    ).casefold()
    if procedural_status == "missing":
        reasons.append("Some procedural texture fallbacks are unavailable")

    import_error_count = output_text.count("ImportError:")
    if import_error_count:
        reasons.append(f"Object import errors: {import_error_count}")
    return reasons, {
        "ignored_modifier_objects": ignored_objects,
        "unsupported_placeholders": placeholders,
        "missing_image_textures": missing_images,
        "import_error_count": import_error_count,
    }


def _structured_report_diagnostics(report):
    """Convert the importer's structured report into worker diagnostics.

    ``import_max.load`` deliberately returns ``FINISHED`` when it managed to
    build a usable (but incomplete) scene.  The detailed result therefore has
    to be consulted separately or a background job can incorrectly hide
    dropped/approximated scene nodes.
    """

    if not isinstance(report, dict):
        report = {}
    status = str(report.get("status") or "").upper()
    missing_nodes = list(report.get("missing_nodes") or [])
    partial_nodes = list(report.get("partial_nodes") or [])
    errors = list(report.get("errors") or [])
    reasons = []
    if status not in {"FINISHED", "PARTIAL", "FAILED"}:
        reasons.append("Structured import diagnostics unavailable")
    if missing_nodes:
        reasons.append(f"Missing scene nodes: {len(missing_nodes)}")
    if partial_nodes:
        reasons.append(
            f"Partially converted scene nodes: {len(partial_nodes)}")
    if errors:
        reasons.append(f"Scene node conversion errors: {len(errors)}")
    if status in {"PARTIAL", "FAILED"} and not reasons:
        reasons.append(f"Importer reported {status.lower()} conversion")
    return reasons, {
        "status": status or "UNKNOWN",
        "missing_nodes": missing_nodes,
        "partial_nodes": partial_nodes,
        "errors": errors,
        "source_nodes": int(report.get("source_nodes") or 0),
        "created_nodes": int(report.get("created_nodes") or 0),
        "created_objects": int(report.get("created_objects") or 0),
    }


def _deduplicate(values):
    return list(dict.fromkeys(str(value) for value in values if value))


def _write_transfer_collection(bpy, root, output_path):
    """Atomically write only the imported Collection and its dependencies.

    ``save_as_mainfile`` serializes every data-block in the isolated worker,
    including orphan meshes left behind by modifier baking and unused images
    discovered while parsing MAX material libraries.  Large imports could
    therefore spend tens of gigabytes in Blender's save stage even though
    those data-blocks were never appended to the user's scene.  Blender's
    library writer expands the Collection's real dependencies and excludes
    that transient worker state.
    """

    output = Path(output_path).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(
        f".{output.stem}.{os.getpid()}.tmp.blend")
    try:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        bpy.data.libraries.write(
            str(temporary), {root}, path_remap='NONE',
            fake_user=False, compress=False,
        )
        if not temporary.is_file() or temporary.stat().st_size <= 0:
            raise RuntimeError(
                "Blender did not create the transfer library")
        os.replace(temporary, output)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return output


def _import_options(manifest, axis_conversion):
    source = Path(manifest["source_path"])
    raw = dict(manifest.get("options") or {})
    object_filter = raw.get("object_filter")
    if object_filter:
        object_filter = set(str(item) for item in object_filter)
    else:
        object_filter = {
            "MATERIAL", "UV", "PRIMITIVE", "EMPTY", "ARMATURE", "LIGHT",
            "CAMERA",
        }
    axis_forward = str(raw.get("axis_forward", "Y"))
    axis_up = str(raw.get("axis_up", "Z"))
    global_matrix = axis_conversion(
        from_forward=axis_forward, from_up=axis_up).to_4x4()
    return {
        "files": [],
        "directory": str(source.parent),
        "filepath": str(source),
        "scale_objects": float(raw.get("scale_objects", 1.0)),
        "use_auto_unit": bool(raw.get("use_auto_unit", True)),
        # When enabled, import_max creates a source-named child collection.
        # _nest_new_collections then moves that child below the transfer root,
        # preserving the foreground option without leaking worker collections
        # beside the imported result in the user's scene.
        "use_collection": bool(raw.get("use_collection", False)),
        "rename_shader_nodes": bool(raw.get("rename_shader_nodes", True)),
        "use_image_search": bool(raw.get("use_image_search", True)),
        "image_search_root": str(manifest.get("image_search_root") or source.parent),
        "object_filter": object_filter,
        "use_apply_matrix": bool(raw.get("use_apply_matrix", True)),
        "preserve_original_quad_topology": bool(raw.get(
            "preserve_original_quad_topology", False)),
        "preserve_original_gamma_2_2": bool(raw.get(
            "preserve_original_gamma_2_2", False)),
        "smooth_angle": float(raw.get(
            "smooth_angle", math.radians(30.0))),
        "global_matrix": global_matrix,
    }


def run_worker(manifest):
    import bpy
    from bpy_extras.io_utils import axis_conversion

    job_id = manifest["job_id"]
    status_path = manifest["status_path"]
    write_status(
        status_path, job_id, "STARTING", progress=0.05,
        message="Starting isolated Blender process",
    )
    _cancel_if_requested(manifest)

    addon_directory = Path(manifest["addon_directory"])
    package_parent = str(addon_directory.parent)
    if package_parent not in sys.path:
        sys.path.insert(0, package_parent)
    import_max = importlib.import_module(
        f"{addon_directory.name}.import_max")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    raw_options = dict(manifest.get("options") or {})
    if bool(raw_options.get("_maxasset_vray_backend", False)):
        try:
            enable_result = bpy.ops.preferences.addon_enable(
                module="vray_blender")
            if "FINISHED" not in enable_result:
                raise RuntimeError("V-Ray add-on enable returned " +
                                   repr(enable_result))
            requested_engine = str(raw_options.get(
                "_maxasset_render_engine") or "VRAY_RENDER_RT")
            bpy.context.scene.render.engine = requested_engine
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            raise RuntimeError(
                "Could not activate the requested V-Ray background backend: "
                f"{exc}") from exc
    root = _activate_root_collection(
        bpy, manifest["root_collection_name"])
    root["io_scene_max_background_job"] = job_id
    root["io_scene_max_source_path"] = manifest["source_path"]
    objects_before = set(bpy.data.objects)
    collections_before = {collection.name for collection in bpy.data.collections}

    _cancel_if_requested(manifest)
    write_status(
        status_path, job_id, "PARSING", progress=0.15,
        message=f"Reading {Path(manifest['source_path']).name}",
    )
    reporter = _ReportCollector()
    capture = io.StringIO()
    stdout = _Tee(sys.stdout, capture)
    stderr = _Tee(sys.stderr, capture)
    options = _import_options(manifest, axis_conversion)
    write_status(
        status_path, job_id, "BUILDING", progress=0.35,
        message="Building objects and materials",
    )
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        operator_result = import_max.load(reporter, bpy.context, **options)

    # Collection appends do not transfer Scene custom properties.  Carry the
    # staged (not applied) MAX World descriptor on the transfer root so the
    # foreground process can expose the same confirmation-only N-panel action.
    pending_world_key = getattr(
        import_max, "PENDING_WORLD_ENVIRONMENT_KEY",
        "maxasset_pending_world_environment")
    pending_world = bpy.context.scene.get(pending_world_key, "")
    if pending_world:
        root[pending_world_key] = pending_world

    structured_report = {}
    structured_report_error = ""
    try:
        structured_report = import_max.get_last_import_report()
    except (AttributeError, TypeError, ValueError) as exc:
        # Older importer builds did not expose this report.  Keep importing,
        # but retain the diagnostic so the omission is visible to developers.
        structured_report_error = f"{type(exc).__name__}: {exc}"

    _cancel_if_requested(manifest)
    imported_objects = [
        obj for obj in bpy.data.objects if obj not in objects_before]
    if not imported_objects:
        raise RuntimeError("The MAX importer produced no objects")
    _nest_new_collections(bpy, root, collections_before)
    reasons, diagnostics = _partial_reasons(
        bpy, imported_objects, capture.getvalue())
    report_reasons, report_diagnostics = _structured_report_diagnostics(
        structured_report)
    reasons.extend(report_reasons)
    archive_pack_diagnostics = {}
    if bool(manifest.get("options", {}).get(
            "_pack_image_search_root", False)):
        temp_storage = importlib.import_module(
            f"{addon_directory.name}.temp_storage")
        transfer_images = temp_storage.images_referenced_by_datablocks(
            (root,), bpy_module=bpy)
        pack_report = temp_storage.pack_images_in_directory(
            manifest.get("image_search_root") or
            Path(manifest["source_path"]).parent,
            bpy_module=bpy,
            images=transfer_images,
        )
        ies_report = temp_storage.embed_ies_profiles_in_directory(
            manifest.get("image_search_root") or
            Path(manifest["source_path"]).parent,
            bpy_module=bpy,
        )
        archive_pack_diagnostics = {
            "directory": pack_report.directory,
            "worker_images": len(bpy.data.images),
            "transfer_images": len(transfer_images),
            "candidates": pack_report.candidates,
            "packed": pack_report.packed,
            "already_embedded": pack_report.already_embedded,
            "embedded_ies_profiles": ies_report.embedded,
            "reused_ies_profiles": ies_report.reused,
            "errors": [*pack_report.errors, *ies_report.errors],
        }
        if pack_report.errors or ies_report.errors:
            first_error = (pack_report.errors or ies_report.errors)[0]
            reasons.append(
                "Could not embed temporary archive resources: "
                + first_error)
    reasons = _deduplicate(reasons)
    diagnostics["structured_import_report"] = report_diagnostics
    if archive_pack_diagnostics:
        diagnostics["archive_image_packing"] = archive_pack_diagnostics
    if structured_report_error:
        diagnostics["structured_import_report_error"] = structured_report_error
        reasons.append("Structured import diagnostics unavailable")
        reasons = _deduplicate(reasons)
    if "FINISHED" not in operator_result:
        reasons.append(
            "Importer returned " + ", ".join(sorted(operator_result)))
        reasons = _deduplicate(reasons)
    outcome = "PARTIAL" if reasons else "FINISHED"
    root["io_scene_max_background_outcome"] = outcome
    if reasons:
        root["io_scene_max_background_warnings"] = "\n".join(reasons)

    write_status(
        status_path, job_id, "SAVING", progress=0.82,
        message="Saving the imported scene",
    )
    output_path = Path(manifest["output_blend"])
    _write_transfer_collection(bpy, root, output_path)
    if not output_path.is_file():
        raise RuntimeError("Blender did not create the transfer file")

    object_types = {}
    for obj in imported_objects:
        object_types[obj.type] = object_types.get(obj.type, 0) + 1
    result = {
        "schema_version": manifest["schema_version"],
        "job_id": job_id,
        "outcome": outcome,
        "source_path": manifest["source_path"],
        "output_blend": str(output_path),
        "root_collection_name": root.name,
        "object_count": len(imported_objects),
        "object_types": object_types,
        "mesh_count": sum(obj.type == "MESH" for obj in imported_objects),
        "material_count": len(bpy.data.materials),
        "image_count": len(bpy.data.images),
        "transfer_writer": "COLLECTION_LIBRARY",
        "warnings": reasons,
        "diagnostics": diagnostics,
        "import_report": structured_report,
        "operator_reports": reporter.messages,
    }
    atomic_write_json(manifest["result_path"], result)
    write_status(
        status_path, job_id, "READY", progress=0.92,
        message="Import ready to add to the current file",
        outcome=outcome,
        object_count=len(imported_objects),
        warning_count=len(reasons),
    )
    return result


def main():
    manifest_path = _manifest_argument()
    raw_manifest = read_json(manifest_path)
    if raw_manifest is None:
        raise BackgroundProtocolError(
            f"Could not read manifest: {manifest_path}")
    manifest = validate_manifest(raw_manifest)
    try:
        return run_worker(manifest)
    except WorkerCancelled as exc:
        write_status(
            manifest["status_path"], manifest["job_id"], "CANCELLED",
            progress=0.0, message=str(exc),
        )
        return None
    except BaseException as exc:
        error_text = "".join(traceback.format_exception(
            type(exc), exc, exc.__traceback__))
        atomic_write_json(manifest["result_path"], {
            "schema_version": manifest["schema_version"],
            "job_id": manifest["job_id"],
            "outcome": "FAILED",
            "source_path": manifest["source_path"],
            "error": str(exc),
            "traceback": error_text,
        })
        write_status(
            manifest["status_path"], manifest["job_id"], "FAILED",
            progress=0.0, message=str(exc), error=str(exc),
        )
        traceback.print_exc()
        raise


if __name__ == "__main__":
    main()
