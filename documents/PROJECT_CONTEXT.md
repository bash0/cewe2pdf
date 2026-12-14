# cewe2pdf implementation rationale

These notes explain why the converter makes certain choices. They complement the
[architecture guide](DEVELOPER_GUIDE.md), [user guide](../README.md), and
[test workflow](../tests/README.md); configuration values and procedures belong there.
Check current code and fixtures when revisiting a decision.

## Interpreting an undocumented format

CEWE product identifiers and XML names are useful clues, not a complete specification.
Use actual per-page geometry, structural tags, installed resource data, and controlled
editor examples. A small fixture varying one parameter at a time is more convincing
than a plausible interpretation of an attribute's name.

Installed CEWE resources are the main real-user scenario. Small, portable fixture
resources exist to exercise the same loading and rendering mechanisms in CI.
Do not let a synthetic test substitute become the specification for normal conversion.
When installed resources are absent, use ordinary missing-resource diagnostics rather
than threading a special no-CEWE mode through every renderer.

## Architecture choices

The [developer guide](DEVELOPER_GUIDE.md#conversion-model) defines ownership.
Separate setup, rendering settings, mutable conversion state, and indexing to prevent
state leaking between successive albums in one Python process. Indexing is optional
output state, so it is passed only to paths that need it.

Specialist packages keep page traversal recognizable while isolating complex features.
Empty package initializers avoid creating another public interface to maintain.
Image rendering remains close to page-area traversal; extraction and generic image
utilities have different responsibilities.

Repeated previews prepare fonts and resource locations once through `PreparedAlbum`,
then draw each XML snapshot through the same page pipeline used by batch conversion.
Retain resource catalogues and character maps, but give each request its own index,
failure records and temporary images. The prepared owner outlives page jobs so MCFX
media are not deleted between previews. Caller-provided canvases must be saved before
their rendering context releases temporary images. See the
[prepared interface](DEVELOPER_GUIDE.md#prepared-rendering-interface) for usage and limits.

Sequential rendering is deliberate. Parallel page conversion would require additional
font initialization, state coordination, merging, and log buffering without a
demonstrated benefit for typical album sizes. A GUI is a separate possible project,
not a prerequisite for converter changes.

Continuing after a page exception preserves useful output for inspection, but
must not report a successful conversion. The session saves a best-effort PDF,
skips final processing that assumes a complete page sequence, and raises a
structured error. Ordinary substitutions and optional-resource warnings retain
their existing policies. See the
[failure contract](DEVELOPER_GUIDE.md#conversion-failures) for caller and CLI behaviour.

## HTML text-highlight geometry

Browser-pasted rich text can retain span and paragraph `background-color` in
CEWE's HTML, although these formats are not all exposed by its editing controls.
Keep interpreting that HTML; absence of a matching CEWE toolbar control is not
evidence that the formatting cannot occur in an album.

ReportLab normally sizes span highlights from the nominal font size and leading,
and paragraph backgrounds from the whole flowable height. This leaves more
colour above the glyphs than the observed CEWE rendering. `texts/backgrounds.py`
uses the already-wrapped lines' font ascent/descent to bound the colour, while
`TextEffectsParagraph` keeps native text layout and horizontal highlight sizing.
Paragraph blocks keep their inter-line colour and trim only their outer edges.
The metric height receives extra space, split equally above and below,
through `HTML_HIGHLIGHT_HEIGHT_SCALE`. This is an empirical visual calibration
to keep colour clear of ascenders and descenders, not a stored CEWE format rule.
Only this added allowance is capped at the midpoint of the actual gap between
neighbouring glyph-line bounds, within and between paragraphs. Font metrics
themselves are retained even when a font exceeds its nominal allocation. An
absent neighbour imposes no cap, so the final paragraph keeps colour below its
descenders. `processTextCore` supplies these neighbour limits after wrapping,
using its existing stack of flowable heights with zero paragraph spacing.
A flowable's nominal allocation is not a reliable colour boundary: some fonts'
descenders already extend below it. Non-paragraph flowables conservatively
occupy their full allocated height. Keep the limit calculation aligned with
the frame's placement rules if paragraph spacing is introduced in future.
Font substitution or inaccurate font metrics can still affect the result.

Span painting needs a contained adapter for the text object's canvas: ReportLab
has no public hook for this rectangle height. The adapter depends on its
`XtraState.backColors` drawing protocol, and the baseline calculation follows
`Paragraph.drawPara` and `_putFragLine`. It does not patch global functions or the
shared canvas. Review these assumptions on ReportLab upgrades. The mixed-size,
wrapped-text regression compares glyph positions with native ReportLab output
and checks rectangle edges against actual font metrics; the existing shadow
check ensures highlights do not enter the glyph-shadow mask.

## Photo filenames

Photo filenames can be URL-encoded in the MCF even when the corresponding files
have literal characters (for example `%23` for `#`, reported in issue #378).
Both photo preparation and drawing first try the literal saved filename, then
its URL-decoded form if necessary. This preserves real filenames containing
percent sequences; the album and resource directory paths are never decoded.

## Video QR codes

The observed `qrcodearea` stores the video filename and geometry, but not a hosted
URL. Never infer a public video URL from a local file. Optional `[QRCODES]` links
are matched during setup using the original-to-stored `fotoRelationships` and
passed through `RenderContext` to both batch and prepared rendering. The renderer
draws a vector QR code and URI annotation, or warns about a missing link at the
point where its page is drawn. Original video locations are retained for these
diagnostics independently of URL configuration, with stored filenames as a
fallback when relationships are absent. No network request or video processing is needed.
The [user configuration](../README.md#video-qr-codes) defines matching and warnings.

## Page and background interpretation

The [page interpretation section](DEVELOPER_GUIDE.md#product-and-page-interpretation)
records the asymmetric opening and closing XML records. Keep that interpretation in
the resolver rather than spreading raw `pagenr` tests across renderers.
A raw `emptypage` is not uniformly an endpaper: the opening record can contain the
first editable content page.

The double-page default extends facing content-page backgrounds onto the endpapers
for a continuous PDF presentation. `insideCoverWhite` exists for readers wanting the
printed product's white endpapers. These are deliberate alternative presentations.

CEWE's branding logo on the spine is deliberately omitted from PDF output.
The ignored `useSpineLogo` switch and `spinelogoarea` placeholder are intentional,
not an outstanding feature request.

Area painting preserves saved XML order. Numeric `zposition` agrees with that
order in the audited fixtures, but is not established as an independent source
of drawing order. Warn if known z-values decrease, without sorting or rewriting
the input, so a changed CEWE saving convention can be investigated first.

A visual background and an editor layout-template reference are different meanings of
"background"; only the former is a paint layer. Regular album backgrounds first
fit to the complete spread, then use their MCF left/centre/right alignment to
select a physical page window. Different neighbouring designs follow the same
spread-first rule. Complementary left/right records for one image share a crop
anchor, including in single-page PDFs, so wide sources stay continuous. Identical
colour settings can paint that crop once in double-page output; differing colours
paint its halves separately. Centre-aligned copies retain independent windows.
Cover, inside-cover and calendar interpretation remains separate.
Image-background offsets must be applied once, not once for the spread and again for
its right-hand page. Aspect-preserving crops are preferred to copying the editor's
slightly softer or distorted resampling.

`backgrounds/colouring.py` isolates the provisional HSV transform calibrated with
background 485 and a controlled synthetic JPEG substituted for downloaded
background 6480. The 485 template marks it `multicolor="1"` with
`multicolor_id="9008"`; adding the same attributes to 6480 exposed colour variants
through the editor's resource-ID search. The full meaning of that ID remains
unconfirmed. Explicit MCF hue and fading values select the transform for any
image-background design.

Missing hue/fading attributes preserve the original JPEG. Explicit zero values
instead select red with a saturation multiplier of one. The controlled 6480
pages 16-17 establish that these cases must remain distinct; treating zero as
an absent effect leaves the original rainbow strips in place of CEWE's red.

The initial 485 comparison suggested uniform saturation. The synthetic test
superseded that interpretation: grey stays grey, and colour strips with source
saturations 100% and 40% retain that ratio after recolouring. Replace hue, scale
each pixel's source saturation, and preserve its HSV value. The fading presets
are not numerically ordered by strength. Their empirical factors and the
reproducible sampling method belong in the
[background recolouring notes](../tests/testColourBackgrounds/CEWE_BACKGROUND_RECOLOURING.md). Do not extrapolate to
other values or apply a brightness correction from the shaded mockup.
Unsupported settings retain the original image with a warning. Facing pages
with different colour settings must be drawn independently even when their
design IDs match.

## Text layout and fonts

Normal text follows the HTML-like content rather than stale or conflicting
`textformat` attributes. Keep the established ReportLab layout path instead of
duplicating it in separate renderers.

Shrink-to-fit tolerates small metric differences before reducing a font. The style's
font size is already adjusted; multiplying it again when measuring ascent/descent or
leading was a double-scaling error. The unusual ascent fallback is generic and should
be tested with a portable fixture font, not a required proprietary font.

Simple tabs need a custom flowable because ordinary ReportLab paragraphs cannot place
the styled runs at the editor's tab stops. Complex cases retain a documented fallback;
its nonbreaking spaces do not mean the simple-tab renderer is unused.
Imported lists provide useful basic support without claiming exact editor indentation.

TextArt uses one ellipse renderer: a circle is the equal-axis case. Old and new MCFs
still obtain geometry differently. For current MCFs, the top inset scales with font
size, not box size: the original 490-unit box / 18-point calibration otherwise lets
large lettering rise above its area. Changing this anchor translates the curve;
it must not change its radii, direction, or character angles. `IndentMargin` reduces
the radii while retaining the centre. Extra synthetic font effects require separate
evidence and scope.

TextArt tracking adds signed gaps between characters, without changing glyph widths
or adding a trailing gap. Reuse the area's MCF letter-spacing value rather than
converting the Qt HTML pixel value. Preserve the original advance radius separately
from the inset painted baseline. Editor comparisons confirm that its crowded letters
are intentional: measuring on a smaller curve expands the text's angular span.
Offset clockwise glyph baselines perpendicular to the original curve, keeping its
tangent for rotation. Subtracting the same inset from both ellipse axes crowds
wide, shallow examples; a constant normal offset preserves the circular results
and matches the controlled large-text examples more closely. This glyph-baseline
inset is separate from the area's `IndentMargin` setting.
On an ellipse, measure and draw at the same starting angle: its local arc scale
varies with angle, so an extent measured elsewhere cannot centre the result.
Resolve font substitutions once before the centring calculation.

The editor's TextArt background is a full ring, even for a short caption. The
490-unit / 18-point fixture has an inner radius of 171 and an outer radius of
245 MCF units: its band uses the same font-sized inset as the curve's top anchor.
Paint it before the border and lettering, using an even-odd path so the centre
shows underlying content rather than a white fill. Background colour and decoration
opacity share the ordinary-text parser, and their alpha values multiply. Stretched
or mixed-font background examples still need controlled editor comparisons.

Per-user fonts and operating-system fonts are different sources. The test environment
suppresses automatic per-user discovery; system font loading is opt-in.
Missing-font substitution is shared by calendars and albums. An active repository-root
`additional_fonts.txt` could silently influence many albums, which is why the supplied
example has a distinct filename. See [font configuration](../README.md#additional_fontstxt).

## Calendars

Calendar support began as an exploratory implementation. Further extensions
have no identified user demand and remain low priority. Embedded custom-scheme
borders and regional holiday selection are deliberately deferred until a real
use case needs them.

The MCF often stores a layout name without its semantics. Calendar resources provide
the base point sizes, alignment, padding, colours, language names, and event definitions;
the MCF percentages modify that style. Do not derive font size from the edited box or
attach special behaviour to a layout name's `(1)` or `(2)` suffix.

Portable tests map editor-faithful names to small fixture layouts and schemas.
The actual installed files remain authoritative in normal use.
Language-selected resources supply holidays and names; a missing resource must not
invent a national holiday calendar.

Preserve XML order for multiple captions. `free` and `show` events have different
holiday/emphasis roles. Wrap captions to their measured cell width; moving them does
not cure an overflow caused by missing wrapping. A personal-event thumbnail can replace
the date number instead of competing for space beside it. Image lookup prefers the
real MCF resource before a configured fixture fallback. Reuse the normal font
substitution mechanism.

## Shared decoration and shadow geometry

Decoration opacity multiplies existing alpha after cropping, masking, and corner
processing. Replacing alpha would discard transparency already in the image.
A passepartout's frame shares the photograph's opacity rather than becoming a
separately opaque overlay.

Passepartout mirroring reflects the frame, mask and photo-opening position in
local area coordinates before rotation, while the photograph retains its
orientation. Its combined shadow must follow the same geometry. See the
[format notes](../clipart/CLP_FILE_FORMAT.md#passepartout-mirroring) for the
MCF axis convention and opening-coordinate transform.

Passepartout shadows combine the masked photo and the decorative frame in the
full frame canvas, positioning the photo using the resource XML's `fotoarea`.
The frame uses the same clip-art rasterisation and colour/opacity handling as
its foreground. Paint one combined shadow at the frame centre before either
foreground component, preserving transparent gaps rather than filling a bounding
rectangle. Mask-only designs retain the existing photo-shadow path.
The same design ID can have revised resource geometry. Keep its XML, mask and
frame artwork from one version: an old `fotoarea` combined with a new editor's
cutout can request pixels outside the source photograph and produce black padding.

Images, clip art, and text use a common silhouette-shadow model.
Stored angles are page-relative; compensate for area rotation rather than inventing
different direction rules for masks, corners, and clip art.

Open-arrow fixtures revealed that protrusion expands silhouette bounds rather than
dilating every opaque stroke. `Utstikk` / `Überstand` is not the original object's
stroke width, and the exact CEWE algorithm remains empirical.
The calibrated spread, blur, and distance factors are documented beside the code in
[decorations/shadows.py](../decorations/shadows.py). Check that source before tuning;
validate against open and solid shapes, rotations, corners, and parameter series.
Moving a shadow cannot correct a silhouette that extends too far beyond both ends.
Check whether an apparent border is part of the photograph before changing decoration
geometry.

Text shadows use alpha from the actual laid-out ReportLab text, rendered through a
temporary transparent PDF and PyMuPDF. This preserves wrapping, fonts, spans, outlines,
and rotation without a simplified Pillow text implementation. WordArt prepares its
curved glyph drawing once and uses it for both the silhouette and foreground; its
ring and border are excluded from the mask. Expand the temporary page to actual
glyph bounds when curved letters protrude beyond their area, and retain that
coordinate offset when positioning the shared image-shadow renderer. Both text
paths use the same in-memory PDF rasteriser and configured image resolution.
Minor accepted softness/darkness differences are specific visual judgments, not a
blanket permission to replace approved output.

### Empty frame artwork

CEWE's album print preview includes passepartout clip art when the native image
element has no photograph filename. This differs from the editor's grey empty
photo placeholder: the printed opening remains clear. Render the frame through
the shared clip-art path, retaining its paint, alpha and transforms, without
inventing a sample photograph or casting the absent photo's border/shadow.
A pure mask and a plain empty photo area have no visible artwork. Keep a missing
referenced photograph distinct from deliberate emptiness so broken resources
still receive their established diagnostic. Tests use portable generated artwork;
the observed CEWE print behaviour remains the source of the rule.

## PDF additions without visual changes

Bookmarks, contents links, page labels, and web links should add navigation without
changing printed appearance. Their destination mapping uses actual output pages so
selections and double-page spreads remain correct.

Web links are added after rendering because introducing link markup changed wrapping.
Slash break opportunities still need checks with real fonts and long, styled URLs.
Group wrapped hits so a reader does not list each line as a separate logical link.
Pixel comparisons cannot prove that invisible annotations work; inspect their objects
and targets too.

Old generated index pictures can be saved back into a CEWE album. Recognize them from
the actual output stem and replace them with fresh index output, retaining recognition
of the former unnumbered PNG convention. The numbering and margin options are documented
in the [index user guide](../README.md#indexing-an-album-not-available-in-the-cewe-editor).

Photo-location links are opt-in and small by default to avoid accidental activation
while scrolling or zooming on touch devices. A URL template avoids provider-specific
code. Adding missing location metadata to the original photograph is preferable to
maintaining a second location database in the converter.

## Resource authoring and platform boundaries

When an authored CLP resource fails, establish that it follows CEWE's canvas conventions
before changing a renderer that already handles delivered resources.
The [CLP format notes](../clipart/CLP_FILE_FORMAT.md) own the encoding and authoring details.
Validate an original resource in the editor, then use identical portable fixture assets.

Windows CEWE discovery uses file associations because retailer branding makes directory
names unreliable. Explicit valid configuration takes precedence. Integration must leave
the editor's file associations intact and account for PyInstaller's same-name
bootloader process when detecting an Explorer launch.
Automatic logging includes named non-propagating loggers, otherwise important messages
would disappear from the album-side log.

A frozen executable has no source checkout to query for provenance, so its build
captures the Git description. The version constant is in a dependency-free module
so CI can read it before installing the full converter environment.
See [version numbering](DEVELOPER_GUIDE.md#version-numbering) and the
[build guide](build_a_compiled_version.md) for the maintained procedures.

## Revisiting decisions

These choices describe the current design rather than permanently excluding alternatives.
Bring a concrete use case, evidence, and regression coverage when proposing a change.
Keep superseded investigations in [history](history/README.md), not in the current
instructions. Avoid treating a local test count, old tool version, or transient CI
failure as a permanent project invariant.
