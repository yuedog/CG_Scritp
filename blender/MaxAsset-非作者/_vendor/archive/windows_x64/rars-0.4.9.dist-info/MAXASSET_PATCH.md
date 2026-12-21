# MaxAsset Windows x64 local patch

This `rars` 0.4.9 ABI3 binary was rebuilt from the upstream 0.4.9 source for
MaxAsset. The local Python binding changes are intentionally narrow:

- filesystem paths use `ArchiveReader::read_path_with_options`, avoiding an
  extra in-memory copy of the complete RAR file;
- `RarFile` and `RarFile.from_bytes` accept the optional
  `rar50_buffered_decode_limit` keyword;
- read, test, and extraction operations forward that value through upstream
  `ArchiveReadOptions`.

MaxAsset derives the value from validated archive metadata and caps it at
1 GiB. The original project metadata, SBOM, and license files remain beside
this notice.
