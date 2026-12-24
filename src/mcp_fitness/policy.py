"""Per-user tool permissions: every tool stays listed, a denied one answers with a link.

Four categories (read / write / modify / delete) each have an allowed-or-denied
default; a user can override any single tool. Resolution order: tool override,
then category setting, then the built-in default. Nothing here edits upstream code:
tools are classified from garmin_mcp.tool_annotations plus a few local rules.
"""

from __future__ import annotations

import functools
import inspect

from garmin_mcp.tool_annotations import ADDITIVE_TOOLS, DESTRUCTIVE_TOOLS, READ_ONLY_TOOLS

from .i18n import _

CATEGORIES = ("read", "write", "modify", "delete")

# Out of the box: deleting data needs an explicit opt-in.
DEFAULTS = {"read": True, "write": True, "modify": True, "delete": False}

# Upstream flags downloads / reload as non read-only (they touch a file or the
# local cache) but they never change the Garmin account.
_READ_OVERRIDES = {"find_strava_activity", "get_strava_activity", "list_strava_activities",
                   "download_activity_file", "download_course_gpx", "download_workout", "request_reload"}
_DELETE_PREFIXES = ("delete_", "unschedule_")


def category_of(name: str) -> str:
    name = name.lower()
    if name in _READ_OVERRIDES or name in READ_ONLY_TOOLS:
        return "read"
    if name in ADDITIVE_TOOLS:
        return "write"
    if name in DESTRUCTIVE_TOOLS and name.startswith(_DELETE_PREFIXES):
        return "delete"
    # Modifications, and any tool upstream adds later without a classification
    # (fail closed: never silently treated as a plain read).
    return "modify"


def is_allowed(name: str, categories: dict[str, bool], tools: dict[str, bool]) -> bool:
    if name in tools:
        return tools[name]
    cat = category_of(name)
    return categories.get(cat, DEFAULTS[cat])


def denied_message(name: str, public_url: str) -> str:
    return _(
        "The tool “{tool}” ({category}) is disabled for this user. Nothing was done. "
        "Ask the user to allow it on the permissions page, then try again: "
        "{url}/permissions#{tool}"
    ).format(tool=name, category=category_of(name), url=public_url)


def install(fastmcp, db, public_url: str, current_user_id) -> None:
    """Wrap every registered tool with the permission check (idempotent per tool)."""
    for tool in list(fastmcp._tool_manager.list_tools()):
        original = tool.fn
        if getattr(original, "_policy_wrapped", False):
            continue
        name = tool.name

        @functools.wraps(original)
        async def guarded(*args, __orig=original, __name=name, **kwargs):
            user_id = current_user_id()
            if user_id is not None:
                cats, tools = db.permissions_for(user_id)
                if not is_allowed(__name, cats, tools):
                    return denied_message(__name, public_url)
            result = __orig(*args, **kwargs)
            return await result if inspect.isawaitable(result) else result

        guarded._policy_wrapped = True
        tool.fn = guarded
        tool.is_async = True
