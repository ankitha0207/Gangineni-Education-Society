"""Safe photo handling shared by the visitor and faculty-attendance modules."""
import io, os, secrets
from flask import send_from_directory, abort

MAX_PHOTO = 8 * 1024 * 1024


def image_kind(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    return None


def save_photo(file, folder, required=True):
    """Check the file's real content (not just its name), optionally shrink it, store under a random name.
    Returns (stored_name, error_message)."""
    if not file or not file.filename:
        return None, ("A photograph is required." if required else None)
    data = file.read(MAX_PHOTO + 1)
    if len(data) > MAX_PHOTO:
        return None, "The photograph is larger than 8 MB."
    kind = image_kind(data)
    if not kind:
        return None, "The photograph must be a real JPG or PNG image."
    try:                                   # Pillow is optional: if present, shrink and strip location/metadata
        from PIL import Image, ImageOps
        img = Image.open(io.BytesIO(data)); img.load()
        img = ImageOps.exif_transpose(img).convert("RGB")
        img.thumbnail((1280, 1280))
        buf = io.BytesIO(); img.save(buf, "JPEG", quality=85)
        data, kind = buf.getvalue(), "jpg"
    except ImportError:
        pass
    except Exception:
        return None, "That image file could not be read. Please take the photo again."
    os.makedirs(folder, exist_ok=True)
    name = f"{secrets.token_hex(16)}.{kind}"
    with open(os.path.join(folder, name), "wb") as f:
        f.write(data)
    return name, None


def send_photo(folder, name):
    if not name:
        abort(404)
    return send_from_directory(folder, os.path.basename(name), max_age=0)


# ---------------------------------------------------------------- documents (PDF / JPG / PNG) used by tasks and payment receipts
MAX_DOCUMENT = 8 * 1024 * 1024


def read_documents(files, max_files=5, label="document"):
    """Validate uploaded documents by their real content (not the file name).
    Returns ([(stored_name, original_name, bytes, kind)], error_message). Nothing is written to disk here."""
    from werkzeug.utils import secure_filename
    prepared = []
    for file in files:
        if not file or not file.filename:
            continue
        data = file.read(MAX_DOCUMENT + 1)
        name = secure_filename(file.filename)[:120]
        if not name or not data or len(data) > MAX_DOCUMENT:
            return None, f"Each {label} must have a valid file name and be smaller than 8 MB."
        if data.startswith(b"%PDF-"):
            ext, kind = ".pdf", "document"
        elif data.startswith(b"\x89PNG\r\n\x1a\n"):
            ext, kind = ".png", "image"
        elif data.startswith(b"\xff\xd8\xff"):
            ext, kind = ".jpg", "image"
        else:
            return None, f"Each {label} must be a PDF, JPG or PNG file."
        prepared.append((secrets.token_hex(16) + ext, name, data, kind))
        if len(prepared) > max_files:
            return None, f"You can upload at most {max_files} files at once."
    return prepared, None


def write_documents(prepared, folder):
    os.makedirs(folder, exist_ok=True)
    for stored, _orig, data, _kind in prepared:
        with open(os.path.join(folder, stored), "wb") as f:
            f.write(data)


def send_document(folder, stored_name, download_name, inline_images=True):
    """Images may be shown in the page; PDFs are always downloaded (never rendered inside our origin)."""
    if not stored_name:
        abort(404)
    stored_name = os.path.basename(stored_name)
    inline = inline_images and stored_name.lower().endswith((".jpg", ".png"))
    return send_from_directory(folder, stored_name, as_attachment=not inline, download_name=download_name, max_age=0)
