"""Typed, monotone release snapshots. Producers never select a Telegram address."""

import json
import os
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import delivery, forum
from .cards import Card
from .models import Incident


class Release(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project: str = Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")
    sha: str = Field(pattern=r"^[a-f0-9]{40}$")
    run: int = Field(gt=0, lt=2**63)
    number: int | None = Field(default=None, gt=0, lt=2**63)
    attempt: int = Field(gt=0, le=9999)
    stage: Literal["built", "prestable", "production", "failed", "rollback"]
    failure: Literal["build", "prestable", "production", "pipeline"] | None = None

    @property
    def key(self):
        return f"@named/release/{self.project}/{self.run}/{self.attempt}"

    def text(self):
        icon, label = {
            "built": ("📦", "built"),
            "prestable": ("🧪", "in prestable"),
            "production": ("✅", "in prod"),
            "failed": ("❌", "failed"),
            "rollback": ("↩️", "rolled back"),
        }[self.stage]
        number = f" {self.number}" if self.number else ""
        return f"{icon} {self.project} release{number} {label}"


def project(db, event):
    config = json.loads(os.getenv("BOT_RELEASE_PROJECTS", "{}")).get(event.project)
    registry = forum.registry()
    if not config or registry.paused or registry.mode == "dm":
        raise HTTPException(403)
    direct = registry.destinations.get(config["destination"])
    if not direct or (event.stage == "failed") != bool(event.failure):
        raise HTTPException(422)
    old = db.get(Incident, event.key, with_for_update=True)
    previous = (old.dm_policy or {}).get("release") if old else None
    history = previous["history"] if previous else []
    if previous and (
        previous["sha"] != event.sha
        or previous.get("number") not in (None, event.number)
        or previous["address"] != [direct.chat_id, direct.message_thread_id]
    ):
        raise HTTPException(409)
    if history:
        transitions = {
            "built": {"prestable", "production", "failed", "rollback"},
            "prestable": {"production", "failed", "rollback"},
            "production": {"rollback"},
            "failed": {"rollback"},
            "rollback": set(),
        }
        if event.stage not in transitions[history[-1]]:
            raise HTTPException(409)
    history = [*history, event.stage]
    audience, jobs, snapshot = delivery.submit_card(
        Card(key=event.key, title=""),
        direct=direct,
        plain=event.text(),
        plain_link=f"https://github.com/{config['repository']}/actions/runs/{event.run}/attempts/{event.attempt}",
        metadata=True,
        transaction=db,
    )
    row = db.get(Incident, event.key)
    row.dm_policy = {
        **row.dm_policy,
        "release": {
            "sha": event.sha,
            "number": event.number,
            "history": history,
            "address": [direct.chat_id, direct.message_thread_id],
        },
    }
    return audience, jobs, snapshot
