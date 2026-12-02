"""Document-camera frame signals used to schedule capture and OCR."""

DOCUMENT_FRAME_STATES = frozenset({
    "no_page", "stabilizing", "scene_motion", "occluded", "page_changed", "stable", "capture_failed",
})


def normalize_document_frame_state(value):
    """Older clients called a change in the image 'writing' without measuring writing."""
    return "scene_motion" if value == "writing" else value
