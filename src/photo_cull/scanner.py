"""Find reviewable JPEG and RAW pairs in a single folder."""

from dataclasses import dataclass
from os import lstat, scandir, stat_result
from pathlib import Path
import re
import stat


JPEG_EXTENSIONS = frozenset({"jpg", "jpeg"})
RAW_EXTENSIONS = frozenset({"arw", "nef", "nrw", "dng", "cr2", "cr3", "raf", "orf", "rw2", "pef"})
NUMBER_PART = re.compile(r"([0-9]+)")


@dataclass(frozen=True, slots=True)
class FileRecord:
    path: Path
    device: int
    inode: int
    size: int
    modified_ns: int


@dataclass(frozen=True, slots=True)
class PhotoPair:
    stem: str
    jpeg: FileRecord
    raw: FileRecord


@dataclass(frozen=True, slots=True)
class SkippedGroup:
    stem: str
    jpegs: tuple[FileRecord, ...]
    raws: tuple[FileRecord, ...]


@dataclass(frozen=True, slots=True)
class ScanResult:
    pairs: tuple[PhotoPair, ...]
    incomplete: tuple[SkippedGroup, ...]
    ambiguous: tuple[SkippedGroup, ...]

    @property
    def incomplete_count(self) -> int:
        return len(self.incomplete)

    @property
    def ambiguous_count(self) -> int:
        return len(self.ambiguous)


def _natural_key(name: str) -> tuple[tuple[str | int, ...], str]:
    # re.split alternates text and digit runs, so each position has a consistent type.
    parts = NUMBER_PART.split(name.casefold())
    return tuple(int(part) if index % 2 else part for index, part in enumerate(parts)), name


def _is_visible_regular_file(info: stat_result) -> bool:
    attributes = getattr(info, "st_file_attributes", 0)
    flags = getattr(info, "st_flags", 0)
    windows_excluded = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_REPARSE_POINT
    return stat.S_ISREG(info.st_mode) and not (
        attributes & windows_excluded or flags & stat.UF_HIDDEN
    )


def scan_folder(folder: Path | str) -> ScanResult:
    """Scan immediate children. Raise filesystem errors other than vanished entries."""
    groups: dict[str, tuple[list[FileRecord], list[FileRecord]]] = {}
    with scandir(Path(folder).absolute()) as entries:
        for entry in entries:
            if entry.name.startswith("."):
                continue
            stem, _, extension = entry.name.rpartition(".")
            extension = extension.lower()
            is_jpeg = extension in JPEG_EXTENSIONS
            if not stem or (not is_jpeg and extension not in RAW_EXTENSIONS):
                continue

            # A fresh lstat preserves file IDs on Windows and does not follow symlinks.
            try:
                info = lstat(entry.path)
            except FileNotFoundError:
                continue
            if not _is_visible_regular_file(info):
                continue

            record = FileRecord(
                Path(entry.path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns
            )
            jpegs, raws = groups.setdefault(stem, ([], []))
            (jpegs if is_jpeg else raws).append(record)

    pairs: list[PhotoPair] = []
    incomplete: list[SkippedGroup] = []
    ambiguous: list[SkippedGroup] = []
    for stem in sorted(groups, key=_natural_key):
        jpegs, raws = groups[stem]
        if len(jpegs) == len(raws) == 1:
            pairs.append(PhotoPair(stem, jpegs[0], raws[0]))
            continue

        group = SkippedGroup(
            stem,
            tuple(sorted(jpegs, key=lambda record: record.path.name)),
            tuple(sorted(raws, key=lambda record: record.path.name)),
        )
        (ambiguous if jpegs and raws else incomplete).append(group)

    pairs.sort(key=lambda pair: _natural_key(pair.jpeg.path.name))
    return ScanResult(tuple(pairs), tuple(incomplete), tuple(ambiguous))
