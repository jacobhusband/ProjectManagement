# --- shrink_pdf.py ---
# Optimizes a PDF by compressing embedded images and streams while keeping vector graphics,
# CAD linework, text, annotations, bookmarks, and optional-content layers intact.
# Built on pure-Python pypdf + Pillow (no PyMuPDF/PDFium dependency).

from dataclasses import dataclass
import io
import os
import shutil
import sys
import tempfile

from PIL import Image
from pypdf import PdfReader, PdfWriter

MIN_PERCENT = 5
MAX_PERCENT = 100
MIN_IMAGE_DIMENSION_PX = 160
MIN_IMAGE_RAW_BYTES = 8192


@dataclass(frozen=True)
class CompressionProfile:
    percent: int
    photo_dpi_target: int
    photo_dpi_threshold: int
    photo_quality: int
    graphic_dpi_target: int
    graphic_dpi_threshold: int
    graphic_quality: int
    bitonal_dpi_target: int
    bitonal_dpi_threshold: int


def clamp(value, lo, hi):
    return max(lo, min(hi, value))


def _lerp_round(lo, hi, t):
    return int(round(lo + (hi - lo) * t))


def build_compression_profile(percent):
    """Map the 5..99% Raster Quality slider to image compression tiers."""
    p = clamp(int(percent), MIN_PERCENT, MAX_PERCENT - 1)
    t = clamp((p - MIN_PERCENT) / 90.0, 0.0, 1.0)

    photo_dpi = _lerp_round(96, 200, t)
    graphic_dpi = _lerp_round(144, 250, t)
    bitonal_dpi = _lerp_round(150, 300, t)

    return CompressionProfile(
        percent=p,
        photo_dpi_target=photo_dpi,
        photo_dpi_threshold=max(photo_dpi + 1, int(round(photo_dpi * 1.2))),
        photo_quality=_lerp_round(35, 85, t),
        graphic_dpi_target=graphic_dpi,
        graphic_dpi_threshold=max(graphic_dpi + 1, int(round(graphic_dpi * 1.2))),
        graphic_quality=_lerp_round(70, 92, t),
        bitonal_dpi_target=bitonal_dpi,
        bitonal_dpi_threshold=max(bitonal_dpi + 1, int(round(bitonal_dpi * 1.2))),
    )


def _format_bytes(size):
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    return f"{size / 1024:.1f} KB"


def _is_grayscale_image(img):
    if img.mode == "L":
        return True
    if img.mode != "RGB":
        return False
    sample = img.resize((min(32, img.width), min(32, img.height)))
    for r, g, b in sample.getdata():
        if max(abs(r - g), abs(g - b), abs(r - b)) > 14:
            return False
    return True


def _is_photo_like(img):
    sample = img.convert("RGB").resize((min(40, img.width), min(40, img.height)))
    colors = sample.getcolors(maxcolors=512)
    return colors is None or len(colors) > 96


def shrink_pdf(input_path, output_path, percent):
    if not os.path.isfile(input_path):
        raise FileNotFoundError(f"PDF not found: {input_path}")

    profile = build_compression_profile(percent)
    input_size = os.path.getsize(input_path)

    output_dir = os.path.dirname(os.path.abspath(output_path)) or "."
    fd, tmp_output = tempfile.mkstemp(prefix=".s-", suffix=".pdf", dir=output_dir)
    os.close(fd)

    stats = {
        "photos": 0,
        "graphics": 0,
        "graphics_lossless": 0,
        "grayscale_converted": 0,
        "binary_packed": 0,
        "masks_packed": 0,
        "ccitt_packed": 0,
        "thumbs_removed": 0,
    }

    try:
        reader = PdfReader(input_path)
        writer = PdfWriter()
        writer.clone_document_from_reader(reader)

        seen_refs = set()
        for page in writer.pages:
            if "/Thumb" in page:
                del page["/Thumb"]
                stats["thumbs_removed"] += 1
            try:
                page_images = list(page.images)
            except Exception:
                continue
            for img_file in page_images:
                ref = getattr(img_file, "indirect_reference", None)
                ref_key = (ref.idnum, ref.generation) if ref is not None else None
                if ref_key is not None and ref_key in seen_refs:
                    continue
                if ref_key is not None:
                    seen_refs.add(ref_key)
                raw_data = img_file.data or b""
                if len(raw_data) < MIN_IMAGE_RAW_BYTES:
                    continue
                try:
                    img = img_file.image
                except Exception:
                    continue
                if img is None or max(img.width, img.height) < MIN_IMAGE_DIMENSION_PX:
                    continue
                if img.mode in ("1", "RGBA", "LA", "P"):
                    continue

                is_photo = _is_photo_like(img)
                quality = profile.photo_quality if is_photo else profile.graphic_quality
                work = img
                if work.mode == "RGB" and _is_grayscale_image(work):
                    work = work.convert("L")
                    stats["grayscale_converted"] += 1
                elif work.mode not in ("RGB", "L"):
                    work = work.convert("RGB")

                # Mild proportional downsample only for very large raster images.
                max_edge = max(work.width, work.height)
                max_target = int(round((profile.photo_dpi_target if is_photo else profile.graphic_dpi_target) * 14))
                if max_edge > max_target and max_target >= MIN_IMAGE_DIMENSION_PX:
                    scale = max_target / float(max_edge)
                    new_size = (max(1, int(round(work.width * scale))), max(1, int(round(work.height * scale))))
                    work = work.resize(new_size, Image.Resampling.LANCZOS)

                buf = io.BytesIO()
                work.save(buf, format="JPEG", quality=quality, optimize=True)
                if len(buf.getvalue()) < len(raw_data) * (0.95 if is_photo else 0.70):
                    try:
                        img_file.replace(work, quality=quality)
                        if is_photo:
                            stats["photos"] += 1
                        else:
                            stats["graphics"] += 1
                    except Exception:
                        continue

        for page in writer.pages:
            try:
                page.compress_content_streams()
            except Exception:
                pass
        try:
            writer.compress_identical_objects(remove_identicals=True, remove_orphans=True)
        except Exception:
            pass

        with open(tmp_output, "wb") as fh:
            writer.write(fh)
    except Exception:
        if os.path.exists(tmp_output):
            try:
                os.remove(tmp_output)
            except OSError:
                pass
        raise

    try:
        output_size = os.path.getsize(tmp_output)
        if output_size >= input_size:
            shutil.copyfile(input_path, output_path)
            os.remove(tmp_output)
            print("Optimized PDF would be larger; kept the original instead.")
            return {
                "kept_original": True,
                "input_size": input_size,
                "output_size": input_size,
                "profile": profile,
                "stats": stats,
            }
        os.replace(tmp_output, output_path)
    except OSError:
        try:
            os.replace(tmp_output, output_path)
        except OSError:
            if os.path.exists(tmp_output):
                try:
                    os.remove(tmp_output)
                except OSError:
                    pass
            raise
        output_size = os.path.getsize(output_path)

    saved_pct = (1.0 - (output_size / input_size)) * 100.0 if input_size else 0.0
    print(
        f"Optimized PDF: {_format_bytes(input_size)} -> {_format_bytes(output_size)} "
        f"(-{saved_pct:.1f}%; photo {profile.photo_dpi_target} dpi q{profile.photo_quality}, "
        f"graphic {profile.graphic_dpi_target} dpi q{profile.graphic_quality}, "
        f"bitonal {profile.bitonal_dpi_target} dpi; "
        f"{stats['photos']} photo, {stats['graphics']} graphic, "
        f"{stats['graphics_lossless']} graphic-lossless, "
        f"{stats['grayscale_converted']} gray, "
        f"{stats['binary_packed']} binary, {stats['masks_packed']} mask, "
        f"{stats['ccitt_packed']} ccitt, {stats['thumbs_removed']} thumb)."
    )
    return {
        "kept_original": False,
        "input_size": input_size,
        "output_size": output_size,
        "profile": profile,
        "stats": stats,
    }


def main():
    if len(sys.argv) < 4:
        print(
            "Usage: python shrink_pdf.py <input_pdf> <output_pdf> <percent>",
            file=sys.stderr,
        )
        sys.exit(1)

    input_path = sys.argv[1]
    output_path = sys.argv[2]
    try:
        percent = int(float(sys.argv[3]))
    except ValueError:
        print("Percent must be a number.", file=sys.stderr)
        sys.exit(1)

    percent = clamp(percent, MIN_PERCENT, MAX_PERCENT)
    if percent >= MAX_PERCENT:
        print("Percent is 100; skipping shrink.")
        return

    shrink_pdf(input_path, output_path, percent)
    print(f"Shrunk PDF created at {output_path} ({percent}%).")


if __name__ == "__main__":
    main()
