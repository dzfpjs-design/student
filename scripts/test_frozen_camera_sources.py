import shutil
from pathlib import Path

import pytest
from PyInstaller.archive.writers import CArchiveWriter, ZlibArchiveWriter

from verify_frozen_camera_sources import CAMERA_MODULES, verify_agent


def test_camera_module_archive_matches_checkout_and_rejects_missing_or_old_code(tmp_path):
    source = Path(__file__).resolve().parents[1] / 'services/local_agent/src/home_study_agent'
    checkout = tmp_path / 'source'
    modules = []
    code = {}
    for module in CAMERA_MODULES:
        relative = Path(*module.split('.')).with_suffix('.py')
        path = checkout / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / relative, path)
        name = 'home_study_agent.' + module
        modules.append((name, str(path), 'PYMODULE'))
        code[name] = compile(path.read_bytes(), str(path), 'exec', dont_inherit=True, optimize=0)

    def freeze(entries):
        pyz = tmp_path / 'PYZ.pyz'
        package = tmp_path / 'agent.pkg'
        ZlibArchiveWriter(str(pyz), entries, code)
        CArchiveWriter(str(package), [('PYZ.pyz', str(pyz), False, 'z')], 'python')
        return package

    package = freeze(modules)
    verify_agent(package, checkout)
    for component in ('worksheet_review_sections', 'document_voice_question'):
        module = 'home_study_agent.' + component
        with pytest.raises(ValueError, match=f'Missing camera module: {module}'):
            verify_agent(freeze([entry for entry in modules if entry[0] != module]), checkout)
    package = freeze(modules)
    with (checkout / 'local_ocr/faint_ink.py').open('a', encoding='utf-8') as stream:
        stream.write('\nCAMERA_FIXTURE_REVISION = 2\n')
    with pytest.raises(ValueError, match=r'Stale camera module: home_study_agent\.local_ocr\.faint_ink'):
        verify_agent(package, checkout)
    with pytest.raises(ValueError, match=r'Missing camera module: home_study_agent\.local_ocr\.faint_ink'):
        verify_agent(freeze(modules[:-1]), checkout)
