"""Failures reach callers without losing cleanup or later rendering operations."""

from contextlib import closing
import logging
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))
from testutils import configureTestImportPaths
configureTestImportPaths(__file__)

from cewe2pdf import collectArgsAndConvert, convertMcf
from conversion.albumConversionSession import AlbumConversionSession
from conversion.errors import ConversionError
from infrastructure.extraLoggers import configlogger


@pytest.fixture
def album(tmp_path):
    path = tmp_path / 'album.mcf'
    pages = ''.join(f'<page type="normalpage" pagenr="{number}">'
        '<bundlesize width="600" height="600"/></page>' for number in (1, 2, 3))
    path.write_text('<fotobook productname="MEM3" imagedir="">'
        f'<articleConfig totalpages="3"/>{pages}</fotobook>', encoding='utf-8')
    return path


def test_failed_page_is_reported_after_later_pages_are_saved(album, tmp_path):
    output = tmp_path / 'incomplete.pdf'
    visited = []
    temporary = tmp_path / 'owned-image.tmp'
    temporary.write_bytes(b'owned')

    def draw(*args, state, **_kwargs):
        page_number = args[7]
        visited.append(page_number)
        if page_number == 2:
            # Simulate failure inside an unfinished graphics operation. Neither
            # the annotation nor the saved transform belongs to the next page.
            args[9].saveState()
            args[9].linkURL('https://example.org/partial', (10, 10, 50, 30))
            args[9].drawString(10, 30, 'Partial page')
            args[9].translate(1000, 1000)
            state.temporary_files.append(str(temporary))
            raise ValueError()  # An exception need not have args[0] or a message.
        if page_number == 3:
            assert args[9].getPageNumber() == 2
            assert args[9].absolutePosition(10, 10) == (10, 10)
            assert not args[9].state_stack
        args[9].drawString(10, 10, f'Page {page_number}')

    with patch('cewe2pdf.processElements', side_effect=draw), \
            patch.object(AlbumConversionSession, '_createIndexOutput') as index:
        with pytest.raises(ConversionError, match='Conversion incomplete') as caught:
            convertMcf(str(album), False, outputFileName=str(output))
    assert visited == [1, 2, 3]
    failure, = caught.value.failed_pages
    assert (failure.page_number, failure.mcf_page_number, failure.error_type) == (2, '2', 'ValueError')
    assert failure.message == ''
    assert caught.value.output_file_name == str(output)
    assert not temporary.exists()
    index.assert_not_called()
    with pymupdf.open(output) as document:
        assert len(document) == 2
        assert not document[1].get_links()
        assert 'Partial page' not in document[1].get_text()
        assert 'Page 3' in document[1].get_text()


def test_save_failure_does_not_run_final_processing(album, tmp_path):
    with patch('conversion.albumConversionSession.canvas.Canvas.save', side_effect=OSError('disk full')), \
            patch.object(AlbumConversionSession, '_createIndexOutput') as index:
        with pytest.raises(ConversionError, match='Could not save') as caught:
            convertMcf(str(album), False, outputFileName=str(tmp_path / 'failed.pdf'))
    assert isinstance(caught.value.__cause__, OSError)
    assert caught.value.output_file_name is None
    index.assert_not_called()


def test_final_processing_failure_identifies_saved_pdf(album, tmp_path):
    output = tmp_path / 'unfinished.pdf'
    with patch.object(AlbumConversionSession, '_addWebLinks', side_effect=ValueError('bad link')):
        with pytest.raises(ConversionError, match='final processing failed') as caught:
            convertMcf(str(album), False, outputFileName=str(output))
    assert output.exists() and caught.value.output_file_name == str(output)
    assert isinstance(caught.value.__cause__, ValueError)


@pytest.mark.parametrize('xml', ['not XML', '<other/>', '<fotobook/>'])
def test_bad_input_preserves_existing_pdf_and_releases_handlers(tmp_path, xml):
    source = tmp_path / 'bad.mcf'
    source.write_text(xml, encoding='utf-8')
    output = tmp_path / 'existing.pdf'
    output.write_bytes(b'previous PDF contents')
    root_handlers, config_handlers = list(logging.getLogger().handlers), list(configlogger.handlers)
    with pytest.raises(ConversionError):
        convertMcf(str(source), False, outputFileName=str(output))
    assert output.read_bytes() == b'previous PDF contents'
    assert logging.getLogger().handlers == root_handlers
    assert configlogger.handlers == config_handlers


def test_output_validation_releases_automatic_log_and_handlers(tmp_path):
    source = tmp_path / 'album.mcf'
    root_handlers = list(logging.getLogger().handlers)
    with pytest.raises(ConversionError, match='not a file'):
        convertMcf(str(source), False, outputFileName=str(tmp_path), automaticWindows=True)
    assert logging.getLogger().handlers == root_handlers
    # Reopening/replacing this log also verifies the Windows file handle closed.
    log = Path(str(source) + '.log')
    log.rename(tmp_path / 'closed.log')
    assert 'not a file' in (tmp_path / 'closed.log').read_text(encoding='utf-8')


def test_mcfx_setup_failure_releases_extracted_folder(tmp_path):
    archive = tmp_path / 'bad.mcfx'
    with closing(sqlite3.connect(archive)) as connection:
        connection.execute('CREATE TABLE Files (Filename TEXT, Data BLOB, LastModified INTEGER)')
        connection.execute('INSERT INTO Files VALUES (?, ?, ?)', ('data.mcf', b'<other/>', 0))
        connection.commit()
    extracted = []
    create_temporary = tempfile.TemporaryDirectory

    def track_temporary():
        folder = create_temporary()
        extracted.append(folder)
        return folder

    with patch('mcfx.tempfile.TemporaryDirectory', side_effect=track_temporary):
        with pytest.raises(ConversionError):
            convertMcf(str(archive), False, outputFileName=str(tmp_path / 'failed.pdf'))
    assert extracted and not Path(extracted[0].name).exists()


def test_message_totals_are_reported_without_comparing_legacy_expectations(album, tmp_path, capsys):
    (tmp_path / 'cewe2pdf.ini').write_text(
        '[DEFAULT]\ncewe_folder =\nexpectedLoggingMessageCounts =\n'
        '    root: ERROR[99], WARNING[99], INFO[99]\n', encoding='utf-8')
    assert convertMcf(str(album), False, outputFileName=str(tmp_path / 'complete.pdf')) is True
    summary = capsys.readouterr().out
    assert 'Total message counts' in summary and 'cewe2pdf.config:' in summary
    assert re.search(r'\n root: +.*INFO\[\d+\]', summary)
    assert 'versus expected' not in summary


@pytest.mark.parametrize('case', ['success', 'missing', 'missing-mcfx', 'incomplete'])
def test_cli_exit_status_matches_conversion_outcome(album, tmp_path, case):
    source = album
    if case == 'missing':
        source = tmp_path / 'missing.mcf'
    elif case == 'missing-mcfx':
        source = tmp_path / 'missing.mcfx'
    elif case == 'incomplete':
        source.write_text(source.read_text(encoding='utf-8').replace(
            'pagenr="2">', 'pagenr="2"><area areatype="textarea">'
            '<position left="0" top="0" width="invalid" height="10" rotation="0"/></area>'),
            encoding='utf-8')
    result = subprocess.run([sys.executable, str(PROJECT_ROOT / 'cewe2pdf.py'), str(source),
        '--outFile', str(tmp_path / 'output.pdf')], cwd=PROJECT_ROOT,
        capture_output=True, text=True, encoding='utf-8', errors='replace', check=False,
        env=dict(os.environ, PYTHONIOENCODING='utf-8'))
    assert result.returncode == (0 if case == 'success' else 1), result.stdout + result.stderr
    if case != 'success':
        assert 'Conversion failed' in result.stdout + result.stderr
    if case == 'incomplete':
        assert 'Conversion incomplete' in result.stdout + result.stderr
        with pymupdf.open(tmp_path / 'output.pdf') as document:
            assert len(document) == 2


def test_explorer_reports_failure_instead_of_created_pdf():
    # Replace only the CLI's os reference; changing the shared os.name also
    # makes pathlib attempt to instantiate WindowsPath on Linux/macOS.
    with patch('sys.argv', ['cewe2pdf', '--automatic', 'album.mcf']), \
            patch('cewe2pdf.os', SimpleNamespace(name='nt', path=os.path)), \
            patch('cewe2pdf.convertMcf', side_effect=ConversionError('incomplete output')), \
            patch('cewe2pdf.showMessage') as message:
        assert collectArgsAndConvert() is False
    assert message.call_count == 1
    assert 'incomplete output' in message.call_args.args[0]
    assert message.call_args.kwargs['error'] is True


if __name__ == '__main__':
    raise SystemExit(pytest.main([__file__, '-q', *sys.argv[1:]]))
