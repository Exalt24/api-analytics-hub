"""How a script started by a clock signs in with what renews, instead of with an access token that has ended by its next start.

Two ways, for a variable prefix such as GBP or SHOPIFY:

    <PREFIX>_TOKEN_FILE      a JSON file holding client_id, client_secret and refresh_token. A vendor that replaces the refresh token when it is used
                             (Intuit, Xero, Shopify) has the new one written back into the file, so this is the only way to give theirs.
    <PREFIX>_CLIENT_ID, <PREFIX>_CLIENT_SECRET, <PREFIX>_REFRESH_TOKEN
                             for Google, whose refresh token stays the same. Shopify takes the client ID and secret alone, and asks for a new token each run.

Neither set: the script goes on as before with the access token in its own variable. The file is locked from before a refresh token is spent until its
replacement is in it, so two runs that overlap never spend the same one.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping

from .renewal import Grant, Vendor

#: How long one run waits for another's renewal before giving up.
LOCK_WAIT = 60.0


def grant(vendor: Vendor, prefix: str, env: Mapping[str, str] | None = None) -> Grant | None:
    """What renews, from the environment, or None when it holds nothing that does. A half-given set is a ValueError naming what to add."""
    env = os.environ if env is None else env
    held = env.get(prefix + "_TOKEN_FILE")
    if held:
        return _from_file(vendor, Path(held))
    client_id, secret = env.get(prefix + "_CLIENT_ID"), env.get(prefix + "_CLIENT_SECRET")
    refresh = env.get(prefix + "_REFRESH_TOKEN")
    if not (client_id and secret):
        if refresh:
            raise ValueError("set %s_CLIENT_ID and %s_CLIENT_SECRET beside %s_REFRESH_TOKEN" % (prefix, prefix, prefix))
        return None
    if refresh and vendor.rotates:
        raise ValueError("%s replaces a refresh token when it is used, and a variable cannot keep the new one: put client_id, client_secret and "
                         "refresh_token in a JSON file and name it in %s_TOKEN_FILE" % (vendor.name, prefix))
    if not refresh and not vendor.client_credentials:
        return None  # a client id and secret alone do not sign in here
    return Grant(vendor, client_id=client_id, client_secret=secret, refresh_token=refresh or "")


def connector(made: type, vendor: Vendor, prefix: str, env: Mapping[str, str], account: Mapping[str, str], kwargs: dict[str, Any]):
    """A connector for a script: `account` maps each of its own arguments to the variable that holds it."""
    renewing = grant(vendor, prefix, env)
    token = prefix + "_ACCESS_TOKEN"
    missing = [name for name in account.values() if not env.get(name)]
    if renewing is None and not env.get(token):
        missing.append(token)
    if missing:
        raise ValueError("set %s in the environment%s" % (" and ".join(missing), ", or %s in place of the token" % ways(vendor, prefix) if token in missing else ""))
    fields = {argument: env[name] for argument, name in account.items()}
    if renewing is None:
        return made(**fields, access_token=env[token], **kwargs)
    built = made(**fields, token_provider=renewing.current, **kwargs)
    built.grant = renewing
    built.sign_with(renewing)
    return built


def ways(vendor: Vendor, prefix: str) -> str:
    """The variables that renew, for the message of a script that was given nothing to sign in with."""
    if not vendor.rotates:
        return "%s_CLIENT_ID, %s_CLIENT_SECRET and %s_REFRESH_TOKEN" % (prefix, prefix, prefix)
    if vendor.client_credentials:
        return "%s_CLIENT_ID and %s_CLIENT_SECRET (or %s_TOKEN_FILE)" % (prefix, prefix, prefix)
    return "%s_TOKEN_FILE" % prefix


def _read(path: Path) -> dict[str, Any]:
    try:
        values = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(values, dict):
            raise ValueError
    except (OSError, ValueError):
        raise ValueError("the token file %s could not be read as a JSON object" % path) from None
    return values


def held(path: Path):
    """The token file, locked for a script that spends a refresh token of its own and writes the replacement back."""
    return _held(path)


def _from_file(vendor: Vendor, path: Path) -> Grant:
    values = _read(path)
    needed = ["client_id", "client_secret"] + ([] if vendor.client_credentials else ["refresh_token"])
    missing = [key for key in needed if not values.get(key)]
    if missing:
        raise ValueError("the token file %s has no %s" % (path, " and no ".join(missing)))
    made = Grant(vendor, client_id=str(values["client_id"]), client_secret=str(values["client_secret"]), refresh_token=str(values.get("refresh_token") or ""))
    made.hold = lambda: _held(path)
    return made


class _FileHeld:
    def __init__(self, path: Path, values: dict[str, Any]):
        self._path, self.values = path, values

    async def write(self, changed: dict[str, str]) -> None:
        """Beside the file and then over it, so a run that stops half way leaves the old file whole."""
        self.values = {**self.values, **changed}
        # a run that was killed here left a copy holding a token; the lock held means no other write is under way
        for left in self._path.parent.iterdir():
            if re.fullmatch(re.escape(self._path.name) + r"[a-z0-9_]{8}[.]new", left.name):
                left.unlink(missing_ok=True)
        handle, beside = tempfile.mkstemp(dir=self._path.parent, prefix=self._path.name, suffix=".new")  # readable by its owner alone
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump(self.values, out, indent=1)
            os.replace(beside, self._path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(beside)


@contextlib.asynccontextmanager
async def _held(path: Path):
    """The system's own lock on a file beside the token file: it goes when the process does, so a run that died holds nothing."""
    with open(str(path) + ".lock", "a+b") as lock:
        for _ in range(int(LOCK_WAIT / 0.05)):
            if _try_lock(lock.fileno()):
                break
            await asyncio.sleep(0.05)  # not a blocking wait: the run that holds it may be this one's own event loop
        else:
            raise ValueError("another run has held the token file %s for %d seconds" % (path, LOCK_WAIT))
        try:
            yield _FileHeld(path, _read(path))
        finally:
            _unlock(lock.fileno())


if sys.platform == "win32":
    import msvcrt

    def _try_lock(handle: int) -> bool:
        os.lseek(handle, 0, os.SEEK_SET)
        try:
            msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(handle: int) -> None:
        os.lseek(handle, 0, os.SEEK_SET)
        msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)
else:  # pragma: no cover - the tests of this branch run on Linux
    import fcntl

    def _try_lock(handle: int) -> bool:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def _unlock(handle: int) -> None:
        fcntl.flock(handle, fcntl.LOCK_UN)
