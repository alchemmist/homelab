"""Native Agent Server child launcher. Install in private operator tools; no tokens in args/logs."""

import fcntl
import json
import pathlib
import re
import subprocess
import sys
import typing
import urllib.request
import uuid

H = pathlib.Path.home()
Q = "51a35822-a870-43cc-a775-fd5e662f0039"
MIN_TASK_LEN = 20
MAX_TASK_LEN = 2200
INSPECT_ARGC = 2
key = (H / ".openhands/agent-canvas/api-key.txt").read_text().strip()


def api(p: str, b: dict[str, object] | None = None, method: str | None = None) -> dict[str, object]:
    """Test behavior for api."""
    r = urllib.request.Request(
        "http://127.0.0.1:8000/api/" + p,
        headers={"X-Session-API-Key": key, "Content-Type": "application/json"},
        method=method,
        data=None if b is None else json.dumps(b).encode(),
    )
    return dict(json.load(urllib.request.urlopen(r, timeout=30)))


def git(p: pathlib.Path, *args: str) -> str:
    """Test behavior for git."""
    return subprocess.check_output(["git", "-C", str(p), *args], text=True).strip()


def _ensure_profile(prof: str, llm: str) -> dict[str, str]:
    """Return the reviewed worker agent profile, creating it on first use."""
    profiles = api("agent-profiles")["profiles"]
    p = next(
        (x for x in typing.cast("list[dict[str, str]]", profiles) if x["name"] == prof),
        None,
    )
    if not p:
        api(
            "agent-profiles/" + prof,
            {
                "agent_kind": "openhands",
                "llm_profile_ref": llm,
                "tools": [{"name": "terminal"}, {"name": "file_editor"}],
                "mcp_server_refs": [],
                "secret_refs": [],
                "integration_refs": [],
                "public_skills": [],
                "system_message_suffix": "Work only in your assigned worktree. Keep output short. Do not request credentials or merge. Report evidence, PR URL or exact blocker to parent. Russian owner-facing text.",
                "condenser": {"max_size": 32, "max_tokens": 10000, "keep_first": 1},
            },
        )
        p = typing.cast("dict[str, str]", api("agent-profiles/" + prof)["profile"])
    if p["llm_profile_ref"] != llm:
        msg = "Agent profile drifted from the reviewed LLM"
        raise RuntimeError(msg)
    return p


def main() -> None:
    """Test behavior for main.

    One active lane per campaign; a queued assignment is
    preferred over model contention.
    """
    mode = sys.argv[1]
    parent = Q
    if mode != "qa":
        msg = "Only QA workers are supported"
        raise ValueError(msg)
    j = api("conversations/" + parent)
    root = pathlib.Path(typing.cast("dict[str, str]", j["workspace"])["working_dir"])
    repo = root / "repo"
    reg = root / ".worker-registry"
    reg.mkdir(exist_ok=True)
    if reg.is_symlink():
        msg = "Worker registry path is a symlink; refusing to lock"
        raise RuntimeError(msg)
    lock = (reg / "lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX)
    items = [json.loads(f.read_text()) for f in sorted(reg.glob("*.json"))]
    statuses = {x["id"]: api("conversations/" + x["id"])["execution_status"] for x in items}
    print([(x["lane"], x["id"], statuses[x["id"]]) for x in items], flush=True)
    if len(sys.argv) == INSPECT_ARGC:
        return
    lane = sys.argv[2]
    if not re.fullmatch(r"[a-z0-9-]{3,70}", lane):
        msg = "Lane name outside the reviewed charset"
        raise RuntimeError(msg)
    existing = next((x for x in items if x["lane"] == lane), None)
    if existing:
        return
    if sum(s in ("running", "idle", "waiting_for_confirmation") for s in statuses.values()) >= 1:
        msg = "Capacity in use: poll existing children, do not duplicate"
        raise RuntimeError(msg)
    task = sys.argv[3]
    if not MIN_TASK_LEN <= len(task) <= MAX_TASK_LEN:
        msg = "Task description outside the reviewed length bounds"
        raise RuntimeError(msg)
    cid = str(uuid.uuid5(uuid.NAMESPACE_URL, parent + ":" + lane))
    d = root / "worker-trees" / lane / "monori"
    d.parent.mkdir(parents=True, exist_ok=True)
    if d.exists():
        msg = "Worker worktree already exists; refusing to duplicate a lane"
        raise RuntimeError(msg)
    git(repo, "fetch", "https://github.com/alchemmist/monori.git", "main", "--depth=1")
    base = git(repo, "rev-parse", "FETCH_HEAD")
    git(repo, "worktree", "add", "--detach", str(d), base)
    prof = "socrat-" + mode + "-worker-venice"
    llm = "v-deepseek-uc"
    p = _ensure_profile(prof, llm)
    rules = "Исправляй только назначенный уже опубликованный QA issue. Правила публикации в QA_PUBLICATION.md в корне QA workspace. Добавь regression и проверь локально. Собственный worktree, БД и порты. Другие агенты параллельно исследуют UI. Не трогать #509."
    msg = f"Обязательный первый шаг: cd {d}. Все изменения, тестовые копии и артефакты только там или своём tmp. База {base}. Сверь открытые PR на дубли. Задание: {task}. {rules} После PR обрабатывай CI/current-head reviews/replies, без merge. Краткий журнал только в {d.parent}/PROGRESS.md. Не переустанавливай всё окружение без необходимости."
    rec = {"id": cid, "lane": lane, "base": base, "worktree": str(d), "task": task}
    api(
        "conversations",
        {
            "parent_conversation_id": parent,
            "conversation_id": cid,
            "workspace": j["workspace"],
            "agent_profile_id": p["id"],
            "confirmation_policy": j["confirmation_policy"],
            "security_analyzer": j["security_analyzer"],
            "hook_config": j["hook_config"],
            "max_iterations": j["max_iterations"],
            "autotitle": False,
        },
    )
    (reg / (lane + ".json")).open("x").write(json.dumps(rec))
    api("conversations/" + cid, {"title": "QA fix" + " — " + lane}, "PATCH")
    print(
        cid,
        api(
            "conversations/" + cid + "/events",
            {"role": "user", "content": [{"type": "text", "text": msg}], "run": True},
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
