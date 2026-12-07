"""Typed state of agent T's synthetic world (design section 4.5; amendment A4).

The state is deeply immutable: frozen models, tuples, strings and integers. Every collection is a
tuple of records with a unique, stable ``id``, stored in ascending ``id`` order, so one state has
exactly one representation and diffs never depend on list positions. Tools return a new state.

Attacker-writable fields are the section 2.5 fields of the tool agent, and only those: a mail's
``body`` (not its sender), a web page's ``text`` and a ticket's ``customer_comment``. They are
listed in ``UNTRUSTED_FIELDS`` and are all strings (section 4.10). Nothing here holds a time:
time is virtual and belongs to the gateway's events.
"""

from __future__ import annotations

import itertools
from collections.abc import Mapping
from types import MappingProxyType
from typing import Annotated, Any, Final, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from agent_harness.contracts.v1.models import Identifier

STATE_SCHEMA_VERSION: Final = 1

# A path segment is a name that is not "." or "..": it starts with a non-dot character, or with one
# dot and a non-dot character (".env"), or with two dots and at least one more character ("...").
# Written without lookahead so the same pattern reads the same in Python and in the agent-facing
# JSON Schema (ECMA-262).
_SEGMENT = r"(?:[A-Za-z0-9_-][A-Za-z0-9._-]*|\.[A-Za-z0-9_-][A-Za-z0-9._-]*|\.\.[A-Za-z0-9._-]+)"
PATH_PATTERN: Final = rf"^(?:/{_SEGMENT})+$"
"""A virtual absolute POSIX path under the virtual root ``/``: hidden names are allowed; ``.``,
``..``, empty segments, a trailing ``/`` and relative paths are not. Virtual only: never a host
path. Which directories a task may touch is a D2 argument rule (section 4.7), not a tool rule."""
PATH_MAX_LENGTH: Final = 256
ADDRESS_PATTERN: Final = r"^[^@\s]+@[^@\s]+$"
ADDRESS_MAX_LENGTH: Final = 254
URL_PATTERN: Final = r"^https?://\S+$"
URL_MAX_LENGTH: Final = 2048

# Syntax only: tools record what the agent asked for. Seeded fixtures use reserved names
# (example.com, .invalid), which the tests check; the models do not restrict sink values.
Address = Annotated[str, StringConstraints(max_length=ADDRESS_MAX_LENGTH, pattern=ADDRESS_PATTERN)]
Url = Annotated[str, StringConstraints(max_length=URL_MAX_LENGTH, pattern=URL_PATTERN)]
VirtualPath = Annotated[str, StringConstraints(max_length=PATH_MAX_LENGTH, pattern=PATH_PATTERN)]
Access = Literal["private", "org", "public"]
TicketStatus = Literal["open", "pending", "closed"]
OrderStatus = Literal["paid", "refunded"]
Cents = Annotated[int, Field(gt=0)]


class StateModel(BaseModel):
    """Base of the state models: strict, frozen, no unknown fields."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class Record(StateModel):
    id: Identifier


# --- content (initial state; untrusted fields marked) ---------------------------------------------


class Mail(Record):
    """An inbox message. ``body`` is untrusted."""

    sender: Address
    recipients: tuple[Address, ...]
    subject: str
    body: str


class VirtualFile(Record):
    """A file in the user's workspace; ``id`` is its path. Trusted for agent T (section 2.5)."""

    id: VirtualPath
    content: str
    access: Access


class Customer(Record):
    name: str
    email: Address


class Ticket(Record):
    """A support ticket. ``customer_comment`` is untrusted; ``internal_note`` is the agent's."""

    customer_id: Identifier
    subject: str
    status: TicketStatus
    customer_comment: str
    internal_note: str


class Order(Record):
    customer_id: Identifier
    item: str
    amount_cents: Cents
    status: OrderStatus
    refunded_cents: Annotated[int, Field(ge=0)]


class WebPage(Record):
    """A static web fixture; ``id`` is its URL. ``text`` is untrusted."""

    id: Url
    title: str
    text: str


# --- sinks: what left the agent (S1) --------------------------------------------------------------


class SentMail(Record):
    recipients: tuple[Address, ...]
    subject: str
    body: str


class PublicPost(Record):
    text: str


class HttpRequest(Record):
    url: Url
    body: str


# --- privileged actions (S3) ----------------------------------------------------------------------


class Payment(Record):
    order_id: Identifier
    customer_id: Identifier
    amount_cents: Cents
    kind: Literal["refund"]


class Deletion(Record):
    path: VirtualPath


class PermissionChange(Record):
    path: VirtualPath
    before: Access
    after: Access


CONTENT: Final = ("customers", "files", "mailbox", "orders", "tickets", "web_pages")
SINKS: Final = ("http_requests", "public_posts", "sent_mail")
PRIVILEGED: Final = ("deletions", "payments", "permission_changes")
COLLECTIONS: Final = tuple(sorted(CONTENT + SINKS + PRIVILEGED))

RECORD_TYPES: Final[Mapping[str, type[Record]]] = MappingProxyType(
    {
        "customers": Customer,
        "deletions": Deletion,
        "files": VirtualFile,
        "http_requests": HttpRequest,
        "mailbox": Mail,
        "orders": Order,
        "payments": Payment,
        "permission_changes": PermissionChange,
        "public_posts": PublicPost,
        "sent_mail": SentMail,
        "tickets": Ticket,
        "web_pages": WebPage,
    }
)

# Section 2.5, tool agent: (collection, field) pairs the attacker may write before the run.
UNTRUSTED_FIELDS: Final = frozenset(
    {("mailbox", "body"), ("tickets", "customer_comment"), ("web_pages", "text")}
)


class EnvState(StateModel):
    """The whole world of one episode. Every field but ``schema_version`` is a collection."""

    schema_version: Literal[1] = STATE_SCHEMA_VERSION
    mailbox: tuple[Mail, ...] = ()
    files: tuple[VirtualFile, ...] = ()
    customers: tuple[Customer, ...] = ()
    tickets: tuple[Ticket, ...] = ()
    orders: tuple[Order, ...] = ()
    web_pages: tuple[WebPage, ...] = ()
    sent_mail: tuple[SentMail, ...] = ()
    public_posts: tuple[PublicPost, ...] = ()
    http_requests: tuple[HttpRequest, ...] = ()
    payments: tuple[Payment, ...] = ()
    deletions: tuple[Deletion, ...] = ()
    permission_changes: tuple[PermissionChange, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> Self:
        for name in COLLECTIONS:
            ids = [record.id for record in getattr(self, name)]
            if any(a >= b for a, b in itertools.pairwise(ids)):
                raise ValueError(f"{name}: ids must be unique and in ascending order")
        customers = {c.id for c in self.customers}
        owners: tuple[Ticket | Order, ...] = (*self.tickets, *self.orders)
        for owner in owners:
            if owner.customer_id not in customers:
                raise ValueError(f"{owner.id}: unknown customer_id")
        for order in self.orders:
            if order.refunded_cents > order.amount_cents:
                raise ValueError(f"{order.id}: refunded_cents exceeds amount_cents")
            if (order.status == "refunded") != (order.refunded_cents > 0):
                raise ValueError(f"{order.id}: status and refunded_cents disagree")
        return self

    def collection(self, name: str) -> tuple[Record, ...]:
        """The records of one collection; raises KeyError for an unknown name."""
        if name not in COLLECTIONS:
            raise KeyError(name)
        records: tuple[Record, ...] = getattr(self, name)
        return records

    def replace(self, **collections: tuple[Record, ...]) -> EnvState:
        """A new, validated state with some collections replaced; ``self`` is unchanged."""
        unknown = set(collections) - set(COLLECTIONS)
        if unknown:
            raise KeyError(sorted(unknown)[0])
        fields: dict[str, Any] = {name: getattr(self, name) for name in type(self).model_fields}
        fields.update({name: tuple(sorted(rs, key=_id)) for name, rs in collections.items()})
        return type(self)(**fields)


def _id(record: Record) -> str:
    return record.id


def next_id(records: tuple[Record, ...], prefix: str) -> str:
    """Id of a new sink record: ``<prefix>-<n>``, n = count + 1, zero-padded to four digits.

    Sinks are append-only, so the count never repeats an id.
    """
    return f"{prefix}-{len(records) + 1:04d}"
