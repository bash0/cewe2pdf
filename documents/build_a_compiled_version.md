# Standalone executables

This guide owns executable build instructions and Windows installation behaviour.
For source installation and Cairo setup, use the [README](../README.md#install).
For source provenance, see [version numbering](DEVELOPER_GUIDE.md#version-numbering).

Run commands from the repository root in an activated Python environment.
Build on the target operating system; these instructions are not a cross-compilation
recipe. The project does not publish executable releases; a developer can build one
for private distribution.

## Windows build

**Python 3.12** is the supported Windows build version and the one used in CI.
Newer versions may work, but the automated build does not test them.
Use the [README environment instructions](../README.md#2-create-a-python-environment)
to create and activate a virtual environment or Conda environment. For a fresh
Windows build, stop after activation and use the commands below.

The [Windows requirements file](../requirements-winexe.txt) is self-contained
for Python dependencies. It includes the pins from `requirements-pinned.txt`
plus PyInstaller and its dependencies. You can skip separate installs of
`requirements.txt` and `requirements-pinned.txt`. Install the
[native Cairo runtime](../README.md#3-install-the-cairo-runtime) separately.

```powershell
python --version
python -m pip install --upgrade pip
python -m pip install -r requirements-winexe.txt
python -m PyInstaller cewe2pdf.spec --noconfirm --clean
.\dist\cewe2pdf.exe --version
```

For a Windows ZIP, include `dist/cewe2pdf.exe` and the accompanying
[Getting started guide](Getting-started-Windows.html). The build copies the
guide to `dist/Getting-started-Windows.html` so it can be opened before installation.

The checked-in specification includes dynamic imports
needed by indexing and ReportLab's barcode registry (including QR codes),
captures build identification, and bundles Cairo with its required
non-system DLLs. Do not replace it with a bare `--onefile cewe2pdf.py` invocation.

Cairo must be available on the build machine. The specification can locate it through
`CEWE2PDF_CAIRO_DLL`, `PATH`, or the standard GTK3 Runtime Win64 installation.
The finished Windows executable does not require its recipient to install Python,
Cairo, GTK, or MSYS2.

Smoke-test the executable itself, not only the Python source:

```powershell
.\dist\cewe2pdf.exe --outFile tests/testEmptyPageOne/executable-smoke.pdf tests\testEmptyPageOne\test_emptyPageOne.mcf
.\dist\cewe2pdf.exe --outFile tests/test378plus/executable-smoke.pdf tests\test378plus\test378plus.mcf
```

Check the process result, confirm the output PDF exists, and inspect it.
The second fixture exercises configured QR-code generation, photo loading and
HTML text highlights. Importing ReportLab's QR widget also initialises its other
barcode widgets through dynamic imports; collecting the complete barcode package
through the converter's `pyinstaller_hooks` directory prevents missing-module
failures in the frozen executable.

Applications embedding cewe2pdf should register that same directory in their
PyInstaller `Analysis(hookspath=[...])`, resolved against the converter source
checkout. Dependency rules then travel with the converter revision, rather than
being copied into each application's specification. For example,
`hook-images.qrcodes.py` collects ReportLab's dynamically imported barcode modules
whenever the QR module is included. PyInstaller is needed only at build time;
the converter does not import these hooks at run time. Hosts using a pinned
converter revision must adopt a revision containing the updated hook and rebuild.
The undated smoke PDF is outside the dated regression cleanup pattern; remove it
separately when finished.

### Troubleshooting Windows builds

**PyInstaller cannot find Cairo.** The [build specification](../cewe2pdf.spec)
looks first for the file named by `CEWE2PDF_CAIRO_DLL`, then for
`libcairo-2.dll` on `PATH`, then in `%ProgramFiles%\GTK3-Runtime Win64\bin`.
To select a particular installation, set the full DLL path in the same
PowerShell session before running PyInstaller. For example, with MSYS2
UCRT64 installed in its default location, use

```powershell
$env:CEWE2PDF_CAIRO_DLL = 'C:\msys64\ucrt64\bin\libcairo-2.dll'
Test-Path -LiteralPath $env:CEWE2PDF_CAIRO_DLL -PathType Leaf
```

If the check returns `False`, correct the path or install the runtime.
For a new MSYS2 installation, use its UCRT64 environment and the package
`mingw-w64-ucrt-x86_64-cairo`. The [Windows CI job](../.github/workflows/pythonapp.yml)
uses the same package and locates it under `ucrt64\bin`.

**The DLL exists but Windows cannot load it.** Check that the Cairo runtime
matches the Python architecture and that its supporting DLLs are still in
the same `bin` directory. The specification searches beside the Cairo DLL
for its dependencies. Copying just `libcairo-2.dll` can leave those behind.
Rebuild and repeat both smoke tests after correcting the runtime.

**A Python module is missing.** Run `python -m pip --version` to check the
environment path and `python -m pip check` to check installed dependencies.
If only the EXE fails, confirm you built with `cewe2pdf.spec` so PyInstaller
uses the project's import hooks.

## Linux build

Prepare the [Linux source environment](../README.md#install), or follow the
[WSL setup](TestingOnWSL.md) when developing from Windows.
The Linux build workflow currently uses this PyInstaller version:

```bash
python -m pip install pyinstaller==6.22.0
python -m PyInstaller cewe2pdf.spec --noconfirm --clean
./dist/cewe2pdf --version
./dist/cewe2pdf --outFile tests/testEmptyPageOne/executable-smoke-linux.pdf \
  tests/testEmptyPageOne/test_emptyPageOne.mcf
./dist/cewe2pdf --outFile tests/test378plus/executable-smoke-linux.pdf \
  tests/test378plus/test378plus.mcf
```

Check the output and process result. Review library availability on the intended target
system; the Windows DLL-bundling rule is not a claim that Linux output runs on every
distribution. Remove the undated smoke PDF separately when finished.
The [Linux executable workflow](../.github/workflows/build_pyinstaller_release.yml)
is manually triggered. This guide does not define a macOS frozen-build procedure.

## Windows Explorer installation and use

A recipient can double-click the Windows executable in Explorer to be offered a
per-user installation. It copies the EXE to `%LOCALAPPDATA%/cewe2pdf` and adds
**Create PDF with cewe2pdf** to the Explorer context menu for `.mcf` and `.mcfx`.
Administrator rights are not required. The editor remains the normal double-click
application for album files.

Right-click an album and select the command. Automatic mode discovers the CEWE
installation from Windows file associations where possible and enables shared
Windows system-font discovery. This deliberately overrides
`loadSystemFonts = False` in either INI file. An explicit, valid `cewe_folder`
still takes precedence over automatic CEWE-folder discovery. Per-user fonts are
also searched unless `IGNORELOCALFONTS` is set. The resulting PDF and a diagnostic
`<album>.mcf.log` or `<album>.mcfx.log` are written beside the input.
The log is overwritten each run.

An argumentless terminal invocation shows help rather than offering installation.
Use explicit commands when installing or removing the menu:

```powershell
.\dist\cewe2pdf.exe --install
.\dist\cewe2pdf.exe --uninstall
```

Uninstalling removes the menu entries and leaves the copied executable in place.
The console may appear briefly during an Explorer launch.
Locked output files must be closed before conversion can replace them.

## Build validation in CI

The [main workflow](../.github/workflows/pythonapp.yml) runs Linux source tests and
builds/smoke-tests the Windows executable. Canonical build tags are created only after
both jobs succeed. Changes to the dependency files or packaging must continue to pass
both paths.
