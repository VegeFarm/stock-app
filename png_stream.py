"""Lossless, bounded-strip PNG composition for the existing PDF screenshot."""
import io
import struct
import zlib
from memory_diag import measured


def _chunk(out, kind, data):
    out.write(struct.pack('>I', len(data)))
    out.write(kind)
    out.write(data)
    out.write(struct.pack('>I', zlib.crc32(data, zlib.crc32(kind)) & 0xffffffff))


@measured('product_totals_png')
def render_joined_png(pdf_bytes, zoom=3.0):
    try:
        import fitz
    except Exception as exc:
        raise RuntimeError('스크린샷 저장은 pymupdf가 필요합니다. (pip install pymupdf)') from exc
    try:
        from PIL import Image
    except Exception:
        Image = None
    mat = fitz.Matrix(zoom, zoom)
    with fitz.open(stream=pdf_bytes, filetype='pdf') as doc:
        count = doc.page_count
        if not count:
            return b'', 0, Image is None
        if count == 1 or Image is None:
            pix = doc[0].get_pixmap(matrix=mat, alpha=False)
            return pix.tobytes('png'), count, Image is None
        sizes = [((page.rect * mat).irect.width, (page.rect * mat).irect.height) for page in doc]
        width = max(w for w, h in sizes)
        height = sum(h for w, h in sizes)
        # PNG scanlines: no filter, RGBA, invisible white margins as original.
        with io.BytesIO() as out:
            out.write(b'\x89PNG\r\n\x1a\n')
            _chunk(out, b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0))
            compressor = zlib.compressobj(level=6)
            for i, (w, h) in enumerate(sizes):
                pix = doc[i].get_pixmap(matrix=mat, alpha=False)
                if (pix.width, pix.height, pix.n) != (w, h, 3):
                    raise ValueError('Unexpected PDF raster dimensions or channels')
                left = b'\xff\xff\xff\x00' * ((width-w)//2)
                right = b'\xff\xff\xff\x00' * (width-w-(width-w)//2)
                # Pillow converts each small strip from RGB to RGBA. No full page
                # copy, decoded page list, or total-height image is allocated.
                samples = pix.samples_mv
                try:
                    for y in range(0, h, 32):
                        n = min(32, h-y)
                        with Image.frombytes('RGB', (w,n), bytes(samples[y*pix.stride:(y+n)*pix.stride])) as rgb:
                            with rgb.convert('RGBA') as rgba:
                                raw = rgba.tobytes()
                        scan = bytearray()
                        for row in range(n):
                            scan.extend(b'\0'); scan.extend(left)
                            scan.extend(raw[row*w*4:(row+1)*w*4]); scan.extend(right)
                        data = compressor.compress(scan)
                        if data:
                            _chunk(out, b'IDAT', data)
                finally:
                    del samples  # PyMuPDF owns and releases its cached memoryview.
                    del pix
            tail = compressor.flush()
            if tail:
                _chunk(out, b'IDAT', tail)
            _chunk(out, b'IEND', b'')
            return out.getvalue(), count, False
