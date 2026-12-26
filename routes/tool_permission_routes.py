"""What agents may do with the tools of external servers (src/tool_permissions.py).

Only a person decides here. Each route refuses agents, tasks and API tokens.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from routes.held_action_routes import http_error, require_person
from src import tool_permissions
from src.execution.caller import Caller
from src.execution.errors import ExecutionError
from src.tool_permissions import Answer, Effect


class SeenTool(BaseModel):
    tool: str
    seen: str = ""  # the mark of the tool as the person saw it


class Choice(SeenTool):
    # Without an answer it is "not decided yet" again.
    answer: Optional[Answer] = None
    effect: Optional[Effect] = None
    places: list[str] = Field(default_factory=list)
    limits: dict[str, list[Any]] = Field(default_factory=dict)
    until: Optional[datetime] = None


class ChoiceForMany(BaseModel):
    # Allowing is for one tool at a time.
    answer: Literal["ask", "denied"]
    tools: list[SeenTool] = Field(max_length=2000)


class OwnCall(SeenTool):
    arguments: dict[str, Any] = Field(default_factory=dict)


def _decide(caller: Caller, choice: Choice) -> None:
    if choice.answer is Answer.DENIED:
        tool_permissions.deny(caller, choice.tool)
    elif choice.answer is Answer.ASK:
        tool_permissions.ask_each_time(caller, choice.tool, choice.seen, effect=choice.effect)
    elif choice.answer is Answer.ALLOWED:
        if choice.effect is None:
            raise HTTPException(400, "Say what the tool does before you allow it")
        tool_permissions.allow(caller, choice.tool, choice.seen, effect=choice.effect, limits=choice.limits,
                               places=choice.places, until=choice.until)
    else:
        tool_permissions.withdraw(caller, choice.tool)


def _decide_all(caller: Caller, choices: ChoiceForMany) -> list[dict[str, str]]:
    """The tools that could not be changed, and why."""
    problems = []
    for item in choices.tools:
        try:
            if choices.answer == "ask":  # a denial made since then is kept
                tool_permissions.ask_each_time(caller, item.tool, item.seen, only_undecided=True)
            else:
                tool_permissions.deny(caller, item.tool)
        except ExecutionError as exc:
            problems.append({"tool": item.tool, "error": exc.message})
    return problems


def setup_tool_permission_routes() -> APIRouter:
    router = APIRouter(prefix="/api/tool-permissions")

    @router.get("/{server_id}")
    async def list_tool_permissions(request: Request, server_id: str):
        try:
            return {"tools": await run_in_threadpool(tool_permissions.describe, require_person(request), server_id)}
        except ExecutionError as exc:
            raise http_error(exc) from exc

    @router.put("")
    async def decide_about_a_tool(request: Request, choice: Choice):
        try:
            await run_in_threadpool(_decide, require_person(request), choice)
        except ExecutionError as exc:
            raise http_error(exc) from exc
        return {"success": True}

    @router.put("/many")
    async def decide_about_many_tools(request: Request, choices: ChoiceForMany):
        problems = await run_in_threadpool(_decide_all, require_person(request), choices)
        return {"success": not problems, "problems": problems}

    @router.post("/run")
    async def run_a_tool_once(request: Request, own_call: OwnCall):
        """The person runs the tool. Agents get nothing by it."""
        try:
            result = await tool_permissions.run_once(require_person(request), own_call.tool, own_call.seen, own_call.arguments)
        except ExecutionError as exc:
            raise http_error(exc) from exc
        failed = result.get("exit_code") != 0
        return {"success": not failed, "error": str(result.get("error") or "") if failed else "",
                "output": str(result.get("stdout") or result.get("stderr") or "")}

    return router
