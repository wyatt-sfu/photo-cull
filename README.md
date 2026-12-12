# photo-cull

View and delete JPG/RAW pairs. See [PLAN.md](PLAN.md) for the development plan.

## Run the viewer

Create and activate a virtual environment with Python 3.12 or later, then run these commands from the repository root.

```sh
python -m pip install -e '.[dev]'
python -m pytest
photo-cull
```

Choose **Open Folder** and use the left and right arrow keys or the **Previous** and **Next** buttons to browse. The viewer shows each JPEG with both filenames. Open the skipped count to see incomplete and ambiguous groups.

Press **D** or **Delete**, or click **Move Pair to Trash**, to send the JPEG and RAW directly to system Trash as separate items. On Windows the button is **Move Pair to Recycle Bin**. The macOS app supports the writable local APFS data volume.

## Recover a pair

- **Undo the most recent delete** with **U** or **Undo Delete**. Photo Cull remembers one deletion while the app is open. When the originals can be verified in the local macOS Trash, undo restores both files and returns the viewer to the pair. On Windows and Linux, use the system Recycle Bin or Trash to restore the originals.
- **After a successful move**, restore the two files individually from Trash or Recycle Bin.
- **If a move fails**, the app reports the affected filename and refreshes the folder. A file already moved stays in system Trash, where you can restore it manually.

## Step 1 verification

| Configuration | Result |
| --- | --- |
| macOS 27.2.1, Apple Silicon, local APFS data volume, Python 3.13, Qt 6.12.1 | The Delete key moved the disposable JPG and RAW directly into Finder Trash as separate files. The U shortcut restored both originals byte-for-byte and selected the restored pair. |
| macOS native picker and Finder restore | Interactive verification remains pending because desktop accessibility access was unavailable. Automated tests exercised the window's folder-selection handler and the recovery check moved the fixture back from the Trash path. |
| Separate ExFAT volume | Pending. macOS denied creation of a disposable disk image. |
| Windows and Linux desktop sessions | Pending. Run the same disposable-folder check in each target desktop session, including a volume or configuration without Trash. |
