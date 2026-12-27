"""Fixture-only competitor research: bounded suggestions, never an approval or send path."""

from collections.abc import Callable
from importlib import import_module
from importlib.resources import files
from typing import Annotated, Any

from pydantic import Field

from gtm.guard import UNTRUSTED_RULE, screen, spotlight
from gtm.schemas import Market, Strict
from gtm.teardown import plain, teardown

MAX_NOTES = 40
MAX_INPUT = 16000
MAX_CALLS = 4
LOCAL_URL = "http://127.0.0.1:11434/v1"


class SelectedNote(Strict):
    note_id: Annotated[str, Field(min_length=1, max_length=32)]
    quote: Annotated[str, Field(min_length=1, max_length=1000)]
    criterion: Annotated[str, Field(min_length=1, max_length=300)]


class ResearchSelection(Strict):
    selections: Annotated[list[SelectedNote], Field(min_length=1, max_length=8)]


def fixture_market() -> Market:
    return Market.model_validate_json(
        files("gtm").joinpath("fixtures/market.json").read_text(encoding="utf-8")
    )


def _scoped_evidence(market: Market) -> dict[str, Any]:
    notes = [
        {
            "note_id": f"note-{index:03d}",
            "competitor": rival.name,
            **note.model_dump(),
        }
        for index, (rival, note) in enumerate(
            ((rival, note) for rival in market.competitors for note in rival.sources), 1
        )
    ]
    return {"criteria": market.criteria, "notes": notes}


def _verified(selection: Any, evidence: dict[str, Any]) -> list[dict[str, str]]:
    selected = ResearchSelection.model_validate(selection)
    notes = {note["note_id"]: note for note in evidence["notes"]}
    seen: set[str] = set()
    verified = []
    for item in selected.selections:
        note = notes.get(item.note_id)
        if (
            note is None
            or item.note_id in seen
            or item.quote != note["claim"]
            or item.criterion not in evidence["criteria"]
        ):
            raise ValueError("Research selection does not match the fixture evidence")
        seen.add(item.note_id)
        verified.append({**note, "suggested_criterion": item.criterion})
    return verified


def research_teardown(
    market: Market,
    selector: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Keep the deterministic report intact; research suggestions are optional."""
    usable, blocked = screen([market.model_dump(mode="json")])
    if blocked:
        raise ValueError("Research input was blocked by the untrusted-text guard")
    clean = Market.model_validate(usable[0])
    report = teardown(clean)
    if selector is None:
        return report
    evidence = _scoped_evidence(clean)
    payload = spotlight(evidence)
    if not 0 < len(evidence["notes"]) <= MAX_NOTES or len(payload) > MAX_INPUT:
        return report
    try:
        selections = _verified(selector(payload), evidence)
    except Exception:
        # Research must not change the original report on any uncertain result.
        return report
    lines = [
        "",
        "## Optional research suggestions (not verified criterion alignment)",
        "",
    ]
    for note in selections:
        lines.append(
            f"- {plain(note['suggested_criterion'])}: "
            f"{plain(note['claim'])} ({plain(note['competitor'])}; "
            f"{plain(note['source'])}, {note['observed_at']}; {note['note_id']})"
        )
    return {
        **report,
        "research_suggestions": selections,
        "markdown": report["markdown"] + "\n".join(lines) + "\n",
    }


def _run_deep_agent(payload: str, model: Any, profile_key: str) -> ResearchSelection:
    """Only expose an immutable in-memory evidence read and structured selection."""
    da = import_module("deepagents")
    backend = import_module("deepagents.backends").StateBackend()
    middleware = import_module("langchain.agents.middleware")
    strategy = import_module("langchain.agents.structured_output")
    ls = import_module("langsmith")
    calls = 0
    reads = 0

    def read_evidence() -> str:
        """Read the only permitted evidence: the bounded fictional market notes."""
        nonlocal reads
        reads += 1
        return payload

    def enforce(request: Any, handler: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls > MAX_CALLS:
            raise RuntimeError("Research call budget exceeded")
        # Protect against unexpected tool injection before a model is invoked.
        allowed = [
            tool
            for tool in request.tools
            if (tool.get("name") if isinstance(tool, dict) else getattr(tool, "name", None))
            in {"read_evidence", "ResearchSelection"}
        ]
        if not allowed:
            raise RuntimeError("No permitted research tools")
        return handler(request.override(tools=allowed))

    def enforce_tool(request: Any, handler: Any) -> Any:
        if request.tool_call["name"] != "read_evidence" or request.tool_call["args"]:
            raise RuntimeError("Unexpected research tool call")
        return handler(request)

    with ls.tracing_context(enabled=False):
        da.register_harness_profile(
            profile_key,
            da.HarnessProfile(
                excluded_tools=frozenset(
                    {
                        "task",
                        "write_todos",
                        "ls",
                        "read_file",
                        "write_file",
                        "edit_file",
                        "delete",
                        "glob",
                        "grep",
                        "execute",
                    }
                ),
                excluded_middleware=frozenset({"SummarizationMiddleware"}),
                general_purpose_subagent=da.GeneralPurposeSubagentProfile(enabled=False),
            ),
        )
        agent = da.create_deep_agent(
            model=model,
            tools=[read_evidence],
            system_prompt=(
                UNTRUSTED_RULE + " Read the evidence tool first. Select up to eight distinct "
                "source notes by ID and exact full quote, plus an existing criterion that "
                "may be worth investigating. Do not claim criterion alignment or invent facts."
            ),
            middleware=[
                da.FilesystemMiddleware(backend=backend, tools=["read_file"]),
                middleware.wrap_model_call(enforce),
                middleware.wrap_tool_call(enforce_tool),
            ],
            subagents=[],
            backend=backend,
            response_format=strategy.ToolStrategy(ResearchSelection, handle_errors=False),
            checkpointer=None,
            store=None,
        )
        result = agent.invoke(
            {"messages": [{"role": "user", "content": "Select sourced research suggestions."}]},
            config={"recursion_limit": 20},
        )
    if reads == 0:
        raise ValueError("Research evidence was not read")
    for message in result["messages"]:
        for call in getattr(message, "tool_calls", ()):
            if call["name"] not in {"read_evidence", "ResearchSelection"}:
                raise ValueError("Unexpected research tool call")
        if getattr(message, "status", None) == "error":
            raise ValueError("Research tool reported an error")
    return ResearchSelection.model_validate(result["structured_response"])


def _local_selection(payload: str, model_name: str) -> ResearchSelection:
    """Always loopback; model selection never chooses a network destination."""
    if not model_name.strip():
        raise ValueError("A local model ID is required")
    httpx = import_module("httpx")
    openai = import_module("langchain_openai")
    ls = import_module("langsmith")
    with ls.tracing_context(enabled=False):
        with httpx.Client(trust_env=False, follow_redirects=False) as client:
            model = openai.ChatOpenAI(
                model=model_name,
                base_url=LOCAL_URL,
                api_key="local-only",
                http_client=client,
                timeout=10,
                max_retries=0,
                max_tokens=1200,
            )
            return _run_deep_agent(payload, model, "openai:" + model_name)


def run_fixture(model_name: str | None = None) -> str:
    selector = None if model_name is None else lambda payload: _local_selection(payload, model_name)
    return str(research_teardown(fixture_market(), selector)["markdown"])
