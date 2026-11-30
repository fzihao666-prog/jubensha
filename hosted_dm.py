"""Run a model-led table with message delivery and an auditable action log."""

from copy import deepcopy
from pathlib import Path

from dm_prompts import DM_PROMPT, PLAYER_PROMPT
from hosted_game import free_message, read_data, valid_response


RULES = (
    "公聊全桌可见，私信仅发件人、收件人和主持人可见。"
    "你可以用自然语言提议调查、回应、反问或跳过。主持稿的流程约定由主持人判断。"
)
ACTION_HELP = {
    "say": "发言。table_text 写台词，to 默认为 all，可填角色名作私信。",
    "deal": "发线索卡。target 填卡号，to 默认为 all；table_text 可附一句给同一受众的说明。",
    "invite": "请一名玩家回应。target 填角色名，table_text 写邀请，to 默认为 all。",
    "discuss": "把话筒交给玩家。players 可指定首发名单与顺序，省略则全员。首发后默认开放玩家互相回应和自愿补充。exchange:false 可只收首发。",
    "private_chat": "邀请玩家自行选择私聊对象。players 可指定参与者；玩家仍可自行选择频道。",
    "advance": "设定幕和轮。stage 可给 [幕,轮]，省略则沿主持稿移到下一轮。",
    "collect_ballots": "邀请独立作答。可用 players 指定玩家，用 questions 指定题目。默认全员、主持稿题目。",
    "lock_ballots": "宣布锁票，记录当前已提交的选票。",
    "reveal": "向桌上说出你的复盘台词。table_text 写内容。",
    "finish": "由你决定对局结束，table_text 可写收场话。",
    "wait": "等待。players 可指定哪些玩家获得发言机会，省略时向全桌开放一次机会。",
}

DELIVERY = (
    '用 JSON 对象投递台词，例如 {"text":"我九点回了房间。"}。公开点名可用 {"to":"角色名","text":"…"}，'
    '想请该玩家直接回答可加 "reply":true；私信加 "private":true。主持人为 "DM"，全桌为 "all"。'
    '你可以在任何轮选择受众。没有内容可用 {"text":""}。'
)

class DeliveryError(ValueError):
    """The requested operation cannot be executed as addressed."""


class HostedGame:
    def __init__(self, script_dir, book_path, dm, player, record):
        directory = Path(script_dir) / "json"
        self.names = read_data(directory / "script_info.json")["character_name"]
        self.book = read_data(book_path)
        self.flow = self.book["带场流程"]["三幕六轮"]
        self.roles = {name: read_data(directory / f"{name}.json") for name in self.names}
        self.cards = {card["编号"]: card for card in self.book["公共线索"]}
        if set(self.names) != set(self.book["主持人全局本"]["个人补充"]):
            raise ValueError("主持稿的角色与剧本角色不一致")
        first = self.flow[0]
        self.stages = {(step["幕"], step["轮"]): step for step in self.flow}
        self.stage = (first["幕"], first["轮"])
        self.dm, self.player, self.record = dm, player, record
        self.events, self.decisions = [], []
        self.public_cards = set()
        self.ballots = {}
        self.locked = False
        self.last_error = ""

    def log(self, kind, value):
        if self.record:
            self.record(kind, value)

    def publish(self, sender, target, text, kind, **metadata):
        event = dict(id=len(self.events) + 1, act=self.stage[0], round=self.stage[1],
                     sender=sender, target=target, text=text, kind=kind, **metadata)
        self.events.append(event)
        self.log("event", event)
        return event

    def ask_model(self, model, name, trigger, **context):
        context = dict(name=name, trigger=trigger, rules=RULES, characters=self.names,
                       decision_number=len(self.decisions) + 1, act=self.stage[0],
                       round=self.stage[1], **context)
        for attempt in (1, 2):
            answer = model(deepcopy(context))
            accepted = valid_response(answer, context)
            self.log("attempt", dict(actor=name, decision=context["decision_number"],
                                     act=self.stage[0], round=self.stage[1],
                                     seen_events=[e["id"] for e in context["history"]],
                                     attempt=attempt, accepted=accepted, proposal=answer))
            if accepted:
                break
            if "player_channel" in context:
                context["format_feedback"] = (
                    '上一条未投递。只输出 JSON，text 写角色说出口的一两句，省去旁白和内心备注。'
                    '日常发言压到 60 字内；投票逐题简答。没有新内容可用 {"text":""}。'
                )
            else:
                context["format_feedback"] = (
                    '上一条消息没有投递。请把发言或操作重写成一个 JSON 对象，'
                    '操作和受众按原意保留，table_text 只写简短现场台词，日常控制在 60 字内。'
                    '登记、分析和计划留在 decision_note；单纯执行操作可以省略台词。'
                )
        else:
            answer = {"text": ""} if "player_channel" in context else {"action": "invalid"}
        decision = dict(actor=name, act=self.stage[0], round=self.stage[1],
                        after_event=len(self.events), trigger=trigger)
        if "player_channel" in context:
            result = free_message(answer, context)
            decision.update(result, action="message" if result["text"] else "wait")
        else:
            result = {"table_text": answer} if isinstance(answer, str) else dict(answer)
            result.setdefault("action", "say")
            decision.update(result, text=result.get("table_text", ""))
        self.decisions.append(decision)
        self.log("decision", decision)
        return result

    def participant(self, name, trigger, channel="public", **extra):
        role = self.roles[name]
        visible = [event for event in self.events
                   if event["target"] in ("all", name) or event["sender"] == name]
        return self.ask_model(
            self.player, name, trigger, player_channel=channel, free_table=True, delivery=DELIVERY,
            history=visible, instruction=PLAYER_PROMPT, script=role["script"], goals=role["acts_goal"],
            role_addendum=self.book["主持人全局本"]["个人补充"][name], **extra,
        )

    def send_player(self, name, trigger, channel="public", **extra):
        message = self.participant(name, trigger, channel, **extra)
        text, target, private = message["text"], message["to"], message["private"]
        if not text:
            return
        if (target not in (None, *self.names, "DM", "all") or type(private) is not bool
                or (private and target in (None, "all"))):
            self.log("execution", dict(actor=name, result="undeliverable", target=target))
            return
        audience = target if private else "all"
        metadata = {}
        if target and target != "all":
            metadata["addressed_to"] = target
        if message["wants_reply"] and target in self.names and target != name:
            metadata["reply_requested"] = True
        if "question" in extra:
            metadata["responds_to"] = extra["question"]["id"]
        if channel == "vote" and audience == "DM":
            kind = "vote"
        elif target == "DM":
            kind = "ask_dm" if private else "ask_dm_public"
        elif private:
            kind = "whisper"
        else:
            kind = "reply" if "question" in extra else "say"
        event = self.publish(name, audience, text, kind, **metadata)
        if kind == "vote":
            self.ballots[name] = event["id"]
        return event

    def follow_player_question(self, event):
        while event and event.get("reply_requested"):
            recipient = event["addressed_to"]
            private = event["target"] != "all"
            event = self.send_player(
                recipient, f"{event['sender']} 请你回应。可以回答、继续追问或跳过。",
                question=event, invitation="player_exchange",
                default_recipient=event["sender"] if private else None, default_private=private,
            )

    def discussion(self, action, audience, text):
        players = self.choose_players(action)
        kind = action["action"]
        exchange = action.get("exchange", kind in ("discuss", "private_chat"))
        if type(exchange) is not bool:
            raise DeliveryError("exchange 应为布尔值")
        if text:
            self.publish("DM", audience, text, kind)
        first_turns = [
            self.send_player(name, "你现在可以发言或交流", invitation=kind) for name in players
        ]
        if not exchange or not players:
            return
        if kind == "discuss":
            self.publish("系统", "all", "现在可以自由补充或互相追问。", "open_floor")
        for event in first_turns:
            self.follow_player_question(event)
        for name in players:
            event = self.send_player(name, "可以自愿补充、回应或向另一位玩家追问",
                                     invitation="player_exchange")
            self.follow_player_question(event)

    def choose_players(self, action):
        players = action.get("players", self.names)
        if not isinstance(players, list) or any(name not in self.names for name in players):
            raise DeliveryError("players 应为可识别的角色名列表")
        return players

    def next_stage(self):
        slots = list(self.stages)
        if self.stage in slots and slots.index(self.stage) + 1 < len(slots):
            return slots[slots.index(self.stage) + 1]
        return self.stage[0], self.stage[1] + 1

    def execute(self, action):
        kind = action["action"]
        text = action.get("table_text", "").strip()
        audience = action.get("to", "all")
        target = action.get("target")
        if audience not in ("all", *self.names):
            raise DeliveryError("to 应为角色名或 all")

        if kind == "deal":
            if not isinstance(target, str) or target not in self.cards:
                raise DeliveryError("无法找到要投递的线索卡")
            card = self.cards[target]
            self.publish("DM", audience, f"【{card['名称']}】{card['卡面']}", "card", card=target)
            if audience == "all":
                self.public_cards.add(target)
            if text:
                self.publish("DM", audience, text, "say")
        elif kind == "invite":
            if target not in self.names:
                raise DeliveryError("invite 需要可识别的角色名")
            if audience not in ("all", target):
                raise DeliveryError("点名台词需让被点名者收到")
            question = self.publish("DM", audience, text, "invite", invited=target)
            self.send_player(target, "主持人请你发言", question=question,
                             default_recipient="DM" if audience != "all" else None,
                             default_private=audience != "all")
        elif kind in ("discuss", "private_chat", "wait"):
            self.discussion(action, audience, text)
        elif kind == "advance":
            stage = action.get("stage", self.next_stage())
            if (not isinstance(stage, (list, tuple)) or len(stage) != 2
                    or any(type(number) is not int or number <= 0 for number in stage)):
                raise DeliveryError("stage 应为两个正整数 [幕,轮]")
            before = self.stage
            self.stage = tuple(stage)
            self.publish("DM", audience, text, "advance",
                         from_stage=list(before), to_stage=list(self.stage))
        elif kind == "collect_ballots":
            players = self.choose_players(action)
            questions = action.get("questions", self.book["作答与结算"]["玩家题目"])
            if not isinstance(questions, list) or any(not isinstance(q, str) for q in questions):
                raise DeliveryError("questions 应为题目文本列表")
            if text:
                self.publish("DM", audience, text, "collect_ballots")
            for name in players:
                self.publish("DM", name, "\n".join(questions), "ballot_questions")
                self.send_player(name, "主持人邀你独立作答", "vote", ballot_questions=questions,
                                 default_recipient="DM", default_private=True)
        elif kind == "lock_ballots":
            self.locked = True
            event = self.publish("DM", audience, text or "选票已锁定。", "ballots_locked",
                                 votes_recorded=len(self.ballots))
            self.log("ballot_snapshot", dict(event=event["id"], ballot_events=self.ballots.copy()))
        elif kind in ("say", "answer", "reveal", "finish"):
            if text or kind == "finish":
                self.publish("DM", audience, text, kind)
        else:
            raise DeliveryError(f"无法执行操作 {kind}；可以直接发言或选用已说明的操作")

    def run(self):
        while True:
            status = {
                "stage": list(self.stage),
                "script_phase": self.stages.get(self.stage),
                "public_cards": sorted(self.public_cards),
                "ballots_locked": self.locked,
                "ballots_received": list(self.ballots),
                "last_execution_error": self.last_error,
            }
            action = self.ask_model(
                self.dm, "DM", "按当前情况主持。", host_protocol="free_table", action_help=ACTION_HELP,
                history=self.events, instruction=DM_PROMPT, host_book=self.book, state=status,
            )
            before = len(self.events)
            self.last_error = ""
            try:
                self.execute(action)
            except DeliveryError as error:
                self.last_error = str(error)
            self.log("execution", dict(actor="DM", decision=len(self.decisions),
                                       action=action["action"], error=self.last_error,
                                       emitted_events=list(range(before + 1, len(self.events) + 1))))
            if not self.last_error and action["action"] == "finish":
                return {"events": self.events, "decisions": self.decisions}


def run_game(script_dir, dm, player, *, host_book, record=None, structured_votes=False):
    return HostedGame(script_dir, Path(host_book), dm, player, record).run()
