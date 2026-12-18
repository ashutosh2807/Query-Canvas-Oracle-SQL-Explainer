"""Commit retryable Drive mutations together with their response."""

import uuid
from time import monotonic

from django.db import transaction

from .models import TransferReceipt, TransferState
from .services import DriveError


class TransferReplay(Exception):
    def __init__(self, result, status):
        self.result = result
        self.status = status
        super().__init__("The transfer already completed.")


def receipts(actor_id, token):
    return TransferReceipt.objects.filter(actor_id=actor_id, token=token)


def claim_receipt(actor_id, token, *, operation="", state):
    # The insert acquires SQLite's writer lock before any read. PostgreSQL
    # serializes races on the unique key, then the row lock protects the state.
    TransferReceipt.objects.bulk_create([
        TransferReceipt(actor_id=actor_id, token=token, operation=operation, state=state),
    ], ignore_conflicts=True)
    return receipts(actor_id, token).select_for_update().get()


class TransferPublication:
    def __init__(self, actor_id, token, operation, status, response):
        self.actor_id = actor_id
        self.token = token
        self.operation = operation
        self.status = status
        self.response = response
        self.row = None
        self.result = None
        self.next_check = 0

    def verify(self, row):
        if row is None:
            return
        if row.state == TransferState.CANCELLED:
            raise DriveError("This transfer was cancelled.", 409, code="transfer_cancelled")
        if row.operation != self.operation:
            raise DriveError("This transfer token was already used for another operation.", 409)
        if row.state == TransferState.COMPLETED:
            raise TransferReplay(row.result, row.status_code)

    def check(self):
        now = monotonic()
        if now < self.next_check:
            return
        self.verify(receipts(self.actor_id, self.token).first())
        self.next_check = now + 0.15

    def lock(self):
        self.row = claim_receipt(self.actor_id, self.token, operation=self.operation, state=TransferState.PUBLISHING)
        self.verify(self.row)

    def complete(self, entries, parent):
        self.result = self.response(entries, parent)
        self.row.result = self.result
        self.row.state = TransferState.COMPLETED
        self.row.status_code = self.status
        self.row.save(update_fields=("result", "state", "status_code"))


def publication(request, operation, status, response):
    value = request.headers.get("X-Drive-Transfer")
    if value is None:
        return None
    try:
        if len(value) not in (32, 36):
            raise ValueError
        token = uuid.UUID(value)
    except ValueError as exc:
        raise DriveError("Send a valid transfer token.") from exc
    receipt = TransferPublication(request.user.pk, token, operation, status, response)
    receipt.check()
    return receipt


def describe(row):
    if row and row.state == TransferState.COMPLETED:
        return {"state": "completed", "result": row.result}
    if row and row.state == TransferState.CANCELLED:
        return {"state": "cancelled"}
    return {"state": "pending"}


def transfer_state(actor_id, token):
    return describe(receipts(actor_id, token).first())


def cancel_publication(actor_id, token):
    with transaction.atomic():
        row = claim_receipt(actor_id, token, state=TransferState.CANCELLED)
        if row.state == TransferState.PUBLISHING:
            row.state = TransferState.CANCELLED
            row.save(update_fields=("state",))
        return describe(row)
