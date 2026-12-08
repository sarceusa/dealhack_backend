"""Store generated files (Word, PowerPoint, PDF, images) privately with their SHA-256."""
import hashlib
import uuid
from pathlib import Path

from django.conf import settings

from .models import StoredFile


def store_bytes(deal, data, name, category, mime_type, user=None):
    ext = Path(name).suffix.lower()
    storage_key = f'deals/{deal.id}/generated/{uuid.uuid4().hex}{ext}'
    target = Path(settings.PRIVATE_MEDIA_ROOT) / storage_key
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return StoredFile.objects.create(
        deal=deal, category=category, original_name=name[:255], storage_key=storage_key, mime_type=mime_type[:120],
        size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(), uploaded_by=user,
    )


def file_path(stored):
    return Path(settings.PRIVATE_MEDIA_ROOT) / stored.storage_key
