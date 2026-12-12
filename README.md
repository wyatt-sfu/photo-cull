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

Press **Delete** or click **Move Pair to Trash** to send the JPEG and RAW directly to system Trash as separate items. On Windows the button is **Move Pair to Recycle Bin**. The macOS app supports the writable local APFS data volume.

## Recover a pair

- **Undo the most recent delete** with **U** or **Undo Delete**. Photo Cull remembers one deletion while the app is open. When the originals can be verified in the local macOS Trash, undo restores both files and returns the viewer to the pair. On Windows and Linux, use the system Recycle Bin or Trash to restore the originals.
- **After a successful move**, restore the two files individually from Trash or Recycle Bin.
- **After an interruption or partial failure**, reopen the photo folder. Photo Cull can restore a moved file automatically when it can verify the file in the local macOS Trash and the original path is clear. If manual recovery is needed, restore the indicated file using the system Trash or Recycle Bin, then reopen the photo folder. If a replacement occupies the original path, move it aside before restoring the original.
- **For pairs moved with an earlier version**, look for the `Photo Cull …` folder in Trash. Recovery journals from that version still work.

The automated suite exercises first- and second-move failures, process interruption, concurrent operations, path conflicts, and recovery from journals created by the earlier staging workflow.

## Run the Trash prototype

Launch `photo-cull --trash-check` to create a disposable `Photo Cull test …` folder. Click **Open Test Folder**, select the generated folder, and verify that the JPEG preview appears. Click **Move Test Pair to Trash** or **Move Test Pair to Recycle Bin**, then verify that `sample.jpg` and `sample.dng` appear as separate items. The DNG holds placeholder bytes because the app only decodes the JPEG. To check a specific volume, launch `photo-cull --fixture-parent <writable-directory-on-volume>`.

## Step 1 verification

| Configuration | Result |
| --- | --- |
| macOS 27.2.1, Apple Silicon, local APFS data volume, Python 3.13, Qt 6.12.1 | The Delete key moved the disposable JPG and RAW directly into Finder Trash as separate files. The U shortcut restored both originals byte-for-byte and selected the restored pair. A real failure on the second move returned the JPG to its original path. |
| macOS native picker and Finder restore | Interactive verification remains pending because desktop accessibility access was unavailable. Automated tests exercised the window's folder-selection handler and the recovery check moved the fixture back from the Trash path. |
| Separate ExFAT volume | Pending. macOS denied creation of a disposable disk image. |
| Windows and Linux desktop sessions | Pending. Run the same disposable-folder check in each target desktop session, including a volume or configuration without Trash. |
