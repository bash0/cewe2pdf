import logging
import os

from fontTools import ttLib
from reportlab.lib.fonts import tt2ps
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

from conversion.ceweInfo import CeweInfo
from conversion.conversionState import ConversionState
from infrastructure.configUtils import getConfigurationBool
from infrastructure.extraLoggers import mustsee, configlogger
from .otf import getTtfsFromOtfs
from infrastructure.pathutils import (localfont_dir, systemfont_dirs,
                                      findFileInDirs, findFilesInDir)
from fonts.font_suggestions import FontSuggestionProvider


def addAdditionalFontsFromFile(configFontFileName, ttfFiles, fontDirs):
    """Add usable font files and directories listed in ``additional_fonts.txt``.

    A bad user-supplied entry is not fatal: report it and continue processing
    the remaining definitions.  Keeping this small operation separate makes
    that important behaviour directly testable without converting an album.
    """
    with open(configFontFileName, 'r') as fp: # pylint: disable=unspecified-encoding
        for line in fp:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            if ' = ' in line:
                # Old "font name = /path/to/file" format.
                path = os.path.expandvars(line.split(' = ', 1)[1])
            else:
                path = os.path.expandvars(line)

            if not os.path.exists(path):
                configlogger.error(f'Custom additional font file does not exist: {path}')
            elif os.path.isdir(path):
                fontDirs.append(path)
            else:
                ttfFiles.append(path)


def findAndRegisterFonts(configSection, appDataDir, albumBaseFolder, cewe_folder,
                         state: ConversionState): # pylint: disable=too-many-statements
    """Register usable font faces and families for this album with ReportLab.

    Return the mapping from registered face names to files. Explicit family
    definitions in the INI take precedence over families inferred from files.
    """
    ttfFiles: list[str] = []
    fontDirs = []
    recursiveFontDirs = []
    fontsToRegister: dict[str, str] = {}
    familiesToRegister: dict[str, dict[str, str | None]] = {}

    if cewe_folder:
        fontDirs.append(CeweInfo.getCeweFontsFolder(cewe_folder))

    # If a user has installed fonts locally on his machine, then we look there as well.
    # This behaviour can be inhibited with the presence of an environment variable to
    # make the local run more like what will happen when it is run by the GitHub check-in
    # workflow.
    if os.getenv("IGNORELOCALFONTS") is None:
        localFontFolder = localfont_dir()
        if os.path.exists(localFontFolder):
            fontDirs.append(str(localFontFolder))

    if getConfigurationBool(configSection, 'loadSystemFonts', False):
        configuredSystemFontDirs = [str(fontDirectory) for fontDirectory in systemfont_dirs()
                                    if os.path.exists(fontDirectory)]
        fontDirs.extend(configuredSystemFontDirs)
        # Linux and macOS commonly arrange fonts in subdirectories. Windows
        # keeps usable fonts directly in its Fonts folder, and recursion can
        # encounter stale deleted-font data below it.
        if os.name != 'nt':
            recursiveFontDirs.extend(configuredSystemFontDirs)

    try:
        searchlocations = (albumBaseFolder, os.path.curdir, os.path.dirname(os.path.realpath(__file__)))
        configFontFileName = findFileInDirs('additional_fonts.txt', searchlocations)
        mustsee.info(f'Using additional font definitions from: {configFontFileName}')
        addAdditionalFontsFromFile(configFontFileName, ttfFiles, fontDirs)
    except ValueError: # noqa: E722. This is a locally thrown exception
        mustsee.info(f'No additional_fonts.txt found in {searchlocations}')
    except: # noqa: E722 # pylint: disable=bare-except
        configlogger.error('Cannot read additional fonts from {configFontFileName}')
        configlogger.error('Content example:')
        configlogger.error('/tmp/vera.ttf')

    addTtfFilesFromFontdirs(ttfFiles, fontDirs, appDataDir, recursiveFontDirs)

    buildFontsToRegisterFromTtfFiles(ttfFiles, fontsToRegister, familiesToRegister)

    logging.info(f"Found {len(fontsToRegister)} fonts; registering them")
    # Iterate over a copy of the names so failed registrations can be removed safely.
    for curFontName in list(fontsToRegister):
        try:
            pdfmetrics.registerFont(TTFont(curFontName, fontsToRegister[curFontName]))
            configlogger.info(f"Registered '{curFontName}' from '{fontsToRegister[curFontName]}'")
        except: # noqa: E722 # pylint: disable=bare-except
            configlogger.error(f"Failed to register font '{curFontName}' (from {fontsToRegister[curFontName]})")
            del fontsToRegister[curFontName]    # remove this item from the font list, so it won't be used later and cause problems.

    # The reportlab manual says:
    #  Before using the TT Fonts in Platypus we should add a mapping from the family name to the individual font
    #  names that describe the behaviour under the <b> and <i> attributes.
    #  from reportlab.pdfbase.pdfmetrics import registerFontFamily
    #  registerFontFamily('Vera',normal='Vera',bold='VeraBd',italic='VeraIt',boldItalic='VeraBI')
    # So now we've registered the fonts, making them known to the pdf system. Now for the font families...
    #  FIRST we register families explicitly defined in the .ini configuration, because they are
    #  potentially providing correct definitions for families which are not correctly identified by
    #  the normal heuristic family setup above  - the "fixed" FranklinGothic being a good example:
    #   fontFamilies =
    #      FranklinGothic,FranklinGothic,FranklinGothic Medium,Franklin Gothic Book Italic,FranklinGothic Medium Italic
    explicitlyRegisteredFamilies: dict[str, dict[str, str | None]] = {}
    explicitlyRegisteredFamilyNames = getExplicitlyRegisteredFamilyNames(
        configSection, fontsToRegister, explicitlyRegisteredFamilies)

    # Now we can register the families we have "observed" and built up as we read the font files,
    #  but ignoring any family name which was registered explicitly from configuration
    registerFontFamilies(familiesToRegister, explicitlyRegisteredFamilyNames)

    # Collect the final registered family mappings for optional suggestions.
    suggestionFontFamilies = dict(explicitlyRegisteredFamilies)
    for familyName, fontFamily in familiesToRegister.items():
        if familyName not in explicitlyRegisteredFamilyNames:
            suggestionFontFamilies[familyName] = {
                style: face
                for style, face in fontFamily.items()
                if face in fontsToRegister
            }
    
    # Enable optional font suggestions for unsupported characters.
    state.font_suggestion_provider = FontSuggestionProvider(
        fontsToRegister,
        suggestionFontFamilies,
        state
    )

    loadMissingFontSubstitutions(configSection, fontsToRegister, state)

    logging.info("Ended font registration")

    return fontsToRegister # pass back a list of all the available fonts


def buildFontsToRegisterFromTtfFiles(ttfFiles, fontList, fontFamilyList):
    """Build two lookups from the names stored inside the font files.

    CEWE specifies a family and style. fontFamilyList resolves that pair to
    a face name, and fontList maps the face name to the file ReportLab needs.
    Both dictionaries are filled in place before registration.
    """
    if len(ttfFiles) > 0:
        redefinedCount = 0
        ttfFiles = list(dict.fromkeys(ttfFiles)) # remove duplicates
        for ttfFile in ttfFiles:
            font = ttLib.TTFont(ttfFile)

            # See https://learn.microsoft.com/en-us/typography/opentype/spec/name#name-ids
            # The dp4 fontviewer shows the contents of ttf files https://us.fontviewer.de/
            fontFamily = font['name'].getDebugName(1) # eg Arial
            fontSubFamily = font['name'].getDebugName(2) # eg Regular, Bold, Bold Italic
            fontFullName = font['name'].getDebugName(4) # eg usually a combo of 1 and 2
            if fontFamily is None:
                configlogger.warning(f'Could not get family (name) of font: {ttfFile}')
                continue
            if fontSubFamily is None:
                configlogger.warning(f'Could not get subfamily of font: {ttfFile}')
                continue
            if fontFullName is None:
                configlogger.warning(f'Could not get full font name: {ttfFile}')
                continue

            # The "font" a user selects in CEWE is a font family. The MCF stores
            # that family name, and the Bold and Italic buttons select a face.
            # To reproduce those choices in ReportLab we need two lookups:
            #   (1) family name -> up to four face names (regular, bold, italic, bold italic)
            #   (2) face name -> the TTF file that supplies that face
            #
            # We used to construct the face names ourselves. We now use each
            # font's official full name to connect the two lookups, with two
            # adjustments:
            #   * CEWE's FranklinGothic files for Regular, Medium and Medium Italic
            #     all give the same full name, FranklinGothic. Append the subfamily
            #     for Medium and Medium Italic so each file has its own entry.
            #   * For a regular face whose full name is the family name followed
            #     by " Regular", use the family name alone.
            if (fontFullName == fontFamily) and fontSubFamily not in ('Regular', 'Light', 'Roman'):
                # We have a non-"normal" subfamily where the full font name which is not different from the family name.
                # That may be a slightly dubious font definition, and it seems to cause us trouble. First, warn about it,
                # in case people have actually used these rather "special" fonts:
                configlogger.warning(f"fontFullName == fontFamily '{fontFullName}' for a non-regular subfamily '{fontSubFamily}'. A bit strange!")
                # Some of the special cases really are special and probably OK, but CEWE FranklinGothic
                # is a case in point where I think the definition is just wrong, and we can successfully
                # fix it, in combination with a manual FontFamilies defintion in the .ini file:
                if fontFamily == "FranklinGothic":
                    fontFullName = fontFamily + " " + fontSubFamily
                    configlogger.warning(f"  constructed fontFullName '{fontFullName}' for '{fontFamily}' '{fontSubFamily}'")

            if fontSubFamily == "Regular" and fontFullName == fontFamily + " Regular":
                configlogger.warning(f"Revised regular fontFullName '{fontFullName}' to '{fontFamily}'")
                fontFullName = fontFamily

            if fontFullName in fontList:
                configlogger.info(f"'{fontFullName}' redefined: the first definition '{fontList[fontFullName]}' is preferred over '{ttfFile}'")
                redefinedCount = redefinedCount + 1
            else:
                fontList[fontFullName] = ttfFile

            # first time we see a family we create an empty entry from that family to the R,B,I,BI font names
            if fontFamily not in fontFamilyList:
                fontFamilyList[fontFamily] = {
                    "normal": None,
                    "bold": None,
                    "italic": None,
                    "boldItalic": None
                }

            # then try some heuristics to guess which fonts in a potentially large font family can be
            # used to represent the more limited set of four fonts offered by cewe. We should perhaps
            # prefer a particular name (eg in case both Light and Regular exist) but for now the last
            # font in each weight wins
            if fontSubFamily in {"Regular", "Light", "Roman"}:
                fontFamilyList[fontFamily]["normal"] = fontFullName
            elif fontSubFamily in {"Bold", "Medium", "Heavy", "Xbold", "Demibold", "Demibold Roman"}:
                fontFamilyList[fontFamily]["bold"] = fontFullName
            elif fontSubFamily in {"Italic", "Light Italic", "Oblique"}:
                fontFamilyList[fontFamily]["italic"] = fontFullName
            elif fontSubFamily in {"Bold Italic", "Medium Italic", "BoldItalic", "Heavy Italic", "Bold Oblique", "Demibold Italic"}:
                fontFamilyList[fontFamily]["boldItalic"] = fontFullName
            else:
                configlogger.warning(f"Unhandled fontSubFamily '{fontSubFamily}', using fontFamily '{fontFamily}' as the regular font name")
                fontFamilyList[fontFamily]["normal"] = fontFamily
                fontList[fontFamily] = ttfFile

        if redefinedCount > 0:
            configlogger.warning(f"Multiple ttf files found for {redefinedCount} fonts, increase the cewe2pdf.config log level to see redefinitions")

def verifyFontNameConventions(m_familyname, normal=None, bold=None, italic=None, boldItalic=None):
    # It seems usual that the bold, italic and boldItalic fonts are named with the normal name
    # plus the words "bold", "italic", "bold italic". Let's verify that, because TextArt relies
    # on it! There are few exceptions, and they're probably not likely to occur in practice
    nonConventional = False
    if bold is not None:
        if bold.lower() != f"{normal.lower()} bold":
            nonConventional = True
    if italic is not None:
        if italic.lower() != f"{normal.lower()} italic":
            nonConventional = True
    if boldItalic is not None:
        if boldItalic.lower() != f"{normal.lower()} bold italic":
            nonConventional = True
    if nonConventional:
        configlogger.info(f"Unconventional font names in family '{m_familyname}': n='{normal}' b='{bold}' i='{italic}' bi='{boldItalic}'")

def getExplicitlyRegisteredFamilyNames(defaultConfigSection, fontList, registeredFamilies=None):
    """Register valid INI families and return their names so automatic discovery leaves them alone."""
    if defaultConfigSection is None:
        return []
    explicitFamilyNames = []
    ff = defaultConfigSection.get('FontFamilies', '').splitlines()
    explicitFontFamilies = filter(lambda bg: (len(bg) != 0), ff)
    for explicitFontFamily in explicitFontFamilies:
        members = explicitFontFamily.split(",")
        if len(members) == 5:
            m_familyname = members[0].strip()
            m_n = members[1].strip()
            m_b = members[2].strip()
            m_i = members[3].strip()
            m_bi = members[4].strip()
            # using font names here which are not already registered as fonts will cause crashes
            # later, so check for that before registering the family
            fontsOk = True
            msg = ""
            for fontToCheck in (m_n, m_b, m_i, m_bi):
                if fontToCheck not in fontList:
                    if fontsOk:
                        msg = f"Configured font family {m_familyname} ignored because of unregistered fonts: "
                    msg += f"{fontToCheck} "
                    fontsOk = False
            if not fontsOk:
                configlogger.error(msg)
            else:
                pdfmetrics.registerFontFamily(m_familyname, normal=m_n, bold=m_b, italic=m_i, boldItalic=m_bi)
                explicitFamilyNames.append(m_familyname)
                configlogger.warning(f"Using configured font family '{m_familyname}': '{m_n}','{m_b}','{m_i}','{m_bi}'")
                verifyFontNameConventions(m_familyname, normal=m_n, bold=m_b, italic=m_i, boldItalic=m_bi)
                if registeredFamilies is not None:
                    registeredFamilies[m_familyname] = {
                        'normal': m_n,
                        'bold': m_b,
                        'italic': m_i,
                        'boldItalic': m_bi
                    }
        else:
            configlogger.error(f'Invalid FontFamilies line ignored (!= 5 comma-separated strings): {explicitFontFamily}')
    return explicitFamilyNames


def addTtfFilesFromFontdirs(ttfFiles, fontDirs, appDataDir, recursiveFontDirs=()):
    if len(fontDirs) > 0:
        mustsee.info(f'Scanning for ttf/otf files in {str(fontDirs)}')
        for fontDir in fontDirs:
            # this is what we really want to do to find extra ttf files:
            #   ttfextras = glob.glob(os.path.join(fontDir, '*.ttf'))
            # but case sensitivity is a problem which will kick in - at least - when executing
            # a Linux subsystem on a Windows machine and file system. So we use a case insensitive
            # alternative [until Python 3.12 when glob itself offers case insensitivity] Ref the
            # discussion at https://stackoverflow.com/questions/8151300/ignore-case-in-glob-on-linux
            ttfextras = findFilesInDir(fontDir, '*.ttf', walk_structure=fontDir in recursiveFontDirs)
            # Recursion is reserved for configured shared system folders on
            # Linux and macOS. Ordinary additional-font folders retain the
            # historical one-folder scan, which is safer on Windows.
            ttfFiles.extend(sorted(ttfextras))

            # CEWE deliver some fonts as otf, which we cannot use witout first converting to ttf
            #   see https://github.com/bash0/cewe2pdf/issues/133
            otfFiles = findFilesInDir(fontDir, '*.otf', walk_structure=fontDir in recursiveFontDirs)
            if len(otfFiles) > 0:
                ttfsFromOtfs = getTtfsFromOtfs(otfFiles,appDataDir)
                ttfFiles.extend(sorted(ttfsFromOtfs))


def registerFontFamilies(fontFamilies, explicitlyRegisteredFamilyNames):
    if len(fontFamilies) > 0:
        for familyName, fontFamily in fontFamilies.items():
            if fontFamily['normal'] is None:
                if fontFamily['italic'] is not None:
                    alternateNormal = 'italic'
                elif fontFamily['bold'] is not None:
                    alternateNormal = 'bold'
                elif fontFamily['boldItalic'] is not None:
                    alternateNormal = 'boldItalic'
                else:
                    alternateNormal = ''
                    configlogger.error(f"Font family '{familyName}' has no normal font and no alternate. The font will not be available")
                if alternateNormal:
                    fontFamily['normal'] = fontFamily[alternateNormal]
                    configlogger.warning(f"Font family '{familyName}' has no normal font, chosen {fontFamily['normal']} from {alternateNormal}")
            for key, value in dict(fontFamily).items(): # looping through normal, bold, italic, bold italic
                if value is None:
                    del fontFamily[key]
            if familyName not in explicitlyRegisteredFamilyNames:
                pdfmetrics.registerFontFamily(familyName, **fontFamily)
                configlogger.info(f"Registered fontfamily '{familyName}': {fontFamily}")
                verifyFontNameConventions(familyName, **fontFamily)
            else:
                configlogger.info(f"Font family '{familyName}' was already registered from configuration file")


# if a font is missing when we need it then we'll try to find an
# alternative from this table
DEFAULT_MISSING_FONT_SUBSTITUTIONS = {
    "Arial": "Liberation Sans Narrow",
    "Arial Narrow": "Liberation Sans Narrow",
    "Arial Rounded MT Bold": "Poppins",
    "Bodoni": "EB Garamond",
    "Calibri": "Liberation Sans Narrow",
    "CalligraphScript": "Dancing Script",
    "CEWE Head": "Liberation Sans",
    "FranklinGothic": "Archivo Narrow",
    "Pecita": "Dancing Script",
    "Stafford": "Liberation Sans Narrow",
    "Balloon Caps": "Liberation Sans Narrow",
    # Crafty Girls
    # Function
    # Harlow Solid Italic
    # Segoe UI Symbol
    }

def loadMissingFontSubstitutions(configSection, availableFonts, state: ConversionState):
    """Build this conversion's missing-font substitution table.

    The defaults remain constants in this module, but the editable mapping and
    the record of warnings both belong to ConversionState.  That avoids a
    previous album's INI settings leaking into a later album conversion.
    """
    # The historical defaults name fonts supplied by the CEWE installation
    # and by our test resources.  They are useful only when that replacement
    # was successfully registered.  In a standalone installation they may be
    # absent, in which case getMissingFontSubstitute deliberately falls back
    # to ReportLab's built-in Helvetica instead of returning an unusable name.
    # availableFonts contains faces registered from font files.  ReportLab's
    # PDF base fonts need no registration, but are also valid replacements.
    usableReplacementFonts = set(availableFonts).union(pdfmetrics.standardFonts)
    state.missing_font_substitutions = {
        originalfont: replacement
        for originalfont, replacement in DEFAULT_MISSING_FONT_SUBSTITUTIONS.items()
        if replacement in usableReplacementFonts
    }
    if configSection is None:
        return
    # build the known missing font substitutions table
    fs = configSection.get('missingFontSubstitutions', '').splitlines()  # newline separated list of fontname: fontname pairs
    ffs = list(filter(lambda fnp: (len(fnp) != 0), fs)) # filter out empty entries
    f2fs = tuple(map(lambda fnp: os.path.expandvars(fnp), ffs)) # expand environment vars pylint: disable=unnecessary-lambda
    for fnp in f2fs:
        definition = fnp.split(':')
        if len(definition) == 2:
            originalfont = definition[0].strip()
            newfont = definition[1].strip()
            if originalfont == '' and newfont == '':
                state.missing_font_substitutions = {}
            else:
                if originalfont != '' and newfont != '':
                    if newfont not in usableReplacementFonts:
                        configlogger.error(f"Font substitution with '{newfont}' ignored, that font has not been found")
                        continue
                    state.missing_font_substitutions[originalfont] = newfont
                else:
                    configlogger.error(f"Invalid font substitution '{originalfont}' : '{newfont}' ignored")
                    continue


def getMissingFontSubstitute(family, state: ConversionState):
    if family in state.missing_font_substitutions: # IMO this is clearest so pylint: disable=consider-using-get
        bodyfont = state.missing_font_substitutions[family]
    else:
        bodyfont = 'Helvetica'
        # reportlabs actually offers Helvetica, which is a bit strange since it is a proprietary font.
    return bodyfont


def noteFontSubstitution(family, replacement, state: ConversionState):
    fontSubstitutionPair = family + "/" + replacement
    fontSubsNotedAlready = fontSubstitutionPair in state.noted_font_substitutions
    if not fontSubsNotedAlready:
        state.noted_font_substitutions.add(fontSubstitutionPair)
    if logging.root.isEnabledFor(logging.DEBUG):
        # At DEBUG level we log all font substitutions, making it easier to find them in the mcf
        logging.debug(f"Using font family = '{replacement}' (wanted {family})")
        return
    # At other logging levels we simply log the first font substitution
    if not fontSubsNotedAlready:
        logging.warning(f"Using font family = '{replacement}' (wanted {family})")


def getAvailableFont(family, pdf, additional_fonts, state: ConversionState):
    reportlabFonts = pdf.getAvailableFonts()
    if family in reportlabFonts or family in additional_fonts:
        return family

    # CEWE names families, whereas the available-font lists contain faces.
    # A family with only an italic/bold face still has a usable normal mapping
    # from registerFontFamilies. Resolve it before declaring the font missing.
    try:
        normalFace = tt2ps(family, 0, 0)
    except ValueError:
        normalFace = None
    # ReportLab keeps family mappings across conversions; accept this alias
    # only when its face was loaded for the current album.
    if normalFace in additional_fonts:
        return normalFace

    bodyfont = getMissingFontSubstitute(family, state)
    noteFontSubstitution(family, bodyfont, state)
    return bodyfont
