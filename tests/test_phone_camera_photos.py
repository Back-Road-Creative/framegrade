"""200-megapixel phone photos open everywhere in the package.

Pillow's default bomb guard refused 16320 x 12240 originals, so 26 of the
Ireland photos could not be measured for picks or hashed for the used-photo
ledger (2026-11-30). The limit is raised once in ``gomoveshift/__init__.py``.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

PIL = pytest.importorskip("PIL")
from PIL import Image  # noqa: E402

import gomoveshift  # noqa: E402

PHONE_200MP = (16320, 12240)


@pytest.fixture(scope="module")
def big_photo(tmp_path_factory):
    path = tmp_path_factory.mktemp("camera") / "IMG_200MP.png"
    # One bit per pixel keeps this at ~25 MB in memory and a tiny file on disk;
    # the guard looks only at the size, not the mode.
    Image.new("1", PHONE_200MP).save(path, optimize=True)
    return path


def test_the_limit_fits_the_largest_phone_sensor():
    assert Image.MAX_IMAGE_PIXELS >= PHONE_200MP[0] * PHONE_200MP[1]
    assert Image.MAX_IMAGE_PIXELS == gomoveshift.PHONE_CAMERA_MAX_PIXELS


def test_a_200mp_photo_opens_in_a_fresh_process(big_photo):
    # A fresh interpreter proves the package import alone sets the limit, for
    # every entry point (journal-day, the photo sort, the used-photo ledger).
    code = (
        "import sys, warnings\n"
        "warnings.simplefilter('error')\n"
        "import gomoveshift.journal_day.photos as photos\n"
        "from PIL import Image\n"
        "with Image.open(sys.argv[1]) as im:\n"
        "    print(im.size)\n"
        "print(photos.read_exif(__import__('pathlib').Path(sys.argv[1])))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(big_photo)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == str(PHONE_200MP)


def test_without_the_raise_pillow_refuses_it(big_photo):
    code = (
        "import sys\n"
        "from PIL import Image\n"
        "try:\n"
        "    Image.open(sys.argv[1])\n"
        "except Image.DecompressionBombError:\n"
        "    print('refused')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(big_photo)], capture_output=True, text=True
    )
    assert result.stdout.strip() == "refused", result.stderr


def test_a_file_past_twice_the_limit_is_still_refused():
    limit = gomoveshift.PHONE_CAMERA_MAX_PIXELS
    with pytest.raises(Image.DecompressionBombError):
        Image._decompression_bomb_check((limit * 2 // 10000 + 1, 10000))
