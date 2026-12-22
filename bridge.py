#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dsh-whalelife-bridge — 手动把 DSH 和 WhaleLife 的对话互相搬一段。

- DSH → WhaleLife：把 DSH 会话里上次同步之后的新消息，按 WhaleLife 原生 episode 记录格式
  追加进 WhaleLife 的 memory/sessions/<id>/episodes/<YYYY-MM>.jsonl
- WhaleLife → DSH：把 WhaleLife 里上次同步之后的新消息写进一张 Markdown 摘要（digest），
  由 DSH 的 agent 自己去读。

只追加、不改旧记录。每次有上限，避免把对方的上下文和账单灌爆。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import datetime, timezone, timedelta

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
TZ = timezone(timedelta(hours=8))

DEFAULT_CONFIG = {
    "dsh_home": "",
    "dsh_session": "",
    "whalelife_root": "",
    "whalelife_session": "",
    "dsh_max_messages": 60,
    "wl_max_messages": 200,
    "truncate_chars": 600,
    "digest_path": "同步-来自WL.md",
    "state_path": "bridge-state.json",
}


# ---------------------------------------------------------------- config


def load_config(path: str) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if path and os.path.exists(path):
        user = json.load(open(path, "r", encoding="utf-8"))
        if not isinstance(user, dict):
            raise SystemExit("配置文件必须是 JSON 对象：" + path)
        cfg.update({k: v for k, v in user.items() if k in DEFAULT_CONFIG})
    cfg["_config_dir"] = os.path.dirname(os.path.abspath(path)) if path else HERE
    return cfg


def resolve(path: str, base: str) -> str:
    path = os.path.expandvars(os.path.expanduser(str(path or "")))
    if not path:
        return ""
    return path if os.path.isabs(path) else os.path.abspath(os.path.join(base, path))


def dsh_home(cfg: dict) -> str:
    return resolve(cfg.get("dsh_home") or os.environ.get("DSH_HOME") or "~/.dsh", cfg["_config_dir"])


def find_dsh_session_file(cfg: dict) -> str:
    explicit = resolve(cfg.get("dsh_session"), cfg["_config_dir"])
    if explicit:
        if os.path.isdir(explicit):
            cands = [os.path.join(explicit, f) for f in os.listdir(explicit) if f.endswith(".jsonl.zstd")]
            if not cands:
                raise SystemExit("DSH 会话目录里没有 .jsonl.zstd：" + explicit)
            return max(cands, key=os.path.getmtime)
        if os.path.exists(explicit):
            return explicit
        raise SystemExit("找不到 dsh_session：" + explicit)
    home = dsh_home(cfg)
    sessions_root = os.path.join(home, "sessions")
    if not os.path.isdir(sessions_root):
        raise SystemExit("找不到 DSH 的 sessions 目录：%s（请检查 dsh_home / DSH_HOME）" % sessions_root)
    cands = []
    for root, _dirs, files in os.walk(sessions_root):
        for f in files:
            if f.endswith(".jsonl.zstd"):
                cands.append(os.path.join(root, f))
    if not cands:
        raise SystemExit("DSH 的 sessions 目录里没有找到会话文件：" + sessions_root)
    # 最新的会话文件（mtime）—— 也可以在配置里用 dsh_session 明确指定
    return max(cands, key=os.path.getmtime)


def find_wl_session_dir(cfg: dict) -> str:
    root = resolve(cfg.get("whalelife_root"), cfg["_config_dir"])
    if not root:
        raise SystemExit("请先在配置里填 whalelife_root（WhaleLife 源码/运行目录，里面有 memory/）")
    sessions_root = os.path.join(root, "memory", "sessions")
    if not os.path.isdir(sessions_root):
        raise SystemExit("找不到 WhaleLife 的 memory/sessions：" + sessions_root)
    wanted = str(cfg.get("whalelife_session") or "").strip()
    dirs = [os.path.join(sessions_root, d) for d in os.listdir(sessions_root) if os.path.isdir(os.path.join(sessions_root, d))]
    if wanted:
        hit = [d for d in dirs if os.path.basename(d) == wanted]
        if not hit:
            raise SystemExit("找不到 WhaleLife 会话：" + wanted)
        return hit[0]
    if not dirs:
        raise SystemExit("WhaleLife 还没有任何会话：" + sessions_root)
    # 最近更新过的会话目录
    return max(dirs, key=lambda d: max([os.path.getmtime(os.path.join(d, f)) for f in os.listdir(d)] or [0]))


# ---------------------------------------------------------------- state


def state_path(cfg: dict) -> str:
    return resolve(cfg.get("state_path") or "bridge-state.json", cfg["_config_dir"])


def load_state(cfg: dict) -> dict:
    p = state_path(cfg)
    if os.path.exists(p):
        try:
            return json.load(open(p, "r", encoding="utf-8"))
        except Exception:
            pass
    return {"dsh_last_seq": -1, "wl_last_ts": ""}


def save_state(cfg: dict, state: dict) -> None:
    p = state_path(cfg)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    json.dump(state, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


# ---------------------------------------------------------------- helpers


def clip(t, n):
    t = (t or "").strip()
    return t if len(t) <= n else t[:n] + "…"


def iso_utc_ms(ms: float) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# ---------------------------------------------------------------- DSH read


def read_dsh(cfg: dict) -> list[dict]:
    import zstandard as zstd

    path = find_dsh_session_file(cfg)
    dctx = zstd.ZstdDecompressor()
    with open(path, "rb") as fh:
        # DSH 的 zstd 文件由多帧追加组成，必须 read_across_frames=True
        data = dctx.stream_reader(fh, read_across_frames=True).read().decode("utf-8", "replace")
    out = []
    for line in data.split("\n"):
        if not line.strip():
            continue
        try:
            o = json.loads(line)
        except Exception:
            continue
        t = o.get("type")
        d = o.get("data") or {}
        if t == "user/message":
            parts = d.get("content") or []
            text = "\n".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("type") == "text").strip()
            if text:
                out.append({"seq": o.get("seq"), "time": o.get("time"), "role": "user", "text": text})
        elif t == "assistant/message":
            msg = d.get("message") or {}
            parts = msg.get("content") or []
            text = "\n".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("type") == "text").strip()
            if text:
                out.append({"seq": o.get("seq"), "time": o.get("time"), "role": "assistant", "text": text})
    return out


# ---------------------------------------------------------------- WhaleLife read / append


def wl_episode_files(session_dir: str) -> list[str]:
    ep_dir = os.path.join(session_dir, "episodes")
    if not os.path.isdir(ep_dir):
        return []
    return [os.path.join(ep_dir, f) for f in sorted(os.listdir(ep_dir)) if f.endswith(".jsonl")]


def read_wl(session_dir: str) -> list[dict]:
    out = []
    for f in wl_episode_files(session_dir):
        for line in open(f, "r", encoding="utf-8"):
            if not line.strip():
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            if o.get("type") == "message" and o.get("role") in ("user", "assistant") and (o.get("text") or "").strip():
                out.append(o)
    return out


def append_wl_records(session_dir: str, records: list[dict]) -> tuple[str, int]:
    files = wl_episode_files(session_dir)
    if not files:
        ep_dir = os.path.join(session_dir, "episodes")
        os.makedirs(ep_dir, exist_ok=True)
        files = [os.path.join(ep_dir, datetime.now(TZ).strftime("%Y-%m") + ".jsonl")]
    target = files[-1]
    need_nl = False
    if os.path.exists(target) and os.path.getsize(target) > 0:
        with open(target, "rb") as fh:
            fh.seek(-1, os.SEEK_END)
            need_nl = fh.read(1) != b"\n"
    with open(target, "a", encoding="utf-8", newline="\n") as fh:
        if need_nl:
            fh.write("\n")
        for r in records:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    return target, len(records)


# ---------------------------------------------------------------- sync


def dsh2wl(cfg: dict, state: dict) -> int:
    session_dir = find_wl_session_dir(cfg)
    wl_id = os.path.basename(session_dir)
    msgs = read_dsh(cfg)
    last = state.get("dsh_last_seq", -1)
    new = [m for m in msgs if m["seq"] is not None and m["seq"] > last]
    if not new:
        print("DSH→WL：没有新消息")
        return 0
    take = new[-int(cfg["dsh_max_messages"]):]
    wl = read_wl(session_dir)
    last_msg = next((r for r in reversed(wl) if r.get("role") == "assistant"), None) or (wl[-1] if wl else {})
    policy = last_msg.get("context_policy") or {
        "memory_mode": "full", "diary_enabled": False, "compression_trigger_percent": 80,
        "compression_target_percent": 50, "history_enabled": True, "short_term_days": 7,
        "short_term_min_messages": 100, "long_term_enabled": True, "budget_tokens": 6000,
        "include_facts": True, "include_summary": True, "history_scope": "session",
    }
    trunc = int(cfg["truncate_chars"])
    recs = []
    for m in take:
        recs.append({
            "ts": iso_utc_ms(m["time"]),
            "id": str(uuid.uuid5(uuid.NAMESPACE_URL, "dsh-sync-%s-%s" % (wl_id, m["seq"]))),
            "type": "message",
            "channel": "dsh",
            "origin": {"plugin": "dsh-sync", "channel": "dsh", "platform": "DSH", "action": "同步自 DSH"},
            "account": "local",
            "peer": wl_id,
            "session": wl_id,
            "role": m["role"],
            "text": clip(m["text"], trunc),
            "external_message_id": "dsh_sync_%s" % m["seq"],
            "persona_id": last_msg.get("persona_id", "default"),
            "timezone": last_msg.get("timezone", "Asia/Shanghai"),
            "persona_name": last_msg.get("persona_name", ""),
            "persona_revision": last_msg.get("persona_revision", ""),
            "summary_id": last_msg.get("summary_id", "p_" + uuid.uuid4().hex),
            "context_policy": policy,
        })
    target, n = append_wl_records(session_dir, recs)
    state["dsh_last_seq"] = take[-1]["seq"]
    save_state(cfg, state)
    print("DSH→WL：追加 %d 条（seq %s–%s）→ %s" % (n, take[0]["seq"], take[-1]["seq"], target))
    if len(new) > len(take):
        print("  （还有 %d 条更早的没搬——再跑一次 sync 继续搬；注意它们会按 seq 顺序往前接）" % (len(new) - len(take)))
    return n


def wl2dsh(cfg: dict, state: dict) -> int:
    session_dir = find_wl_session_dir(cfg)
    msgs = read_wl(session_dir)
    last_ts = state.get("wl_last_ts", "")
    new = [m for m in msgs if str(m.get("ts", "")) > last_ts and m.get("channel") != "dsh"]
    if not new:
        print("WL→DSH：没有新消息")
        return 0
    new = new[-int(cfg["wl_max_messages"]):]
    trunc = int(cfg["truncate_chars"])
    lines = []
    for m in new:
        try:
            dt = datetime.fromisoformat(m["ts"].replace("Z", "+00:00")).astimezone(TZ)
            when = dt.strftime("%m-%d %H:%M")
        except Exception:
            when = str(m.get("ts", ""))
        who = m.get("persona_name") if m.get("role") == "assistant" and m.get("persona_name") else ("assistant" if m.get("role") == "assistant" else "user")
        if m.get("role") == "user":
            who = "user"
        lines.append("- [%s] **%s**：%s" % (when, who, clip(m.get("text", ""), trunc + 200).replace("\n", " ⏎ ")))
    out_path = resolve(cfg.get("digest_path") or "同步-来自WL.md", cfg["_config_dir"])
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    content = "# 同步自 WhaleLife（%s）\n\n> 下面是 WhaleLife 那边上次同步之后的新对话，由 dsh-whalelife-bridge 生成。\n> user = 用户；assistant = WhaleLife 那边的伙伴。\n\n%s\n" % (
        datetime.now(TZ).strftime("%Y-%m-%d %H:%M"), "\n".join(lines))
    open(out_path, "w", encoding="utf-8", newline="\n").write(content)
    state["wl_last_ts"] = str(new[-1].get("ts", ""))
    save_state(cfg, state)
    print("WL→DSH：%d 条新消息 → %s" % (len(new), out_path))
    return len(new)


def cmd_status(cfg: dict, state: dict) -> None:
    try:
        dsh = read_dsh(cfg)
        print("DSH 消息数：%d，已同步到 seq=%s" % (len(dsh), state.get("dsh_last_seq")))
        print("DSH 会话文件：%s" % find_dsh_session_file(cfg))
    except SystemExit as e:
        print("DSH：%s" % e)
    try:
        sd = find_wl_session_dir(cfg)
        wl = read_wl(sd)
        print("WhaleLife 会话：%s（%d 条消息），已同步到 ts=%s" % (os.path.basename(sd), len(wl), state.get("wl_last_ts") or "(无)"))
    except SystemExit as e:
        print("WhaleLife：%s" % e)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="dsh-whalelife-bridge — 手动把 DSH / WhaleLife 的对话互相搬一段")
    ap.add_argument("command", nargs="?", default="sync", choices=["sync", "status", "dsh2wl", "wl2dsh"], help="默认 sync（双向）")
    ap.add_argument("--config", default=os.path.join(HERE, "bridge.config.json"), help="配置文件路径（默认 bridge.config.json）")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    state = load_state(cfg)
    if args.command == "status":
        cmd_status(cfg, state)
    elif args.command == "dsh2wl":
        dsh2wl(cfg, state)
    elif args.command == "wl2dsh":
        wl2dsh(cfg, state)
    else:
        dsh2wl(cfg, state)
        wl2dsh(cfg, state)


if __name__ == "__main__":
    main()
