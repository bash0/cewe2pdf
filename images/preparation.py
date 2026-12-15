"""Bounded photo preparation; only the calling thread touches the PDF canvas."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from io import BytesIO
from math import sqrt
from typing import Any

from PIL import Image

from decorations.corners import CornersInfo, applyCornerMask
from images.utils import autorot


def savePhoto(image, destination, quality):
    """Use the same encoding for file-backed and in-memory photos."""
    if image.mode in ('RGBA', 'LA', 'P', '1'):
        image.save(destination, 'PNG')
    elif image.mode in ('RGB', 'L', 'CMYK'):
        image.save(destination, 'JPEG', quality=quality)
    else:
        with image.convert('RGBA') as converted:
            converted.save(destination, 'PNG')


def cropAndResize(image, cutout, size, resolution, resampling):
    """Preserve CEWE crop rounding and the converter's downsample threshold."""
    left, top, scale = cutout
    width, height = size
    # Pillow clips values above 255 on direct conversion to RGB. Map the
    # entire unsigned 16-bit range before resampling, masking or applying alpha.
    if image.mode.startswith('I;16'):
        image = image.convert('I').point(lambda value: (value + 128) / 257).convert('L')
    cropped = image.crop((int(0.5 - left / scale), int(0.5 - top / scale),
        int(0.5 - left / scale + width / scale), int(0.5 - top / scale + height / scale)))
    target = (int(0.5 + width * resolution / 254.0), int(0.5 + height * resolution / 254.0))
    factor = sqrt(target[0] * target[1] / float(cropped.width * cropped.height))
    if factor <= 0.8:
        try:
            return cropped.resize(target, resampling)
        finally:
            cropped.close()
    return cropped


def applyOpacity(image, opacity):
    """Scale existing alpha rather than replacing corners or a mask's alpha."""
    if opacity == 1:
        return image
    result = image.convert('RGBA')
    result.putalpha(result.getchannel('A').point(lambda value: int(value * opacity)))
    return result


@dataclass(frozen=True)
# A request explicitly carries all pixel-affecting settings across the boundary.
# pylint: disable-next=too-many-instance-attributes
class PhotoRequest:
    """Resolved values only: no XML, canvas, configuration or mutable run state."""

    path: str
    cutout: tuple[float, float, float]
    size: tuple[float, float]
    resolution: int
    resampling: Any
    quality: int
    corners: CornersInfo
    opacity: float


@dataclass
class PreparedPhoto:
    """Keep the final pixels for shadows and identical encoded bytes for placement."""

    image: Image.Image
    encoded: bytes

    def close(self):
        self.image.close()


def preparePhoto(request):
    """Own all Pillow handles in this job; return only its final image and bytes."""
    with ExitStack() as images:
        original = images.enter_context(Image.open(request.path))
        oriented = autorot(original)
        if oriented is not original:
            images.callback(oriented.close)
        cropped = cropAndResize(oriented, request.cutout, request.size,
            request.resolution, request.resampling)
        images.callback(cropped.close)
        rounded = applyCornerMask(cropped, request.corners, request.size[0])
        if rounded is not cropped:
            images.callback(rounded.close)
        final = applyOpacity(rounded, request.opacity)
        if final is not rounded:
            images.callback(final.close)
        with BytesIO() as encoded:
            savePhoto(final, encoded, request.quality)
            # The returned pixels are owned independently of all job intermediates.
            return PreparedPhoto(final.copy(), encoded.getvalue())


class PhotoPreparationBatch:
    """Page-owned look-ahead with at most ``workers`` unfinished/retained jobs.

    Requests arrive in paint order. Jobs never touch ReportLab or shared state.
    On an early page failure, join jobs before closing their returned images.
    """

    def __init__(self, requests, workers):
        self.requests = iter(requests)
        self.workers = workers
        self.executor: ThreadPoolExecutor | None = None
        self.pending = {}

    def __enter__(self):
        try:
            if self.workers > 1:
                self.executor = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix='photo-prepare')
                self._fill()
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def _fill(self):
        # Serial batches leave the requests untouched for the drawing path.
        if self.executor is None:
            return
        while len(self.pending) < self.workers:
            item = next(self.requests, None)
            if item is None:
                return
            key, request = item
            self.pending[key] = self.executor.submit(preparePhoto, request)

    def take(self, key):
        """Transfer one result to the caller; that caller must close it."""
        future = self.pending.pop(key, None)
        if future is None:
            return None
        result = future.result()
        try:
            self._fill()
        except BaseException:
            result.close()
            raise
        return result

    def __exit__(self, exceptionType, exceptionValue, traceback):
        if self.executor is not None:
            self.executor.shutdown(wait=True, cancel_futures=True)
        for future in self.pending.values():
            if not future.cancelled() and future.exception() is None:
                future.result().close()
        self.pending.clear()
        return False
