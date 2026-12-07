"""Passepartout discovery tolerates unrelated XML in a resource search tree."""

from pathlib import Path
import sys

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))
from testutils import configureTestImportPaths
configureTestImportPaths(__file__)

from decorations.passepartout import Passepartout


def test_untyped_decorations_do_not_interrupt_resource_discovery(tmp_path):
    scratch = tmp_path / 'scratch'
    scratch.mkdir()
    (scratch / 'sample-area.xml').write_text(
        '<area areatype="textarea"><decoration/></area>', encoding='utf-8')
    descriptor = tmp_path / 'frame.xml'
    descriptor.write_text(
        '<decorations><decoration/><decoration type=""/>'
        '<decoration type="fading" designElementId="1" id="example">'
        '<fading designElementType="passepartout" file="mask.svg"/>'
        '</decoration></decorations>', encoding='utf-8')

    assert Passepartout.buildElementIdIndex([str(tmp_path)]) == {1: str(descriptor)}


if __name__ == '__main__':
    raise SystemExit(pytest.main([__file__, '-q', *sys.argv[1:]]))
