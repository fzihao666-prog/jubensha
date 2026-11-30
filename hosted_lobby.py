"""Local lobby management. Seat links grant access to one role and its mailbox."""

from datetime import datetime
from secrets import token_urlsafe
from uuid import uuid4

from human_players import read_json, write_json


class Lobby:
    def __init__(self, book, runs, names):
        self.book = book
        self.characters = read_json(book.parent / "json" / "script_info.json")["character_name"]
        if (not isinstance(names, list) or not names or any(name not in self.characters for name in names)
                or len(set(names)) != len(names)):
            raise ValueError("请选择不同的真人座位。")
        self.tokens = {token_urlsafe(32): name for name in names}
        self.ready = set()
        self.run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8]
        self.bridge = runs / ".lobbies" / self.run_id
        self.bridge.mkdir(parents=True)
        write_json(self.bridge / "seats.json", names)
        self.started = False
        self.mode = None
        self.error = ""

    def seats(self):
        humans = set(self.tokens.values())
        return [{"name": name, "human": name in humans, "ready": name in self.ready}
                for name in self.characters]

    def roster(self):
        return {"seats": self.seats(), "started": self.started, "run_id": self.run_id,
                "links": [{"name": name, "token": token} for token, name in self.tokens.items()]}

    def current_turn(self, name):
        try:
            turn = read_json(self.bridge / "turn.json")
        except FileNotFoundError:
            return None
        if turn["name"] != name or (self.bridge / f"reply-{turn['id']}.json").exists():
            return None
        return turn

    def player_view(self, name, running):
        role = read_json(self.book.parent / "json" / f"{name}.json")
        notes = read_json(self.book)["主持人全局本"]["个人补充"][name]
        return {"name": name, "seats": self.seats(), "started": self.started,
                "script": role["script"], "goals": role["acts_goal"], "notes": notes,
                "turn": self.current_turn(name) if running else None}

    def submit(self, name, body):
        turn = self.current_turn(name)
        if not turn or body.get("turn") != turn["id"]:
            raise ValueError("当前没有可提交的发言，或这次发言已经提交。")
        text = body.get("text")
        audience = body.get("audience")
        if not isinstance(text, str) or audience not in (None, "all", "DM", *self.characters):
            raise ValueError("请填写发言并选择有效的收件人。")
        message = {"text": text.strip()}
        if audience is not None:
            message.update(to=audience, private=audience != "all")
        addressed = body.get("addressed")
        if (audience in (None, "all") and addressed is not None):
            if addressed not in ("DM", *self.characters):
                raise ValueError("点名对象不存在。")
            message.update(to=addressed, private=False)
        if body.get("reply") is True:
            message["reply"] = True
        write_json(self.bridge / f"reply-{turn['id']}.json", message)
