"""Failures which an application embedding the converter can inspect."""

from dataclasses import dataclass


@dataclass(frozen=True)
class PageFailure:
    """One failed rendering operation, using CEWE's resolved page numbering."""

    page_number: int
    mcf_page_number: str | None
    page_type: str
    error_type: str
    message: str


class ConversionError(RuntimeError):
    """A failed conversion, optionally retaining a best-effort PDF for inspection.

    ``output_file_name`` is supplied only after the primary PDF was saved.
    A saved PDF can contain omitted or partially drawn pages and is not approved
    output. ``failed_pages`` describes the failed resolved rendering operations.
    """

    def __init__(self, message, failed_pages=(), output_file_name=None):
        super().__init__(message)
        self.failed_pages = tuple(failed_pages)
        self.output_file_name = output_file_name


def raiseForPageFailures(failures, output_file_name=None):
    """Use one incomplete-rendering contract for disk and in-memory output."""
    if not failures:
        return
    numbers = ', '.join(str(number) for number in sorted({item.page_number for item in failures}))
    output = (f'A best-effort PDF was saved to {output_file_name}; '
        'it may contain missing or partially drawn pages.' if output_file_name else
        'No complete PDF result was produced.')
    raise ConversionError(f'Conversion incomplete: rendering failed on page(s) {numbers}. {output}',
        failed_pages=failures, output_file_name=output_file_name)
