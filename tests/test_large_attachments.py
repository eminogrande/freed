"""Large screenshots go to the scripted model as bounded copies, not the originals."""
from __future__ import annotations

import base64
import random
import struct
import sys
import zlib
from io import BytesIO

import pytest

from fakes import FakeResponses, say
from freehand import attachments, inputs, session
from repl_driver import Driver

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5E"
                       "rkJggg==")


@pytest.fixture()
def screenshot(tmp_path):
    # Without Pillow (Python < 3.11) resizing is unavailable, so a terminal run explains instead of shrinking.
    def chunk(name, data):
        return struct.pack('!I', len(data)) + name + data + struct.pack('!I', zlib.crc32(name + data))

    path = tmp_path / 'shot.png'
    rng = random.Random(42)
    rows = b''.join(b'\0' + rng.randbytes(1800 * 3) for _ in range(900))
    header = struct.pack('!2I5B', 1800, 900, 8, 2, 0, 0, 0)
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(rows, 0))
                     + chunk(b'IEND', b''))
    assert 4_000_000 < path.stat().st_size < 20_000_000
    return path


def sent_image(model):
    part = model.requests[0]['input'][-1]['content'][-1]
    assert part['type'] == 'input_image' and part['image_url'].startswith('data:image/png;base64,')
    data = base64.b64decode(part['image_url'].split(',')[1])
    assert 0 < len(data) <= 4_000_000
    assert data.startswith(b'\x89PNG\r\n\x1a\n')
    w, h = struct.unpack_from('!II', data, 16)
    if sys.version_info >= (3, 11):
        from PIL import Image
        with Image.open(BytesIO(data)) as image:
            image.load()
    assert 0 < w < 1800 and abs(w - 2 * h) <= 1
    return data


@pytest.mark.parametrize('kind', ['named', 'clipboard', 'drop'])
def test_terminal_large_image(tmp_path, screenshot, monkeypatch, kind):
    original = screenshot.read_bytes()
    model = FakeResponses([[say('A screenshot.')]])
    try:
        session.save_setting('api_base', model.url)
        driver = Driver(session.create(tmp_path, interactive=True), tmp_path)
        try:
            if sys.version_info < (3, 11):
                problems = []
                monkeypatch.setattr(driver.app, 'flash', problems.append)
                if kind == 'named':
                    _, images, _, problems = driver.app.compose(screenshot.name)
                    assert not images
                elif kind == 'clipboard':
                    monkeypatch.setattr(inputs, 'clipboard_image', lambda: original)
                    assert driver.app.paste_image() is None
                else:
                    assert driver.app.on_paste(str(screenshot)) == str(screenshot)
                assert not driver.app.images and not model.requests
                assert 'smaller image' in problems[0] and 'Python 3.11' in problems[0]
                assert screenshot.read_bytes() == original
                return
            if kind == 'clipboard':
                monkeypatch.setattr(inputs, 'clipboard_image', lambda: original)
                token = driver.app.paste_image()
                assert token
            elif kind == 'drop':
                token = driver.app.on_paste(str(screenshot))
                assert token.strip() == '[Image #1]'
            else:
                token = screenshot.name
            driver.turn('Review ' + token)
        finally:
            driver.quit()
        sent_image(model)
        assert screenshot.read_bytes() == original
    finally:
        model.close()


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


def test_large_corrupt_and_oversize_terminal_images_are_not_attached(tmp_path):
    path = tmp_path / 'bad.png'
    with path.open('wb') as stream:
        stream.write(b'\x89PNG\r\n\x1a\n')
        stream.truncate(20_000_001)
    found, notes = inputs.find_images(path.name, tmp_path)
    assert not found and '20 MB' in notes[0]
    with path.open('r+b') as stream:
        stream.truncate(20_000_000)
    found, notes = inputs.find_images(path.name, tmp_path)
    expected = 'could not read' if sys.version_info >= (3, 11) else 'smaller image'
    assert not found and expected in notes[0]


def test_multiple_named_images_respect_the_space_left_by_pastes(tmp_path):
    for number in range(3):
        (tmp_path / f'{number}.png').write_bytes(PNG)
    found, notes = inputs.find_images('0.png 1.png 2.png', tmp_path, remaining=2)
    assert [data for _, data in found] == [PNG, PNG]
    assert len(notes) == 1 and '8 images' in notes[0]
