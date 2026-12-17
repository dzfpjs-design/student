"""Check that the camera code in the bundled local agent matches the build checkout."""
import argparse
from pathlib import Path
from types import CodeType

from PyInstaller.archive.readers import CArchiveReader


CAMERA_MODULES = (
    'app', 'config', 'agent_runtime', 'document_lighting', 'daily_observed_report_source', 'daily_visual_evidence',
    'document_monitoring', 'document_frame_state', 'daily_observation_projection',
    'document_ocr_preview', 'document_operation_receipts', 'document_work_alignment',
    'daily_diagnostic_schema', 'daily_learner_progress', 'proactive_plan', 'proactive_practice',
    'learner_state', 'mistake_learning', 'teaching_notes', 'tutor_playback',
    'document_report_source_guard', 'document_vision', 'document_vision_regions',
    'worksheet_photo', 'worksheet_photo_gaps', 'worksheet_gap_review', 'worksheet_photo_consent', 'visual_capture_producer',
    'document_preview_accumulator', 'document_text_continuity', 'document_text_overlap',
    'document_preview_recovery', 'document_visual_registration', 'document_voice_source',
    'document_voice_question', 'agent_orchestrator', 'realtime_capability_tools', 'realtime_native_context',
    'local_media_ai', 'local_ocr.text_geometry', 'paper_writing_projection', 'paper_ocr_metadata',
    'worksheet_review_sections', 'worksheet_geometry', 'parent_worksheet_reading',
    'document_answer_regions', 'document_page_question_inventory', 'observed_question_regions',
    'document_printed_history', 'parent_assisted_pages', 'parent_paper_vision', 'parent_handwriting_reviews', 'parent_assisted_page_http', 'tutor_ocr_confirmation',
    'local_ocr.service', 'local_ocr.workflow', 'local_ocr.arithmetic_ink', 'local_ocr.arithmetic_region', 'local_ocr.arithmetic_focus',
    'local_ocr.resource_budget', 'local_ocr.runtime_adapter',
    'local_ocr.written_responses', 'local_ocr.faint_ink',
)


def verify_agent(executable, package_source):
    archive = CArchiveReader(str(executable))
    libraries = [name for name, entry in archive.toc.items() if entry[-1] == 'z']
    if len(libraries) != 1:
        raise ValueError('Expected one embedded Python module archive')
    library = archive.open_embedded_archive(libraries[0])
    for module in CAMERA_MODULES:
        name = 'home_study_agent.' + module
        if name not in library.toc:
            raise ValueError(f'Missing camera module: {name}')
        bundled = library.extract(name)
        source = package_source.joinpath(*module.split('.')).with_suffix('.py')
        if not isinstance(bundled, CodeType) or compile(
            source.read_bytes(), bundled.co_filename, 'exec', dont_inherit=True, optimize=0
        ) != bundled:
            raise ValueError(f'Stale camera module: {name}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('executable', type=Path)
    parser.add_argument('package_source', type=Path)
    args = parser.parse_args()
    verify_agent(args.executable, args.package_source)
    print(f'Verified {len(CAMERA_MODULES)} frozen camera modules against source')
