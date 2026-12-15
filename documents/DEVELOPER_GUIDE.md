# Developer guide

This guide is for contributors working on cewe2pdf, both as an MCF(X)-to-PDF
converter and as a renderer used inside other applications. It describes the
source layout, rendering model and test workflow. User installation, command-line
options, CEWE-resource configuration and the standalone executable are documented
in [README.md](../README.md).

The converter is a careful interpretation of an undocumented CEWE format. A small, well-tested change based on an MCF fixture is usually preferable to a large theoretical rewrite.

For working conventions, see [AGENTS.md](../AGENTS.md). For the reasons behind
important implementation choices, see [project context](PROJECT_CONTEXT.md).
The [unused MCF data audit](CodexAnalysis/MCF_DATA_AUDIT.md) distinguishes possible missing
features from editor metadata, duplicate records and print-production settings.
For measured performance findings and proposed preparation/placement boundaries,
see [rendering optimisation research](RENDERING_OPTIMISATION.md).

## First steps

Prepare the [source environment](../README.md#install), then follow the
[test workflow](../tests/README.md#running-tests). Run commands from the repository root.

Read [the two uses of the rendering code](#two-uses-of-the-same-rendering-code)
before following either entry point. The batch conversion entry point is
`convertMcf(...)` in [cewe2pdf.py](../cewe2pdf.py); its failure contract is described
under [conversion failures](#conversion-failures). Applications drawing repeated
previews use the [prepared-rendering interface](#prepared-rendering-interface).
For an initial code reading, follow `conversion/albumConversionSession.py`,
`conversion/preparedRendering.py`, `conversion/conversionSetup.py`,
`conversion/ceweInfo.py`, `conversion/cewePageResolver.py`, then
`conversion/pages.py`, `backgrounds/rendering.py` and `conversion/pageElements.py`.

## Conversion model

### Two uses of the same rendering code

The primary purpose of cewe2pdf is to turn an MCF(X) document into a finished PDF.
It also provides rendering to other applications. Both uses share resource
preparation, MCF interpretation and the code that draws each page.

1. **Finished PDF conversion (the primary use).** A command-line or Explorer
   request calls `convertMcf(...)`. Its `AlbumConversionSession` prepares the
   resources, draws all requested pages, saves a PDF file and completes
   album-level work such as index merging, web links and PDF page labels. The
   session owns this conversion from start to finish.
2. **Rendering for another application (the secondary use).** An application,
   such as an album editor, keeps a `PreparedAlbum` open while the user works.
   The host maintains the editable XML as the user makes changes. It prepares
   fonts and resources once, then repeatedly renders selected pages from stable
   snapshots of its current XML, including unsaved edits. It receives PDF bytes,
   page labels and index metadata. The host application turns those PDFs into
   preview images and owns display, request scheduling, cancellation checkpoints
   and persistent caches.

```mermaid
flowchart TD
    Host["Host application<br/>for example,<br/>an album editor"]
    Batch["Single Shot<br/>Conversion<br/>(cewe2pdf AlbumConversionSession)"]
    %% The extra dash aligns the entry boxes despite the longer XML-snapshot path.
    Batch ---> Prepared
    Host -->|Apply committed edits| Document["Host-owned live XML document"]
    Host -->|Prepare once| Prepared
    Document -->|Copy current revision| Snapshot["Stable rendering snapshot"]
    Snapshot --> Drawing
    Prepared["PreparedAlbum<br/>MCF(X), configuration, fonts and resources"] --> Drawing
    Drawing["PreparedRender<br/>current XML snapshot and requested pages"] --> Pages
    Pages["Shared product/page interpretation<br/>and page rendering"] --> Areas
    Areas["Shared backgrounds and area renderers<br/>images, text, clip art, calendars and decorations"] --> Canvas
    %% Match the top-level sides: application left, single shot conversion right.
    Canvas["ReportLab PDF drawing"] -->|Application request| Result
    Canvas -->|Single shot conversion| Finalise
    Result["PDF bytes and metadata<br/>Host rasterises, displays<br/>and caches previews"]
    Finalise["Save PDF and complete album-level output"] --> Finished["Finished PDF file"]
    Result --> Host
```

`AlbumConversionSession` uses `PreparedAlbum` and `PreparedRender` internally;
application previews use that same drawing path. A change to background fitting,
text layout, image masks or shadows therefore affects both conversion output and
application previews. The different callers determine resource lifetime and what
happens around the drawing. For example, an in-memory page request collects index
entries but does not perform the batch session's final index merging, web-link
postprocessing or PDF page-label installation.

### The host owns the editable XML

In an editor, the host owns the working XML document and updates it to represent
the user's committed edits: moving a photograph, changing its frame, editing text
and so on. It also owns undo/redo and saving those edits to MCF(X). Temporary UI
feedback, such as a drag outline, can be separate; the XML supplied for a native
preview must describe the album appearance that the preview is meant to show.

Before requesting a render, the host makes a stable snapshot of that document.
It can pass a copied lxml root directly, or let its worker read a private MCF
snapshot and pass the parsed root. The host keeps that snapshot unchanged until
the render completes and supplies the media location through `source_directory`
when it differs from the prepared album's location. Further edits update the
host's live document and produce another snapshot for the next request. The host
also tracks which document revision a result belongs to, so an older result does
not replace a newer preview.

`PreparedAlbum` retains the XML loaded during preparation as its default input.
It does not automatically follow edits in the host's working tree or reread the
original MCF on each request. Pass the latest snapshot as `root=` to `render_page`,
`render_pdf` or `rendering`; omitting it uses the initially loaded XML. Prepared
fonts and resources can still be reused across these different snapshots.

The flow is **user edit -> host updates XML -> stable snapshot -> renderer ->
PDF and metadata -> host displays preview**. The renderer reads the supplied XML
without modifying it. It returns drawing results and metadata; updating the live
document, reconciling it with the UI and saving it remain the host's responsibilities.

### Changes affect both uses

Keep the application use in mind even when working on a batch-conversion feature.
Shared rendering code can be called repeatedly in a long-lived process, with a
new XML snapshot each time, without starting the CLI or writing an output PDF
file. Preserve that use when changing setup, resource discovery, drawing or
cleanup. Keep album-level final processing in the conversion session and preview
UI policy in the host application.

Reuse fixed resources while isolating each request's mutable diagnostics, index
entries and temporary images. In particular, rendering one page must not leak
failures or index entries into the next request, modify the caller's source XML
or release media still owned by the prepared album. Do not add conversion-time
mutable globals: one Python process may handle several albums or repeated previews.

Check both uses when changing shared code. Existing album regressions check the
finished PDFs; the [prepared-rendering tests](../tests/testPreparedRendering/test_preparedRendering.py)
also check matching pixels, edited snapshots, resource reuse, independent request
state and cleanup after failure. Review those checks even when a change leaves
batch output unchanged. The [interface details](#prepared-rendering-interface)
below describe the ownership and failure contracts.

`conversion.pageElements.processElements` owns a page-scoped photo preparation batch.
`images.preparation` crops, resizes and encodes eligible photos using a bounded
thread pool (three threads by default; `photoPreparationThreads = 1` disables it).
Only resolved values cross into jobs. The calling thread consumes results in
paint order, performs shadows and PDF drawing, and closes each returned image.
Leaving the batch cancels queued work, joins running jobs and closes unused
results before session cleanup. Masks, SVGs, backgrounds and GPS-enabled photos
retain the serial path. See [measurements and limits](RENDERING_OPTIMISATION.md).

For JPEG photos and the first frame of MPO files, `images.utils.autorot`
applies EXIF orientation before cropping. Orientation 5 reflects across the
top-left to bottom-right diagonal and 7 across the opposite diagonal.

Use `mcfFloat` for decimal attributes in CEWE XML. This accepts decimal
commas and points in product diagnostics, page and area dimensions, page
number margins, calendar font percentages, background rotation and the
photo opening in a passepartout resource. Missing positions
and missing or invalid photo cutouts are reported as page failures. Empty
frames need no cutout. Both photo paths preserve grayscale alpha and map
unsigned 16-bit grayscale to 8-bit before applying masks or opacity.

Each photo, including its shadow, frame and borders, uses a saved ReportLab
graphics state that is restored even if drawing fails. This prevents transforms
from accumulating across photos. It can change edge rounding slightly because
ReportLab no longer combines adjacent transforms across photo boundaries.

If rendering fails, the converter discards the current unfinished PDF canvas,
including any earlier content on the same spread, before continuing. This
keeps partial drawings and transforms out of subsequent pages. The incomplete
conversion still reports the failed page to the caller.

[The MCF content audit](../conversion/mcfAudit.py) runs during album preparation
on the parsed XML, before page selection. A prepared album reports once even
when callers render several views. Findings count occurrences by category,
structural name and stored page number. Only the log summary is limited to
20 distinct findings and eight page ranges per finding. The audit examines
direct children of pages, areas, images and image backgrounds, plus area types
and image attributes. It does not descend into text HTML or calendar schemas.

Live maps are the exception to silent handling of familiar structures.
The audit counts each `osm` area once and issues a separate omission warning.
For interior album spreads it names both pages. For other products, mixed
locations and unpaired records it retains the stored MCF page numbers.
See the [map fixture and rationale](CodexAnalysis/MCF_DATA_AUDIT.md#live-maps).

Recognition is independent of rendering support. Investigate unfamiliar fields
before adding them to the catalogue, using the
[MCF data audit](CodexAnalysis/MCF_DATA_AUDIT.md) for context. Keep the audit
read-only and avoid logging captions, filenames or adjustment values.
Run `python -m pytest tests/testMcfAudit -q` to check fixture coverage,
warning aggregation and rendering with unfamiliar content.

On Windows, the application data and per-user font directories use
`LOCALAPPDATA`. If it is missing or empty, both paths use `AppData/Local`
under the user's home directory. An explicit application data directory
still takes precedence for converted fonts.

MCFX extraction is shared by conversion and the standalone
[mcfxextract utility](../utilities/mcfxextract/README.md).
`infrastructure.mcfx_archive.extract_mcfx` opens SQLite read-only, validates member
paths and the single main document, strips only that document's trailing binary
padding and reads one resource BLOB at a time. It raises ordinary exceptions and
does not change cwd. The `mcfx.unpackMcfx` compatibility wrapper retains the
converter's timestamp cache and temporary-directory ownership, translating archive
errors into `ConversionError` rather than exiting the caller's process.
The utility requires a new output directory and has no PDF/rendering dependencies.

### Data ownership

| Object | Owns |
| --- | --- |
| Host application | Editable XML model, undo/redo, saving edits, stable render snapshots and matching preview results to document revisions. |
| `ConversionSetup` | Parsed MCF, merged configuration, resolved resource locations, registered fonts, line scales, and calendar data. These are normally fixed after setup. |
| `RenderContext` | Drawing settings and shared resources passed to renderers: unit scale, resolutions, image settings, clip art/passepartout locations, and line scales. |
| `ConversionState` | Mutable per-run caches, missing-resource reports, font and character substitutions, font character maps, unsupported-character diagnostics, temporary files, and diagnostic counters. |
| `AlbumIndex` | Optional mutable index data, deliberately separate from general state. |
| `PreparedAlbum` | Fixed setup, reusable resource/character-map caches, and owned MCFX extraction until closed. |
| `PreparedRender` | One snapshot's state, index entries and temporary images through canvas saving; fresh by default. |

MCF geometry is in tenths of a millimetre; ReportLab geometry is in points. `RenderContext.mcf_to_reportlab` is the conversion factor. Area renderers translate to the area centre, rotate, then draw around `(0, 0)`.

### Prepared-rendering interface

Import the concrete module
[`conversion.preparedRendering`](../conversion/preparedRendering.py). This
interface produces PDFs and recognition metadata; the application owns PDF
rasterisation, UI scheduling, cancellation between requests and persistent caches.
It introduces no Qt dependency.

```python
from copy import deepcopy
from dataclasses import replace
from conversion.preparedRendering import PreparedAlbum

with PreparedAlbum("album.mcf") as album:
    # The host owns this working document and applies committed user edits to it.
    document_root = deepcopy(album.setup.fotobook)
    context = replace(album.context, image_resolution=150, geo_links_enabled=False)
    first = album.render_page(2, root=deepcopy(document_root), context=context)
    # first.pdf_bytes can be opened by a PDF reader directly from memory.
    # first.index_entries and first.index_configuration belong to this result.

    # After the host has applied further edits to document_root, render a fresh copy.
    snapshot = deepcopy(document_root)
    updated = album.render_page(2, root=snapshot, context=context)
    spreads = album.render_pdf([2, 4], root=deepcopy(document_root), keep_double_pages=True)
```

Preparation follows the existing cwd/album INI merge and resource-discovery rules;
it does not change cwd. Discovered resource and font paths are anchored at
preparation time so subsequent host cwd changes do not redirect rendering.
`source_directory` defaults to the original MCF directory (the extracted directory
for MCFX). Supply another directory when a snapshot refers to a different media
tree. The source root and snapshot XML are not modified. A snapshot changing the
product type requires another prepared album.

`render_page` accepts a positive editable page number or `"front"`/`"back"` for
individual album cover faces. Explicit cover previews can include empty artwork,
which batch conversion deliberately omits. Supply `cover=element` from the
snapshot if multiple cover records make the intended empty cover ambiguous.
`render_pdf` accepts the same `PageSelection`/integer-list values as `convertMcf`;
double-page selection retains the existing spread rules. Calendars and Photo
Pairs use their native page interpretation through that method.

`RenderedPdf` contains independent `pdf_bytes`, a `page_labels` tuple, detached
`index_entries` and `index_configuration` dictionaries. Metadata includes the
effective index configuration, recognition definitions and bookmark title.
Every ordinary render gets fresh index entries, failures, temporary files and
per-render warning suppression. Resource catalogues and font character maps are
reused; `passepartout_catalogue` returns a copy of the lazily built catalogue.
Do not change prepared configuration or installed resources in place: close and
prepare again after such changes. Optional HEIF registration is shared with
normal conversion and does not require importing the CLI.

For a caller-owned ReportLab canvas, keep the rendering context open until saving:

```python
with PreparedAlbum("album.mcf") as album:
    with album.rendering(root=edited_root) as drawing:
        drawing.draw_pages(pdf_canvas, [2, 3])
        pdf_canvas.save()
```

`RenderContext.from_setup` owns the common defaults, including LANCZOS image
resampling; the batch session does not forward a second hard-coded filter.
Use `dataclasses.replace` for request-specific settings. `output_file_name`
supplies the logical output identity used to recognise old index images, even for
an in-memory PDF. Advanced
batch callers may supply their existing `state` and `process_elements` callback;
normal applications should omit them.

Only one operation may be active per prepared album. Rendering is serial within
that operation apart from the existing bounded photo preparation. This is not a
thread-safety guarantee for ReportLab's process-wide font registry; keep independent
GUI rendering processes as application policy. Keep one prepared font environment
per worker: preparing another album with different font mappings can replace global
registrations, requiring the earlier environment to be prepared again. Closed
operations cannot draw again.
Temporary images are released after saving (or on error); owned extraction survives
all page jobs until `PreparedAlbum.close()`. Caller-supplied extraction directories
are retained. Closing twice is harmless.

Failed page drawing raises `ConversionError` instead of returning a successful
preview with partial index metadata. Batch conversion alone uses
`draw_pages(..., allow_partial=True)`, saves the best-effort file, then calls the
shared failure check. In-memory output does not perform final index merging,
web-link postprocessing or PDF page-label installation. Those remain the full
`convertMcf` session's responsibilities; returned metadata is available to the host.
See [prepared-rendering tests](../tests/testPreparedRendering/test_preparedRendering.py)
for pixel equivalence, edited snapshots, resource reuse and lifecycle checks.

## Product and page interpretation

`PdfProductStyle` describes the shape of the output PDF, not CEWE's product marketing name:

- `AlbumSingleSide` is the normal album output. CEWE stores a spread, while the PDF contains individual pages.
- `AlbumDoubleSide` is selected by `--keepdoublepages` for an album.
- `Calendar` represents independently rendered calendar cover/month pages.
- `MemoryCard` represents CEWE Photo Pairs (`MEM3`) cards.

`ProductInfo.pdfStyleFromMcf(...)` derives the style from MCF structure before using an identifier fallback. In particular, calendar cover/area tags are more reliable than retailer-specific CAL identifiers. Product IDs and `ceweFormats` are fallback/diagnostic information: actual `bundlesize` values on MCF pages determine normal rendering dimensions. A diagnostic warns when the product identifier and structure disagree or a known fallback differs substantially from the MCF.

### Album pages are asymmetric

CEWE album XML does not map cleanly to visible pages. `conversion/cewePageResolver.py` is the single location for this interpretation. It yields immutable `ResolvedPage` values; `conversion/pages.py` performs drawing and decides when to call `showPage()`.

- The composite `fullcover` MCF record supplies visible cover/spine artwork. The separate `spine` record is structural metadata and is not independently drawn.
- The opening `emptypage` record can hold the first real content page, while normal page 1 supplies its background. The resolver labels those operations `FrontInsideCoverBackground` and `OpeningContentPage`.
- The final normal page holds the closing content; the trailing `emptypage` is the back inside-cover/endpaper record. Both operations share the final PDF canvas where appropriate.
- In the normal single-page PDF the inside cover/endpaper pages are omitted. In a double-page PDF, their backgrounds default to the facing content-page background. `insideCoverWhite=True` instead reproduces CEWE's white printed endpapers.

When changing those rules, extend `tests/testCewePageResolver/test_cewePageResolver.py` first. Do not scatter tests for raw CEWE `pagenr` values into area renderers.

## Source layout

The top level retains `cewe2pdf.py`, test launchers/support and the `mcfx.py`
compatibility wrapper. `conversion/` groups the conversion spine; specialist
packages keep feature code out of `conversion/pageElements.py`.

| Location | Responsibility |
| --- | --- |
| `conversion/` | Conversion lifetime, setup, state/context, product interpretation, page resolution, selection, labels, numbering and area dispatch. |
| `calendars/` | Calendar area rendering; CEWE schemas/layouts; localised month, weekday, holiday, and personal-event data; layout substitutions. |
| `texts/` | CEWE HTML-like text, markup, lists, tabs, spacing, outlines, and text art. |
| `decorations/` | Borders, corners, passepartouts, shadows, shared CEWE colour decoding, and ReportLab colour frames. |
| `images/` | Image-area rendering, EXIF/orientation helpers, MCFX image extraction, and bounded parallel photo preparation. |
| `clipart/` | Clip-art catalogue lookup, area rendering, and CEWE `.clp` parsing. |
| `fonts/` | Font discovery and registration, OTF handling, line-scale rules, Unicode character-support checks, missing-character handling, and optional alternative-font suggestions. |
| `indexing/` | The optional cewe2pdf-only album index. |
| `infrastructure/` | Configuration helpers, paths, version/build information, logging, and Windows Explorer integration. |
| `backgrounds/` | Page-background rendering and CEWE hue/fading recolouring. |

Package `__init__.py` files deliberately contain no public façade. Import the specific module which provides the operation you need.

`conversion/pageElements.py` paints areas in saved XML order and delegates to the specialist
modules. A diagnostic warns if known numeric `zposition` values decrease, but
does not reorder the areas. The audited fixtures use nondecreasing z-values.
See the [drawing-order audit](CodexAnalysis/MCF_DATA_AUDIT.md#drawing-order) before changing
this assumption. Keep it a coordinator: put feature-specific
interpretation and drawing in the appropriate package whenever possible.

Ordinary text spans inherit inline font and colour properties from their
paragraph and body before their own overrides are applied. Qt rich text may
store a subtitle's font only on its paragraph, with colour on the child span.

`fonts/character_support.py` checks whether the actual registered font face
supports each character in a text span. It handles configured character
replacements and font overrides, and reports unsupported characters.
`fonts/font_suggestions.py` provides alternative-font suggestions for those
diagnostics. Suggestions are advisory only; they do not change font selection
or rendering.

## Calendars

The `calendars` package loads schemas, layouts, and locale resources during setup
only for calendar products. See [calendar rationale](PROJECT_CONTEXT.md#calendars)
for interpretation rules and [user configuration](../README.md#calendars) for local substitutions.

## Configuration and resources

`prepareConversion(...)` owns resource setup. The [user configuration guide](../README.md#configuration-files)
defines INI merge order, additional-font lookup, and system-font options.
Use the same loading mechanisms for installed and portable test resources; missing
CEWE resources should generate ordinary lookup diagnostics rather than a second rendering pipeline.

Passepartout discovery scans XML recursively within the configured resource roots.
Those trees may also contain unrelated XML with ordinary MCF `<decoration/>`
elements. Entries without a resource `type` are skipped so they cannot interrupt
discovery of valid passepartouts.

### Missing-character handling

The `[MissingCharacterHandling]` section is loaded during conversion setup.
It supports three settings:

- `ShowAllUnsupportedCharacters` controls whether every occurrence is
  reported or each distinct font/character combination is reported only once
  per conversion.
- `Replacements` maps an unsupported character to replacement text rendered
  in the original font.
- `FontOverrides` maps an unsupported character to a character rendered
  using another registered font family. The replacement character is
  optional and defaults to the original character.

Rules are applied only when the selected font does not support the character.
If a replacement and an override are both configured for the same
font/character pair, neither is applied and a warning is issued.

Alternative-font suggestions are diagnostic information only. They do not
register fonts or affect rendering. See the user configuration guide for
the INI syntax and examples.

## Logging and diagnostics

### Conversion failures

`convertMcf(...)` returns `True` after successful PDF saving and final processing.
Invalid page selections retain their existing `False` result. Expected fatal input,
archive and output failures raise
[`ConversionError`](../conversion/errors.py); unexpected exceptions may also propagate.
Reusable conversion code does not call `sys.exit()`. The command-line boundary logs
failures and returns exit status 1; successful conversion returns 0. Explorer mode
shows an error message instead of a success notification.

`conversion.pages.processPages` continues after individual rendering exceptions,
recording immutable `PageFailure` values in `ConversionState.failed_pages`. These
contain the resolved `page_number`, actual XML `mcf_page_number` (or `None`),
rendering `page_type`, exception `error_type` and `message`. The function retains
its page-label return value, so direct page-rendering callers must inspect the
state for failures.

After page failures, the session attempts to save a best-effort PDF and then raises
`ConversionError`. Its `failed_pages` tuple identifies the failed operations, and
`output_file_name` identifies a successfully saved primary PDF. Such output may
contain missing or partially drawn pages. Index merging, links and page labels are
skipped because destinations cannot be trusted. A save failure does not proceed
to final processing; a final-processing failure also raises and identifies the
saved primary PDF. These paths are covered by
[failure tests](../tests/testConversionFailures/test_conversionFailures.py).

Font substitutions, unavailable optional resources and other existing warnings
retain their rendering policies; logged warnings alone do not make conversion fail.
Temporary images, unpacked MCFX folders and log handlers are released on failure,
including errors during session entry or preparation. Checking access to an existing
output PDF does not truncate it; a subsequent save can still fail or overwrite it.

### Diagnostic loggers

`infrastructure/extraLoggers.py` defines named loggers:

- `cewe2pdf.mustsee` — short, user-visible conversion facts such as the product diagnostic and rendered side.
- `cewe2pdf.config` — configuration and font-resource diagnostics.
- `cewe2pdf.page_rendering` — focused debug trace of opening/closing content and inside-cover/endpaper backgrounds actually sent to the PDF canvas.

`loggerconfig.yaml` is read at import time from the **process working directory**, not beside the MCF or test file. It enables the focused `page_rendering` trace without enabling all root debug output. A Visual Studio test launch may use the project directory as its working directory; do not assume it uses the selected test's directory.

Explorer automatic mode writes `<album>.mcf.log` or `<album>.mcfx.log` beside the album. It attaches the automatic file handler to all named loggers that do not propagate, including `page_rendering`, so the same trace is retained after Explorer closes the console.

Use `mustsee` for important conversion facts, ordinary `logging` for general diagnostics, and a specialised named logger only for a coherent optional trace. Avoid adding high-volume detail to `mustsee`.

`ConversionMessageCounters` counts messages for each conversion and prints totals
by severity for `root` and `cewe2pdf.config` before detaching its handlers.
There is no expected-count comparison. Legacy `expectedLoggingMessageCounts`
entries are ignored; failure status is determined by the conversion failure
contract rather than by changes in diagnostic totals.

## Tests and approved output

The [test guide](../tests/README.md) owns test commands, fixtures, reference naming,
visual approval, comparison policy, and cleanup. The [comparison helper](../tests/compare-pdf/README.md)
owns its API and diagnostic measurements.

### Page selection API

The [user guide](../README.md#selecting-pages) defines CLI selection semantics.
The parser creates `PageSelection`; the public `convertMcf` argument retains its
historical `pageNumbers` name and also accepts an iterable of integers. Legacy zero
maps to `cover`. Keep that compatibility at the boundary rather than inside renderers.
Extend resolver tests when changing CEWE page interpretation.

## Linting

Before pushing, run `python -m mypy` from the repository root and resolve
all errors. GitHub Actions runs the same check. [mypy.ini](../mypy.ini)
lists the production directories and top-level modules. Add new production
directories or top-level modules there. Passing `cewe2pdf.py` on the command
line overrides that list and misses standalone tools such as
`images/extractor.py`. The configured scope excludes tests, temporary files,
build hooks and maintenance utilities.

The type checker targets Python 3.12 on Windows on every host so it can
validate Windows registry and DLL calls. The Ubuntu test job exercises
Linux runtime behaviour.

The GitHub workflow treats Python syntax/undefined-name flake8 findings as errors and reports broader style/complexity findings as warnings. Run:

```bash
python -m flake8 .
python -m pylint --rcfile=.pylintrc *.py conversion backgrounds calendars clipart decorations fonts images indexing infrastructure texts
```

Use a local pylint suppression only when the parameter-rich rendering boundary is genuinely clearer than an artificial wrapper; explain the reason in a nearby comment.

## Working conventions

Use [AGENTS.md](../AGENTS.md) for coding/review conventions and the
[test guide](../tests/README.md#cleaning-up-temporary-files) for safe cleanup.
Treat diagnostics as user interface: state the useful fact in appropriate units,
include recovery advice when available, and avoid unsupported claims of pixel-perfect CEWE compatibility.

## Support boundary

The primary target is CEWE albums. Calendar pages and the Photo Pairs memory-card product have explicit support. CEWE-only or third-party features can be approximated, omitted with a warning, or unsupported. Keep that distinction visible in both code and documentation.

## Python dependencies

The project has three dependency files with distinct jobs:

- `requirements.txt` is maintained by hand. It lists the direct runtime,
  test, type-checking and lint dependencies, with the ranges the project supports.
- `requirements-pinned.txt` is the generated lock file for that normal Python
  environment. It pins those packages and their dependencies to the exact
  versions which have been tested. Do not edit it by hand.
- `requirements-winexe.txt` is generated from `requirements-winexe.in`. It includes
  the normal pins plus PyInstaller and its dependencies for developers
  building `cewe2pdf.exe`.

Create new environments using the [README installation procedure](../README.md#install).

GitHub Actions uses `requirements-pinned.txt` for type checking, linting and tests, and
`requirements-winexe.txt` for its separate Windows executable build. Therefore,
when a direct dependency is added or its supported range is changed in
`requirements.txt`, regenerate the pinned file, run the full tests and the
Windows executable build, and commit the related files together:

```
python -m piptools compile --allow-unsafe --output-file=requirements-pinned.txt requirements.txt
python -m piptools compile --allow-unsafe --output-file=requirements-winexe.txt requirements-winexe.in
```

When upgrading ReportLab, check the failed-page recovery in
[`conversion/pages.py`](../conversion/pages.py) against `Canvas._startPage`.
ReportLab 5.1.3 has no public operation that discards an unfinished page.
The converter uses `_restartAccumulators()`, `init_graphics_state()` and
an empty `state_stack` to discard pending content, links and transformations
without publishing the page or advancing the page number. Page numbering
uses the dimensions supplied to `setPageSize()` by the page renderer.

Run this focused regression before the full suite. It interrupts drawing
with a saved graphics state and a pending hyperlink, then checks the next
page and the saved PDF.

```bash
python -m pytest tests/testConversionFailures/test_conversionFailures.py::test_failed_page_is_reported_after_later_pages_are_saved -q
```

Use `--upgrade` on the first command to refresh the normal pins. Regenerate
the Windows lock whenever those pins or the Windows build dependencies change.
The latest refresh used pip 26.3 and pip-tools 7.6.2.

Use `pip-tools` only for lock file maintenance. Generate both locks with
Python 3.12 in a separate dependency-maintenance environment.
Record the pip/pip-tools versions used when updating the lock, and validate the
result rather than treating an old local tool version as a permanent requirement.

## Version numbering

Each conversion logs a user-facing program version and Git build
identification. The user-facing version is the manually maintained
`PROGRAM_VERSION` constant in [infrastructure/programversion.py](../infrastructure/programversion.py), currently in `m.n` form.
Incrementing `m` or `n` is intentionally a maintainer judgement, based on the
significance of the changes being merged into `bash0/cewe2pdf` master.

To display this information without converting an album, use:

```
python cewe2pdf.py --version
```

The same option is available from the standalone executable:

```
dist\cewe2pdf.exe --version
```

After the tests succeed for a commit pushed to canonical `bash0/cewe2pdf`
master, the GitHub workflow creates a tag of the form
`cewe2pdf-v<m.n>-build-<GitHub-run-number>`. Tags identify the exact tested
commit without making an automatic commit to master. They can be seen in the GitHub web
interface on the code tab:

<img width="382" height="420" alt="image" src="https://github.com/user-attachments/assets/a512c662-dc21-4ad1-99d2-229c25f71894" />

Forks and branches run the
same checks but do not create canonical tags; fetch upstream tags to make their
nearest canonical build available locally.

Example log forms (the version and build numbers are illustrative):

```
>>> cewe2pdf version 1.0; Git identification: cewe2pdf-v1.0-build-178-0-g844e6d0
>>> cewe2pdf version 1.0; Git identification: cewe2pdf-v1.0-build-178-3-g844e6d0-dirty
>>> cewe2pdf version 1.0; Git identification: a046aed-dirty
```

The first form means that the working tree is exactly at the specified build.
The second form means that the working tree is 3 commits later than the specified build.
The third means that no matching build tag is available locally;
`a046aed` and the `g`-prefixed suffix identify abbreviated commit IDs.
`dirty` is a diagnostic indication that
the working tree has uncommitted changes, so it is not an approved reproducible
build. A source archive without `.git` metadata logs that Git identification
is unavailable. PyInstaller captures the Git description while building a
standalone executable and bundles it, so a normally built executable retains
the identification of its source build.

To reproduce an approved canonical build, clone the canonical repository,
fetch its tags, and check out the reported build tag:

```
git clone https://github.com/bash0/cewe2pdf.git
cd cewe2pdf
git fetch --tags
git checkout cewe2pdf-v1.0-build-184
```

This gives the exact source commit which passed the canonical test workflow.
Developers working in a fork can instead fetch the same tags from their
`upstream` remote.

