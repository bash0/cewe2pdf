"""Frozen dependencies of the converter's optional video QR rendering."""

from PyInstaller.utils.hooks import collect_submodules

# Importing the QR widget initialises ReportLab's whole barcode registry.
# widgets.py builds imports with exec(), so static analysis misses modules
# such as code128. Keep this converter-owned rule here: both the converter
# and applications embedding it register this hook directory in their specs.
hiddenimports = collect_submodules('reportlab.graphics.barcode')
