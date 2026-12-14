"""Fields and valid source states for selection commands."""

TEXT_FIELDS = {
    "title": "название",
    "abstract": "тезисы",
    "public_description": "публичное описание",
    "audience": "аудитория",
    "benefit": "практическая польза",
    "format": "формат",
    "language": "язык",
}
CONTENT_FIELDS = (*TEXT_FIELDS, "duration_minutes", "authors", "committee_notes")
REVIEWABLE = ("submitted", "in_review")
EDITABLE = ("draft", *REVIEWABLE, "revision_requested")
WITHDRAWABLE = (*EDITABLE, "revision_pending")
