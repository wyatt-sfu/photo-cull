from pathlib import Path
import stat
from types import SimpleNamespace

import pytest

from photo_cull import scanner


def write_files(folder, *names):
    for name in names:
        (folder / name).write_bytes(b"test fixture")


@pytest.mark.parametrize(
    "extension", ["ARW", "NEF", "NRW", "DnG", "CR2", "CR3", "RaF", "ORF", "RW2", "PEF"]
)
def test_pairs_supported_extensions_and_multi_dot_stems(tmp_path, extension):
    jpeg = tmp_path / "Session.02.JpEg"
    raw = tmp_path / f"Session.02.{extension}"
    write_files(tmp_path, jpeg.name, raw.name, "Session.02.xmp", "notes.txt")

    result = scanner.scan_folder(tmp_path)
    (pair,) = result.pairs
    assert (pair.stem, pair.jpeg.path, pair.raw.path) == ("Session.02", jpeg, raw)
    assert result.incomplete_count == result.ambiguous_count == 0
    assert set(tmp_path.iterdir()) == {jpeg, raw, tmp_path / "Session.02.xmp", tmp_path / "notes.txt"}
    for record in (pair.jpeg, pair.raw):
        info = record.path.lstat()
        assert (record.device, record.inode, record.size, record.modified_ns) == (
            info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns
        )


def test_sorts_pairs_naturally_with_original_names_breaking_ties(tmp_path):
    for stem in ("IMG_10", "IMG_2", "IMG_02", "IMG_1"):
        write_files(tmp_path, f"{stem}.jpg", f"{stem}.arw")

    result = scanner.scan_folder(str(tmp_path))

    assert [pair.stem for pair in result.pairs] == ["IMG_1", "IMG_02", "IMG_2", "IMG_10"]


def test_returns_skipped_counts_and_files_with_exact_case_matching(tmp_path):
    write_files(
        tmp_path,
        "IMG_3.jpg", "img_3.nef",
        "IMG_4.jpg", "IMG_4.nef", "IMG_4.dng",
        "IMG_5.jpg", "IMG_5.jpeg", "IMG_5.cr3",
        "IMG_6.jpg", "IMG_6.jpeg",
        "IMG_7.arw", "IMG_7.dng",
    )

    result = scanner.scan_folder(tmp_path)

    assert not result.pairs
    assert result.incomplete_count == 4
    assert result.ambiguous_count == 2
    assert [group.stem for group in result.incomplete] == ["IMG_3", "img_3", "IMG_6", "IMG_7"]
    first, second = result.ambiguous
    assert [record.path.name for record in first.jpegs] == ["IMG_4.jpg"]
    assert [record.path.name for record in first.raws] == ["IMG_4.dng", "IMG_4.nef"]
    assert [record.path.name for record in second.jpegs] == ["IMG_5.jpeg", "IMG_5.jpg"]
    assert [record.path.name for record in second.raws] == ["IMG_5.cr3"]


def test_ignores_hidden_files_directories_and_unsupported_extensions(tmp_path):
    write_files(tmp_path, ".hidden.jpg", ".hidden.nef", "folder.dng", "solo.jpg", "solo.png")
    (tmp_path / "folder.jpg").mkdir()
    write_files(tmp_path / "folder.jpg", "nested.jpg", "nested.arw")

    result = scanner.scan_folder(tmp_path)

    assert result.pairs == result.ambiguous == ()
    assert [group.stem for group in result.incomplete] == ["folder", "solo"]


def test_ignores_symbolic_links(tmp_path):
    write_files(tmp_path, "target.txt", "linked.nef")
    try:
        (tmp_path / "linked.jpg").symlink_to(tmp_path / "target.txt")
        (tmp_path / "dangling.jpg").symlink_to(tmp_path / "missing.txt")
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"Symbolic links are unavailable on this filesystem: {error}")

    result = scanner.scan_folder(tmp_path)

    assert result.pairs == result.ambiguous == ()
    assert [group.stem for group in result.incomplete] == ["linked"]


@pytest.mark.parametrize(
    ("field", "flag"),
    [
        ("st_flags", stat.UF_HIDDEN),
        ("st_file_attributes", stat.FILE_ATTRIBUTE_HIDDEN),
        ("st_file_attributes", stat.FILE_ATTRIBUTE_REPARSE_POINT),
    ],
)
def test_filters_native_file_attributes(tmp_path, monkeypatch, field, flag):
    write_files(tmp_path, "photo.jpg", "photo.dng")
    real_lstat = scanner.lstat

    def flagged_lstat(path):
        info = real_lstat(path)
        if Path(path).name == "photo.jpg":
            return SimpleNamespace(st_mode=info.st_mode, **{field: flag})
        return info

    monkeypatch.setattr(scanner, "lstat", flagged_lstat)

    result = scanner.scan_folder(tmp_path)

    assert not result.pairs
    (group,) = result.incomplete
    assert not group.jpegs
    assert [record.path.name for record in group.raws] == ["photo.dng"]


def test_returns_empty_scan_for_empty_folder(tmp_path):
    assert scanner.scan_folder(tmp_path) == scanner.ScanResult((), (), ())


def test_reports_missing_folder(tmp_path):
    with pytest.raises(FileNotFoundError):
        scanner.scan_folder(tmp_path / "missing")
