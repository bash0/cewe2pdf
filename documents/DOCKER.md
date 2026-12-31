# Docker

The Docker image lets you run `cewe2pdf` without installing Python and Cairo
on the host. The image contains the converter and a small fallback font set;
CEWE resources stay on the host and can be mounted when needed.

## Build the image

From the repository root, build a local image named `cewe2pdf`:

```shell
docker build -t cewe2pdf .
```

The Dockerfile uses Linux containers. Docker Desktop should be running with its
Linux container engine. Rebuild the image after changing the Dockerfile or
converter source. Mounting an album or CEWE installation does not require an
image rebuild. To build and run a small conversion manually on a GitHub Linux
runner, use the [Docker image smoke workflow](../.github/workflows/docker_smoke.yml).
It starts only when selected from the GitHub Actions page; it does not run on
each push.

## Convert an album with the basic setup

Mount the host folder containing the album at `/data`. The PDF is written beside
the source album in that mounted folder. For PowerShell, run from the album
folder:

```powershell
docker run --rm -v "${PWD}:/data" -w /data cewe2pdf /data/MyAlbum.mcf
```

For macOS or Linux, use:

```shell
docker run --rm -v "$PWD:/data" -w /data cewe2pdf /data/MyAlbum.mcf
```

Keep `cewe2pdf.ini` and any `additional_fonts.txt` beside the album. Since this
command sets `/data` as the working directory, the album-side INI is used; the
sample INI copied into `/app` in the image is not used by this command.

For basic conversion with the fonts installed in the image, put this in the
album-side `cewe2pdf.ini`:

```ini
[DEFAULT]
cewe_folder =
loadSystemFonts = True
```

The image includes DejaVu core fonts. Without this INI setting, system-font
loading stays disabled. This basic setup does not provide CEWE fonts,
backgrounds, clipart or passepartouts, so albums using those resources can have
font substitutions and missing decorations. A test-only setting such as
`cewe_folder = tests` does not point to a CEWE installation inside the
container.

`loadSystemFonts = True` searches font directories inside the container; it
does not automatically search the host computer's fonts. To use Windows system
fonts, mount the Windows Fonts folder under `/usr/share/fonts`, which the
container scans. In PowerShell, check the folder and mount it read-only:

```powershell
$windowsFonts = Join-Path $env:WINDIR 'Fonts'
Test-Path -LiteralPath $windowsFonts
```

When the check returns `True`, add this volume to the Docker command:

```powershell
-v "${windowsFonts}:/usr/share/fonts/windows:ro"
```

Run the album with Windows system fonts mounted:

```powershell
docker run --rm -v "${PWD}:/data" -v "${windowsFonts}:/usr/share/fonts/windows:ro" -w /data cewe2pdf /data/MyAlbum.mcf
```

Windows per-user fonts can be mounted the same way from
`%LOCALAPPDATA%\Microsoft\Windows\Fonts` if that folder exists. Mount it at a
subdirectory under `/usr/share/fonts`, such as `/usr/share/fonts/user`, so
`loadSystemFonts` can find those files too.

## Use a CEWE installation from the host

The container cannot see host files until Docker bind-mounts them. Mount the
CEWE installation read-only and set `cewe_folder` to its path inside the
container. The host folder must be the installation root containing a
`Resources` directory. See [Docker bind mounts](https://docs.docker.com/engine/storage/bind-mounts/)
for Docker Desktop's host-folder sharing details.

On Windows, set `$ceweRoot` to the host installation directory in PowerShell.
The check should return `True`:

```powershell
$ceweRoot = 'C:\Program Files\CEWE\your CEWE installation folder'
Test-Path -LiteralPath (Join-Path $ceweRoot 'Resources')
```

On macOS or Linux, set the corresponding host path and check it:

```shell
ceweRoot='/path/to/CEWE installation'
test -d "$ceweRoot/Resources" && echo 'CEWE Resources found'
```

In the album-side `cewe2pdf.ini`, use the container path `/cewe`:

```ini
[DEFAULT]
cewe_folder = /cewe
loadSystemFonts = True
```

Run from the album folder. PowerShell:

```powershell
docker run --rm -v "${PWD}:/data" -v "${ceweRoot}:/cewe:ro" -v "${windowsFonts}:/usr/share/fonts/windows:ro" -w /data cewe2pdf /data/MyAlbum.mcf
```

macOS or Linux:

```shell
docker run --rm -v "$PWD:/data" -v "$ceweRoot:/cewe:ro" -w /data cewe2pdf /data/MyAlbum.mcf
```

If the mount is correct, CEWE-delivered fonts, backgrounds, clipart and
passepartouts can be loaded. The Windows path is used only as the Docker mount
source; `cewe_folder` must name the container path `/cewe`.

## Optional HPS account resources

Some CEWE installations keep downloaded HPS account resources outside the
installation folder. If present, mount that folder read-only at `/cewe-hps` and
add this line to the `[DEFAULT]` section of the album-side INI:

```ini
hpsFolder = /cewe-hps
```

Typical host locations are `%LOCALAPPDATA%\CEWE\hps` on Windows and
`~/.mcf/hps` on macOS or Linux.

For PowerShell:

```powershell
$hpsRoot = Join-Path $env:LOCALAPPDATA 'CEWE\hps'
Test-Path -LiteralPath $hpsRoot
```

For macOS or Linux:

```shell
hpsRoot="$HOME/.mcf/hps"
test -d "$hpsRoot" && echo 'HPS resources found'
```

If the folder exists, add this mount to the corresponding `docker run` command:

```text
-v "${hpsRoot}:/cewe-hps:ro"
```

Omit the mount and `hpsFolder` setting when no HPS folder is available. Any
other host paths in `cewe2pdf.ini` or `additional_fonts.txt` must also be
mounted and written as container paths.
