"""Check FLAC files, and ALAC files made from them, for damage.

Every FLAC frame ends with a CRC. `check_frames` checks all of them without
decoding any audio. Qobuz leaves the MD5 of the audio empty, `add_md5` fills
it in, so that later checks (also by other FLAC programs) can compare it.
"""

import hashlib
import logging
import mmap
import os
import shutil
import subprocess
import sys
import tempfile

from mutagen import MutagenError
from mutagen.mp4 import MP4

from qobuz_dl.color import GREEN, OFF, RED, YELLOW

logger = logging.getLogger(__name__)

# STREAMINFO is always the first metadata block
_MD5_OFFSET = 4 + 4 + 18
NO_MD5 = bytes(16)
# ALAC has no checksum of its own, `qobuz-dl convert` stores it in this tag
ALAC_MD5_TAG = "----:com.apple.iTunes:AUDIO_MD5"
_MAX_HEADER = 16


class DamagedFile(Exception):
    pass


def _crc8_table():
    table = []
    for crc in range(256):
        for _ in range(8):
            crc = (crc << 1 ^ (0x07 if crc & 0x80 else 0)) & 0xFF
        table.append(crc)
    return table


_CRC8 = _crc8_table()


def _crc16_ok(frame):
    """True if the frame, including its CRC-16 at the end, has remainder 0.

    The frame is one big polynomial. Because of the generator P = x^16 + x^15 +
    x^2 + 1, x^(16k) can be replaced by x^(15k) + x^(2k) + 1 for every power of
    two k. This is far faster than going through the bytes in Python.
    """
    value = int.from_bytes(frame, "big")
    k = 1
    while 32 * k < value.bit_length():
        k *= 2
    while k:
        mask = (1 << 16 * k) - 1
        while value > mask:
            high = value >> 16 * k
            value = (value & mask) ^ high ^ (high << 2 * k) ^ (high << 15 * k)
        k //= 2
    return value == 0


def _parse_frame_header(data, pos):
    """(is_variable, number, block size) of the frame at `pos`, or None."""
    head = data[pos : pos + _MAX_HEADER]
    if len(head) < 6 or head[0] != 0xFF or head[1] & 0xFE != 0xF8:
        return None
    size_code, rate_code = head[2] >> 4, head[2] & 0x0F
    if size_code == 0 or rate_code == 15 or head[3] & 1:
        return None

    # frame or sample number, coded like UTF-8
    first, length = head[4], 0
    while length < 8 and first & (0x80 >> length):
        length += 1
    if length in (1, 8):
        return None
    number = first & (0x7F >> length)
    for byte in head[5 : 4 + max(length, 1)]:
        if byte & 0xC0 != 0x80:
            return None
        number = number << 6 | byte & 0x3F
    end = 4 + max(length, 1)

    if size_code == 1:
        block = 192
    elif size_code <= 5:
        block = 576 << size_code - 2
    elif size_code <= 7:
        n = size_code - 5
        block = int.from_bytes(head[end : end + n], "big") + 1
        end += n
    else:
        block = 256 << size_code - 8
    end += {12: 1, 13: 2, 14: 2}.get(rate_code, 0)

    if len(head) <= end:
        return None
    crc = 0
    for byte in head[:end]:
        crc = _CRC8[crc ^ byte]
    return (head[1] & 1, number, block) if crc == head[end] else None


def _audio_start(data):
    if data[:4] != b"fLaC" or data[4] & 0x7F:
        raise DamagedFile("not a FLAC file")
    pos = 4
    while True:
        head = data[pos : pos + 4]
        if len(head) < 4:
            raise DamagedFile("metadata is cut off")
        pos += 4 + int.from_bytes(head[1:], "big")
        if head[0] & 0x80:
            return pos


def check_frames(path):
    """Raise DamagedFile unless every audio frame is there and intact."""
    if os.path.getsize(path) < 42:
        raise DamagedFile("file is too short")
    with open(path, "rb") as f, mmap.mmap(
        f.fileno(), 0, access=mmap.ACCESS_READ
    ) as data:
        total = int.from_bytes(data[18:26], "big") & (1 << 36) - 1
        pos = _audio_start(data)
        header = _parse_frame_header(data, pos)
        if not header:
            raise DamagedFile("no audio found")
        samples = 0
        while header:
            variable, number, block = header
            samples += block
            expected = number + (block if variable else 1)
            following, header = pos + 2, None
            while not header:
                following = data.find(bytes((0xFF, 0xF8 | variable)), following)
                if following < 0:
                    break
                header = _parse_frame_header(data, following)
                if header and header[1] != expected:
                    header = None
                if not header:
                    following += 1
            end = following if header else len(data)
            if not _crc16_ok(data[pos:end]):
                raise DamagedFile(f"damaged audio frame {number}")
            pos = end
        if total and samples != total:
            raise DamagedFile("audio is incomplete")


def stored_md5(path):
    with open(path, "rb") as f:
        f.seek(_MD5_OFFSET)
        return f.read(16)


def bits_per_sample(path):
    with open(path, "rb") as f:
        f.seek(20)
        return (int.from_bytes(f.read(2), "big") >> 4 & 0x1F) + 1


def _hash_stream(stream, size=None):
    md5 = hashlib.md5()
    while size is None or size > 0:
        chunk = stream.read(1 << 20 if size is None else min(size, 1 << 20))
        if not chunk:
            break
        md5.update(chunk)
        if size is not None:
            size -= len(chunk)
    return md5.digest()


def decode_to_wav(path, bits, out):
    """Decode a FLAC or ALAC file with the converter of macOS."""
    try:
        subprocess.run(
            ["/usr/bin/afconvert", "-f", "WAVE", "-d", f"LEI{bits}"]
            + [os.path.abspath(path), out],
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise DamagedFile("audio can't be decoded") from None


def wav_md5(path):
    with open(path, "rb") as f:
        f.seek(12)
        while len(head := f.read(8)) == 8:
            size = int.from_bytes(head[4:], "little")
            if head[:4] == b"data":
                return _hash_stream(f, size)
            f.seek(size + size % 2, os.SEEK_CUR)
    raise DamagedFile("audio can't be decoded")


def audio_md5(path, bits=None):
    """MD5 of the decoded audio as defined by FLAC, None without a decoder.
    `bits` is needed for ALAC files."""
    is_flac = bits is None
    bits = bits or bits_per_sample(path)
    if bits not in (16, 24):
        return None
    with tempfile.TemporaryDirectory(prefix="qobuz-dl-") as tmp:
        out = os.path.join(tmp, "audio")
        if is_flac and shutil.which("flac"):
            command = ["flac", "-d", "-s", "--force-raw-format", "--endian=little"]
            command += ["--sign=signed", "-o", out, os.path.abspath(path)]
            try:
                subprocess.run(command, check=True, capture_output=True)
            except (OSError, subprocess.SubprocessError):
                raise DamagedFile("audio can't be decoded") from None
            with open(out, "rb") as f:
                return _hash_stream(f)
        if sys.platform != "darwin":
            return None
        decode_to_wav(path, bits, out)
        return wav_md5(out)


def verify_alac(path):
    """Like `verify_file` for files made by `qobuz-dl convert`."""
    try:
        audio = MP4(path)
    except MutagenError:
        raise DamagedFile("metadata can't be read") from None
    actual = audio_md5(path, audio.info.bits_per_sample)
    stored = (audio.tags or {}).get(ALAC_MD5_TAG)
    if not stored or actual is None:
        return False
    if bytes(stored[0]).decode("ascii", "replace") != actual.hex():
        raise DamagedFile("audio doesn't match its MD5")
    return True


def verify_file(path, add_md5=False):
    """Raise DamagedFile if the file is damaged. Returns True if its MD5 was
    compared or added, False if there is no MD5 to compare."""
    if path.lower().endswith(".m4a"):
        return verify_alac(path)
    check_frames(path)
    stored = stored_md5(path)
    if stored == NO_MD5 and not add_md5:
        return False
    actual = audio_md5(path)
    if actual is None:
        return False
    if stored == NO_MD5:
        # Same length, so nothing else in the file moves
        with open(path, "r+b") as f:
            f.seek(_MD5_OFFSET)
            f.write(actual)
    elif stored != actual:
        raise DamagedFile("audio doesn't match its MD5")
    return True


def _is_alac(path):
    try:
        return MP4(path).info.codec == "alac"
    except MutagenError:
        return True  # let the check report it


def find_audio(paths, extensions=(".flac", ".m4a")):
    for path in paths:
        if not os.path.isdir(path):
            yield path
            continue
        for folder, subfolders, files in os.walk(path):
            subfolders.sort()
            for name in sorted(files):
                if name.startswith(".") or not name.lower().endswith(extensions):
                    continue
                file = os.path.join(folder, name)
                if not name.lower().endswith(".m4a") or _is_alac(file):
                    yield file


def verify_paths(paths, add_md5=False):
    """Check files and folders, print the result. True if nothing is damaged."""
    good, without_md5, bad = 0, 0, []
    for path in find_audio(paths):
        try:
            compared = verify_file(path, add_md5)
        except (DamagedFile, OSError) as e:
            reason = e if isinstance(e, DamagedFile) else e.strerror
            bad.append(path)
            logger.error(f"{RED}DAMAGED  {path}: {reason}")
            continue
        good += 1
        if compared:
            logger.info(f"{GREEN}OK  {OFF}{path}")
        else:
            without_md5 += 1
            logger.info(f"{GREEN}OK  {OFF}{path} {YELLOW}(no MD5)")
    logger.info(f"\n{RED if bad else GREEN}{good} file(s) OK, {len(bad)} damaged")
    if without_md5:
        logger.info(
            f"{YELLOW}{without_md5} file(s) have no MD5, so not everything "
            "could be checked. For FLAC, add it with 'qobuz-dl verify --add-md5'"
        )
    return not bad
