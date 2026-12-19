"""Entry module orchestrating one PLE task session."""

from __future__ import annotations

import sys

import taskbridge

from ple_agent.config import Config
from ple_agent.workflow import WorkflowRunner


async def solve(session: taskbridge.Session) -> str:
  """Solves one PLE task over the competition serve protocol."""
  config = Config.from_env()
  print(
      f"ple-fact-verify: mode={config.mode} model={config.model_name}"
      f" workdir={session.workdir} mcp_servers={len(session.mcp_servers)}"
      f" effort={config.reasoning_effort}",
      file=sys.stderr,
      flush=True,
  )
  runner = WorkflowRunner(session, config)
  return await runner.run()
