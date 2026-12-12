import pytest

from photo_cull import deletion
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
    monkeypatch.setattr(deletion, 'trash_restore_directory', lambda: trash)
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
