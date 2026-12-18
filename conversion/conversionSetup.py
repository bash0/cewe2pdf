"""Prepare the input, configuration, and rendering resources for one conversion."""

# This module deliberately gathers the many resources required for one
# conversion into one named result.  Splitting the preparation function or its
# dataclass purely to satisfy Pylint's default size limits would obscure that
# relationship.  Broad catches are also intentional: the legacy configuration
# file is optional, and malformed album input needs a user-facing error.
# pylint: disable=bare-except,broad-exception-caught,too-many-instance-attributes,too-many-locals,too-many-statements

import configparser
import logging
import os
import os.path
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lxml import etree

from conversion.ceweInfo import CeweInfo, ProductInfo, PdfProductStyle
from conversion.conversionState import ConversionState
from conversion.errors import ConversionError
from conversion.mcfAudit import auditMcfContent, reportMcfFindings
from calendars.entries import CalendarEntries, loadCalendarEntries
from calendars.names import CalendarNames, loadCalendarNames
from calendars.layouts import (CalendarLayouts, applyCalendarLayoutSubstitutions,
                               loadCalendarLayouts)
from calendars.schemas import (CalendarSchemas, applyCalendarSchemaSubstitutions,
                               loadCalendarSchemas)
from clipart.catalog import readClipArtConfigXML
from infrastructure.configUtils import (getConfigurationBool, getConfigurationFloat,
                                        getConfigurationInt)
from infrastructure.extraLoggers import mustsee
from fonts.manager import findAndRegisterFonts
from fonts.line_scales import LineScales
from mcfx import unpackMcfx
from infrastructure.windowsIntegration import findInstalledCeweFolder
from images.utils import DEFAULT_GEO_LINK_URL_TEMPLATE
from images.qrcodes import loadQrCodeLinks, loadVideoOriginalNames


@dataclass
class ConversionSetup:
    """Input and read-only resources resolved before the PDF canvas is created.

    Values here describe the album and its configured rendering environment.
    Data discovered while rendering belongs in :class:`ConversionState`
    instead, so it is clear which values are safe to share with all pages.
    """

    key_account_folder: str | None  # Account-specific CEWE data directory when one can be determined.

    configuration: configparser.ConfigParser            # Merged current-directory and album INI configuration.
    default_config_section: Any             # The DEFAULT INI section, passed to renderers needing an individual setting.

    background_locations: tuple[str, ...]   # Ordered directories searched for CEWE page-background images.
    clipart_files: dict[int, str]           # Extra clipart ID-to-file mappings configured in the INI file.
    clipart_paths: tuple[str, ...]          # Clipart XML/resource search paths resolved from the CEWE installation.
    passepartout_folders: tuple[str, ...]   # Ordered directories searched when building the passepartout index.
    calendar_schemas: CalendarSchemas        # Named calendar cell styles loaded from CEWE or minimal test resources.
    calendar_layouts: CalendarLayouts        # Named calendar cell layouts loaded from CEWE or minimal test resources.
    calendar_entries: CalendarEntries        # Localised holiday and observance definitions loaded from CEWE resources.
    calendar_names: CalendarNames            # Localised month, weekday, and week-heading labels loaded from CEWE resources.
    calendar_event_image_folders: tuple[str, ...]  # Portable fallback folders for personal-event thumbnails.

    mcf_xml_name: str           # Actual XML file to parse: the source MCF, or data.mcf unpacked from MCFX.
    mcf_base_folder: str        # Folder containing mcf_xml_name, used to resolve album image references.
    unpacked_folder: str | None # TemporaryDirectory returned when an MCFX archive was unpacked; otherwise None.
    album_base_folder: str      # Original album location, used to find its optional configuration file.

    fotobook: Any       # Root <fotobook> XML element used by the page-processing stage.
    product_style: PdfProductStyle  # Rendering style derived once from the MCF structure.
    album_title: str    # Human-readable album name used in generated album content and as the PDF-title fallback.
    pdf_title: str      # PDF title from [PDF_METADATA], or album_title when it is not configured.
    pdf_author: str     # Optional PDF author from [PDF_METADATA].
    geo_links_enabled: bool  # Whether EXIF GPS locations become invisible map links over photographs.
    geo_link_hotspot_size_mm: float  # Size of the top-left geolocation hotspot in millimetres.
    geo_link_url_template: str  # ``str.format`` template receiving latitude and longitude.
    qr_code_links: dict[str, str]  # Configured video URLs resolved to stored video basenames.
    qr_video_names: dict[str, str]  # Original video locations for user-facing diagnostics.

    available_fonts: Any        # Font faces successfully registered with ReportLab for this conversion.
    line_scales: LineScales     # Default and per-font line-spacing rules read from the INI configuration.

    image_resolution: int       # Target DPI for ordinary images.
    background_resolution: int  # Target DPI for page-background images.


def loadMissingCharacterRules(configuration, state):
    """Load font-specific missing-character replacements and font overrides."""

    if not configuration.has_section('MissingCharacterHandling'):
        return

    section = configuration['MissingCharacterHandling']

    state.show_all_unsupported_characters = section.getboolean(
        'ShowAllUnsupportedCharacters', fallback=True)

    def parseCharacterCode(characterCode):
        characterCode = characterCode.strip()

        if characterCode.upper().startswith('U+'):
            try:
                codePoint = int(characterCode[2:], 16)
            except ValueError:
                raise ValueError('Invalid Unicode character code')

            if (codePoint > 0x10FFFF
                    or 0xD800 <= codePoint <= 0xDFFF):
                raise ValueError('Invalid Unicode character code')

            return chr(codePoint)

        if len(characterCode) != 1:
            raise ValueError(
                'Expected U+XXXX notation or a single character')

        return characterCode


    def parseRules(optionName, isFontOverride=False):
        """Resolve one INI rule set by source font family and Unicode character."""
        rules: dict[tuple[str, str], str | tuple[str, str]] = {}
        invalidKeys = set()

        rawRules = section.get(optionName, fallback='', raw=True)

        for lineNumber, line in enumerate(rawRules.splitlines(), start=1):
            line = line.strip()

            if not line or line.startswith('#'):
                continue

            key = None

            try:
                left, right = line.split('=', 1)
                fontFamily, characterCode = left.rsplit(',', 1)

                fontFamily = fontFamily.strip()
                character = parseCharacterCode(characterCode)

                if not fontFamily:
                    raise ValueError('Missing font family')

                if isFontOverride:
                    targetFont = right.strip()
                    targetCharacter = character

                    if ',' in right:
                        targetFont, characterCode = right.rsplit(',', 1)
                        targetFont = targetFont.strip()
                        targetCharacter = parseCharacterCode(characterCode)

                    if not targetFont:
                        raise ValueError('Missing target font family')

                    value = (targetFont, targetCharacter)
                else:
                    value = right.strip()

                    if not value:
                        raise ValueError('Missing replacement value')

                key = (fontFamily, character)

                # Conflicting entries disable the rule. Remember the key after
                # removing the first entry so a third cannot reinstate it.
                if key in rules or key in invalidKeys:
                    rules.pop(key, None)
                    invalidKeys.add(key)

                    logging.warning(
                        "Ignoring duplicate %s rule for font '%s', "
                        "character U+%04X",
                        optionName, fontFamily, ord(character))
                    continue

                rules[key] = value

            except ValueError as error:
                if key is not None:
                    rules.pop(key, None)
                    invalidKeys.add(key)

                logging.warning(
                    "Ignoring invalid %s rule on line %d: '%s' (%s)",
                    optionName, lineNumber, line, error)

        return rules

    replacements = parseRules('Replacements')
    fontOverrides = parseRules('FontOverrides', isFontOverride=True)

    # A font/character pair cannot use both mechanisms.
    conflicts = replacements.keys() & fontOverrides.keys()

    for fontFamily, character in conflicts:
        logging.warning(
            "Conflicting missing-character rules for font '%s', "
            "character U+%04X. Ignoring both rules.",
            fontFamily, ord(character))

        del replacements[(fontFamily, character)]
        del fontOverrides[(fontFamily, character)]

    state.character_replacements = replacements
    state.character_font_overrides = fontOverrides

 
def readConfigurationFiles(configuration, filenames):
    """Read configuration files, supporting UTF-8 and legacy Windows-1252."""

    filesRead = []

    for filename in filenames:
        try:
            configBytes = Path(filename).read_bytes()
        except OSError:
            # Match ConfigParser.read(): silently skip inaccessible files.
            continue

        try:
            configText = configBytes.decode('utf-8-sig')
            encoding = 'UTF-8'
        except UnicodeDecodeError:
            configText = configBytes.decode('cp1252')
            encoding = 'Windows-1252'

        configuration.read_string(configText, source=filename)
        filesRead.append(filename)

        logging.debug(
            "Read configuration file '%s' using %s",
            filename, encoding
        )

    return filesRead


def prepareConversion(albumname, mcfxTmpDir, appDataDir, state: ConversionState,
                      automaticWindows: bool = False) -> ConversionSetup: # noqa: C901
    """Read an album and resolve the configuration and resources it requires."""
    albumTitle, dummy = os.path.splitext(os.path.basename(albumname))

    # Check for the archive format introduced around CEWE 7.3.
    mcfxFormat = albumname.endswith('.mcfx')
    if mcfxFormat:
        albumPathObj = Path(albumname).resolve()
        unpackedFolder, mcfxmlname = unpackMcfx(albumPathObj, mcfxTmpDir)
    else:
        unpackedFolder = None
        mcfxmlname = albumname
    # The session must own extraction before parsing or resource setup can fail.
    state.unpacked_folder = unpackedFolder

    # The original album folder locates configuration; the MCF folder locates images.
    albumBaseFolder = str(Path(albumname).resolve().parent)
    mcfPathObj = Path(mcfxmlname).resolve()
    mcfBaseFolder = str(mcfPathObj.parent)

    # Read as binary so the XML parser retains the file's UTF-8 encoding.
    try:
        with open(mcfxmlname, 'rb') as mcffile:
            mcf = etree.parse(mcffile)
    except Exception as exception:
        invalidmsg = f'Cannot open mcf file {mcfxmlname}'
        if mcfxFormat:
            invalidmsg += f' (unpacked from {albumname})'
        raise ConversionError(f'{invalidmsg}: {exception}') from exception

    fotobook = mcf.getroot()
    CeweInfo.ensureAcceptableAlbumMcf(fotobook, albumname, mcfxmlname, mcfxFormat)
    productStyle = ProductInfo.pdfStyleFromMcf(fotobook)
    article = fotobook.find('articleConfig')
    normalPages = article.get('normalpages', '') if article is not None else ''
    albumPages = int(normalPages) if ProductInfo.isAlbumProduct(productStyle) and normalPages.isdecimal() else 0
    reportMcfFindings(auditMcfContent(fotobook), albumPages)

    clipartFiles = {}
    passepartoutFolders = tuple[str]()
    defaultConfigSection = None
    configuration = None
    ceweFolder = None
    keyAccountFolder = None
    backgroundLocations = tuple[str]()
    imageResolution = 150
    backgroundResolution = 150
    calendarSchemas = {}
    calendarLayouts = {}
    calendarEntries = {}
    calendarNames = {}
    calendarEventImageFolders = tuple[str, ...]()

    # Read the current-directory INI first and the album INI second, so the
    # album-specific values override the current-directory defaults. Neither
    # configuration source is required: without a CEWE installation we can
    # still render album-contained photos and ordinary text using local fonts.
    #
    # cewe_folder.txt was the original one-value configuration mechanism. Do
    # not read it: its implicit precedence made configuration hard to reason
    # about. Warn once per distinct file so an existing user can migrate it.
    # This module now lives in conversion/; the legacy program folder is still
    # its parent, alongside cewe2pdf.py, rather than the package directory.
    legacyConfigPaths = {
        os.path.abspath(os.path.join(folder, 'cewe_folder.txt'))
        for folder in (albumBaseFolder, os.path.curdir, str(Path(__file__).resolve().parent.parent))
    }
    for legacyConfigPath in legacyConfigPaths:
        if os.path.isfile(legacyConfigPath):
            logging.warning(
                f'Ignoring legacy CEWE configuration file: {legacyConfigPath}. '
                'Move its CEWE folder setting to cewe2pdf.ini.')

    logging.info('Trying cewe2pdf.ini from current directory and from the album directory.')
    configuration = configparser.ConfigParser()
    filesread = readConfigurationFiles(configuration,['cewe2pdf.ini',os.path.join(albumBaseFolder, 'cewe2pdf.ini')])
    defaultConfigSection = configuration['DEFAULT']
    metadataSection = (configuration['PDF_METADATA']
                       if configuration.has_section('PDF_METADATA') else None)
    geoLinksSection = (configuration['PDF_GEO_LINKS']
                       if configuration.has_section('PDF_GEO_LINKS') else None)
    
    loadMissingCharacterRules(configuration, state)

    if automaticWindows:
        # Explorer's context menu is designed for non-programmers: do not
        # require manual INI editing. Local system fonts are also useful in
        # this self-contained mode.
        defaultConfigSection['loadSystemFonts'] = 'True'
    if filesread:
        mustsee.info(f'Using configuration files, in order: {str(filesread)}')
    elif automaticWindows:
        # Explorer mode can discover CEWE from the MCF/MCFX association,
        # so the absence of an INI file is expected rather than a warning.
        mustsee.info(
            'No CEWE configuration found; trying automatic CEWE installation discovery.')
    else:
        mustsee.warning(
            'No CEWE configuration or installation found: continuing with local fonts and '
            'album-contained resources only. CEWE backgrounds, delivered clipart and '
            'passepartouts will be unavailable.')

    configuredCeweFolder = defaultConfigSection.get('cewe_folder', '').strip()
    # An album-side INI can explicitly identify the CEWE folder. In Explorer
    # mode a valid configured folder still wins: the album owner knows best.
    # If it is absent or no longer exists, try to discover the installed CEWE
    # application instead.
    if automaticWindows and (not configuredCeweFolder or
                             not os.path.isdir(configuredCeweFolder)):
        if configuredCeweFolder:
            logging.warning(
                f"Configured CEWE folder does not exist: {configuredCeweFolder}; "
                'trying automatic CEWE installation discovery instead.')
        configuredCeweFolder = findInstalledCeweFolder() or ''
        if configuredCeweFolder:
            mustsee.info(f'Automatically located CEWE folder: {configuredCeweFolder}')
        else:
            mustsee.warning(
                'Could not automatically locate the CEWE installation: '
                'continuing without CEWE resources.')
    if configuredCeweFolder:
        if os.path.isdir(configuredCeweFolder):
            ceweFolder = configuredCeweFolder
            CeweInfo.checkCeweFolder(ceweFolder)
            keyAccountNumber = CeweInfo.getKeyAccountNumber(ceweFolder, defaultConfigSection)
            CeweInfo.SetEnvironmentVariables(ceweFolder, keyAccountNumber)
            keyAccountFolder = CeweInfo.getKeyAccountDataFolder(keyAccountNumber, defaultConfigSection)
            backgroundLocations = CeweInfo.getBaseBackgroundLocations(ceweFolder, keyAccountFolder)
        else:
            logging.warning(
                f"Configured CEWE folder does not exist: {configuredCeweFolder}; "
                'continuing without CEWE resources.')
    else:
        logging.warning(
            "CEWE folder deliberately left unspecified: "
            'continuing without CEWE resources.')

    extraBackgroundFolders = defaultConfigSection.get('extraBackgroundFolders', '').splitlines()
    backgroundLocations += tuple(
        os.path.expandvars(folder) for folder in extraBackgroundFolders if folder)

    extraClipArts = defaultConfigSection.get('extraClipArts', '').splitlines()
    for extraClipArt in extraClipArts:
        if not extraClipArt:
            continue
        definition = os.path.expandvars(extraClipArt).split(',')
        if len(definition) == 2:
            clipartFiles[int(definition[0])] = definition[1].strip()

    configuredPassepartoutFolders = defaultConfigSection.get('passepartoutFolders', '').splitlines()
    if ceweFolder:
        configuredPassepartoutFolders.append(ceweFolder)
    passepartoutFolders = tuple(
        os.path.expandvars(folder) for folder in configuredPassepartoutFolders if folder)

    imageResolution = getConfigurationInt(defaultConfigSection, 'pdfImageResolution', '150', 100)
    backgroundResolution = getConfigurationInt(defaultConfigSection, 'pdfBackgroundResolution', '150', 100)

    mustsee.info(f'Using image resolution {imageResolution}, background resolution {backgroundResolution}')

    lineScales = LineScales(defaultConfigSection)
    if ceweFolder and keyAccountFolder is not None:
        passepartoutFolders += CeweInfo.getCewePassepartoutFolders(ceweFolder, keyAccountFolder)

    if productStyle == PdfProductStyle.Calendar:
        calendarSchemas = loadCalendarSchemas(ceweFolder)
        calendarLayouts = loadCalendarLayouts(ceweFolder)
        calendarEntries = loadCalendarEntries(ceweFolder)
        calendarNames = loadCalendarNames(ceweFolder)
    if productStyle == PdfProductStyle.Calendar and configuration.has_section('CALENDAR'):
        calendarSchemas = applyCalendarSchemaSubstitutions(
            calendarSchemas,
            configuration['CALENDAR'].get('schemaSubstitutions', ''))
        calendarLayouts = applyCalendarLayoutSubstitutions(
            calendarLayouts,
            configuration['CALENDAR'].get('layoutSubstitutions', ''))
        calendarEventImageFolders = tuple(
            str((mcfPathObj.parent / os.path.expandvars(folder.strip())).resolve())
            if not os.path.isabs(os.path.expandvars(folder.strip())) else
            os.path.expandvars(folder.strip())
            for folder in configuration['CALENDAR'].get(
                'calendarEventImageFolders', '').splitlines()
            if folder.strip())

    availableFonts = findAndRegisterFonts(defaultConfigSection, appDataDir, albumBaseFolder, ceweFolder, state)
    # Extra clipart file mappings work independently of the CEWE installation.
    # With no CEWE root this returns an empty delivered catalogue; a later
    # clipart lookup then uses its normal "not found" warning.
    clipartPaths = readClipArtConfigXML(ceweFolder, keyAccountFolder, clipartFiles)

    # An empty title would be less useful than the established filename-based
    # default.  Author deliberately remains empty unless the user supplies it.
    pdfTitle = metadataSection.get('title', '').strip() if metadataSection else ''
    pdfAuthor = metadataSection.get('author', '').strip() if metadataSection else ''
    geoLinksEnabled = getConfigurationBool(geoLinksSection, 'enabled', False)
    geoLinkHotspotSizeMm = (
        getConfigurationFloat(geoLinksSection, 'hotspotSizeMm', '10', 0.1)
        if geoLinksSection else 10.0)
    geoLinkUrlTemplate = (
        geoLinksSection.get('urlTemplate', DEFAULT_GEO_LINK_URL_TEMPLATE).strip()
        if geoLinksSection else DEFAULT_GEO_LINK_URL_TEMPLATE)
    try:
        if not geoLinkUrlTemplate:
            raise ValueError('empty template')
        geoLinkUrlTemplate.format(latitude='0', longitude='0')
    except (IndexError, KeyError, ValueError):
        logging.error(
            'Invalid [PDF_GEO_LINKS] urlTemplate; using the Google Maps default.')
        geoLinkUrlTemplate = DEFAULT_GEO_LINK_URL_TEMPLATE

    # Use names here rather than relying on ConversionSetup's declaration
    # order.  The dataclass is intentionally grouped for readability above,
    # and its fields should be freely rearrangeable without changing values.
    return ConversionSetup(
        key_account_folder=keyAccountFolder,
        configuration=configuration,
        default_config_section=defaultConfigSection,
        background_locations=backgroundLocations,
        clipart_files=clipartFiles,
        clipart_paths=clipartPaths,
        passepartout_folders=passepartoutFolders,
        calendar_schemas=calendarSchemas,
        calendar_layouts=calendarLayouts,
        calendar_entries=calendarEntries,
        calendar_names=calendarNames,
        calendar_event_image_folders=calendarEventImageFolders,
        mcf_xml_name=mcfxmlname,
        mcf_base_folder=mcfBaseFolder,
        unpacked_folder=unpackedFolder,
        album_base_folder=albumBaseFolder,
        fotobook=fotobook,
        product_style=productStyle,
        album_title=albumTitle,
        pdf_title=pdfTitle or albumTitle,
        pdf_author=pdfAuthor,
        geo_links_enabled=geoLinksEnabled,
        geo_link_hotspot_size_mm=geoLinkHotspotSizeMm,
        geo_link_url_template=geoLinkUrlTemplate,
        qr_code_links=loadQrCodeLinks(configuration, fotobook),
        qr_video_names=loadVideoOriginalNames(fotobook),
        available_fonts=availableFonts,
        line_scales=lineScales,
        image_resolution=imageResolution,
        background_resolution=backgroundResolution)
