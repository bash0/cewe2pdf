"""Tests for conversion setup when no CEWE installation is available."""

import configparser
import os
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

# Bootstrap the project root so this test can also run directly.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from conversion.conversionSetup import prepareConversion
from conversion.conversionState import ConversionState
from infrastructure.extraLoggers import configlogger
from fonts.manager import getMissingFontSubstitute, loadMissingFontSubstitutions


def test_prepareConversionWithoutCeweConfiguration():
    """A self-contained MCF can be prepared without CEWE configuration.

    Font registration is outside the scope of this setup test, and is mocked
    so the assertion does not depend on the fonts installed on the host.
    """
    sourceMcf = PROJECT_ROOT / 'tests' / 'testEmptyPageOne' / 'test_emptyPageOne.mcf'

    with TemporaryDirectory() as temporaryDirectory:
        temporaryPath = Path(temporaryDirectory)
        albumMcf = temporaryPath / sourceMcf.name
        shutil.copy2(sourceMcf, albumMcf)
        originalCwd = Path.cwd()
        try:
            # The temporary folder contains neither configuration format.
            # Changing cwd prevents the repository sample INI participating.
            os.chdir(temporaryPath)
            with patch('conversion.conversionSetup.findAndRegisterFonts', return_value={}):
                setup = prepareConversion(str(albumMcf), None, None, ConversionState())
        finally:
            os.chdir(originalCwd)

    assert setup.key_account_folder is None
    assert setup.background_locations == ()
    assert setup.clipart_files == {}
    assert setup.clipart_paths == ()
    assert setup.passepartout_folders == ()
    assert setup.pdf_title == 'test_emptyPageOne'
    assert setup.pdf_author == ''
    assert not setup.geo_links_enabled


def test_pdfMetadataComesFromDedicatedIniSection():
    """Title and author are optional document properties, not CEWE settings."""
    sourceMcf = PROJECT_ROOT / 'tests' / 'testEmptyPageOne' / 'test_emptyPageOne.mcf'

    with TemporaryDirectory() as temporaryDirectory:
        temporaryPath = Path(temporaryDirectory)
        albumMcf = temporaryPath / sourceMcf.name
        shutil.copy2(sourceMcf, albumMcf)
        (temporaryPath / 'cewe2pdf.ini').write_text(
            '[PDF_METADATA]\ntitle = A readable album title\nauthor = Pete\n',
            encoding='utf-8')
        originalCwd = Path.cwd()
        try:
            os.chdir(temporaryPath)
            with patch('conversion.conversionSetup.findAndRegisterFonts', return_value={}):
                setup = prepareConversion(str(albumMcf), None, None, ConversionState())
        finally:
            os.chdir(originalCwd)

    assert setup.pdf_title == 'A readable album title'
    assert setup.pdf_author == 'Pete'


def test_albumSetupDoesNotLoadCalendarResources():
    """Calendar resources are only useful after calendar structure is detected."""
    sourceMcf = PROJECT_ROOT / 'tests' / 'testEmptyPageOne' / 'test_emptyPageOne.mcf'

    with TemporaryDirectory() as temporaryDirectory:
        temporaryPath = Path(temporaryDirectory)
        albumMcf = temporaryPath / sourceMcf.name
        shutil.copy2(sourceMcf, albumMcf)
        originalCwd = Path.cwd()
        try:
            os.chdir(temporaryPath)
            with patch('conversion.conversionSetup.findAndRegisterFonts', return_value={}), \
                    patch('conversion.conversionSetup.loadCalendarSchemas') as schemas, \
                    patch('conversion.conversionSetup.loadCalendarLayouts') as layouts, \
                    patch('conversion.conversionSetup.loadCalendarEntries') as entries, \
                    patch('conversion.conversionSetup.loadCalendarNames') as names:
                prepareConversion(str(albumMcf), None, None, ConversionState())
        finally:
            os.chdir(originalCwd)

    schemas.assert_not_called()
    layouts.assert_not_called()
    entries.assert_not_called()
    names.assert_not_called()


def test_automaticWindowsSetupEnablesSystemFontsWithoutCewe():
    """Explorer mode must need neither an INI file nor an installed CEWE app."""
    sourceMcf = PROJECT_ROOT / 'tests' / 'testEmptyPageOne' / 'test_emptyPageOne.mcf'

    with TemporaryDirectory() as temporaryDirectory:
        temporaryPath = Path(temporaryDirectory)
        albumMcf = temporaryPath / sourceMcf.name
        shutil.copy2(sourceMcf, albumMcf)
        originalCwd = Path.cwd()
        try:
            os.chdir(temporaryPath)
            with patch('conversion.conversionSetup.findInstalledCeweFolder', return_value=None), \
                    patch('conversion.conversionSetup.findAndRegisterFonts', return_value={}):
                setup = prepareConversion(
                    str(albumMcf), None, None, ConversionState(), automaticWindows=True)
        finally:
            os.chdir(originalCwd)

    assert setup.default_config_section.getboolean('loadSystemFonts')
    assert setup.key_account_folder is None


def test_automaticWindowsSetupIgnoresInvalidConfiguredCeweFolder():
    """Explorer mode falls back to discovery after a stale album INI path."""
    sourceMcf = PROJECT_ROOT / 'tests' / 'testEmptyPageOne' / 'test_emptyPageOne.mcf'

    with TemporaryDirectory() as temporaryDirectory:
        temporaryPath = Path(temporaryDirectory)
        albumMcf = temporaryPath / sourceMcf.name
        shutil.copy2(sourceMcf, albumMcf)
        (temporaryPath / 'cewe2pdf.ini').write_text(
            '[DEFAULT]\ncewe_folder = tests/\n', encoding='utf-8')
        originalCwd = Path.cwd()
        try:
            os.chdir(temporaryPath)
            with patch('conversion.conversionSetup.findInstalledCeweFolder', return_value=None) as discover, \
                    patch('conversion.conversionSetup.findAndRegisterFonts', return_value={}):
                setup = prepareConversion(
                    str(albumMcf), None, None, ConversionState(), automaticWindows=True)
        finally:
            os.chdir(originalCwd)

    discover.assert_called_once_with()
    assert setup.key_account_folder is None


def test_legacyCeweFolderFileIsIgnored():
    """The retired cewe_folder.txt file must not silently override an INI."""
    sourceMcf = PROJECT_ROOT / 'tests' / 'testEmptyPageOne' / 'test_emptyPageOne.mcf'

    with TemporaryDirectory() as temporaryDirectory:
        temporaryPath = Path(temporaryDirectory)
        albumMcf = temporaryPath / sourceMcf.name
        shutil.copy2(sourceMcf, albumMcf)
        (temporaryPath / 'cewe_folder.txt').write_text(
            r'C:\This legacy path must never be read', encoding='utf-8')
        originalCwd = Path.cwd()
        try:
            os.chdir(temporaryPath)
            with patch('conversion.conversionSetup.findAndRegisterFonts', return_value={}), \
                    patch('conversion.conversionSetup.logging.warning') as warning:
                setup = prepareConversion(str(albumMcf), None, None, ConversionState())
        finally:
            os.chdir(originalCwd)

    assert setup.key_account_folder is None
    assert any(
        'Ignoring legacy CEWE configuration file' in call.args[0]
        for call in warning.call_args_list)


def test_defaultFontSubstitutionsNeedAvailableReplacementFonts():
    """Standalone mode falls back to Helvetica, not an absent test font."""
    state = ConversionState()

    loadMissingFontSubstitutions(None, {}, state)

    assert 'CEWE Head' not in state.missing_font_substitutions
    assert getMissingFontSubstitute('CEWE Head', state) == 'Helvetica'


def test_configuredFontSubstitutionCanUseReportLabBaseFont():
    """An INI mapping may target a ReportLab font needing no file registration."""
    configuration = configparser.ConfigParser()
    configuration['DEFAULT'] = {
        'missingFontSubstitutions': 'Courier PS: Courier\nTimes New Roman: Times-Roman'
    }
    state = ConversionState()

    loadMissingFontSubstitutions(configuration['DEFAULT'], {}, state)

    assert getMissingFontSubstitute('Courier PS', state) == 'Courier'
    assert getMissingFontSubstitute('Times New Roman', state) == 'Times-Roman'


def test_configuredFontSubstitutionStillRejectsUnavailableReplacement():
    """A configured replacement must be a registered or ReportLab base font."""
    configuration = configparser.ConfigParser()
    configuration['DEFAULT'] = {
        'missingFontSubstitutions': 'Courier PS: A Font That Does Not Exist'
    }
    state = ConversionState()

    with patch.object(configlogger, 'error') as logError:
        loadMissingFontSubstitutions(configuration['DEFAULT'], {}, state)

    assert 'Courier PS' not in state.missing_font_substitutions
    logError.assert_called_once_with(
        "Font substitution with 'A Font That Does Not Exist' ignored, that font has not been found")
