import json
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

from hosted_dm import HostedGame
from hosted_session import ChatEndpoint, table_delivery


class TableSpeechTests(unittest.TestCase):
    def setUp(self):
        self.host = {"host_protocol": "free_table", "history": [{"id": 1}]}
        self.player = {"player_channel": "public", "free_table": True}

    def test_model_content_must_be_an_envelope(self):
        env = {"WELLPLAY_DM_MODEL": "test", "WELLPLAY_DM_URL": "https://api.deepseek.com/chat/completions"}
        with patch.dict("os.environ", env):
            endpoint = ChatEndpoint("DM")
        ctx = dict(self.host, rules="", instruction="", name="DM")
        for content, expected in [
            ("我需要先判断下一步。", {}),
            (json.dumps({"action": "say", "table_text": "谁先到？"}), {"action": "say", "table_text": "谁先到？"}),
        ]:
            response = {"choices": [{"message": {"content": content, "reasoning_content": "内部思考"}}]}
            endpoint.opener = Mock()
            endpoint.opener.open.return_value = BytesIO(json.dumps(response).encode())
            self.assertEqual(endpoint(ctx), expected)

    def test_internal_drafts_never_become_speech(self):
        for text in ("第二幕前的登记我记下了。", "<think>内部判断</think>请发言。", "【内心独白】稍后再问。"):
            action = {"action": "invite", "to": "周明", "target": "周明", "table_text": text}
            self.assertEqual(table_delivery(action, self.host), {})
            repaired = table_delivery(action, dict(self.host, format_feedback="retry"))
            self.assertEqual(repaired, {**action, "table_text": "请说说你看到的情况。"})
        action = {"action": "say", "table_text": "先不公布这个矛盾。", "decision_note": "先不公布这个矛盾。"}
        self.assertEqual(table_delivery(action, self.host), {})

    def test_length_limits_apply_to_ai_dialogue_and_preserve_addressing(self):
        answer = {"text": "我九点回房。" * 30, "to": "周明", "private": True}
        self.assertEqual(table_delivery(answer, self.player), {})
        self.assertEqual(table_delivery(answer, dict(self.player, format_feedback="retry")), {**answer, "text": ""})
        self.assertEqual(table_delivery(answer, dict(self.player, player_channel="vote")), answer)
        short = {**answer, "text": "我觉得他的时间对不上。"}
        self.assertEqual(table_delivery(short, self.player), short)

    def test_only_table_words_reach_players_and_observers(self):
        scripts = Path(__file__).resolve().parents[1] / "chinese" / "无间旅途（4人封闭）"
        seat_contexts = []
        human_line = "这是我自己输入的完整证词。" * 20

        def seat(context):
            seat_contexts.append(context)
            return {"text": human_line}

        backstage = "后台独有的判断"
        action = {"action": "discuss", "players": ["周明"], "exchange": False,
                  "decision_note": backstage, "table_text": "你几点回房？"}
        game = HostedGame(scripts, scripts / "host_book.json", lambda _: action, seat, None)
        result = game.ask_model(game.dm, "DM", "主持", host_protocol="free_table", history=[])
        game.execute(result)
        self.assertEqual([event["text"] for event in game.events], ["你几点回房？", human_line])
        self.assertNotIn(backstage, str(seat_contexts))
        self.assertIn(backstage, str(game.decisions))

    def test_ballot_questions_cannot_carry_host_notes(self):
        action = {"action": "collect_ballots", "questions": ["【后台备注】先观察这位玩家。"]}
        self.assertEqual(table_delivery(action, self.host), {"action": "collect_ballots"})
