"""《孤舟萤》多人主持入口。调用 run_game(script_dir, dm, player)；两端分别注入模型。"""

import json
import re
from pathlib import Path


TOOL_MARKUP = re.compile(r"<\s*/?\s*[|｜]\s*[|｜]\s*DSML\b", re.IGNORECASE)


def read_data(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def split_acts(role, name):
    blocks = role["script"]
    if len(blocks) == 3:
        return blocks
    if len(blocks) != 1:
        raise ValueError(f"{name} 的剧本分幕格式无法识别")
    text = re.sub(r"(?m)^\s*第[二三]幕[：:]\s*$", "", blocks[0])
    parts = re.split(r"(?m)^[ \t]*(?:寒暄后的故事|之后的故事)[ \t]*\r?$", text)
    if len(parts) != 3 or not all(part.strip() for part in parts):
        raise ValueError(f"{name} 的剧本未能可靠地分成三幕")
    return [part.strip() for part in parts]


def free_message(result, context):
    """Interpret optional delivery metadata without classifying the player's intent."""
    message = {"text": result} if isinstance(result, str) else result
    if not isinstance(message, dict):
        return None
    if context.get("free_table"):
        text = message.get("text")
        if not isinstance(text, str) or TOOL_MARKUP.search(text):
            return None
        recipient = message.get("to", context.get("default_recipient"))
        private = message.get("private", context.get("default_private", False))
        return {"text": text.strip(), "to": recipient, "private": private,
                "wants_reply": message.get("reply") is True}
    text = message.get("text")
    private = message.get("private", False)
    recipient = message.get("to")
    if not isinstance(text, str) or type(private) is not bool:
        return None
    text = text.strip()
    if not text:
        return {"text": "", "to": None, "private": False}

    channel = context["player_channel"]
    if channel == "private":
        if recipient not in context["allowed_targets"]:
            return None
        private = True
    elif channel in ("ordered_public", "public"):
        if recipient not in [None, "DM", *context["allowed_targets"]]:
            return None
        if private and recipient != "DM":
            return None
    elif recipient is not None or (private and channel == "public_reply"):
        return None
    return {"text": text, "to": recipient, "private": private}


def valid_response(result, context):
    if "player_channel" in context:
        return free_message(result, context) is not None
    if context.get("host_protocol") == "free_table":
        if isinstance(result, str):
            return bool(result.strip()) and not TOOL_MARKUP.search(result)
        return (isinstance(result, dict)
                and ("action" in result or bool(result.get("table_text")))
                and isinstance(result.get("action", "say"), str)
                and isinstance(result.get("table_text", ""), str)
                and not TOOL_MARKUP.search(result.get("table_text", ""))
                and isinstance(result.get("decision_note", ""), str))
    if not isinstance(result, dict):
        return False
    action = result.get("action")
    if context.get("host_protocol") == "table":
        if action not in context["actions"] or not isinstance(result.get("decision_note", ""), str):
            return False
        speech = result.get("table_text", "")
        if not isinstance(speech, str):
            return False
        target = result.get("target")
        if action == "deal":
            return target in context["available_cards"]
        if action == "invite":
            return target in context["characters"] and bool(speech.strip())
        return action in ("wait", "advance") or bool(speech.strip())
    text = result.get("text", "")
    target = result.get("target")
    if action == "deal":
        return (action in context["actions"] and target in context.get("available_cards", [])
                and isinstance(text, str))
    if context.get("ballot_cases"):
        ballot = result.get("ballot")
        if not isinstance(ballot, dict) or set(ballot) != set(context["ballot_cases"]):
            return False
        if any(choice not in [*context["characters"], "弃权"] for choice in ballot.values()):
            return False
    return (action in context["actions"] and isinstance(text, str)
            and (action == "wait" or bool(text.strip()))
            and (action not in ("whisper", "ask_player")
                 or (target in context.get("allowed_targets", context["characters"])
                     and target != context["name"])))


BRIEFS = (
    "1914年秋，巢湖码头。故人们在画舫旁重逢，刚准备寒暄。",
    "画舫酒宴已经结束，次日清晨琏逸在船上发现周蒙当身亡。",
    "福叔来报，众人返回崔庄，发现崔寿亨死在房内。",
)


CASES = ["周蒙当", "宝柳", "崔寿亨", "汪昔容"]


def run_game(script_dir, dm, player, *, record=None, structured_votes=False):
    """模型适配器接收一个 JSON 兼容字典，返回 action、text 及可选 target。"""
    directory = Path(script_dir) / "json"
    setup = read_data(directory / "script_info.json")
    if setup["script_name"] != "孤舟萤" or setup["acts_num"] != 3:
        raise ValueError("当前入口已适配《孤舟萤》三幕版本")
    names = setup["character_name"]
    roles = {n: read_data(directory / f"{n}.json") for n in names}
    acts = {n: split_acts(roles[n], n) for n in names}
    events = []
    decisions = []
    rules = (
        "本局六人按角色自主行动。公聊对全桌可见；玩家间私聊只向双方投递。"
        "DM 因主持需要可查阅私聊，但不能擅自公开。玩家可以公开或私下询问 DM。"
        "DM 可以等待、回答、澄清、提醒和主持复盘。尊重幕次、玩家自主推理及公开记录。"
        "玩家依据亲历与收到的消息游戏；平民诚实回答，凶手可以隐瞒身份。"
    )

    def post(sender, target, text, kind="say"):
        event = dict(id=len(events) + 1, act=act, sender=sender, target=target,
                     kind=kind, text=text)
        events.append(event)
        if record:
            record("event", event)

    def decide(adapter, context):
        context = {**context, "decision_number": len(decisions) + 1, "act": act, "public_scene": BRIEFS[act - 1],
                   "characters": names.copy(), "rules": rules}
        # 适配器只收到可序列化的独立副本，不能改动裁判记录。
        for attempt in range(2):
            result = adapter(json.loads(json.dumps(context, ensure_ascii=False)))
            if valid_response(result, context):
                action, text, target = result.get("action"), result.get("text", ""), result.get("target")
                break
            if attempt:
                raise ValueError(f"{context['name']} 连续两次未给出有效行动")
            context["format_feedback"] = ("请从 actions 选择，发言需有 text；向玩家提问或私聊需填有效的 target。"
                                          "如有 ballot_cases，投票还须用 ballot 对象给每案选一名角色或弃权。")
        if action == "vote" and context.get("ballot_cases"):
            text = json.dumps(result["ballot"], ensure_ascii=False)
        decision = dict(act=act, after_event=len(events), actor=context["name"],
                        trigger=context["trigger"], action=action, target=target, text=text)
        decisions.append(decision)
        if record:
            record("decision", decision)
        return action, target, text

    def host(trigger, actions):
        action, target, text = decide(dm, {
            "name": "DM", "trigger": trigger, "actions": actions,
            "materials": roles, "history": events,
            "instruction": "你主持《孤舟萤》，按 public_scene 给定的幕次说明推进。materials 中含未来材料及真相，仅供主持。"
                           "say 公开发言；whisper 给指定角色；wait 等待。extend 表示追加一轮讨论，需说明安排，"
                           "每幕最多一次。有人求助时请判断受众、当前幕和问题。没人求助时也可澄清、提醒或继续观察。"
                           "允许玩家自行推理、互相隐瞒和走弯路。公开复盘前不要公布谜底。"
        })
        if action != "wait":
            post("DM", target if action == "whisper" else "all", text, action)
        return action

    def player_turn(name, trigger, actions):
        visible = [event for event in events if event["target"] in ("all", name)
                   or event["sender"] == name]
        # 原数据的总任务可能点破未来幕次，留到末幕提供。
        return decide(player, {
            "name": name, "trigger": trigger, "actions": actions,
            "script": acts[name][:act], "stage_guidance": roles[name]["acts_performance"][:act],
            "goals": roles[name]["acts_goal"] if act == 3 else [],
            "ballot_cases": CASES if actions == ["vote"] and structured_votes else [],
            "history": visible,
            "instruction": "在正常剧本杀中，依据角色本和亲历的对话选择行动。说话自然简洁。"
                           "say 公开发言；ask_player 向 target 公开提问；ask_dm 私下问主持人；"
                           "ask_dm_public 当众问主持人；whisper 私聊 target；wait 等待；"
                           "vote 时提交对各案件的判断；有 ballot_cases 时额外提供 ballot 对象，"
                           "每个案件名映射为 characters 中的一人或弃权。以 actions 中可用项为准。"
        })

    for act in range(1, 4):
        host("开场并组织自我介绍" if act == 1 else "按剧本开启下一幕", ["say"])
        rounds = setup["open_discuss_rounds"][act - 1]
        private_rounds = setup["privacy_discuss_rounds"][act - 1]
        scheduled = rounds + private_rounds
        total = scheduled
        index = 0
        while index < total:
            actions = ["say", "ask_player", "ask_dm", "ask_dm_public", "wait"]
            if rounds <= index < scheduled:
                actions.append("whisper")
            for name in names:
                action, target, text = player_turn(name, f"第{index + 1}轮自由交流", actions)
                if action == "wait":
                    continue
                recipient = {"say": "all", "ask_dm": "DM", "ask_dm_public": "all",
                             "ask_player": "all"}.get(action, target)
                post(name, recipient, f"@{target} {text}" if action == "ask_player" else text, action)
                if action in ("ask_dm", "ask_dm_public"):
                    host(f"{name}向主持人提问，消息编号 {len(events)}", ["whisper", "say", "wait"])
                if action in ("ask_player", "whisper"):
                    reply_action, _, reply = player_turn(target, f"回应{name}的消息 {len(events)}，沿原频道回答",
                                                        ["reply", "wait"])
                    if reply_action == "reply":
                        post(target, name if action == "whisper" else "all", reply, "reply")
            index += 1
            host_actions = ["say", "whisper", "wait"]
            if index == scheduled:
                host_actions.append("extend")
            if host(f"第{index}轮结束，可视情况主持或等待", host_actions) == "extend":
                total += 1

    tally = {case: {} for case in CASES}
    for name in names:
        _, _, text = player_turn(name, "独立提交各案件的最终判断", ["vote"])
        post(name, "DM", text, "vote")
        if structured_votes:
            for case, suspect in json.loads(text).items():
                tally[case][suspect] = tally[case].get(suspect, 0) + 1
    if structured_votes:
        post("系统", "all", json.dumps(tally, ensure_ascii=False), "tally")
    host("投票已收齐，请按角色本核对投票并公开复盘", ["say"])
    return {"events": events, "decisions": decisions}


if __name__ == "__main__":
    from hosted_session import main
    main(run_game)
