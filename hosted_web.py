"""WellPlay 本机观战台。只监听 127.0.0.1。"""

import argparse
from ipaddress import IPv4Address
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from hosted_lobby import Lobby
from human_players import read_json


ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
ASSETS = {"/": ("index.html", "text/html"), "/view.css": ("view.css", "text/css"),
          "/view.js": ("view.js", "text/javascript"),
          "/play": ("player.html", "text/html"), "/player.js": ("player.js", "text/javascript"),
          "/lobby.js": ("lobby.js", "text/javascript")}
for image in ("hotel", "zhou-ming", "bai-duyun", "su-ning", "lin-keke"):
    path = f"images/{image}.webp"
    ASSETS[f"/{path}"] = (path, "image/webp")
RUN_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{8}")


class MatchManager:
    def __init__(self, repo, runs):
        self.repo, self.runs = repo, runs
        self.lock = threading.RLock()
        self.process = None
        self.error = ""
        self.stopped = False
        self.lobbies = {}
        self.current_lobby = None
        self.active_lobby = None
        self.book = repo / "chinese" / "无间旅途（4人封闭）" / "host_book.json"
        self.characters = read_json(self.book.parent / "json" / "script_info.json")["character_name"]

    def start(self, mode, lobby=None):
        with self.lock:
            if self.process is not None:
                return False, "已有一局正在运行。"
            if lobby is None and self.current_lobby and not self.current_lobby.started:
                return False, "当前有真人大厅等待开局，请先处理该大厅。"
            if mode == "live":
                roles = ("DM",) if lobby and len(lobby.tokens) == len(lobby.characters) else ("DM", "PLAYER")
                required = [f"WELLPLAY_{role}_{field}" for role in roles
                            for field in ("URL", "MODEL")]
                if any(not os.getenv(key, "").strip() for key in required):
                    return False, "请先在启动观战台的终端配置 DM 和玩家的模型接口。"
            args = [sys.executable, "-X", "utf8", "-B", str(self.repo / "hosted_game.py"),
                    "--mode", mode, "--host-book", str(self.book), "--runs-dir", str(self.runs)]
            if lobby:
                args.extend(("--human-bridge", str(lobby.bridge), "--run-id", lobby.run_id))
            self.process = subprocess.Popen(args, cwd=self.repo, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                            errors="replace")
            self.error = ""
            self.stopped = False
            self.active_lobby = lobby
            if lobby:
                lobby.started = True
                lobby.mode = mode
            threading.Thread(target=self.wait, args=(self.process,), daemon=True).start()
            return True, ""

    def create_lobby(self, names):
        with self.lock:
            if self.process or (self.current_lobby and not self.current_lobby.started):
                raise ValueError("请先结束当前对局或取消等候中的大厅。")
            lobby = Lobby(self.book, self.runs, names)
            self.lobbies.update({token: lobby for token in lobby.tokens})
            self.current_lobby = lobby
            return lobby.roster()

    def cancel_lobby(self):
        with self.lock:
            lobby = self.current_lobby
            if not lobby or lobby.started:
                raise ValueError("当前没有可取消的等候大厅。")
            for token in lobby.tokens:
                del self.lobbies[token]
            self.current_lobby = None

    def start_lobby(self, mode):
        with self.lock:
            lobby = self.current_lobby
            if not lobby or lobby.started or lobby.ready != set(lobby.tokens.values()):
                raise ValueError("等所有真人确认读完后才可以开局。")
            return self.start(mode, lobby)

    def seat(self, token, action=None, body=None):
        with self.lock:
            lobby = self.lobbies.get(token)
            if not lobby:
                return None
            name = lobby.tokens[token]
            running = self.process is not None and self.active_lobby is lobby
            if action == "ready":
                lobby.ready.add(name)
            elif action == "message":
                if not running:
                    raise ValueError("当前没有运行中的对局。")
                lobby.submit(name, body)
            result = lobby.player_view(name, running)
            events = self.history(lobby.run_id, False, seat=name) if lobby.started else None
            result.update(running=running, events=events["events"] if events else [],
                          complete=events["complete"] if events else False, error=lobby.error)
            return result

    def stop(self):
        with self.lock:
            if self.process is None or self.process.poll() is not None:
                return False
            self.process.terminate()
            self.stopped = True
            return True

    def wait(self, process):
        _, error = process.communicate()
        with self.lock:
            if self.stopped:
                self.error = "观战者已结束本局。已收到的消息保留在对局记录中。"
            elif process.returncode:
                lines = error.strip().splitlines()
                self.error = lines[-1] if lines else "对局进程中止，可查看已记录的事件。"
            if self.active_lobby:
                self.active_lobby.error = self.error
                self.active_lobby = None
            self.process = None

    def matches(self):
        result = []
        if self.runs.is_dir():
            for folder in sorted(self.runs.iterdir(), reverse=True):
                if not RUN_ID.fullmatch(folder.name) or folder.is_symlink():
                    continue
                try:
                    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if "host_book_hash" in manifest:
                    result.append({"id": folder.name, "mode": manifest["mode"],
                                   "complete": (folder / "complete.json").is_file()})
        with self.lock:
            waiting = self.current_lobby is not None and not self.current_lobby.started
            return {"matches": result, "running": self.process is not None, "lobby_waiting": waiting,
                    "error": self.error}

    def history(self, run_id, observer, seat=None):
        if not RUN_ID.fullmatch(run_id):
            return None
        folder = self.runs / run_id
        if folder.is_symlink() or not folder.is_dir():
            return None
        manifest = folder / "manifest.json"
        try:
            metadata = json.loads(manifest.read_text(encoding="utf-8"))
            if "host_book_hash" not in metadata:
                return None
        except (OSError, ValueError):
            return None
        source = ""
        for attempt in range(5):
            for name in ("trace.jsonl", "trace.partial.jsonl"):
                try:
                    source = (folder / name).read_text(encoding="utf-8")
                    break
                except (FileNotFoundError, PermissionError):
                    continue
            else:
                if attempt < 4:
                    time.sleep(.02)
                continue
            break
        records = []
        for line in source.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row["kind"] != "event":
                continue
            event = row["data"]
            if (event["target"] == "all" or (observer and not metadata.get("human_players"))
                    or (seat is not None and seat in (event["sender"], event["target"]))):
                records.append(event)
        return {"events": records, "complete": (folder / "complete.json").is_file()}


class Handler(BaseHTTPRequestHandler):
    def respond(self, status, data, mime="application/json"):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime if mime.startswith("image/") else f"{mime}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def allowed_host(self):
        port = self.server.server_port
        hosts = ["127.0.0.1", "localhost"]
        if self.server.lan:
            hosts.append(self.server.lan)
        return self.headers.get("Host") in tuple(f"{host}:{port}" for host in hosts)

    def local_admin(self):
        return self.client_address[0] == "127.0.0.1" and self.headers.get("Host") in (
            f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}")

    def seat_token(self):
        scheme, _, token = self.headers.get("Authorization", "").partition(" ")
        return token if scheme == "Bearer" else ""

    def read_object(self, max_length=32768):
        length = int(self.headers.get("Content-Length", 0))
        if not 0 < length <= max_length or self.headers.get_content_type() != "application/json":
            raise ValueError("无法读取请求。")
        body = json.loads(self.rfile.read(length))
        if not isinstance(body, dict):
            raise ValueError("提交格式不正确。")
        return body

    def do_GET(self):
        if not self.allowed_host():
            return self.respond(403, {"error": "仅支持本机访问。"})
        url = urlsplit(self.path)
        if url.path in ASSETS:
            name, mime = ASSETS[url.path]
            return self.respond(200, (WEB / name).read_bytes(), mime)
        if url.path == "/api/seat":
            result = self.server.manager.seat(self.seat_token())
            return self.respond(200, result) if result else self.respond(401, {"error": "入座链接无效或已失效。"})
        if not self.local_admin():
            return self.respond(403, {"error": "请使用你的入座链接。"})
        if url.path == "/api/lobby":
            manager = self.server.manager
            with manager.lock:
                lobby = manager.current_lobby.roster() if manager.current_lobby else None
            host = self.server.lan or self.headers.get("Host").split(":")[0]
            return self.respond(200, {"lobby": lobby, "characters": manager.characters,
                                      "join_base": f"http://{host}:{self.server.server_port}"})
        if url.path == "/api/matches":
            return self.respond(200, self.server.manager.matches())
        if url.path.startswith("/api/matches/"):
            result = self.server.manager.history(url.path.rsplit("/", 1)[-1],
                                                 parse_qs(url.query).get("observer") == ["1"])
            if result is not None:
                return self.respond(200, result)
        self.respond(404, {"error": "未找到内容。"})

    def do_POST(self):
        origin = self.headers.get("Origin")
        if not self.allowed_host() or origin != f"http://{self.headers.get('Host')}":
            return self.respond(403, {"error": "仅接受观战页同源请求。"})
        manager = self.server.manager
        if self.path in ("/api/seat/ready", "/api/seat/message"):
            try:
                action = self.path.rsplit("/", 1)[-1]
                result = manager.seat(self.seat_token(), action, self.read_object())
            except (ValueError, OSError) as error:
                return self.respond(409, {"error": str(error)})
            return self.respond(200, result) if result else self.respond(401, {"error": "入座链接无效或已失效。"})
        if not self.local_admin():
            return self.respond(403, {"error": "需要在开局电脑上操作。"})
        if self.path in ("/api/lobby", "/api/lobby/cancel", "/api/lobby/start"):
            try:
                body = self.read_object()
                if self.path == "/api/lobby":
                    return self.respond(201, manager.create_lobby(body.get("humans")))
                if self.path == "/api/lobby/cancel":
                    manager.cancel_lobby()
                    return self.respond(200, {"ok": True})
                mode = body.get("mode")
                if mode not in ("demo", "live"):
                    raise ValueError("请选择离线演示或真实模型。")
                with manager.lock:
                    ok, error = manager.start_lobby(mode)
                    run_id = manager.current_lobby.run_id if ok else None
                return self.respond(202 if ok else 409, {"error": error, "run_id": run_id})
            except (ValueError, OSError) as error:
                return self.respond(409, {"error": str(error)})
        if self.path == "/api/matches/stop":
            if self.server.manager.stop():
                return self.respond(202, {"error": ""})
            return self.respond(409, {"error": "当前没有在运行的对局。"})
        if self.path != "/api/matches":
            return self.respond(404, {"error": "未找到内容。"})
        try:
            mode = self.read_object(256)["mode"]
            if mode not in ("demo", "live"):
                raise ValueError()
        except (ValueError, KeyError, TypeError):
            return self.respond(400, {"error": "请选择离线演示或真实模型。"})
        try:
            ok, error = self.server.manager.start(mode)
        except OSError:
            return self.respond(500, {"error": "无法启动 WellPlay 对局进程。"})
        self.respond(202 if ok else 409, {"error": error})

    def log_message(self, *_):
        pass


def configure_deepseek():
    key = subprocess.check_output(
        ["/usr/bin/security", "find-generic-password", "-s", "jubensha.local.deepseek",
         "-a", "wellplay", "-w"], text=True, stderr=subprocess.DEVNULL,
    ).strip()
    if not key:
        raise ValueError("DeepSeek 密钥为空")
    for role in ("DM", "PLAYER"):
        prefix = f"WELLPLAY_{role}_"
        os.environ[prefix + "URL"] = "https://api.deepseek.com/chat/completions"
        os.environ[prefix + "MODEL"] = "deepseek-v4-flash"
        os.environ[prefix + "KEY"] = key


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("--runs-dir", type=Path)
    parser.add_argument("--deepseek", action="store_true", help="从 macOS 钥匙串读取密钥，为 DM 和 AI 玩家启用 DeepSeek Flash")
    parser.add_argument("--lan", type=IPv4Address, help="允许同一局域网加入，填写本机局域网 IPv4")
    args = parser.parse_args()
    if args.deepseek:
        try:
            configure_deepseek()
        except (OSError, subprocess.CalledProcessError, ValueError):
            parser.error("无法读取 macOS 钥匙串中的 DeepSeek 密钥（服务 jubensha.local.deepseek，账户 wellplay）。")
    repo = args.repo.resolve()
    bind = "0.0.0.0" if args.lan else "127.0.0.1"
    with ThreadingHTTPServer((bind, args.port), Handler) as server:
        server.lan = str(args.lan) if args.lan else None
        server.manager = MatchManager(repo, (args.runs_dir or repo / "hosted_runs").resolve())
        print(f"http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
