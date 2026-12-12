from pathlib import PureWindowsPath
from struct import pack
from types import SimpleNamespace

import pytest

from photo_cull import deletion, filesystem
from photo_cull.filesystem import rename_exclusive
from photo_cull.scanner import scan_folder


@pytest.fixture
def pair_and_trash(tmp_path, monkeypatch):
    folder, trash = tmp_path / 'photos', tmp_path / 'trash'
    folder.mkdir()
    trash.mkdir()
    for name in ('photo.jpg', 'photo.arw', 'photo.xmp'):
        (folder / name).write_bytes(name.encode())
    pair, = scan_folder(folder).pairs
    monkeypatch.setattr(filesystem, 'trash_restore_directory', lambda: trash)
    return pair, trash


def move_to_trash(path, trash):
    target = trash / path.name
    rename_exclusive(path, target)
    return str(target)


def test_delete_and_undo_pair(pair_and_trash):
    pair, trash = pair_and_trash
    folder = pair.jpeg.path.parent
    deleted = deletion.delete_pair(pair, trash=lambda path: move_to_trash(path, trash))
    assert {p.name for p in folder.iterdir()} == {'photo.xmp'}
    assert {p.name for p in trash.iterdir()} == {'photo.jpg', 'photo.arw'}

    deletion.undo_delete(deleted)

    assert {p.name: p.read_bytes() for p in folder.iterdir()} == {
        name: name.encode() for name in ('photo.jpg', 'photo.arw', 'photo.xmp')
    }
    assert not list(trash.iterdir())


@pytest.mark.parametrize('failed_name', ['photo.jpg', 'photo.arw'])
def test_trash_failure_reports_file_and_keeps_completed_moves(pair_and_trash, failed_name):
    pair, trash = pair_and_trash

    def fail(path):
        if path.name == failed_name:
            raise PermissionError('File in use')
        return move_to_trash(path, trash)

    with pytest.raises(OSError, match=failed_name):
        deletion.delete_pair(pair, trash=fail)

    assert pair.raw.path.exists()
    assert pair.jpeg.path.exists() == (failed_name == 'photo.jpg')
    assert not list(pair.jpeg.path.parent.glob('.photo-cull*'))


def test_delete_leaves_both_paths_alone_if_raw_was_replaced(pair_and_trash):
    pair, trash = pair_and_trash
    raw = pair.raw.path
    raw.rename(raw.with_name('original.arw'))
    raw.write_bytes(b'replacement')

    with pytest.raises(OSError, match='photo.arw changed'):
        deletion.delete_pair(pair, trash=lambda path: move_to_trash(path, trash))

    assert pair.jpeg.path.read_bytes() == b'photo.jpg'
    assert raw.read_bytes() == b'replacement'
    assert not list(trash.iterdir())


def test_undo_refuses_a_replacement_folder(pair_and_trash):
    pair, trash = pair_and_trash
    deleted = deletion.delete_pair(pair, trash=lambda path: move_to_trash(path, trash))
    original = deleted.folder.with_name('original')
    deleted.folder.rename(original)
    deleted.folder.mkdir()

    with pytest.raises(OSError, match='original photo folder has changed'):
        deletion.undo_delete(deleted)

    assert not list(deleted.folder.iterdir())
    assert {p.name for p in trash.iterdir()} == {'photo.jpg', 'photo.arw'}


@pytest.mark.parametrize('obstacle', ['occupied', 'missing'])
def test_undo_checks_both_files_before_restoring(pair_and_trash, obstacle):
    pair, trash = pair_and_trash
    deleted = deletion.delete_pair(pair, trash=lambda path: move_to_trash(path, trash))
    if obstacle == 'occupied':
        pair.raw.path.write_bytes(b'replacement')
    else:
        (trash / 'photo.arw').rename(trash / 'missing.arw')

    with pytest.raises(OSError):
        deletion.undo_delete(deleted)

    assert not pair.jpeg.path.exists()
    assert (trash / 'photo.jpg').read_bytes() == b'photo.jpg'
    if obstacle == 'occupied':
        assert pair.raw.path.read_bytes() == b'replacement'


@pytest.mark.parametrize('location', ['home', 'mount', 'shared'])
def test_linux_undo_restores_files_and_removes_only_their_trash_metadata(
    pair_and_trash, tmp_path, monkeypatch, location
):
    pair, _ = pair_and_trash
    monkeypatch.setattr(filesystem, 'sys', SimpleNamespace(platform='linux'))
    monkeypatch.setattr(filesystem.os, 'getuid', lambda: 1000, raising=False)
    monkeypatch.setenv('XDG_DATA_HOME', str(tmp_path / 'data'))
    # Simulate Linux Trash paths on hosts that lack the Linux rename syscall.
    monkeypatch.setattr(deletion, 'rename_exclusive', lambda source, destination: source.rename(destination))
    roots = {
        'home': tmp_path / 'data' / 'Trash',
        'mount': tmp_path / '.Trash-1000',
        'shared': tmp_path / '.Trash' / '1000',
    }
    files = roots[location] / 'files'
    info = roots[location] / 'info'
    files.mkdir(parents=True)
    info.mkdir()
    (info / 'other.trashinfo').write_text('unrelated')

    def trash(path):
        target = files / f'{path.stem}-2{path.suffix}'
        path.rename(target)
        (info / (target.name + '.trashinfo')).write_text(f'[Trash Info]\nPath={path}\n')
        return str(target)

    deleted = deletion.delete_pair(pair, trash=trash)
    assert deleted.can_undo
    deletion.undo_delete(deleted)

    assert pair.jpeg.path.read_bytes() == b'photo.jpg'
    assert pair.raw.path.read_bytes() == b'photo.arw'
    assert not list(files.iterdir())
    assert {p.name for p in info.iterdir()} == {'other.trashinfo'}


@pytest.mark.parametrize('reports_path', [True, False])
def test_windows_undo_recovers_exact_recycled_files(pair_and_trash, tmp_path, monkeypatch, reports_path):
    pair, _ = pair_and_trash
    platform = SimpleNamespace(platform='win32')
    monkeypatch.setattr(deletion, 'sys', platform)
    monkeypatch.setattr(filesystem, 'sys', platform)
    bin_folder = tmp_path / '$Recycle.Bin' / 'S-1-5-21-123-456-789-1001'
    bin_folder.mkdir(parents=True)
    monkeypatch.setattr(deletion, 'windows_recycle_candidates', lambda _: bin_folder.glob('$R*'))
    (bin_folder / '$Iother.jpg').write_bytes(b'unrelated')
    (bin_folder / '$Rother.jpg').write_bytes(b'unrelated')

    def recycle(path):
        target = bin_folder / ('$R123abc' + path.suffix)
        original = (str(PureWindowsPath(path)) + '\0').encode('utf-16-le')
        metadata = pack('<QQQI', 2, path.stat().st_size, 0, len(original) // 2) + original
        (bin_folder / ('$I123abc' + path.suffix)).write_bytes(metadata)
        path.rename(target)
        return str(target) if reports_path else ''

    deleted = deletion.delete_pair(pair, trash=recycle)
    assert deleted.can_undo
    deletion.undo_delete(deleted)

    assert pair.jpeg.path.read_bytes() == b'photo.jpg'
    assert pair.raw.path.read_bytes() == b'photo.arw'
    assert {p.name for p in bin_folder.iterdir()} == {'$Iother.jpg', '$Rother.jpg'}
