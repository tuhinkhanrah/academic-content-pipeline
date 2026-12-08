"""Compatibility imports for the command-specific processor modules."""

from .processors.shared import (
    _xml_syntax_error,
    _question_signature,
    _check_preserved_questions,
    _repair_malformed_xml,
    load_yaml_or_json_file,
    resolve_output_layout,
    find_existing_output,
    build_generated_output_stem,
    build_paper_metadata,
    write_json_atomically,
    write_text_atomically,
)
from .processors.difficulty import (
    DEFAULT_DIFFICULTY_MIX,
    _normalize_subject_key,
    _parse_difficulty_mix,
    _allocate_subject_difficulty_counts,
    resolve_difficulty_mix,
    build_chapter_difficulty_hint,
    build_chapter_difficulty_contract,
    build_global_difficulty_hint,
    build_subject_difficulty_contract,
)
from .processors.question_types import (
    _question_type_entries,
    _validate_chapter_grading_support,
    build_question_type_contract,
    resolve_separate_question_type_allocations,
    resolve_adaptive_question_type_profile,
    parse_adaptive_question_type_plan,
)
from .processors.tutorial import (
    TutorialPromptSpec,
    TutorialPromptResolver,
    TutorialSystemPromptResolver,
    build_tutorial_system_instruction,
    build_tutorial_language_instruction,
    TutorialGenerator,
)
from .processors.extractor import (
    flag_unreviewed_grading,
    load_question_checkpoint,
    is_valid_empty_question_response,
    is_ncert_exemplar_source,
    ncert_exemplar_section_context,
    validate_ncert_exemplar_questions,
    validate_ncert_exemplar_files,
    QuestionPaperExtractor,
)
from .processors.questions import (
    is_valid_moodle_xml_question_file,
    QuestionGenerator,
)
from .processors.paper import (
    PaperGenerator,
)
