"""Per-turn runner timezone: "today" is the runner's local date, not the container's UTC date."""

from typing import Optional

from google.adk.agents.invocation_context import InvocationContext
from google.adk.plugins.base_plugin import BasePlugin
from google.genai import types

from ..shared import dates


class RunnerTimezonePlugin(BasePlugin):
    """Sets `shared.dates`' runner timezone from `user_profile["timezone"]` before each run.

    ADK 2.17 awaits `before_run_callback` in the runner's task and only then creates the root node
    task, so every node, model callback and tool of the run inherits the ContextVar. Turns before the
    profile is in session state (a brand-new session) use `RUNNER_DEFAULT_TZ`.
    """

    def __init__(self) -> None:
        super().__init__(name="runner_timezone")

    async def before_run_callback(self, *, invocation_context: InvocationContext) -> Optional[types.Content]:
        profile = invocation_context.session.state.get("user_profile")
        dates.set_runner_timezone(profile.get("timezone") if isinstance(profile, dict) else None)
        return None
