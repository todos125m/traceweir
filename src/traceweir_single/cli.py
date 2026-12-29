"""Read-only, ephemeral Codex transport for a SingleTask proposal."""

import asyncio
import json
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import codex_args


def request(
    cli: str,
    model: str,
    prompt: str,
    effort: str = "low",
    *,
    trial_id: str | None = None,
    brief: bool = False,
) -> dict[str, Any]:
    """Record every completed turn, including attempts the host may reject."""
    with tempfile.TemporaryDirectory(prefix="tw_single_") as value:
        folder = Path(value)
        flags = codex_args(
            folder, model, effort, trial_id=trial_id, brief=brief
        )
        last = folder / "reply.json"
        proc = subprocess.run(
            [cli, *flags, "-o", str(last), "-"],
            cwd=folder,
            input=prompt,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=540,
            check=False,
        )
        events = []
        usages = []
        answer = ""
        for line in proc.stdout.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == "turn.completed":
                usages.append(event["usage"])
            if event.get("type") == "item.completed":
                item = event["item"]
                events.append(
                    {
                        k: item.get(k)
                        for k in ("type", "tool", "server", "status")
                    }
                )
                if item["type"] == "agent_message":
                    answer = item["text"]
        if last.is_file():
            answer = last.read_text(encoding="utf-8-sig")
        if proc.returncode or not usages:
            raise RuntimeError(
                f"Codex proposal failed (status {proc.returncode}): "
                + proc.stderr[-400:]
            )
        return {
            "response": answer,
            "usage_events": usages,
            "events": events,
            "exit": proc.returncode,
        }


@dataclass(frozen=True, slots=True)
class Codex:
    executable: str
    model: str
    effort: str = "low"

    brief: bool = False

    async def __call__(self, prompt: str) -> str:
        reply = await asyncio.to_thread(
            request,
            self.executable,
            self.model,
            prompt,
            self.effort,
            brief=self.brief,
        )
        return str(reply["response"])
