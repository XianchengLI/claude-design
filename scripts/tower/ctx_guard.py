"""PostToolUse hook: remind a session once when its real context crosses the project's wrap-up / hard-cut line.

  hook stdin JSON | python ctx_guard.py --slug <project dir slug part> [--repo <repo root>]

  --slug  matched against the hook's transcript_path, e.g. capp-career-agent; other sessions exit at once
  --repo  repo root holding notes/SESSIONS.md, used to tell the control tower from worker sessions

Lines (decided by the CAPP tower 2026-10-23, CAPP CLAUDE.md):
  200k window: 150k wrap up / 200k hard cut (tower and workers)
  1M window:   workers 300k wrap up / 400k hard cut; tower 400k stop dispatching / 500k hard line
Each line fires once per session (state in ~/.claude/state/ctx_guard/). The reminder is injected as
additionalContext (~50 tokens, appended, so the prompt cache is untouched) and shown to the user as a
systemMessage. Never blocks: exit 0 on every path, so a bug here cannot stop a session.
Why: 2026-10-23 scan, 133 of 186 workers crossed the written 200k line; a line nobody enforces is not a line.
Window size is not in the transcript (model id has no [1m]): Opus, Fable (user 2026-12-10) or any request
above 200k = 1M window.
Override with CTX_GUARD_WINDOW=200000|1000000.
"""
import argparse
import json
import os
import sys
import time

TAIL_BYTES = 512 * 1024
STATE_DIR = os.path.expanduser("~/.claude/state/ctx_guard")


def last_context(transcript_path):
    """Context tokens of the latest main-thread request, read from the transcript tail only."""
    with open(transcript_path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - TAIL_BYTES))
        tail = f.read().decode("utf-8", errors="ignore")
    model = ""
    for line in reversed(tail.splitlines()):
        if '"usage"' not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("type") != "assistant" or row.get("isSidechain"):
            continue
        msg = row.get("message") or {}
        u = msg.get("usage") or {}
        if not u:
            continue
        model = msg.get("model") or ""
        ctx = u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
        return ctx, model
    return None, model


def is_tower(repo, session_id):
    """A SESSIONS.md row for this session whose topic is the control tower and not yet handed over."""
    if not repo:
        return False
    path = os.path.join(repo, "notes", "SESSIONS.md")
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if session_id[:8] in line:
                    return "控制塔" in line and "已交班" not in line and "已交接" not in line
    except OSError:
        pass
    return False


def lines_for(window, tower):
    if window <= 200_000:
        return 150_000, 200_000
    return (400_000, 500_000) if tower else (300_000, 400_000)


def message(ctx, level, soft, hard, tower):
    k = ctx // 1000
    if tower:
        if level == "hard":
            return f"[ctx-guard] 上下文实测 {k}k，已过控制塔硬线 {hard // 1000}k：现在找安静点 /shift-out 交班。"
        return f"[ctx-guard] 上下文实测 {k}k，已过不派单线 {soft // 1000}k（硬线 {hard // 1000}k）：不再派新单，找安静点交班。"
    if level == "hard":
        return (f"[ctx-guard] 上下文实测 {k}k，已过硬切线 {hard // 1000}k：停手，把进度写进任务卡，"
                f"按本 session 的收工流程交接（干活 session 走 /task-out）。")
    return (f"[ctx-guard] 上下文实测 {k}k，已过收尾线 {soft // 1000}k（硬切 {hard // 1000}k）："
            f"不开新子任务，把进度写进任务卡，做完当前一步就收工交接（干活 session 走 /task-out）。")


def load_state(session_id):
    try:
        with open(os.path.join(STATE_DIR, session_id + ".json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"fired": []}


def save_state(session_id, state):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(os.path.join(STATE_DIR, session_id + ".json"), "w", encoding="utf-8") as f:
        json.dump(state, f)
    cutoff = time.time() - 14 * 86400
    for name in os.listdir(STATE_DIR):
        p = os.path.join(STATE_DIR, name)
        try:
            if os.path.getmtime(p) < cutoff:
                os.remove(p)
        except OSError:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slug", required=True)
    ap.add_argument("--repo")
    args = ap.parse_args()
    data = json.load(sys.stdin)
    transcript = data.get("transcript_path") or ""
    session_id = data.get("session_id") or ""
    if args.slug not in transcript or not session_id or data.get("agent_id"):
        return
    ctx, model = last_context(transcript)
    if ctx is None or ctx < 150_000:
        return
    env_window = os.environ.get("CTX_GUARD_WINDOW")
    if env_window:
        window = int(env_window)
    else:
        window = 1_000_000 if ("opus" in model or "fable" in model or ctx > 200_000) else 200_000
    tower = is_tower(args.repo, session_id)
    soft, hard = lines_for(window, tower)
    level = "hard" if ctx >= hard else "soft" if ctx >= soft else None
    if level is None:
        return
    state = load_state(session_id)
    if level in state["fired"]:
        return
    # Crossing straight past both lines fires the hard reminder only, and marks soft as done too.
    state["fired"] = sorted(set(state["fired"]) | ({"soft", "hard"} if level == "hard" else {"soft"}))
    save_state(session_id, state)
    text = message(ctx, level, soft, hard, tower)
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps({
        "systemMessage": text,
        "hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text},
    }, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
