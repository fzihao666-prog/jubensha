"""Hand off selected player seats to the web lobby while keeping model seats intact."""

import json
import time
from pathlib import Path


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    # The web server can briefly hold the previous request open on Windows.
    for attempt in range(5):
        try:
            temporary.replace(path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(.02)


class HumanSeats:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.names = set(read_json(self.directory / "seats.json"))

    def player(self, fallback):
        def respond(context):
            if context["name"] not in self.names:
                return fallback(context)
            number = context["decision_number"]
            request = {key: context[key] for key in (
                "name", "trigger", "act", "round", "player_channel",
                "default_recipient", "default_private", "ballot_questions",
            ) if key in context}
            request["id"] = number
            write_json(self.directory / "turn.json", request)
            response = self.directory / f"reply-{number}.json"
            while True:
                try:
                    return read_json(response)
                except FileNotFoundError:
                    time.sleep(.2)
        return respond
