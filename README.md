# Photo Cull

Browse JPGs and send unwanted JPG/RAW pairs to system Trash.

## Install and run

Use Python 3.12 or later. Run the commands from the repository folder.

**macOS and Linux**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/photo-cull
```

**Windows (PowerShell)**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\photo-cull.exe
```

## Use Photo Cull

1. Click **Open Folder** and choose a folder with matching filenames such as `IMG_1234.jpg` and `IMG_1234.arw`.
2. Use **←** and **→** or **Previous** and **Next** to browse pairs.
3. Press **D** or **Delete** to move both files to Trash or Recycle Bin.
4. Press **U** or click **Undo Delete** to restore the last pair while the app is open.

On macOS, pair deletion requires a writable folder on the local APFS data volume.
