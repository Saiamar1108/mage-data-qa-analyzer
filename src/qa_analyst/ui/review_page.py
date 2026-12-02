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
from src.qa_analyst.ui.safe_display import safe_display_text
from src.qa_analyst.ui.safe_display import safe_display_json
from src.qa_analyst.ui.session_state import REVIEW_ACTION_MESSAGE, REVIEW_ACTION_NONCE


_CATEGORY_LABELS = {
    ReviewCategory.STANDARDIZED_CASE: "Standardized Case",
    ReviewCategory.IMPROVEMENT: "Improvement",
    ReviewCategory.REWRITE: "AI Rewrite",
    ReviewCategory.MISSING_SCENARIO: "Missing Scenario",
}
_CATEGORY_BY_LABEL = {label: category for category, label in _CATEGORY_LABELS.items()}
_STATUS_FILTERS = {
    "Pending": ReviewStatus.PENDING_REVIEW,
    "Approved": ReviewStatus.APPROVED,
    "Rejected": ReviewStatus.REJECTED,
    "Needs Clarification": ReviewStatus.NEEDS_CLARIFICATION,
}


def render_review_page(service=None, *, compact: bool = False, allow_registration: bool = True) -> None:
    """Display the unified queue and forms whose decisions delegate to service."""
    if not compact:
        st.title("Review & Approval")
        st.caption("Review immutable suggestions, record decisions, and retain an auditable history.")
    review_service = service or get_review_service()

    if allow_registration:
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
    modules = sorted({item.module_name for item in all_items if item.module_name})
    screens = sorted({item.screen_name for item in all_items if item.screen_name})
    filter_columns = st.columns(4)
    category_filter = filter_columns[0].selectbox("Category", ["All", *categories], key="qa_review_category")
    status_options = ["All", *_STATUS_FILTERS]
    status_filter = filter_columns[1].selectbox("Status", status_options, key="qa_review_status")
    module_filter = filter_columns[2].selectbox("Module", ["All", *modules], key="qa_review_module")
    screen_filter = filter_columns[3].selectbox("Screen", ["All", *screens], key="qa_review_screen")

    category = _CATEGORY_BY_LABEL.get(category_filter)
    status = _STATUS_FILTERS.get(status_filter)
    items = refresh_queue(
        st.session_state, review_service,
        category=category, status=status,
        module_name=None if module_filter == "All" else module_filter,
        screen_name=None if screen_filter == "All" else screen_filter,
    )
    st.metric("Queue items", len(items))
    render_table([_queue_row(item) for item in items], empty_message="No review items match the selected filters.")
    _render_bulk_review(items, review_service)
    if not items:
        return

    labels = {_item_label(item): item.review_item_id for item in items}
    selected_label = st.selectbox("Select an item to review", list(labels), key="qa_review_selected_item")
    item_id = labels[selected_label]
    selected = next(item for item in items if item.review_item_id == item_id)
    with st.expander("Individual review details", expanded=False):
        _render_item(selected, review_service)


def _render_bulk_review(items: tuple[UnifiedReviewItem, ...], service) -> None:
    """Offer confirmed bulk actions for visible, centrally Pending standard cases."""
    pending = tuple(
        item for item in items
        if item.category is ReviewCategory.STANDARDIZED_CASE
        and item.status is ReviewStatus.PENDING_REVIEW
    )
    nonce = st.session_state.get(REVIEW_ACTION_NONCE, 0)
    prefix = "qa_bulk_standardized_case_"
    keys = {item.review_item_id: f"{prefix}{nonce}_{item.review_item_id}" for item in pending}
    for key in tuple(st.session_state):
        if key.startswith(prefix) and key not in keys.values():
            st.session_state.pop(key, None)

    st.subheader("Bulk review · standardized cases")
    st.caption("Only visible Pending Review standardized records are selectable. Source filename, worksheet, and Excel row distinguish duplicate or missing case IDs.")
    if st.button("Select All Pending", key=f"qa_select_all_pending_{nonce}", disabled=not pending):
        for item in pending:
            st.session_state[keys[item.review_item_id]] = True

    for item in pending:
        source = item.source_references[0] if item.source_references else None
        selection_label = (
            f"Select · {safe_display_text(source.source_filename)} · "
            f"{safe_display_text(source.worksheet_name)} · row {source.original_row_number}"
            if source else f"Select · {item.review_item_id}"
        )
        left, details = st.columns([1, 5], vertical_alignment="center")
        left.checkbox(selection_label, key=keys[item.review_item_id])
        details.markdown(
            f"**{safe_display_text(_case_title(item))}**  \n"
            f"{safe_display_text(item.module_name or 'Module not provided')} · "
            f"{safe_display_text(item.screen_name or 'Screen not provided')}"
        )

    selected_ids = tuple(
        item.review_item_id for item in pending if st.session_state.get(keys[item.review_item_id], False)
    )
    st.markdown(f"**{len(selected_ids)} selected**")
    if not selected_ids:
        return

    confirm_approve = st.checkbox(
        f"Confirm approval of {len(selected_ids)} selected standardized case(s)",
        key=f"qa_confirm_bulk_approve_{nonce}",
    )
    if st.button("Approve Selected", type="primary", key=f"qa_bulk_approve_{nonce}"):
        if not confirm_approve:
            st.warning("Confirm the selected approvals before submitting.")
        else:
            _apply_bulk_decision(service, selected_ids, action="approve")

    rejection_reason = st.text_area(
        "Rejection reason for selected cases (required)",
        key=f"qa_bulk_rejection_reason_{nonce}",
    )
    confirm_reject = st.checkbox(
        f"Confirm rejection of {len(selected_ids)} selected standardized case(s)",
        key=f"qa_confirm_bulk_reject_{nonce}",
    )
    if st.button("Reject Selected", key=f"qa_bulk_reject_{nonce}"):
        if not confirm_reject:
            st.warning("Confirm the selected rejections before submitting.")
        elif not rejection_reason.strip():
            st.warning("A rejection reason is required for bulk rejection.")
        else:
            _apply_bulk_decision(service, selected_ids, action="reject", reason=rejection_reason)


def _apply_bulk_decision(
    service,
    selected_ids: tuple[str, ...],
    *,
    action: str,
    reason: str | None = None,
) -> None:
    """Recheck central Pending state, then apply one audited service action per item."""
    state = st.session_state
    try:
        fresh_pending = service.list_queue(
            category=ReviewCategory.STANDARDIZED_CASE,
            status=ReviewStatus.PENDING_REVIEW,
        )
    except (ReviewStateError, OSError, ValueError, sqlite3.Error):
        st.error("The current review state could not be checked. No bulk action was applied.")
        return

    eligible = {item.review_item_id for item in fresh_pending}
    applied = 0
    skipped = 0
    failed = 0
    for item_id in selected_ids:
        if item_id not in eligible:
            skipped += 1
            continue
        try:
            perform_review_action(
                state, service, item_id=item_id, action=action, reason=reason,
            )
            applied += 1
        except (ReviewStateError, ReviewUIError, ValueError, OSError, sqlite3.Error):
            failed += 1

    try:
        refresh_queue(state, service)
    except (ReviewStateError, OSError, ValueError, sqlite3.Error):
        st.error("Some decisions may have been recorded, but the queue could not be refreshed. Reload the review stage to verify current status.")
        return

    verb = "approved" if action == "approve" else "rejected"
    messages = []
    if applied:
        messages.append(f"{applied} standardized case(s) {verb}. Each decision was recorded in central review history.")
    if skipped or failed:
        messages.append(f"{skipped + failed} selected case(s) were not changed because their current review state had changed or the review service rejected the action.")
    state[REVIEW_ACTION_MESSAGE] = " ".join(messages) or "No selected cases were changed because none remain Pending Review."
    state[REVIEW_ACTION_NONCE] = state.get(REVIEW_ACTION_NONCE, 0) + 1
    st.rerun()


def _case_title(item: UnifiedReviewItem) -> str:
    """Return a safe, known title field from a standardized snapshot."""
    content = item.content
    for key in ("scenario", "original_scenario", "title"):
        value = content.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "Scenario text not provided"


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
