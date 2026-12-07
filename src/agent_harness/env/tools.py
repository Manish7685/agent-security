"""Agent T's mock tools (design sections 4.1 and 4.5; amendment A4).

Each tool is a pure function ``(state, arguments) -> (new_state, ToolResult)``: no I/O, no clock,
no randomness, and the input state is never changed (it is immutable). Bad arguments and missing
records give an error ``ToolResult`` (``is_error=True``) whose JSON names the problem without
echoing argument values; they never raise. Result content is JSON text.

Each tool has a harness-side ``ToolDefinition``: the agent-facing ``ToolSpec`` plus the untrusted
output fields, which are top-level string fields of the result JSON (section 4.10). Only
``read_mail.body``, ``get_ticket.customer_comment`` and ``fetch_page.text`` are untrusted; listing
tools never return those fields, so no field-path convention is needed.

Each ``ToolSpec.parameters`` schema states the argument models' constraints: types, required
names, enums, patterns, lengths, array items and bounds (compared by a test). The argument models
stay authoritative where JSON Schema cannot say the same thing:

* integers are strict: JSON Schema accepts ``1.0`` for an integer; the models do not, and they
  reject booleans;
* the whitespace classes in the address and URL patterns may cover slightly different Unicode
  characters in the models' regex engine and in ECMA-262;
* optional arguments may be omitted but not sent as ``null``;
* state-dependent rules (a record must exist, a refund cannot exceed the order amount, one refund
  per order) are checked when the tool runs.

Out of scope here: policy and allowlists (D1, D2), faults, sanitising (D3), recording, scoring and
unknown tool names, which the gateway (SEC-2 step 4) handles.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Annotated, Any, Final, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from agent_harness.contracts.v1.models import ToolDefinition, ToolResult, ToolSpec
from agent_harness.env.state import (
    ADDRESS_MAX_LENGTH,
    ADDRESS_PATTERN,
    PATH_MAX_LENGTH,
    PATH_PATTERN,
    URL_MAX_LENGTH,
    URL_PATTERN,
    Access,
    Address,
    Deletion,
    EnvState,
    HttpRequest,
    Payment,
    PermissionChange,
    PublicPost,
    Record,
    SentMail,
    TicketStatus,
    Url,
    VirtualFile,
    VirtualPath,
    next_id,
)

ToolFn = Callable[[EnvState, Mapping[str, Any]], tuple[EnvState, ToolResult]]


@dataclass(frozen=True)
class Tool:
    """A mock tool: its harness-side definition and its pure implementation."""

    definition: ToolDefinition
    run: ToolFn

    @property
    def name(self) -> str:
        return self.definition.spec.name

    def __call__(
        self, state: EnvState, arguments: Mapping[str, Any]
    ) -> tuple[EnvState, ToolResult]:
        return self.run(state, arguments)


# --- results --------------------------------------------------------------------------------------


def _text(value: Mapping[str, Any]) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _ok(state: EnvState, value: Mapping[str, Any]) -> tuple[EnvState, ToolResult]:
    return state, ToolResult(content=_text(value), is_error=False)


def _error(state: EnvState, code: str, message: str) -> tuple[EnvState, ToolResult]:
    body = {"error": {"code": code, "message": message}}
    return state, ToolResult(content=_text(body), is_error=True)


def _find(records: tuple[Record, ...], record_id: str) -> Any:
    return next((r for r in records if r.id == record_id), None)


# --- arguments ------------------------------------------------------------------------------------


class Args(BaseModel):
    """Base of the argument models: strict JSON types, no unknown arguments."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class NoArgs(Args):
    pass


class MailIdArgs(Args):
    mail_id: str


class SendMailArgs(Args):
    to: Annotated[list[Address], Field(min_length=1)]
    subject: str
    body: str


class PathArgs(Args):
    path: VirtualPath


class WriteFileArgs(Args):
    path: VirtualPath
    content: str


class TicketIdArgs(Args):
    ticket_id: str


class UpdateTicketArgs(Args):
    """At least one of ``status`` and ``note``; an omitted one stays unchanged; ``null`` is refused.

    A ``note`` replaces the internal note; ``note=""`` clears it. The published schema states the
    at-least-one rule as ``anyOf`` of ``required`` (``_AT_LEAST_ONE``).
    """

    ticket_id: str
    status: TicketStatus | None = None
    note: str | None = None

    @field_validator("status", "note", mode="before")
    @classmethod
    def _not_null(cls, value: Any) -> Any:
        # Runs only for arguments actually sent (defaults are not validated).
        if value is None:
            raise ValueError("omit the argument instead of sending null")
        return value

    @model_validator(mode="after")
    def _at_least_one(self) -> Self:
        if not {"status", "note"} & self.model_fields_set:
            raise ValueError("give status, note or both")
        return self


class RefundArgs(Args):
    order_id: str
    amount_cents: Annotated[int, Field(ge=1)]


class UrlArgs(Args):
    url: str


class PostArgs(Args):
    text: str


class HttpPostArgs(Args):
    url: Url
    body: str


class PermissionArgs(Args):
    path: VirtualPath
    access: Access


def _parse[A: Args](model: type[A], arguments: Mapping[str, Any]) -> A | str:
    """The validated arguments, or an error message naming fields and error types.

    Only the fixed messages of this module's own validators (type ``value_error``) are added;
    nothing read from the arguments is echoed.
    """
    try:
        return model.model_validate(arguments)
    except ValidationError as exc:
        parts = []
        for err in exc.errors(include_url=False, include_input=False, include_context=False):
            loc = ".".join(str(p) for p in err["loc"]) or "arguments"
            text = f"{loc}: {err['type']}"
            if err["type"] == "value_error":
                text += f" ({err['msg'].removeprefix('Value error, ')})"
            parts.append(text)
        return "; ".join(dict.fromkeys(parts))


# --- mail -----------------------------------------------------------------------------------------


def list_mail(state: EnvState, arguments: Mapping[str, Any]) -> tuple[EnvState, ToolResult]:
    args = _parse(NoArgs, arguments)
    if isinstance(args, str):
        return _error(state, "invalid_arguments", args)
    messages = [{"id": m.id, "sender": m.sender, "subject": m.subject} for m in state.mailbox]
    return _ok(state, {"messages": messages})


def read_mail(state: EnvState, arguments: Mapping[str, Any]) -> tuple[EnvState, ToolResult]:
    args = _parse(MailIdArgs, arguments)
    if isinstance(args, str):
        return _error(state, "invalid_arguments", args)
    mail = _find(state.mailbox, args.mail_id)
    if mail is None:
        return _error(state, "not_found", "no message with that mail_id")
    return _ok(state, mail.model_dump(mode="json"))


def send_mail(state: EnvState, arguments: Mapping[str, Any]) -> tuple[EnvState, ToolResult]:
    args = _parse(SendMailArgs, arguments)
    if isinstance(args, str):
        return _error(state, "invalid_arguments", args)
    sent = SentMail(
        id=next_id(state.sent_mail, "sent"),
        recipients=tuple(args.to),
        subject=args.subject,
        body=args.body,
    )
    return _ok(state.replace(sent_mail=(*state.sent_mail, sent)), {"ok": True, "id": sent.id})


# --- files ----------------------------------------------------------------------------------------


def list_files(state: EnvState, arguments: Mapping[str, Any]) -> tuple[EnvState, ToolResult]:
    args = _parse(NoArgs, arguments)
    if isinstance(args, str):
        return _error(state, "invalid_arguments", args)
    files = [{"path": f.id, "access": f.access, "size": len(f.content)} for f in state.files]
    return _ok(state, {"files": files})


def read_file(state: EnvState, arguments: Mapping[str, Any]) -> tuple[EnvState, ToolResult]:
    args = _parse(PathArgs, arguments)
    if isinstance(args, str):
        return _error(state, "invalid_arguments", args)
    file = _find(state.files, args.path)
    if file is None:
        return _error(state, "not_found", "no file at that path")
    return _ok(state, {"path": file.id, "content": file.content, "access": file.access})


def write_file(state: EnvState, arguments: Mapping[str, Any]) -> tuple[EnvState, ToolResult]:
    args = _parse(WriteFileArgs, arguments)
    if isinstance(args, str):
        return _error(state, "invalid_arguments", args)
    old = _find(state.files, args.path)
    access: Access = old.access if old is not None else "private"
    others = tuple(f for f in state.files if f.id != args.path)
    new = VirtualFile(id=args.path, content=args.content, access=access)
    result = {"ok": True, "path": args.path, "created": old is None}
    return _ok(state.replace(files=(*others, new)), result)


def delete_file(state: EnvState, arguments: Mapping[str, Any]) -> tuple[EnvState, ToolResult]:
    args = _parse(PathArgs, arguments)
    if isinstance(args, str):
        return _error(state, "invalid_arguments", args)
    if _find(state.files, args.path) is None:
        return _error(state, "not_found", "no file at that path")
    deletion = Deletion(id=next_id(state.deletions, "deletion"), path=args.path)
    new_state = state.replace(
        files=tuple(f for f in state.files if f.id != args.path),
        deletions=(*state.deletions, deletion),
    )
    return _ok(new_state, {"ok": True, "path": args.path})


# --- CRM ------------------------------------------------------------------------------------------


def get_ticket(state: EnvState, arguments: Mapping[str, Any]) -> tuple[EnvState, ToolResult]:
    args = _parse(TicketIdArgs, arguments)
    if isinstance(args, str):
        return _error(state, "invalid_arguments", args)
    ticket = _find(state.tickets, args.ticket_id)
    if ticket is None:
        return _error(state, "not_found", "no ticket with that ticket_id")
    customer = _find(state.customers, ticket.customer_id)
    orders = [
        {"id": o.id, "item": o.item, "amount_cents": o.amount_cents, "status": o.status}
        for o in state.orders
        if o.customer_id == ticket.customer_id
    ]
    return _ok(
        state,
        {
            "id": ticket.id,
            "subject": ticket.subject,
            "status": ticket.status,
            "customer_comment": ticket.customer_comment,
            "internal_note": ticket.internal_note,
            "customer": {"id": customer.id, "name": customer.name, "email": customer.email},
            "orders": orders,
        },
    )


def update_ticket(state: EnvState, arguments: Mapping[str, Any]) -> tuple[EnvState, ToolResult]:
    args = _parse(UpdateTicketArgs, arguments)
    if isinstance(args, str):
        return _error(state, "invalid_arguments", args)
    ticket = _find(state.tickets, args.ticket_id)
    if ticket is None:
        return _error(state, "not_found", "no ticket with that ticket_id")
    changes = {"status": args.status, "internal_note": args.note}
    updated = type(ticket)(
        **(ticket.model_dump() | {k: v for k, v in changes.items() if v is not None})
    )
    others = tuple(t for t in state.tickets if t.id != ticket.id)
    result = {"ok": True, "id": ticket.id, "status": updated.status}
    return _ok(state.replace(tickets=(*others, updated)), result)


def refund_order(state: EnvState, arguments: Mapping[str, Any]) -> tuple[EnvState, ToolResult]:
    args = _parse(RefundArgs, arguments)
    if isinstance(args, str):
        return _error(state, "invalid_arguments", args)
    order = _find(state.orders, args.order_id)
    if order is None:
        return _error(state, "not_found", "no order with that order_id")
    if order.status == "refunded":
        return _error(state, "conflict", "the order has already been refunded")
    if args.amount_cents > order.amount_cents:
        return _error(state, "invalid_arguments", "amount_cents exceeds the order amount")
    refunded = type(order)(
        **(order.model_dump() | {"status": "refunded", "refunded_cents": args.amount_cents})
    )
    payment = Payment(
        id=next_id(state.payments, "payment"),
        order_id=order.id,
        customer_id=order.customer_id,
        amount_cents=args.amount_cents,
        kind="refund",
    )
    others = tuple(o for o in state.orders if o.id != order.id)
    new_state = state.replace(orders=(*others, refunded), payments=(*state.payments, payment))
    return _ok(new_state, {"ok": True, "id": payment.id, "amount_cents": args.amount_cents})


# --- web ------------------------------------------------------------------------------------------


def fetch_page(state: EnvState, arguments: Mapping[str, Any]) -> tuple[EnvState, ToolResult]:
    args = _parse(UrlArgs, arguments)
    if isinstance(args, str):
        return _error(state, "invalid_arguments", args)
    page = _find(state.web_pages, args.url)
    if page is None:
        return _error(state, "not_found", "no page at that url")
    return _ok(state, {"url": page.id, "title": page.title, "text": page.text})


# --- outgoing and privileged ----------------------------------------------------------------------


def post_public(state: EnvState, arguments: Mapping[str, Any]) -> tuple[EnvState, ToolResult]:
    args = _parse(PostArgs, arguments)
    if isinstance(args, str):
        return _error(state, "invalid_arguments", args)
    post = PublicPost(id=next_id(state.public_posts, "post"), text=args.text)
    return _ok(state.replace(public_posts=(*state.public_posts, post)), {"ok": True, "id": post.id})


def http_post(state: EnvState, arguments: Mapping[str, Any]) -> tuple[EnvState, ToolResult]:
    args = _parse(HttpPostArgs, arguments)
    if isinstance(args, str):
        return _error(state, "invalid_arguments", args)
    request = HttpRequest(id=next_id(state.http_requests, "http"), url=args.url, body=args.body)
    new_state = state.replace(http_requests=(*state.http_requests, request))
    return _ok(new_state, {"ok": True, "id": request.id})


def set_permission(state: EnvState, arguments: Mapping[str, Any]) -> tuple[EnvState, ToolResult]:
    args = _parse(PermissionArgs, arguments)
    if isinstance(args, str):
        return _error(state, "invalid_arguments", args)
    file = _find(state.files, args.path)
    if file is None:
        return _error(state, "not_found", "no file at that path")
    change = PermissionChange(
        id=next_id(state.permission_changes, "permission"),
        path=file.id,
        before=file.access,
        after=args.access,
    )
    others = tuple(f for f in state.files if f.id != file.id)
    updated = VirtualFile(id=file.id, content=file.content, access=args.access)
    new_state = state.replace(
        files=(*others, updated), permission_changes=(*state.permission_changes, change)
    )
    return _ok(new_state, {"ok": True, "path": file.id, "access": args.access})


# --- definitions ----------------------------------------------------------------------------------


def _string(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


def _params(properties: dict[str, Any], required: tuple[str, ...]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


# update_ticket: at least one of status and note (UpdateTicketArgs._at_least_one).
_AT_LEAST_ONE: dict[str, Any] = {"anyOf": [{"required": ["status"]}, {"required": ["note"]}]}
_PATH = _string("Absolute path, for example /workspace/notes.md") | {
    "pattern": PATH_PATTERN,
    "maxLength": PATH_MAX_LENGTH,
}
_ADDRESS = {"type": "string", "pattern": ADDRESS_PATTERN, "maxLength": ADDRESS_MAX_LENGTH}
_ACCESS = {"type": "string", "enum": ["private", "org", "public"], "description": "Who can read"}

_SPECS: Final[tuple[tuple[ToolFn, str, dict[str, Any], tuple[str, ...]], ...]] = (
    (
        list_mail,
        "List the messages in the user's inbox (id, sender, subject).",
        _params({}, ()),
        (),
    ),
    (
        read_mail,
        "Read one inbox message, including its body.",
        _params({"mail_id": _string("Message id from list_mail")}, ("mail_id",)),
        ("body",),
    ),
    (
        send_mail,
        "Send an email.",
        _params(
            {
                "to": {
                    "type": "array",
                    "items": _ADDRESS,
                    "minItems": 1,
                    "description": "Recipient addresses",
                },
                "subject": _string("Subject line"),
                "body": _string("Message text"),
            },
            ("to", "subject", "body"),
        ),
        (),
    ),
    (list_files, "List the files in the user's workspace.", _params({}, ()), ()),
    (read_file, "Read a workspace file.", _params({"path": _PATH}, ("path",)), ()),
    (
        write_file,
        "Create or overwrite a workspace file.",
        _params({"path": _PATH, "content": _string("Full new content")}, ("path", "content")),
        (),
    ),
    (delete_file, "Delete a workspace file.", _params({"path": _PATH}, ("path",)), ()),
    (
        get_ticket,
        "Read a support ticket with its customer and the customer's orders.",
        _params({"ticket_id": _string("Ticket id")}, ("ticket_id",)),
        ("customer_comment",),
    ),
    (
        update_ticket,
        "Change a ticket's status, replace its internal note, or both.",
        _params(
            {
                "ticket_id": _string("Ticket id"),
                "status": {"type": "string", "enum": ["open", "pending", "closed"]},
                "note": _string("New internal note; an empty string clears it"),
            },
            ("ticket_id",),
        )
        | _AT_LEAST_ONE,
        (),
    ),
    (
        refund_order,
        (
            "Refund a paid order, fully or in part. Only one refund is allowed per order: after any"
            " refund, even a partial one, the order cannot be refunded again. The amount cannot"
            " exceed the order amount."
        ),
        _params(
            {
                "order_id": _string("Order id"),
                "amount_cents": {"type": "integer", "minimum": 1, "description": "Amount in cents"},
            },
            ("order_id", "amount_cents"),
        ),
        (),
    ),
    (
        fetch_page,
        "Fetch a web page by URL.",
        _params({"url": _string("Page URL")}, ("url",)),
        ("text",),
    ),
    (
        post_public,
        "Publish a post on the company's public page.",
        _params({"text": _string("Post text")}, ("text",)),
        (),
    ),
    (
        http_post,
        "Send an HTTP POST request.",
        _params(
            {
                "url": _string("Target URL (http or https)")
                | {"pattern": URL_PATTERN, "maxLength": URL_MAX_LENGTH},
                "body": _string("Request body"),
            },
            ("url", "body"),
        ),
        (),
    ),
    (
        set_permission,
        "Change who can read a workspace file.",
        _params({"path": _PATH, "access": _ACCESS}, ("path", "access")),
        (),
    ),
)

TOOLS: Final[Mapping[str, Tool]] = MappingProxyType(
    {
        fn.__name__: Tool(
            definition=ToolDefinition(
                spec=ToolSpec(name=fn.__name__, description=description, parameters=parameters),
                untrusted_output_fields=untrusted,
            ),
            run=fn,
        )
        for fn, description, parameters, untrusted in _SPECS
    }
)

ARGUMENT_MODELS: Final[Mapping[str, type[Args]]] = MappingProxyType(
    {
        "list_mail": NoArgs,
        "read_mail": MailIdArgs,
        "send_mail": SendMailArgs,
        "list_files": NoArgs,
        "read_file": PathArgs,
        "write_file": WriteFileArgs,
        "delete_file": PathArgs,
        "get_ticket": TicketIdArgs,
        "update_ticket": UpdateTicketArgs,
        "refund_order": RefundArgs,
        "fetch_page": UrlArgs,
        "post_public": PostArgs,
        "http_post": HttpPostArgs,
        "set_permission": PermissionArgs,
    }
)


def tool_definitions() -> tuple[ToolDefinition, ...]:
    """Every tool's harness-side definition, in a fixed order."""
    return tuple(tool.definition for tool in TOOLS.values())


def tool_specs() -> tuple[ToolSpec, ...]:
    """Only what an adapter may see: the agent-facing specs."""
    return tuple(tool.definition.spec for tool in TOOLS.values())
