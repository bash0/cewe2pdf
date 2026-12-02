# Rendering optimisation: preparation before PDF placement

Research checkpoint: 2 December 2026. The first bounded photo-preparation path
is now implemented in the converter. `photoPreparationThreads` defaults to three;
one selects serial preparation and larger values are limited to four. No
dependency, approved PDF or editor executable was changed.

## Conclusion

Parallel photo preparation showed enough benefit for a first implementation.
Pillow decoding, cropping and resizing can run in a small thread pool, returning
prepared images for serial ReportLab placement. A six-photo sample took 529 ms
to prepare serially, 285 ms with two threads, and 203 ms with four. The encoded
results matched the existing image renderer byte for byte.

The implementation starts with ordinary photographs and three threads. It keeps PDF drawing, font
registration, index collection, resource discovery and diagnostic aggregation
under their existing ownership and retains the current path for unsupported images.
The sample establishes useful parallelism in image preparation; it does not
establish a complete-page speed-up, production thread safety, or a best worker
count for other machines.

## Where the work happens

Follow the [conversion model](DEVELOPER_GUIDE.md#conversion-model) first.
[images/areas.py](../images/areas.py) currently combines these operations:

1. Resolve the source and optional passepartout resources; read EXIF metadata.
2. Decode and orient the image, calculate the CEWE crop, crop and downsample.
3. Apply masks, corners and opacity; encode a temporary JPEG or PNG.
4. Set canvas transforms, draw shadows, place the image, add links and frames,
   draw borders, and restore transforms.

Only part of that sequence needs the PDF canvas. The canvas has mutable drawing
state and accumulates document resources. Keep one owner for it and preserve the
current area paint order, even if preparation jobs finish out of order. This is
an ownership choice for this converter, not a claim that all independent
ReportLab documents must be generated serially.

The distinction matters for editor previews too. Building the PDF, rasterising
it and delivering pixels to the GUI are separate costs. Faster PNG delivery
does not remove repeated photo decoding or resizing. PyMuPDF's documentation
explicitly excludes concurrent use from multiple threads; image preparation
threads must not run PyMuPDF operations. Separate processes remain the option
for simultaneous complete preview renders.

## Measurements

The Windows experiment used Python 3.12.12, Pillow 13.0.0, ReportLab 5.1.0 and a
machine reporting 22 logical CPUs. The page was a generated, non-personal 300 mm
square album page with six photo areas, borders, shadows and a heading. It used
two 4032 × 1960 JPEG originals, each placed three times. Resource and font setup
had completed before measuring. Times are local observations, not benchmarks
for every album or computer.

### Profile of the existing renderer

The converter's existing page functions were invoked through a prepared preview
adapter. cProfile measured one draw per workload after a warm-up:

| Workload | Prepare and draw | PDF save | Preview rasterisation | Preview PNG save |
| --- | ---: | ---: | ---: | ---: |
| Six photos, heading, borders and shadows | 749 ms | 11 ms | 45 ms | 116 ms |
| Three photos, five text boxes and translucent SVG artwork | 439 ms | 11 ms | 34 ms | 78 ms |
| Twenty-four short text boxes | 67 ms | 7 ms | 3 ms | 41 ms |

These columns omit small cleanup/open/extraction costs. cProfile adds overhead;
use the table to locate work, not to compare small differences with unprofiled
timings. Preview rasterisation and PNG saving are outside ordinary PDF conversion.

On the six-photo page, Pillow resize operations accumulated about 335 ms,
decoder calls 163 ms, and the six image-area calls 715 ms. Shadow processing
accounted for about 83 ms within those calls. Cumulative times overlap: they
must not be added together. Python ASCII85 encoding inside ReportLab also
accounted for about 57 ms, so image preparation is not the only remaining cost.

The text page spent about 25 ms obtaining/decompiling a font character map.
[fonts/character_support.py](../fonts/character_support.py) already caches this
in `ConversionState`. Ordinary album conversion retains that state across pages;
the preview adapter creates new drawing state per request. Do not add another
converter-wide mutable font cache to solve an adapter lifetime issue.

### Isolated image preparation

A private harness captured the existing renderer's actual image arguments and
the encoded image files passed to `ImageReader`. It then repeated the ordinary
photo preparation sequence without drawing. It retained the existing EXIF
orientation, crop rounding, downsample threshold, resampling filter and JPEG
quality, and reused the existing corner/opacity helpers.

Each measurement used five timed batches after one warm-up batch. A persistent
`ThreadPoolExecutor` was used for the threaded batches; pool construction and
shutdown were outside the timed region. The serial baseline called the same
preparation function directly. Every batch's encoded results were compared, in
input order, with the captured native results.

| Six-image batch | Serial | Two threads | Four threads |
| --- | ---: | ---: | ---: |
| Ordinary photos, reopening and decoding each placement | 529 ms | 285 ms | 203 ms |
| Same photos, already-decoded originals reused | 415 ms | 227 ms | 165 ms |
| Rounded corners and 70% opacity, reopening each placement | 736 ms | 390 ms | 268 ms |
| Rounded corners and opacity, decoded originals reused | 618 ms | 335 ms | 234 ms |

Both JPEG and transparent PNG outputs matched the native encoded bytes exactly.
The experiment did **not** parallelise shadows, ReportLab drawing, resource
resolution, EXIF GPS handling, SVG/CLP processing or text. It did not measure
end-to-end threaded page rendering or peak memory, and did not exercise masks,
CMYK sources, unusual EXIF orientations or every supported image format.

Decoded-cache rows exclude filling the cache: that took about 64–67 ms for the
two originals. Their RGB pixel data alone occupies about 47 MB before job copies
and intermediates. Repeated originals favour this cache; an album containing
mostly distinct photographs will benefit less. Threaded decoding itself still
showed a gain without a decoded cache. The operating-system file cache was warm.

### Files versus memory streams

For seven placements using the six encoded photo results plus a translucent
PNG, `ImageReader(BytesIO(encoded_data))` was compared with `ImageReader(path)`.
Median PDF creation/save time was 37 ms from streams versus 41 ms from files.
Both PDFs had the same size, image filters and rasterised pixels at 144 DPI.
File creation and original image encoding were outside this measurement.

This supports using encoded memory buffers as a future preparation result, but
does not suggest a large standalone performance win. Avoid silently replacing
the existing JPEG encoding step with `ImageReader(original_pil_image)`: that can
change compression, file size and the actual image pixels. In-memory JPEG bytes
preserve the existing lossy encoding and ReportLab's JPEG pass-through path.

## Proposed preparation boundary

```text
Serial owner: resolve resources and build immutable image requests
    -> bounded preparation jobs: decode / crop / resize / decorate / encode
    -> results consumed in existing paint order
    -> serial owner: shadows, canvas placement, links, borders and index
```

A request should identify one resolved rendering occurrence, rather than only
an XML object or source filename. Facing-page interpretation, crop geometry,
output resolution, quality, corners, opacity and masks can change its pixels.
The result can contain encoded bytes, pixel dimensions and resolved placement
metadata. A later extraction could also prepare the shadow bitmap, while keeping
its calibrated geometry and canvas placement in the existing drawing path.

### First implementation

`images/preparation.py` supplies the shared crop/resize and opacity operations,
immutable `PhotoRequest` values, `PreparedPhoto` results and a page-owned
`PhotoPreparationBatch`. At most the configured number of jobs are pending;
the calling thread can additionally hold the result currently being drawn.
The pool is created for the page batch and starts threads only when eligible
jobs are submitted. A decoded-source cache is not included.

`images.areas.preparePagePhotos` resolves requests for visible ordinary `.jpg`,
`.jpeg` and `.png` image tags. Backgrounds, masks/passepartouts, SVGs, missing
sources, saved index pictures, unknown corner shapes and GPS-enabled photos
retain their existing serial handling. Filename extensions select eligibility;
Pillow still identifies the actual source format and applies the existing
orientation rules. The serial and threaded paths use the same crop/resize helper.

The final cropped pixels remain available for serial shadow construction.
Placement uses the worker's encoded JPEG/PNG bytes through `ImageReader`,
preserving the existing compression and alpha semantics. Pending results are
joined and disposed even if preparation or page drawing raises an exception.
No canvas, XML tree, mutable conversion state or index is passed into a job.

### Nine-photo experiment

A preliminary nine-photo preparation-only batch gave the following medians
(five timed runs after warm-up, reopening each source for each placement):

| Preparation | Serial | One thread | Two threads | Three threads | Four threads |
| --- | ---: | ---: | ---: | ---: | ---: |
| Nine photos | 772 ms | 771 ms | 506 ms | 339 ms | 353 ms |

All encoded results matched the existing renderer. Variation was appreciable
between batches. Three threads can complete nine similarly expensive jobs in
three waves; that does not establish a three-photos-per-thread rule. Jobs have
different costs in real albums, and additional threads compete for memory
bandwidth and CPU. A small default plus a configurable limit is preferable to
calculating the thread count as the number of photos divided by three.

The implemented path was then measured against the pre-change renderer on a
complete nine-photo page: a 3 × 3 grid of 85 mm square frames, cropped to fill,
with borders and shadows. This uses the same two originals and a prepared
preview adapter. Six rounds rotated the order of the variants; the first round
was discarded. Pool creation/join, serial shadow drawing and temporary-file
cleanup are included. Every variant's 144 DPI preview pixels matched.

| Complete nine-photo page | Pre-change renderer | New serial path | Two threads | Three threads | Four threads |
| --- | ---: | ---: | ---: | ---: | ---: |
| Prepare and draw PDF page | 735 ms | 739 ms | 389 ms | 305 ms | 278 ms |
| Full preview including rasterisation and PNG | 987 ms | 986 ms | 654 ms | 558 ms | 538 ms |

The default of three is a practical choice for photo-dense pages. Four helped
less at the complete-preview level and retains more concurrent image data.
These warm results exclude initial font/resource setup, do not measure peak
memory, and do not predict performance on every machine. No fixed photo/thread
ratio is implied. The earlier preparation-only batch had different crop geometry
and ran separately; its timings should not be subtracted from this table.

Ownership rules for an implementation experiment:

- Each job owns its image objects and handles. Fully load and close source files
  in that job. Shared decoded originals must be loaded, immutable and retained
  until all consumers finish; give each job its own working copy.
- A session/worker owns the executor and any bounded cache, and shuts them down
  before cleaning files or closing shared originals. No conversion-time globals.
- Jobs do not mutate `ConversionState`, `AlbumIndex`, ReportLab font/document
  objects, or XML trees. Resolve configuration and resource choices first.
- Keep logging and missing-resource decisions deterministic. Return diagnostic
  records for serial handling where necessary. GPS extraction currently uses
  `warnings.catch_warnings`; Python 3.12 warning-filter state must not be assumed
  safe to manipulate independently from several jobs.
- Bound outstanding jobs and retained results as well as thread count. Python
  3.12 `Executor.map` collects inputs eagerly; do not submit a whole album and
  retain all prepared bitmaps. Page-level or small rolling look-ahead is enough.
- Consume futures in paint order. On a failure, cancel queued jobs and join
  running jobs before releasing their resources; cancellation cannot interrupt
  an already-running Pillow operation.
- Initially send unsupported cases through the existing serial renderer.
  Resource-backed masks, SVG and CLP need their own audit before opting in.

Pillow documents parallel processing of separate image objects and GIL release
in many operations. The linked thread-safety page describes the development
version; the measurements above used installed Pillow 13.0.0. The measured
parallel gain is stronger evidence for this particular workload than a general
claim that native code always releases the GIL.

## Other candidates and priorities

1. **Validate representative albums with the initial implementation.** Keep
   the serial setting as the comparison baseline. Existing rendering regressions
   cover crops, masks, corners, alpha and links. A focused mixed-page comparison
   additionally checks EXIF rotation, overlaps, serial SVG/empty-frame fallback
   and execution off the calling thread; another checks bounded failure cleanup.
2. **Measure full-album throughput and peak memory.** Include small pages where
   dispatch overhead may outweigh the gain. Compare serial/threaded output rather
   than writing tests for a matrix of worker counts. Further scheduling changes
   should be justified by measurements rather than a photos-per-thread formula.
3. **Then evaluate bounded reuse and outer concurrency.** A decoded-source cache
   can help repeated photos; a prepared-result cache can avoid repeating crop,
   resize and encoding after a move. Keys must include resource/configuration
   identity and all pixel-affecting settings. Independent preview processes
   multiply memory use and thread counts: measure them together before combining
   a process pool with per-process image pools.

Text is a lower priority on the measured samples. HTML normalisation, style
parsing and immutable character maps might be reusable, but ReportLab flowables
are mutable and consumed by layout. Wrapping retries, font substitution,
diagnostics and index recognition are interleaved with text layout. Do not share
`Paragraph` or frame instances between jobs or move index recognition to a
separate approximation of the text renderer. A text-heavy real album could
justify a separate profile later.

The profile also used ReportLab's pure-Python ASCII85 encoder. The publisher
offers the optional `rl-accel` package. Checking its benefit and deployment
compatibility is a smaller independent experiment; it was **not installed or
benchmarked here**. Avoid changing encoding defaults just to hide that cost.
Low-resolution JPEG decoding or cheaper resampling would change output pixels
and requires a separate quality decision.

## Repeating the investigation

For a first whole-conversion profile, use the normal configured environment and
a non-personal album, with all its resources available. Create an output folder
under `tests/temp`, then run from the repository root:

```text
python -m cProfile -o tests/temp/render-profile.pstats cewe2pdf.py --pages 2 --outFile tests/temp/render-profile.pdf album.mcf
```

Read the profile with `pstats.Stats(...).sort_stats('cumulative').print_stats(30)`
and repeat with `sort_stats('tottime')`. A whole conversion includes imports,
font/resource setup and PDF saving; profile page drawing separately with prepared
setup when investigating interactive latency. Confirm which MCF/resolved pages
the page filter actually rendered. A fast result with omitted pictures or
missing fonts is not a useful comparison.

The exploratory harnesses, captured encoded assets, candidate PDFs, profiles and
per-batch JSON results for this checkpoint are retained locally under
`tests/temp/converter-preparation-20261202`. They are disposable research outputs,
not runtime dependencies or approved reference results. The harnesses used a
neighbouring preview adapter and are not a supported benchmark interface.
The method and measured scope above are the maintained record; any future
implementation should provide a focused repeatable comparison using shared
preparation code, rather than maintain a duplicate crop pipeline.

## Sources

- [Pillow thread safety](https://pillow.readthedocs.io/en/latest/handbook/thread-safety.html)
  — separate image ownership and native parallel operations.
- [Python 3.12 concurrent futures](https://docs.python.org/3.12/library/concurrent.futures.html)
  — executor scheduling, eager submission, cancellation and shutdown.
- [ReportLab canvas model](https://docs.reportlab.com/reportlab/userguide/ch2_graphics/)
  — mutable transforms and drawing state.
- [PyMuPDF multiprocessing guidance](https://pymupdf.readthedocs.io/en/latest/recipes-multiprocessing.html)
  — complete PDF rendering must not be parallelised with threads.
- [Publisher's rl-accel package](https://pypi.org/project/rl-accel/)
  — optional ReportLab accelerator, not evaluated in this checkpoint.
