"""Read model previews from SKP without loading geometry or the SketchUp SDK."""
from pathlib import Path
import struct
import zipfile
import zlib

PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
MAX_PREVIEW_BYTES = 16 * 1024 * 1024
MAX_PREVIEW_PIXELS = 16 * 1024 * 1024
MAX_LEGACY_HEADER_BYTES = 1024 * 1024


def _png_bytes(data):
    """Reject truncated/corrupt/oversized images before the image decoder."""
    if not data.startswith(PNG_SIGNATURE):
        return None
    offset = 8
    saw_header = False
    while offset + 12 <= len(data):
        size = struct.unpack_from('>I', data, offset)[0]
        end = offset + 12 + size
        if end > len(data) or end > MAX_PREVIEW_BYTES:
            return None
        kind = data[offset + 4:offset + 8]
        payload = data[offset + 8:end - 4]
        checksum = struct.unpack_from('>I', data, end - 4)[0]
        if zlib.crc32(kind + payload) & 0xffffffff != checksum:
            return None
        if not saw_header:
            if kind != b'IHDR' or size != 13:
                return None
            width, height = struct.unpack_from('>II', payload)
            if not width or not height or width * height > MAX_PREVIEW_PIXELS:
                return None
            saw_header = True
        if kind == b'IEND':
            return data[:end] if size == 0 else None
        offset = end
    return None


def skp_thumbnail_bytes(filepath):
    """Read only dedicated model thumbnails, never a material's texture.

    New SKP files contain a ZIP after their SketchUp header. Older files keep
    the model PNG near the header. No model.dat decompression is performed.
    """
    path = Path(filepath)
    try:
        with path.open('rb') as stream:
            header = stream.read(80)
            if 'SketchUp Model'.encode('utf-16-le') not in header:
                return None
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as archive:
                for name in ('meta/model_thumbnail.png',
                             'meta/preview_thumbnail.png'):
                    try:
                        entry = archive.getinfo(name)
                    except KeyError:
                        continue
                    if entry.file_size > MAX_PREVIEW_BYTES:
                        continue
                    with archive.open(entry) as stream:
                        encoded = stream.read(MAX_PREVIEW_BYTES + 1)
                    result = _png_bytes(encoded)
                    if result:
                        return result
            # A texture PNG in a ZIP SKP is NOT a model preview.
            return None
        with path.open('rb') as stream:
            header = stream.read(MAX_LEGACY_HEADER_BYTES)
            offset = header.find(PNG_SIGNATURE)
            if offset < 0:
                return None
            stream.seek(offset)
            return _png_bytes(stream.read(MAX_PREVIEW_BYTES))
    except (OSError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile,
            NotImplementedError, zlib.error):
        return None
