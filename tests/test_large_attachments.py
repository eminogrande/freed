"""Large screenshots go to the scripted model as bounded copies, not the originals."""
from __future__ import annotations

import base64
import random
import sys
from io import BytesIO

import pytest

from freehand import attachments

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5E"
                       "rkJggg==")


def test_fitting_bytes_are_untouched_and_smaller_gateway_budgets_keep_jpeg():
    assert attachments.prepare(PNG, len(PNG)) is PNG
    if sys.version_info < (3, 11):
        with pytest.raises(ValueError, match='smaller image'):
            attachments.prepare(PNG + bytes(2048), 1024)
        return
    from PIL import Image
    out = BytesIO()
    image = Image.frombytes('RGB', (640, 320), random.Random(23).randbytes(640 * 320 * 3))
    image.save(out, 'JPEG', quality=98)
    original = out.getvalue()
    assert attachments.prepare(original, len(original)) is original
    copy = attachments.prepare(original, 50_000)
    assert len(copy) <= 50_000
    with Image.open(BytesIO(copy)) as small:
        assert small.format == 'JPEG' and abs(small.width - 2 * small.height) <= 1
