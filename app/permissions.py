"""Every authorization rule in one file. The UI hides buttons, but these checks are
what actually protect the data, for browser and curl/Postman callers alike.

Status code choices
-------------------
401  no valid login (security.require_user).
404  a PO you are not allowed to *see*. We answer "not found" rather than 403 so
     a creator can't probe IDs to learn which POs exist or how many there are.
403  a PO you *can* see but an action you may not take on it: approving
     without the Approver role, approving your own PO, an approver editing.
409  the action is allowed for you, but not in the PO's current status
     (approve twice, edit a SUBMITTED PO...).
"""
from __future__ import annotations

from .db import APPROVED, DRAFT, REJECTED, SUBMITTED, PurchaseOrder, User
from .errors import AppError

EDITABLE = (DRAFT, REJECTED)


def can_view(user: User, po: PurchaseOrder) -> bool:
    # Rule 4: creators see only their own POs.
    if po.created_by == user.id:
        return True
    # Rule 7: approvers see everything that has entered the approval flow.
    # Other people's drafts stay private until submitted.
    return user.is_approver and po.status != DRAFT


def ensure_can_view(user: User, po: PurchaseOrder | None) -> PurchaseOrder:
    if po is None or not can_view(user, po):
        raise AppError(404, "Purchase order not found.")
    return po


def ensure_creator_role(user: User) -> None:
    if not user.is_creator:
        raise AppError(403, "Only users with the Creator role can create purchase orders.")


def ensure_can_edit(user: User, po: PurchaseOrder) -> None:
    ensure_can_view(user, po)
    if po.created_by != user.id:
        raise AppError(403, "Only the person who created this PO can change it. Approvers don't edit PO contents.")
    if po.status not in EDITABLE:
        raise AppError(409, f"This PO is {po.status} and locked; it can only be edited while DRAFT or REJECTED.")


def ensure_can_submit(user: User, po: PurchaseOrder) -> None:
    ensure_can_view(user, po)
    if po.created_by != user.id:
        raise AppError(403, "Only the person who created this PO can submit it.")
    if po.status not in EDITABLE:
        raise AppError(409, f"This PO is already {po.status}.")


def ensure_can_decide(user: User, po: PurchaseOrder | None) -> PurchaseOrder:
    """Approve / reject. Order matters: role first, so a creator learns nothing about the PO."""
    if not user.is_approver:                      # Rule 2
        raise AppError(403, "Only Approvers can approve or reject purchase orders.")
    po = ensure_can_view(user, po)
    if po.created_by == user.id:                  # Rule 3, whatever other roles they hold
        raise AppError(403, "You can't approve or reject a PO you created.")
    if po.status != SUBMITTED:                    # Rule 5
        raise AppError(409, f"Only SUBMITTED POs can be decided; this one is {po.status}.")
    return po


def allowed_actions(user: User, po: PurchaseOrder) -> dict[str, bool]:
    """What the UI should offer. Purely cosmetic - the ensure_* checks above are the real gate."""
    own = po.created_by == user.id
    return {
        "edit": own and po.status in EDITABLE,
        "submit": own and po.status in EDITABLE,
        "decide": user.is_approver and not own and po.status == SUBMITTED,
    }


__all__ = [
    "APPROVED", "DRAFT", "REJECTED", "SUBMITTED", "EDITABLE",
    "can_view", "ensure_can_view", "ensure_creator_role", "ensure_can_edit",
    "ensure_can_submit", "ensure_can_decide", "allowed_actions",
]
