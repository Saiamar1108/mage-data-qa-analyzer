"""Central review workspace powered by the existing ReviewQueueService."""

from __future__ import annotations

import json
import sqlite3

import streamlit as st

from src.qa_analyst.ai.review_store import ReviewStateError, ReviewStatus
from src.qa_analyst.models.review import ReviewCategory, UnifiedReviewItem
from src.qa_analyst.ui.components.status_indicator import render_status
from src.qa_analyst.ui.components.tables import render_table
from src.qa_analyst.ui.review_controller import (
    ReviewUIError,
    get_review_service,
    perform_review_action,
    refresh_queue,
    sync_current_results,
)
from src.qa_analyst.ui.safe_display import safe_display_json
from src.qa_analyst.ui.session_state import REVIEW_ACTION_MESSAGE, REVIEW_ACTION_NONCE


_CATEGORY_LABELS = {
    ReviewCategory.STANDARDIZED_CASE: "Standardized Case",
    ReviewCategory.IMPROVEMENT: "Improvement",
    ReviewCategory.REWRITE: "AI Rewrite",
    ReviewCategory.MISSING_SCENARIO: "Missing Scenario",
}
_CATEGORY_BY_LABEL = {label: category for category, label in _CATEGORY_LABELS.items()}
_STATUS_BY_LABEL = {status.value: status for status in ReviewStatus}


def render_review_page(service=None) -> None:
    """Display the unified queue and forms whose decisions delegate to service."""
    st.title("Review & Approval")
    st.caption("Review immutable suggestions, record decisions, and retain an auditable history.")
    review_service = service or get_review_service()

    with st.expander("Current analysis results", expanded=False):
        st.caption("Register current generated results explicitly. Existing queue entries are preserved.")
        if st.button("Add Current Results to Review Queue", key="qa_register_review_results"):
            try:
                sync_current_results(st.session_state, review_service)
                st.success("Current results were added or matched to their existing immutable review records.")
            except (ReviewUIError, ReviewStateError, ValueError, OSError, sqlite3.Error):
                st.error("Current results could not be added. Check that standardization or suggestions were generated for this upload.")

    try:
        all_items = refresh_queue(st.session_state, review_service)
    except (ReviewStateError, OSError, ValueError, sqlite3.Error):
        st.error("The review queue could not be loaded from the local review store.")
        return

    action_message = st.session_state.pop(REVIEW_ACTION_MESSAGE, None)
    if action_message:
        st.success(action_message)

    if not all_items:
        st.info("The central review queue is empty. Generate results, then add them to the queue above.")
        return

    categories = sorted({_CATEGORY_LABELS[item.category] for item in all_items})
    statuses = sorted({item.status.value for item in all_items})
    modules = sorted({item.module_name for item in all_items if item.module_name})
    screens = sorted({item.screen_name for item in all_items if item.screen_name})
    filter_columns = st.columns(4)
    category_filter = filter_columns[0].selectbox("Category", ["All", *categories], key="qa_review_category")
    status_filter = filter_columns[1].selectbox("Status", ["All", *statuses], key="qa_review_status")
    module_filter = filter_columns[2].selectbox("Module", ["All", *modules], key="qa_review_module")
    screen_filter = filter_columns[3].selectbox("Screen", ["All", *screens], key="qa_review_screen")

    category = _CATEGORY_BY_LABEL.get(category_filter)
    status = _STATUS_BY_LABEL.get(status_filter)
    items = refresh_queue(
        st.session_state, review_service,
        category=category, status=status,
        module_name=None if module_filter == "All" else module_filter,
        screen_name=None if screen_filter == "All" else screen_filter,
    )
    st.metric("Queue items", len(items))
    render_table([_queue_row(item) for item in items], empty_message="No review items match the selected filters.")
    if not items:
        return

    labels = {_item_label(item): item.review_item_id for item in items}
    selected_label = st.selectbox("Select an item to review", list(labels), key="qa_review_selected_item")
    item_id = labels[selected_label]
    selected = next(item for item in items if item.review_item_id == item_id)
    _render_item(selected, review_service)


def _queue_row(item: UnifiedReviewItem) -> dict[str, object]:
    source = "; ".join(_source_label(reference) for reference in item.source_references)
    return {
        "Category": _CATEGORY_LABELS[item.category],
        "Status": item.status.value,
        "Module": item.module_name or "",
        "Screen": item.screen_name or "",
        "Source": source,
        "Created": item.created_at,
        "Updated": item.updated_at,
    }


def _item_label(item: UnifiedReviewItem) -> str:
    source = item.source_references[0] if item.source_references else None
    suffix = f" · row {source.original_row_number}" if source else ""
    return f"{_CATEGORY_LABELS[item.category]} · {item.status.value}{suffix} · {item.review_item_id}"


def _render_item(item: UnifiedReviewItem, service) -> None:
    st.divider()
    st.subheader(f"{_CATEGORY_LABELS[item.category]}")
    render_status(item.status.value)
    st.caption(f"Created {item.created_at} · Updated {item.updated_at} · reviewer identity is not authenticated or inferred")
    content = item.content
    _render_content(item, content)
    with st.expander("Source traceability", expanded=True):
        render_table([{
            "Source filename": ref.source_filename,
            "Worksheet": ref.worksheet_name,
            "Excel row": ref.original_row_number,
            "Test Case ID": ref.original_test_case_id or "",
            "Original scenario": ref.original_scenario or "",
        } for ref in item.source_references])
    with st.expander("Review history and audit events", expanded=True):
        try:
            events = service.events(item.review_item_id)
            render_table([{
                "Event": event.event_type,
                "From": event.from_status.value if event.from_status else "",
                "To": event.to_status.value if event.to_status else "",
                "Reviewer": event.reviewer or "",
                "Comment": event.comment or "",
                "Reason": event.reason or "",
                "Timestamp": event.created_at,
            } for event in events], empty_message="No audit events are available.")
        except (ReviewStateError, OSError, sqlite3.Error):
            st.error("Audit history could not be loaded for this item.")
    _render_action_forms(item, service)


def _render_content(item: UnifiedReviewItem, content: dict) -> None:
    # Avoid dumping unknown source columns or raw_data blobs into the UI.
    omitted = {"original_data", "unknown_columns", "content_hash", "review_status", "source_validation_issues"}
    rows = []
    for key, value in content.items():
        if key in omitted or value in (None, "", [], {}):
            continue
        if key == "original_values" and isinstance(value, dict):
            rows.extend({"Field": f"Original {field}", "Value": _display(value)} for field, value in value.items())
        elif key == "changes" and isinstance(value, list):
            for change in value:
                if isinstance(change, dict):
                    rows.append({"Field": f"Change: {change.get('field_name', '')}", "Value": _display(change.get("standardized_value"))})
                    rows.append({"Field": "Change reason", "Value": _display(change.get("reason"))})
        elif key in {
            "evidence", "explanation", "reason", "original_value", "suggested_value",
            "standardized_value", "rewritten_value", "original_scenario", "scenario", "title",
            "coverage_category", "module", "module_name", "screen_name", "preconditions",
            "test_steps", "expected_result", "priority", "test_case_id",
        }:
            rows.append({"Field": key.replace("_", " ").title(), "Value": _display(value)})
    render_table(rows, empty_message="This review item has no displayable suggestion fields.")
    with st.expander("Full immutable suggestion snapshot", expanded=False):
        # Redact unknown/source payload containers while keeping the stored record untouched.
        safe = {key: value for key, value in content.items() if key not in omitted}
        st.code(safe_display_json(safe), language="json")


def _render_action_forms(item: UnifiedReviewItem, service) -> None:
    nonce = st.session_state.get(REVIEW_ACTION_NONCE, 0)
    item_key = item.review_item_id
    if item.status in {ReviewStatus.PENDING_REVIEW, ReviewStatus.NEEDS_CLARIFICATION}:
        approval_comment = st.text_input("Optional approval comment", key=f"approve_comment_{item_key}_{nonce}")
        confirm_approval = st.checkbox(
            "I confirm approval of this immutable suggestion", key=f"confirm_approve_{item_key}_{nonce}"
        )
        if st.button("Confirm approval", type="primary", key=f"approve_{item_key}_{nonce}"):
            if confirm_approval:
                _action(service, item, "approve", comment=approval_comment)
            else:
                st.warning("Confirm approval before submitting this decision.")

        rejection_reason = st.text_area("Rejection reason (required)", key=f"reject_reason_{item_key}_{nonce}")
        rejection_comment = st.text_input("Optional rejection comment", key=f"reject_comment_{item_key}_{nonce}")
        confirm_rejection = st.checkbox(
            "I confirm rejection of this immutable suggestion", key=f"confirm_reject_{item_key}_{nonce}"
        )
        if st.button("Confirm rejection", key=f"reject_{item_key}_{nonce}"):
            if not confirm_rejection:
                st.warning("Confirm rejection before submitting this decision.")
            elif not rejection_reason.strip():
                st.warning("A rejection reason is required.")
            else:
                _action(service, item, "reject", reason=rejection_reason, comment=rejection_comment)

    else:
        st.info("Approval and rejection are unavailable for this status under the review state rules.")

    if item.status is not ReviewStatus.NEEDS_CLARIFICATION:
        clarification = st.text_area("Clarification request (required)", key=f"clarify_reason_{item_key}_{nonce}")
        clarification_comment = st.text_input("Optional clarification comment", key=f"clarify_comment_{item_key}_{nonce}")
        if st.button("Request clarification", key=f"clarify_{item_key}_{nonce}"):
            if not clarification.strip():
                st.warning("A clarification request is required.")
            else:
                _action(service, item, "clarify", reason=clarification, comment=clarification_comment)
    else:
        st.info("Clarification has already been requested. Resolve it or leave a comment.")

    comment = st.text_area("Add reviewer comment", key=f"comment_text_{item_key}_{nonce}")
    if st.button("Add comment", key=f"comment_{item_key}_{nonce}"):
        if not comment.strip():
            st.warning("Enter a comment before submitting.")
        else:
            _action(service, item, "comment", comment=comment)


def _action(service, item, action: str, *, reason: str | None = None, comment: str | None = None) -> None:
    try:
        perform_review_action(
            st.session_state, service, item_id=item.review_item_id,
            action=action, reason=reason, comment=comment,
        )
        st.session_state[REVIEW_ACTION_MESSAGE] = {
            "approve": "Suggestion approved. The central queue was refreshed.",
            "reject": "Suggestion rejected and retained in audit history. The queue was refreshed.",
            "clarify": "Clarification requested. The central queue was refreshed.",
            "comment": "Comment added to audit history. The queue was refreshed.",
        }[action]
        st.session_state[REVIEW_ACTION_NONCE] = st.session_state.get(REVIEW_ACTION_NONCE, 0) + 1
        st.rerun()
    except (ReviewStateError, ValueError, OSError, sqlite3.Error):
        st.error("The review action was not applied. The current review state and required fields were checked.")


def _source_label(reference) -> str:
    return f"{reference.source_filename} · {reference.worksheet_name} · row {reference.original_row_number}"


def _display(value) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
