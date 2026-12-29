"""Convert FLAC files to ALAC (.m4a) with the converter of macOS.

A new file is only kept if its decoded audio has the same MD5 as the FLAC file
and all tags and pictures can be read back. The FLAC files are never changed.
"""

import logging
import os
import shutil
import subprocess
import sys
import tempfile

from mutagen import MutagenError
from mutagen.flac import FLAC
from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm

from qobuz_dl.color import GREEN, OFF, RED, YELLOW
from qobuz_dl.verify import (
    ALAC_MD5_TAG,
    NO_MD5,
    DamagedFile,
    audio_md5,
    bits_per_sample,
    check_frames,
    decode_to_wav,
    find_audio,
    stored_md5,
    wav_md5,
)

logger = logging.getLogger(__name__)

# FLAC tag: MP4 tag. All others become "----:com.apple.iTunes:NAME"
TAGS = {
    "title": "\xa9nam",
    "artist": "\xa9ART",
    "albumartist": "aART",
    "album": "\xa9alb",
    "composer": "\xa9wrt",
    "genre": "\xa9gen",
    "date": "\xa9day",
    "copyright": "cprt",
    "comment": "\xa9cmt",
    "lyrics": "\xa9lyr",
}
NUMBERS = {
    "trkn": ("tracknumber", ("tracktotal", "totaltracks")),
    "disk": ("discnumber", ("disctotal", "totaldiscs")),
}
FORMATS = {
    "image/jpeg": MP4Cover.FORMAT_JPEG,
    "image/jpg": MP4Cover.FORMAT_JPEG,
    "image/png": MP4Cover.FORMAT_PNG,
}


class ConversionError(Exception):
    pass


def _number_pair(tags, number_key, total_keys):
    """(number, total) for MP4, or None if the FLAC tags aren't plain numbers."""
    number, _, total = tags.get(number_key, [""])[0].partition("/")
    for key in total_keys:
        total = tags.get(key, [total])[0]
    try:
        pair = int(number), int(total or 0)
    except ValueError:
        return None
    return pair if all(0 <= n < 1 << 16 for n in pair) else None


def _mp4_tags(flac):
    source = {}
    for key, value in flac.tags or []:
        source.setdefault(key.lower(), []).append(value)
    result = {}
    for atom, (number_key, total_keys) in NUMBERS.items():
        pair = _number_pair(source, number_key, total_keys)
        if pair:
            result[atom] = [pair]
            for key in (number_key, *total_keys):
                source.pop(key, None)
    for key, values in source.items():
        if key in TAGS:
            result[TAGS[key]] = values
        else:
            result[f"----:com.apple.iTunes:{key.upper()}"] = [
                MP4FreeForm(value.encode("utf-8")) for value in values
            ]
    # MP4 programs show the first picture: put the front cover there
    pictures = sorted(flac.pictures, key=lambda picture: picture.type != 3)
    covers = [
        MP4Cover(picture.data, FORMATS[picture.mime.lower()])
        for picture in pictures
        if picture.mime.lower() in FORMATS
    ]
    if covers:
        result["covr"] = covers
    return result


def convert_file(source, target):
    """Convert one file. Raises DamagedFile or ConversionError."""
    check_frames(source)
    flac = FLAC(source)
    bits = bits_per_sample(source)
    if bits not in (16, 24):
        raise ConversionError(f"{bits} bit audio is not supported")

    with tempfile.TemporaryDirectory(prefix="qobuz-dl-") as tmp:
        wav, alac = os.path.join(tmp, "audio.wav"), os.path.join(tmp, "audio.m4a")
        decode_to_wav(source, bits, wav)
        md5 = wav_md5(wav)
        if stored_md5(source) not in (NO_MD5, md5):
            raise DamagedFile("audio doesn't match its MD5")
        try:
            subprocess.run(
                ["/usr/bin/afconvert", "-f", "m4af", "-d", "alac", wav, alac],
                check=True,
                capture_output=True,
            )
        except (OSError, subprocess.SubprocessError):
            raise ConversionError("the converter failed") from None
        os.remove(wav)

        tags = _mp4_tags(flac)
        tags[ALAC_MD5_TAG] = [MP4FreeForm(md5.hex().encode("ascii"))]
        audio = MP4(alac)
        audio.delete()
        if audio.tags is None:
            audio.add_tags()
        audio.tags.update(tags)
        audio.save()

        # Check the finished file, not what was meant to be written
        audio = MP4(alac)
        info = audio.info
        if (info.codec, info.bits_per_sample, info.sample_rate, info.channels) != (
            "alac",
            bits,
            flac.info.sample_rate,
            flac.info.channels,
        ):
            raise ConversionError("the audio format changed")
        if audio_md5(alac, bits) != md5:
            raise ConversionError("the audio is not bit-identical")
        if dict(audio.tags) != tags:
            raise ConversionError("the tags were not copied completely")

        os.makedirs(os.path.dirname(target), exist_ok=True)
        partial = os.path.join(
            os.path.dirname(target), f".{os.getpid()}.convert.tmp"
        )
        try:
            shutil.copyfile(alac, partial)
            os.replace(partial, target)
        finally:
            if os.path.exists(partial):
                os.remove(partial)


def _copy_extras(source_folder, target_folder):
    """Cover and booklet"""
    for name in os.listdir(source_folder):
        target = os.path.join(target_folder, name)
        if name == "cover.jpg" or name.lower().endswith(".pdf"):
            if not os.path.exists(target):
                shutil.copyfile(os.path.join(source_folder, name), target)


def alac_folder(library, configured=""):
    """The folder from the config file, by default next to the FLAC files"""
    if configured.strip():
        return os.path.expanduser(configured.strip())
    return library.rstrip("/") + " ALAC"


def convert_paths(paths, output, library):
    """Convert files and folders. Keeps the folders below `library`; anything
    else keeps the name of the given folder. True if nothing failed."""
    if sys.platform != "darwin":
        logger.error(f"{RED}Converting to ALAC needs macOS")
        return False
    output, library = os.path.abspath(output), os.path.abspath(library)
    done, skipped, failed, folders = 0, 0, [], set()
    for path in map(os.path.abspath, paths):
        inside = os.path.commonpath([library, path]) == library
        base = library if inside else os.path.dirname(path)
        for source in find_audio([path], (".flac",)):
            relative = os.path.relpath(source, base)
            target = os.path.join(output, os.path.splitext(relative)[0] + ".m4a")
            try:
                if os.path.exists(target):
                    skipped += 1
                    logger.info(f"{OFF}{relative} was already converted")
                else:
                    convert_file(source, target)
                    done += 1
                    logger.info(f"{GREEN}OK  {OFF}{relative}")
                # The cover of albums with several discs is one level higher
                pair = os.path.dirname(source), os.path.dirname(target)
                if os.path.basename(pair[0]).startswith("Disc "):
                    pair = os.path.dirname(pair[0]), os.path.dirname(pair[1])
                if pair not in folders:
                    folders.add(pair)
                    _copy_extras(*pair)
            except (DamagedFile, ConversionError, MutagenError, OSError) as e:
                failed.append(source)
                logger.error(f"{RED}FAILED  {relative}: {e}")
    logger.info(
        f"\n{RED if failed else GREEN}{done} file(s) converted, "
        f"{len(failed)} failed{OFF}, {skipped} already there"
    )
    if done:
        logger.info(f"{YELLOW}ALAC files: {output}")
    return not failed
