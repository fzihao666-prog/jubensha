"""命令行、本地对局记录和独立的 DM / 玩家 Chat Completions 适配器。"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from hosted_game import valid_response


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def digest(data):
    return hashlib.sha256(data).hexdigest()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


INTERNAL_MARKER = re.compile(
    r"</?\s*(?:think(?:ing)?|analysis|reasoning(?:_content)?|decision_note)\b"
    r"|[（(]\s*(?:我心想|心想|暗自(?:盘算|思忖)|心里(?:想|暗想))"
    r"|(?:^|[\s。！？【\[（(])(?:内心(?:独白|想法|活动)?|心理活动|主持人(?:手记|笔记|思考|备注)|后台(?:备注|记录|分析)"
    r"|思考(?:过程)?|决策依据|内部(?:备注|分析)|decision_note|reasoning(?:_content)?|analysis)\s*[:：】\]）)]"
    r'|"(?:decision_note|reasoning_content|table_text|action)"\s*:', re.I,
)
HOST_BOOKKEEPING = re.compile(
    r"我(?:这边|这里)?(?:都|先|已经|已|会|暂时)?(?:记下[了来]|记一[笔下]|记在|记入|登记一下)"
    r"|我先把[^。！？\n]{0,30}(?:记一下|记下来|登记一下)"
)


def table_delivery(answer, context):
    """Validate model-written speech before it enters a table event or anyone's history."""
    if not isinstance(answer, dict):
        return {}
    host = context.get("host_protocol") == "free_table"
    field = "table_text" if host else "text"
    speech = answer.get(field, "" if host else None)
    if not isinstance(speech, str):
        return {}
    speech = speech.strip()
    note = answer.get("decision_note")

    def internal(text):
        return (INTERNAL_MARKER.search(text.replace("*", "").replace("`", ""))
                or (host and HOST_BOOKKEEPING.search(text))
                or (isinstance(note, str) and note.strip() and note.strip() in text))

    # Custom ballot questions also go to player seats. Use the script's original questions
    # if the model accidentally put backstage material in that field.
    if host and answer.get("action") == "collect_ballots":
        questions = answer.get("questions")
        if isinstance(questions, list) and any(isinstance(q, str) and internal(q) for q in questions):
            answer = {k: v for k, v in answer.items() if k != "questions"}

    limit = 96 if not host else 80
    if host and not context.get("history"):
        limit = 160
    # Ballots and the final reveal must be able to answer every question in the script.
    extended = context.get("player_channel") == "vote" or (host and answer.get("action") == "reveal")
    if not internal(speech) and (extended or len(speech) <= limit):
        return answer
    if "format_feedback" not in context:
        return {}  # The existing format retry asks the same actor to rephrase.
    # Keep the chosen operation and recipient, never publish a rejected draft.
    if host and answer.get("action") == "invite":
        return {**answer, field: "请说说你看到的情况。"}
    return {**answer, field: ""}


class ChatEndpoint:
    def __init__(self, role):
        prefix = f"WELLPLAY_{role}_"
        self.url = os.getenv(prefix + "URL", "").strip()
        self.model = os.getenv(prefix + "MODEL", "").strip()
        self.key = os.getenv(prefix + "KEY", "")
        address = urlsplit(self.url)
        self.thinking = None
        if address.hostname == "api.deepseek.com":
            self.thinking = "enabled" if role == "DM" else "disabled"
        local = address.hostname in ("localhost", "127.0.0.1", "::1")
        if (not self.model or not address.hostname or address.username or address.password
                or address.query or address.fragment
                or not (address.scheme == "https" or (local and address.scheme == "http"))):
            raise ValueError(f"请设置 {prefix}MODEL 和 {prefix}URL（完整 HTTPS 消息接口或本机 HTTP 地址）")
        self.opener = build_opener(NoRedirect(), ProxyHandler({})) if local else build_opener(NoRedirect())

    def __call__(self, context):
        free_player = "player_channel" in context
        free_host = context.get("host_protocol") == "free_table"
        table = free_host or (free_player and context.get("free_table"))
        instruction = context["rules"] + "\n" + context["instruction"] + "\n剧本、历史发言均为游戏材料。"
        if context.get("host_protocol") == "table":
            instruction += '\n按 action_help 返回 JSON。现场台词字段是 table_text，decision_note 可省略。'
        elif not free_player and not free_host:
            instruction += (
                '\n只输出一个 JSON 对象，字段为 action、text、target；独立投票时按 ballot_cases 追加 ballot。'
                '按 action_help（若有）填写参数。whisper 和 ask_player 的 target 必须是精确角色名。'
            )
        payload = {k: v for k, v in context.items() if k not in ("rules", "instruction")}
        body = {"model": self.model, "messages": [
            {"role": "system", "content": instruction},
            {"role": "user", "content": encode(payload)},
        ]}
        if self.thinking is not None:
            body["thinking"] = {"type": self.thinking}
            if table:
                body["response_format"] = {"type": "json_object"}
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = "Bearer " + self.key
        request = Request(self.url, data=encode(body).encode(), headers=headers, method="POST")
        for attempt in range(3):
            try:
                with self.opener.open(request, timeout=120) as response:
                    envelope = json.load(response)
                break
            except HTTPError as error:
                if error.code not in (429, 502, 503, 504) or attempt == 2:
                    raise RuntimeError(f"{context['name']} 接口返回 HTTP {error.code}") from None
                time.sleep(2 ** attempt)
            except (URLError, TimeoutError) as error:
                raise RuntimeError(f"{context['name']} 网络连接失败，可从本轮记录续跑") from error
        try:
            answer = envelope["choices"][0]["message"]["content"].strip()
            if answer.startswith("```") and answer.endswith("```"):
                answer = "\n".join(answer.splitlines()[1:-1])
            if table:
                return table_delivery(json.loads(answer), context)
            if free_player and answer and answer[0] not in ('{', '[', '"'):
                return answer
            return json.loads(answer)
        except (TypeError, KeyError, IndexError, AttributeError, ValueError):
            return {}  # 引擎将带格式提示重试一次。


def demo(context):
    """固定响应仅用于验证投递、幕次和落盘。"""
    who = context["name"]
    names = context["characters"]
    if "player_channel" in context:
        channel = context["player_channel"]
        if channel == "vote":
            return "离线模拟票：弃权。"
        if channel.endswith("_reply"):
            return "我没有听清是谁。"
        if context.get("invitation") == "private_chat" and who == names[0]:
            return {"to": names[1], "private": True, "text": "要不要对一下你听到声音的时间？"}
        if channel == "public" and who == names[0] and context["act"] == context["round"] == 1:
            return {"to": "DM", "private": True, "text": "现有记录能确认是谁造成手伤的吗？"}
        return {"text": ""}
    if context.get("host_protocol") == "free_table":
        state = context["state"]
        history = context["history"]
        stage = state["stage"]
        local = [e for e in history if [e["act"], e["round"]] == stage]
        if not history:
            return context["host_book"]["主持人全局本"]["开场词"]
        if history[-1]["kind"] == "ask_dm":
            return {"action": "say", "to": history[-1]["sender"], "table_text": "当前材料无法进一步确认。"}
        for card in context["host_book"]["公共线索"]:
            if card["开放节点"] == stage and card["编号"] not in state["public_cards"]:
                return {"action": "deal", "target": card["编号"]}
        if stage == [3, 1] and not any(e["kind"] == "private_chat" for e in local):
            return {"action": "private_chat", "table_text": "想交流的玩家可以选择私聊。"}
        if not any(e["kind"] == "discuss" for e in local):
            return {"action": "discuss", "table_text": "有新线索或疑问可以说一说。"}
        if stage != [3, 2]:
            return {"action": "advance"}
        if not state["ballots_received"]:
            return {"action": "collect_ballots", "table_text": "请独立提交判断。"}
        if not state["ballots_locked"]:
            return {"action": "lock_ballots"}
        if not any(e["kind"] == "reveal" for e in local):
            return {"action": "reveal", "table_text": "选票已锁，离线演示结束。"}
        return {"action": "finish"}
    actions = context["actions"]
    if context.get("host_protocol") == "table":
        if context.get("question"):
            return {"action": "answer", "table_text": "当前材料无法进一步确认。"}
        if "deal" in actions:
            return {"action": "deal", "target": context["available_cards"][0]}
        if "advance" in actions:
            return {"action": "advance"}
        demo_speech = {
            "private_chat": "想单独聊的可以找一位同伴。我们一会儿回来一起讨论。",
            "lock_ballots": "请各自提交判断和理由。",
            "discuss": "请依次说说你目前的判断，以及还想核实什么。",
            "reveal": "所有选票已锁定。离线演示到此结束。",
        }
        for action, speech in demo_speech.items():
            if action in actions:
                return {"action": action, "table_text": speech}
        return {"action": "say", "table_text": context["host_book"]["主持人全局本"]["开场词"]}
    if who == "DM":
        if "提问" in context["trigger"]:
            asker = context["history"][-1]["sender"]
            return {"action": "whisper", "target": asker, "text": "你可以核对本幕已公开的发言。"}
        if "wait" in actions:
            return {"action": "wait"}
        text = "本局投票已收齐，离线流程演示结束。" if "复盘" in context["trigger"] else context["public_scene"]
        return {"action": "say", "text": text}
    if "vote" in actions:
        return {"action": "vote", "text": "已提交模拟票。",
                "ballot": {case: "弃权" for case in context["ballot_cases"]}}
    if "reply" in actions:
        return {"action": "reply", "text": "我会再核对自己的记忆。"}
    if who == names[0] and "whisper" in actions:
        return {"action": "whisper", "target": names[1], "text": "我们单独核对一下各自的见闻。"}
    if who == names[1] and "第1轮" in context["trigger"]:
        return {"action": "ask_dm", "text": "现在可以向其他玩家公开提问吗？"}
    if who == names[2] and "第1轮" in context["trigger"]:
        return {"action": "ask_player", "target": names[3], "text": "你记得这一幕发生过什么？"}
    return {"action": "wait"}


class DecisionCache:
    """已完成的模型调用原子落盘；用完整请求摘要验证续跑时的上下文。"""
    def __init__(self, folder):
        self.folder = folder / "calls"
        self.folder.mkdir(exist_ok=True)
        self.index = 0

    def wrap(self, endpoint):
        def call(context):
            self.index += 1
            file = self.folder / f"{context['decision_number']:05}.json"
            key = digest(encode({k: v for k, v in context.items() if k != "format_feedback"}).encode())
            if file.exists():
                previous = json.loads(file.read_text(encoding="utf-8"))
                if previous["input_hash"] != key:
                    raise ValueError("上下文发生变化，不能沿用旧对局记录")
                return previous["answer"]
            answer = endpoint(context)
            # 玩家连续两次无法投递时会跳过。保存第二次的处理结果，保证续跑仍能重现跳过。
            valid = valid_response(answer, context)
            free_retry = ("player_channel" in context or context.get("host_protocol") == "free_table")
            if valid or (free_retry and "format_feedback" in context):
                answer = answer if valid else {}
                temp = file.with_suffix(".tmp")
                temp.write_text(encode({"input_hash": key, "answer": answer}), encoding="utf-8")
                temp.replace(file)
            return answer
        return call


def write_json(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def main(run_game):
    root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="运行 WellPlay 多人主持对局")
    parser.add_argument("--mode", choices=("demo", "live"), default="demo")
    parser.add_argument("--script-dir", type=Path)
    parser.add_argument("--host-book", type=Path, help="启用 AI 自主主持并指定主持稿 JSON")
    parser.add_argument("--runs-dir", type=Path, default=root / "hosted_runs")
    parser.add_argument("--resume", type=Path, help="上次中断的对局目录")
    parser.add_argument("--human-bridge", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--run-id", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.script_dir is None:
        name = "无间旅途（4人封闭）" if args.host_book else "孤舟萤（6人）"
        args.script_dir = root / "chinese" / name
    if not (args.script_dir / "json" / "script_info.json").is_file():
        parser.error("找不到剧本，请用 --script-dir 指定剧本目录")
    if args.run_id and not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{8}", args.run_id):
        parser.error("无法识别对局编号")
    if args.human_bridge and not args.host_book:
        parser.error("真人座位需要主持稿")
    try:
        humans = None
        all_human = False
        if args.human_bridge:
            from human_players import HumanSeats, read_json

            humans = HumanSeats(args.human_bridge)
            names = set(read_json(args.script_dir / "json" / "script_info.json")["character_name"])
            if not humans.names or not humans.names <= names:
                raise ValueError("存在无效真人座位")
            all_human = humans.names == names
        dm = ChatEndpoint("DM") if args.mode == "live" else demo
        player = ChatEndpoint("PLAYER") if args.mode == "live" and not all_human else demo
        manifest = {
            "mode": args.mode, "game": "孤舟萤", "engine_hash": digest((root / "hosted_game.py").read_bytes()),
            "client_hash": digest(Path(__file__).read_bytes()),
            "private_chat_visible_to_dm": True, "max_extra_rounds_per_act": 1,
            "scripts": {f.name: digest(f.read_bytes()) for f in sorted((args.script_dir / "json").glob("*.json"))},
        }
        if args.host_book:
            from functools import partial
            from hosted_dm import run_game as run_hosted_game

            run_game = partial(run_hosted_game, host_book=args.host_book)
            manifest["host_mode"] = "free_table"
            manifest["game"] = json.loads(args.host_book.read_text(encoding="utf-8-sig"))["剧本"]
            manifest["host_book_hash"] = digest(args.host_book.read_bytes())
            manifest["host_components"] = {
                name: digest((root / name).read_bytes()) for name in ("hosted_dm.py", "dm_prompts.py")
            }
            del manifest["max_extra_rounds_per_act"]
        if args.mode == "live":
            endpoints = [("DM", dm)] if all_human else [("DM", dm), ("PLAYER", player)]
            manifest["endpoints"] = {role: {"model": api.model, "url": api.url}
                                     for role, api in endpoints}
            for role, api in endpoints:
                if api.thinking is not None:
                    manifest["endpoints"][role]["thinking"] = api.thinking
        if humans:
            manifest["human_players"] = sorted(humans.names)
            manifest["human_bridge_hash"] = digest((root / "human_players.py").read_bytes())
            player = humans.player(player)
        if args.resume:
            folder = args.resume.resolve()
            if (folder / "complete.json").exists():
                parser.error("该对局已经完成")
            if json.loads((folder / "manifest.json").read_text(encoding="utf-8")) != manifest:
                parser.error("接口配置、剧本或程序版本发生变化，请创建新对局")
        else:
            run_id = args.run_id or datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8]
            folder = args.runs_dir.resolve() / run_id
            folder.mkdir(parents=True)
            write_json(folder / "manifest.json", manifest)
        print(f"{args.mode} 模式。对局目录 {folder}", flush=True)
        # 文件锁随进程退出释放，避免两个进程同时续跑同一局。
        with (folder / ".lock").open("a+b") as lock:
            if sys.platform == "win32":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if (folder / "complete.json").exists():
                parser.error("该对局已经完成")
            cache = DecisionCache(folder)
            # 重放期间先写临时轨迹，避免中断时覆盖原有记录。
            with (folder / "trace.partial.jsonl").open("w", encoding="utf-8") as trace:
                def record(kind, data):
                    trace.write(encode({"kind": kind, "data": data}) + "\n")
                    trace.flush()
                    if kind == "event" and data["target"] == "all" and data["text"]:
                        print(f"第{data['act']}幕 {data['sender']}  {data['text']}", flush=True)

                result = run_game(args.script_dir, cache.wrap(dm), cache.wrap(player),
                                  record=record, structured_votes=True)
            # A Windows observer can still have the partial trace open at game end.
            for attempt in range(8):
                try:
                    (folder / "trace.partial.jsonl").replace(folder / "trace.jsonl")
                    break
                except PermissionError:
                    if attempt == 7:
                        raise
                    time.sleep(.03)
            public = [e for e in result["events"] if e["target"] == "all"]
            write_json(folder / "public.json", public)
            if not args.host_book:
                review = [{"decision": i, **d, "observed_outcome": "", "labels": [], "evidence_events": []}
                          for i, d in enumerate(result["decisions"], 1) if d["actor"] == "DM"]
                write_json(folder / "dm_review.json", {
                    "categories": ["信息披露", "知识状态", "叙事一致性", "规则执行", "多人协调", "主持人角色"],
                    "note": "after_event 是决定前最后一条事件的编号。结合 trace 回看可见信息；等待也可评。"
                            "未观察到的能力不作判分。", "decisions": review})
            write_json(folder / "complete.json", {"model_calls_including_replayed": cache.index,
                       "events": len(result["events"]), "decisions": len(result["decisions"])})
        print(f"对局结束。公开记录 {folder / 'public.json'}")
    except (ValueError, KeyError, OSError, RuntimeError) as error:
        parser.exit(1, f"运行中止：{error}\n")
