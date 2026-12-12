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

Press **Delete** or click **Move Pair to Trash** to send both originals to one folder in system Trash on macOS and Linux. On Windows the button is **Move Pair to Recycle Bin**. The macOS build supports the writable local APFS data volume. On Windows and Linux, if the system cannot recycle the folder, Photo Cull reports the failure and rolls back the move.

## Recover a pair

- **After a successful move**, find the named `Photo Cull …` folder in Trash and move its two files back to the original photo folder.
- **After an interruption or failure**, reopen the photo folder. Photo Cull checks the recovery journal and restores staged files whose original paths are clear. If a replacement occupies either path, keep it under another name before reopening the folder. The viewer reports the paths to check and pauses deletion until recovery succeeds.
- **If the Trash handoff was interrupted and the staging folder is gone**, look for the named `Photo Cull …` folder in Trash. Restore both originals to the photo folder and reopen it so Photo Cull can verify the originals and clear the recovery journal.

The macOS Delete shortcut was verified against system Trash with a disposable pair. Both files were restored byte-for-byte, and the sidecar was unchanged. A real Trash permission failure also rolled back both files. The automated suite exercises first- and second-move failures, process exit during staging, concurrent operations, and path conflicts.

## Run the Trash prototype

Launch `photo-cull --trash-check` to create a disposable `Photo Cull test …` folder. Click **Open Test Folder**, select the generated folder, and verify that the JPEG preview appears. Click **Move Test Pair to Trash** or **Move Test Pair to Recycle Bin**, then find the named directory in the system Trash or Recycle Bin. Restore it and check that it contains `sample.jpg` and `sample.dng`. The DNG holds placeholder bytes because the app only decodes the JPEG. To check a specific volume, launch `photo-cull --fixture-parent <writable-directory-on-volume>`.

## Step 1 verification

| Configuration | Result |
| --- | --- |
| macOS 27.2.1, Apple Silicon, local APFS data volume, Python 3.13, Qt 6.12.1 | The desktop entry point launched. Using Qt's Cocoa backend, the probe decoded the JPEG and moved the directory to the system Trash. Restoring the directory from the path Qt returned recovered both files byte-for-byte. Making the generated parent directory unwritable caused the real Trash call to fail and left the two files intact. |
| macOS native picker and Finder restore | Interactive verification remains pending because desktop accessibility access was unavailable. Automated tests exercised the window's folder-selection handler and the recovery check moved the fixture back from the Trash path. |
| Separate ExFAT volume | Pending. macOS denied creation of a disposable disk image. |
| Windows and Linux desktop sessions | Pending. Run the same disposable-folder check in each target desktop session, including a volume or configuration without Trash. |
