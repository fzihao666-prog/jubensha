"use strict";

(() => {
  const get = id => document.getElementById(id);
  const token = location.hash.slice(1);
  const form = get("player-form");
  const feed = get("player-feed");
  let turn = null;
  let seen = "";
  let loaded = false;
  let started = false;
  let updating = false;
  let sending = false;
  const tag = (name, text, className) => {
    const element = document.createElement(name);
    element.textContent = text;
    if (className) element.className = className;
    return element;
  };

  async function request(path, body) {
    const headers = {"Authorization": `Bearer ${token}`};
    const options = {headers};
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      options.method = "POST";
      options.body = JSON.stringify(body);
    }
    const response = await fetch(path, options);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "无法连接这一席。");
    return data;
  }
  function error(message) {
    get("player-error").textContent = message;
    get("player-error").hidden = !message;
  }
  function option(label, value) {
    const item = tag("option", label);
    item.value = value;
    return item;
  }
  function update(data) {
    if (!loaded) {
      get("role-name").textContent = data.name;
      const book = get("script");
      for (const section of data.script) book.append(tag("p", section));
      if (data.goals.length) book.append(tag("h2", "角色目标"), tag("p", data.goals.join("\n")));
      if (data.notes) book.append(tag("h2", "个人补充"), tag("p", data.notes));
      get("role-book").hidden = false;
      get("audience").append(option("全桌", "all"), option("私聊主持人", "DM"));
      get("addressed").append(option("不点名", ""), option("主持人", "DM"));
      for (const seat of data.seats) {
        if (seat.name === data.name) continue;
        get("audience").append(option(`私聊 ${seat.name}`, seat.name));
        get("addressed").append(option(seat.name, seat.name));
      }
      loaded = true;
    }
    if (data.started && !started) get("book-details").open = false;
    started = data.started;
    get("player-table").hidden = !started;
    const own = data.seats.find(seat => seat.name === data.name);
    get("ready").hidden = own.ready || started;
    get("seat-status").replaceChildren(...data.seats.map(seat =>
      tag("span", `${seat.name} · ${seat.human ? (seat.ready ? "已读" : "读本中") : "AI"}`, "seat")));
    get("player-status").textContent = data.complete ? "对局已完成" :
      data.running ? (data.turn ? "轮到你" : "等待其他玩家") :
      started ? "对局已停止" : own.ready ? "已读完 · 等候开局" : "请先阅读角色本";
    if (data.error) error(data.error);

    const signature = data.events.map(event => event.id).join(",");
    if (signature !== seen) {
      const follow = feed.scrollHeight - feed.clientHeight - feed.scrollTop < 80;
      seen = signature;
      feed.replaceChildren(...data.events.map(event => {
        const item = tag("article", "", "message");
        const author = event.sender === "DM" ? "主持人" : event.sender;
        const scope = event.target === "all" ? "公聊" : `私信给 ${event.target === "DM" ? "主持人" : event.target}`;
        item.append(tag("header", `${author} · ${scope} · ${event.act} 幕 ${event.round} 轮`, "byline"));
        if (event.text) item.append(tag("p", event.text));
        return item;
      }));
      if (follow) feed.scrollTop = feed.scrollHeight;
    }
    form.hidden = !data.turn;
    if (data.turn && data.turn.id !== turn?.id) {
      get("turn-status").textContent = data.turn.trigger;
      get("message").value = "";
      get("audience").value = data.turn.default_private ? data.turn.default_recipient : "all";
      get("addressed").value = "";
      get("reply-request").checked = false;
      get("addressed-label").hidden = get("audience").value !== "all";
    }
    turn = data.turn;
  }
  async function refresh() {
    if (updating || sending) return;
    updating = true;
    try { update(await request("/api/seat")); }
    catch (failure) { error(failure.message); }
    finally { updating = false; }
  }
  async function send(path, body) {
    if (sending) return;
    sending = true;
    error("");
    try { update(await request(path, body)); }
    catch (failure) { error(failure.message); }
    finally { sending = false; }
  }
  function submit(skip) {
    if (!turn) return;
    const text = skip ? "" : get("message").value.trim();
    if (!skip && !text) { get("message").focus(); return; }
    const audience = get("audience").value;
    const addressed = get("addressed").value || null;
    send("/api/seat/message", {turn: turn.id, text, audience, addressed, reply: get("reply-request").checked});
  }
  get("ready").addEventListener("click", () => send("/api/seat/ready", {}));
  get("audience").addEventListener("change", () => {
    get("addressed-label").hidden = get("audience").value !== "all";
  });
  form.addEventListener("submit", event => { event.preventDefault(); submit(false); });
  get("skip").addEventListener("click", () => submit(true));
  if (token) {
    refresh();
    setInterval(refresh, 1200);
  } else {
    error("请打开分配给你的角色入座链接。");
  }
})();
