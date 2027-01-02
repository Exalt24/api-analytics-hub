"""The tools a tenant connects so the hub can act: what each one asks for, how it is checked, kept and opened again.

The same shape as app/connectors/stored.py: every field is one AES-GCM blob bound to its row, the request role may write it and cannot read it back, and only
the worker role opens it. The server a client calls is never typed by a tenant; an operator may point one at another address (a stand-in for a local run) with
the variable named in `ADDRESSES`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import uuid
from dataclasses import dataclass
from typing import Any, Callable

import asyncpg
import httpx

from app import outside
from app.pasted import pasted
from app.automations.words import META_ADS_TOKEN, META_PAGE_TOKEN, passing, why
from app.connectors.registry import CredentialField
from app.crypto import CredentialCipher, CryptoError
from app.orchestration.clickup import ClickUpClient
from app.orchestration.dropbox import APPROVE_URL, DropboxClient, exchange_code
from app.orchestration.errors import ApiError, AuthError, OrchestrationError
from app.orchestration.klaviyo import KlaviyoClient
from app.orchestration.meta_ads_write import MetaAdsWriter
from app.orchestration.meta_page_comments import MetaPageClient
from app.orchestration.textract import TextractClient, UnreadableDocument
from app.orchestration.track17 import Track17Client

log = logging.getLogger("hub")

#: client argument -> the variable an operator may set to replace the vendor's address.
ADDRESSES = {
    "track17": {"base_url": "TRACK17_BASE_URL"},
    "klaviyo": {"base_url": "KLAVIYO_BASE_URL"},
    "clickup": {"base_url": "CLICKUP_BASE_URL"},
    "dropbox": {"api_url": "DROPBOX_API_URL", "content_url": "DROPBOX_CONTENT_URL"},
    "textract": {"endpoint": "TEXTRACT_ENDPOINT"},
    "meta_ads": {"base_url": "META_ADS_BASE_URL"},
    "meta_page": {"base_url": "META_PAGE_BASE_URL"},
}


def _addresses(tool: str) -> dict[str, str]:
    return {arg: os.environ[var] for arg, var in ADDRESSES[tool].items() if os.environ.get(var)}


@dataclass(frozen=True)
class Tool:
    name: str
    label: str
    does: str
    fields: tuple[CredentialField, ...]
    #: values -> the client the flows use
    build: Callable[[dict[str, str]], Any]
    #: values -> the name the connection is listed under. Never a secret.
    account: Callable[[dict[str, str]], str]
    #: one harmless read that proves the credential; None where the vendor gives no call that changes nothing and needs no document
    check: Callable[[Any, dict[str, str]], Any] | None = None
    #: the path segment of the webhook the vendor is given, when this tool sends any
    hook: str | None = None
    #: what a person does at the vendor before there is anything to paste, a step a line
    steps: tuple[str, ...] = ()
    #: a page at the vendor to open: its words, its address, and the field whose value the address holds as {value}
    link: tuple[str, str, str] | None = None
    #: added to the refusal of what was typed, for a vendor with several kinds of token that look alike
    refusal: str = ""


def _field(key: str, label: str, hint: str = "", *, secret: bool = True, optional: bool = False) -> CredentialField:
    return CredentialField(key, label, secret=secret, hint=hint, optional=optional)


def _first(items) -> Any:
    return next(iter(items), None)


def _dropbox(values: dict[str, str]) -> DropboxClient:
    if values.get("refresh_token"):
        return DropboxClient(refresh_token=values["refresh_token"], app_key=values["app_key"], app_secret=values["app_secret"], **_addresses("dropbox"))
    return DropboxClient(values["access_token"], **_addresses("dropbox"))


#: What the app must be allowed to do, by the names on its Permissions tab: the folder is listed and read, the filed copy written, and a link made when asked for.
_DROPBOX_SCOPES, _LINK_SCOPES = ("files.metadata.read", "files.content.read", "files.content.write"), ("sharing.read", "sharing.write")


def _lacking(values: dict[str, str], granted: frozenset[str]) -> list[str]:
    needed = _DROPBOX_SCOPES + (_LINK_SCOPES if values.get("share_links", "").lower() == "yes" else ())
    return [s for s in needed if s not in granted]


#: Said after anything that went wrong once a code was pasted: the same code is never taken again.
_NEW_CODE = "A code works only once, so open the approval page again, press Allow and paste the new code."
#: A code that was taken, and a first look at the folders that got no answer: what the code bought is kept.
_FIRST_LOOK = "Connected. Dropbox did not answer a first look at its folders just now. There is no need to connect it again."


def _spent(exc: BaseException) -> Exception:
    """A failure that came after a code was pasted, as a refusal that does not send the person round with the same code."""
    if passing(exc):
        return Unanswered("Dropbox is busy or down, so nothing was saved. " + _NEW_CODE)
    said = why("Dropbox", exc, replace="").strip()
    return BadFields("%s Nothing was saved. %s" % (said if said.endswith((".", "?", "!")) else said + ".", _NEW_CODE), "code")


def _trade_code(values: dict[str, str]) -> dict[str, str]:
    """The values with the code a person pasted traded for the refresh token that is kept in its place."""
    api = _addresses("dropbox").get("api_url")
    try:
        refresh, granted = exchange_code(values["code"], values["app_key"], values["app_secret"], **({"api_url": api} if api else {}))
    except AuthError:
        raise BadFields("Dropbox did not take that code, app key and app secret. A code works once and only for a few minutes: open the approval page again, press Allow "
                        "and paste the new code.", "code") from None
    except (OrchestrationError, httpx.HTTPError) as exc:
        raise _spent(exc) from None
    if granted and _lacking(values, granted):
        raise BadFields("The Dropbox app is not allowed to do this. On its Permissions tab turn on %s, press Save changes, then open the approval page again for a new code."
                        % ", ".join(_lacking(values, granted)), "code")
    kept = {k: v for k, v in values.items() if k not in ("code", "access_token")}
    return {**kept, "refresh_token": refresh}


def dropbox_replace(values: dict[str, str]) -> str:
    """What to do about a Dropbox key that is refused: a connection holding only an access token has simply run out."""
    if values.get("refresh_token"):
        return "Replace it under Connected tools."
    return "The access token has run out: under Connected tools, replace the credentials with the app key, app secret and a code."


def _notice(found: "Connected | None") -> str | None:
    if found is None or found.tool != "dropbox" or found.values.get("refresh_token"):
        return None
    return ("This connection holds only an access token, which Dropbox stops taking about four hours after it is made. Replace the credentials with the app key, "
            "app secret and a code, and it keeps working.")


def _textract_check(client, values) -> None:
    """Textract has no call that only reads an account, so bytes that are no document are sent: AWS judges the key first, and a refused file is not billed."""
    try:
        client.analyze_expense(b"not a document")
    except UnreadableDocument:
        pass


TOOLS: dict[str, Tool] = {t.name: t for t in (
    Tool("track17", "17TRACK", "follows each shipped order's tracking number",
         (_field("key", "Security key", "17TRACK API settings"),),
         lambda v: Track17Client(v["key"], **_addresses("track17")),
         lambda v: "17TRACK",
         lambda c, v: c.get_track_info(["VERIFY00000000"]), "17track"),
    Tool("klaviyo", "Klaviyo", "records Order Shipped and Order Delivered for the customer's flows",
         (_field("api_key", "Private API key", "needs events write"),),
         lambda v: KlaviyoClient(v["api_key"], **_addresses("klaviyo")),
         lambda v: "Klaviyo",
         lambda c, v: c.check_key()),
    Tool("clickup", "ClickUp", "keeps one task per shipped order",
         (_field("token", "API token"), _field("list_id", "List id", "the list the tasks go in: right-click it, Copy link, and take the number after /li/", secret=False),
          _field("team_id", "Workspace id", "the number after app.clickup.com/ in the address; with a public address set on this server, the hub registers its own webhook", secret=False, optional=True),
          _field("webhook_secret", "Webhook secret", "only if you made the webhook yourself", optional=True)),
         lambda v: ClickUpClient(v["token"], **_addresses("clickup")),
         lambda v: "list %s" % v["list_id"],
         lambda c, v: (c.me(), c.closed_status(v["list_id"])), "clickup"),
    Tool("dropbox", "Dropbox", "reads receipts dropped in a folder and files the ones read",
         (_field("app_key", "App key", "on the Settings tab of your app at dropbox.com/developers/apps", secret=False, optional=True), _field("app_secret", "App secret", "same tab; it also signs the change notices"),
          _field("code", "Code from Dropbox", "shown when you press Allow at dropbox.com/oauth2/authorize?client_id=APP_KEY&response_type=code&token_access_type=offline, "
                 "with your app key for APP_KEY; each code works once", optional=True),
          _field("refresh_token", "Refresh token", "only if you already made one; then leave the code empty", optional=True),
          _field("access_token", "Access token", "for a short trial only: it stops working about four hours after Dropbox makes it", optional=True),
          _field("inbox_folder", "Folder to read", "such as /receipts/inbox", secret=False),
          _field("filed_folder", "Folder to file into", "such as /receipts/filed; not inside the folder read", secret=False),
          _field("share_links", "Make shared links", "yes to make a link for each filed receipt", secret=False, optional=True)),
         _dropbox,
         lambda v: v["inbox_folder"],
         lambda c, v: c.list_folder(""), "dropbox",
         steps=("At dropbox.com/developers/apps make an app, or open the one you have. On its Permissions tab turn on files.metadata.read, files.content.read and "
                "files.content.write, and for shared links sharing.read and sharing.write, then press Save changes.",
                "Copy the App key and App secret from its Settings tab into the boxes below.",
                "Open the approval page, press Continue if Dropbox warns about a new app, then Allow, and paste the code it shows into Code from Dropbox."),
         link=("Open the approval page", APPROVE_URL.replace("{app_key}", "{value}"), "app_key")),
    Tool("textract", "Amazon Textract", "reads the figures off a receipt",
         (_field("access_key", "Access key id", secret=False), _field("secret_key", "Secret access key"), _field("region", "Region", "such as us-east-1", secret=False)),
         lambda v: TextractClient(access_key=v["access_key"], secret_key=v["secret_key"], region=v["region"], **_addresses("textract")),
         lambda v: "%s in %s" % (v["access_key"], v["region"]), _textract_check),
    Tool("meta_ads", "Meta ads (write)", "ranks ads and, when you confirm, pauses or scales them",
         (_field("access_token", "Access token",
                 "a system user token with ads_management (Business settings, System users, Generate token), which can be set never to expire. A user token "
                 "lasts hours, or about 60 days once extended"),
          _field("ad_account_id", "Ad account id", "the number after act= in the Ads Manager address, with or without the act_ prefix", secret=False)),
         lambda v: MetaAdsWriter(v["access_token"], **_addresses("meta_ads")),
         lambda v: "act_%s" % v["ad_account_id"],
         lambda c, v: _first(c.iter_campaigns(v["ad_account_id"])),
         refusal=" " + META_ADS_TOKEN),
    Tool("meta_page", "Meta page comments", "sorts the comments on a Page and answers the ones you allow",
         (_field("page_token", "Page access token",
                 "the Page access token made from a long-lived user token, which does not expire. One made from a user token that lasts hours ends with it"),
          _field("page_id", "Page id", "on the Page, under About, then Page transparency", secret=False), _field("app_secret", "App secret", "signs the webhooks"),
          _field("verify_token", "Verify token", "the one you type into the webhook settings")),
         lambda v: MetaPageClient(v["page_token"], v["page_id"], **_addresses("meta_page")),
         lambda v: "page %s" % v["page_id"],
         lambda c, v: _first(c.iter_posts(1)), "meta-page", refusal=" " + META_PAGE_TOKEN),
)}


class BadFields(ValueError):
    """What a person typed cannot be kept. The message is for them and carries no secret. `fields` are the boxes it is about."""

    def __init__(self, message: str, *fields: str):
        super().__init__(message)
        self.fields = list(fields)


class Unanswered(RuntimeError):
    """The vendor did not answer, and what was typed cannot be sent again. The message is for the person and carries no secret."""


class NotConnected(RuntimeError):
    def __init__(self, tool: str):
        super().__init__("%s is not connected. An admin connects it under Connected tools on the Operations page." % TOOLS[tool].label)
        self.tool = tool


def clean(tool: Tool, typed: dict[str, str]) -> dict[str, str]:
    known = {f.key: f for f in tool.fields}
    unknown = sorted(set(typed) - set(known))
    if unknown:
        raise BadFields("%s has no field named %s." % (tool.label, ", ".join(unknown)))
    values = {key: pasted(typed.get(key, "")) for key in known}
    missing = [f for f in tool.fields if not values[f.key] and not f.optional]
    if missing:
        raise BadFields("Give %s." % ", ".join(f.label for f in missing), *(f.key for f in missing))
    values = {k: v for k, v in values.items() if v}
    if tool.name == "meta_ads":
        values["ad_account_id"] = values["ad_account_id"].removeprefix("act_")
    if tool.name == "meta_ads" and not values["ad_account_id"].isdigit():
        raise BadFields("The ad account id is digits only.", "ad_account_id")
    if tool.name == "dropbox":
        if ("code" in values or "refresh_token" in values) and "app_key" not in values:
            raise BadFields("Give App key.", "app_key")
        if not values.keys() & {"code", "refresh_token", "access_token"}:
            raise BadFields("Give App key and Code from Dropbox.", "app_key", "code")
        if "code" in values:
            values.pop("refresh_token", None)
        if "code" in values or "refresh_token" in values:
            values.pop("access_token", None)
        inbox, filed = (values[k].rstrip("/").lower() for k in ("inbox_folder", "filed_folder"))
        if not inbox.startswith("/") or not filed.startswith("/"):
            raise BadFields("A Dropbox folder starts with /.", "filed_folder" if inbox.startswith("/") else "inbox_folder")
        if filed == inbox or filed.startswith(inbox + "/"):
            raise BadFields("The folder to file into cannot be the folder read, or inside it.", "filed_folder")
    return values


@dataclass
class Connected:
    id: str
    tenant_id: str
    tool: str
    values: dict[str, str]
    settings: dict[str, Any]
    hook_token: str
    #: what it was connected to, and the credential as it is stored: how a run that took a while knows whether it is still what is connected
    account: str
    sealed: bytes

    def client(self) -> Any:
        return TOOLS[self.tool].build(self.values)


def _aad(tenant_id: str, row_id: str, tool: str) -> bytes:
    return CredentialCipher.aad(tenant_id, row_id, "tool:" + tool)


def seal(cipher: CredentialCipher, tenant_id: str, row_id: str, tool: str, values: dict[str, str]) -> bytes:
    return cipher.encrypt(json.dumps(values), _aad(tenant_id, row_id, tool))


def _open(row) -> Connected:
    tenant_id, row_id = str(row["tenant_id"]), str(row["id"])
    secret = CredentialCipher().decrypt(bytes(row["credentials_enc"]), _aad(tenant_id, row_id, row["tool"]))
    return Connected(row_id, tenant_id, row["tool"], json.loads(secret.reveal()), json.loads(row["settings"]), row["hook_token"], row["account"], bytes(row["credentials_enc"]))


_COLUMNS = "select id, tenant_id, tool, account, credentials_enc, settings, hook_token from tool_connection "


async def load(worker_db, tenant_id: str, tool: str) -> Connected | None:
    """The tenant's connection to a tool, opened. The worker role sees every tenant, so the tenant is named in the query."""
    async with worker_db.unscoped() as conn:
        row = await conn.fetchrow(_COLUMNS + "where tenant_id = $1::uuid and tool = $2", tenant_id, tool)
    if row is None:
        return None
    try:
        return _open(row)
    except (CryptoError, ValueError):
        log.warning("a tool credential could not be read", extra={"event": "tool_unreadable"})
        return None


async def need(worker_db, tenant_id: str, tool: str) -> Connected:
    found = await load(worker_db, tenant_id, tool)
    if found is None:
        raise NotConnected(tool)
    return found


async def by_hook(worker_db, tool: str, hook_token: str) -> Connected | None:
    """The connection a webhook address names. The vendor's signature, checked next, is what authenticates the delivery."""
    async with worker_db.unscoped() as conn:
        row = await conn.fetchrow(_COLUMNS + "where hook_token = $1 and tool = $2", hook_token, tool)
    if row is None:
        return None
    try:
        return _open(row)
    except (CryptoError, ValueError):
        return None


async def set_problem(worker_db, of: Connected, problem: str | None) -> None:
    """What a run met, written only onto the connection it ran with: one connected again since, even to the same account, is not what failed.
    The worker role writes it, since the request role may not read the credential it is compared by."""
    async with worker_db.unscoped() as conn:
        await conn.execute("update tool_connection set problem = $4 where tenant_id = $1::uuid and id = $2::uuid and credentials_enc = $3",
                           of.tenant_id, of.id, of.sealed, None if problem is None else problem[:300])


async def still_connected(conn, of: Connected) -> bool:
    """Whether `of`'s account is still the one connected. The row is held until the transaction ends, so that connecting another waits for what is
    written here and then finds it."""
    return bool(await conn.fetchval("select 1 from tool_connection where tool = $1 and id = $2::uuid and account = $3 for share", of.tool, of.id, of.account))


async def set_setting(app_db, tenant_id: str, tool: str, key: str, value: Any, of: Connected | None = None) -> None:
    """Keep one setting. With `of`, it is something a run learned about that account, and is dropped when another account has been connected since."""
    async with app_db.tenant(tenant_id) as conn:
        await conn.execute("update tool_connection set settings = jsonb_set(settings, array[$2::text], $3::jsonb) where tool = $1 "
                           "and ($4::uuid is null or (id = $4::uuid and account = $5))", tool, key, json.dumps(value), of and of.id, of and of.account)


def public_url() -> str:
    return os.environ.get("PUBLIC_URL", "").rstrip("/")


def hook_path(tool: Tool, token: str) -> str | None:
    return "/api/webhooks/%s/%s" % (tool.hook, token) if tool.hook else None


#: Boxes a connect again keeps when they are left empty: the form opens empty, and the workspace or the setting would go without a word.
_KEPT_WHEN_EMPTY = {"clickup": ("team_id",), "dropbox": ("share_links",)}

#: One connect of one tool of one account at a time, so two people pressing Connect get one row and one webhook.
_connecting: dict[tuple[str, str], asyncio.Lock] = {}


async def connect(app_db, worker_db, tenant_id: str, name: str, typed: dict[str, str]) -> dict[str, Any]:
    """Check the fields, try them once, and keep them. Raises BadFields, Unanswered, CryptoError or an OrchestrationError; nothing is kept then."""
    async with _connecting.setdefault((tenant_id, name), asyncio.Lock()):
        held = await load(worker_db, tenant_id, name)
        if held:
            # the form of a connect again opens empty: a plain setting the tool cannot do without is not asked for twice
            plain = [f.key for f in TOOLS[name].fields if not f.secret and not f.optional]
            typed = {**typed, **{key: held.values[key] for key in plain if held.values.get(key) and not str(typed.get(key, "")).strip()}}
        values = clean(TOOLS[name], typed)
        CredentialCipher()  # a server that cannot keep a credential says so before a code is spent
        traded = name == "dropbox" and "code" in values
        if traded:
            values = await outside.run("dropbox", _trade_code, values)
        try:
            return await _connect(app_db, worker_db, tenant_id, name, dict(values), traded)
        except asyncpg.UniqueViolationError:  # another server process connected it in between: there is a row to write over now
            return await _connect(app_db, worker_db, tenant_id, name, dict(values), traded)


async def _connect(app_db, worker_db, tenant_id: str, name: str, values: dict[str, str], traded: bool) -> dict[str, Any]:
    """`values` are cleaned, and `traded` says they were bought with a code that cannot be used again."""
    tool = TOOLS[name]
    cipher = CredentialCipher()
    async with app_db.tenant(tenant_id) as conn:
        earlier = await conn.fetchrow("select id, hook_token, account from tool_connection where tool = $1", name)
    row_id = str(earlier["id"]) if earlier else str(uuid.uuid4())
    token = earlier["hook_token"] if earlier else secrets.token_urlsafe(24)
    held = await load(worker_db, tenant_id, name) if earlier else None
    if held:
        for key in _KEPT_WHEN_EMPTY.get(name, ()):
            if not values.get(key) and held.values.get(key):
                values[key] = held.values[key]
    if name == "clickup" and held and not values.get("webhook_secret") and held.values.get("webhook_secret") and held.values.get("team_id") == values.get("team_id"):
        # connecting again (a new API token, another list) keeps the webhook ClickUp already has for this address, so it never ends up with two;
        # one a person made themselves has no address of ours beside it, and is kept as it is
        made_at = held.values.get("webhook_url")
        if not made_at or not public_url() or made_at == public_url() + hook_path(tool, token):
            values.update({key: held.values[key] for key in ("webhook_secret", "webhook_url") if held.values.get(key)})
    client = tool.build(values)
    problem = None
    try:
        if tool.check is not None:
            try:
                await outside.run(name, tool.check, client, values)
            except (OrchestrationError, httpx.HTTPError) as exc:
                if not traded:
                    raise
                if not passing(exc):
                    raise _spent(exc) from None
                problem = _FIRST_LOOK
        if name == "clickup" and values.get("team_id") and public_url() and not values.get("webhook_secret"):
            # the webhook only brings task changes back, so ClickUp refusing it (it refuses some addresses) does not stop orders getting their tasks
            try:
                made = await outside.run("clickup", client.create_webhook, values["team_id"], public_url() + hook_path(tool, token), ["taskStatusUpdated", "taskDeleted"])
                values["webhook_secret"] = str((made.get("webhook") or made)["secret"])
                values["webhook_url"] = public_url() + hook_path(tool, token)
            except OrchestrationError as exc:
                said = why("ClickUp", exc)
                ask = " Connect ClickUp again to have it asked again."
                if not said.endswith((".", "?", "!")):
                    said += "."
                problem = ("Connected, but ClickUp did not register the webhook, so task changes made there are not shown here. " + said)[:300 - len(ask)] + ask
    finally:
        await outside.run(name, client.close)
    sealed = seal(cipher, tenant_id, row_id, name, values)
    # another folder, ad account or Page starts clean: what was kept for the old one (how far a folder was read, a currency, reply rules) is not its own
    moved = bool(earlier) and tool.account(values).rstrip("/").lower() != str(earlier["account"]).rstrip("/").lower()
    # two statements, not an upsert: `excluded.credentials_enc` would need the request role to read the column it may only write
    async with app_db.tenant(tenant_id) as conn:
        if earlier:
            await conn.execute("update tool_connection set account = $2, credentials_enc = $3, problem = $4, next_run_at = now(), "
                               "settings = case when $5 then '{}'::jsonb else settings end where tool = $1", name, tool.account(values), sealed, problem, moved)
            if moved and name == "meta_page":
                await conn.execute("update page_comment set status = 'closed', closed_by = 'another page was connected' where status = 'open'")
        else:
            await conn.execute("insert into tool_connection (id, tenant_id, tool, account, credentials_enc, hook_token, problem) values ($1::uuid, $2::uuid, $3, $4, $5, $6, $7)",
                               row_id, tenant_id, name, tool.account(values), sealed, token, problem)
            if name == "meta_page":
                await conn.execute("update page_comment set status = 'open', closed_by = null where status = 'closed' and closed_by = $1", _UNPLUGGED + tool.account(values))
    if name == "dropbox":
        async with app_db.tenant(tenant_id) as conn:
            # what waited on the old key is filed at the next turn
            await conn.execute("update receipt_unfiled set tries = least(tries, 1), next_try_at = now()")
    return {"tool": name, "account": tool.account(values), "hook_path": hook_path(tool, token), "problem": problem}


async def listed(app_db, worker_db, tenant_id: str) -> list[dict[str, Any]]:
    notices = {"dropbox": _notice(await load(worker_db, tenant_id, "dropbox"))}
    async with app_db.tenant(tenant_id) as conn:
        rows = {r["tool"]: r for r in await conn.fetch("select tool, account, problem, hook_token, created_at from tool_connection")}
    out = []
    for name, tool in TOOLS.items():
        row = rows.get(name)
        out.append({
            "tool": name, "label": tool.label, "does": tool.does,
            "fields": [{"key": f.key, "label": f.label, "secret": f.secret, "hint": f.hint, "optional": f.optional} for f in tool.fields],
            "steps": list(tool.steps), "link": None if tool.link is None else {"text": tool.link[0], "url": tool.link[1], "field": tool.link[2]},
            "connected": None if row is None else {"account": row["account"], "problem": row["problem"], "notice": notices.get(name), "hook_path": hook_path(tool, row["hook_token"]),
                                                    "since": row["created_at"].isoformat()},
        })
    return out


#: How a waiting comment is closed when its Page is disconnected, followed by the Page, so that connecting the same Page brings it back.
_UNPLUGGED = "page disconnected: "


async def disconnect(app_db, tenant_id: str, name: str) -> bool:
    async with app_db.tenant(tenant_id) as conn:
        account = await conn.fetchval("delete from tool_connection where tool = $1 returning account", name)
        if account is not None and name == "textract":
            # the watched folder is read only with both: what the last reading said, with its promise to try again, goes
            await conn.execute("update tool_connection set problem = null where tool = 'dropbox'")
        if account is not None and name == "dropbox":
            # nothing files them while it is off, so they say so
            await conn.execute("update receipt set filing_problem = case when filed_path is null then $1 else $2 end where id in (select receipt_id from receipt_unfiled)",
                               "Dropbox is not connected. The file is filed when Dropbox is connected again.",
                               "The file is filed, but no shared link was made. Dropbox is not connected.")
        if account is not None and name == "meta_page":
            await conn.execute("update page_comment set status = 'closed', closed_by = $1 where status = 'open'", _UNPLUGGED + account)
    return account is not None
