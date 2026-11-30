"use strict";

(() => {
  const get = id => document.getElementById(id);
  const panel = get("lobby-panel");
  const form = get("lobby-form");
  const roster = get("lobby-roster");
  const actions = get("lobby-actions");
  let localSignature = "";
  let busy = false;

  const tag = (type, text, className) => {
    const item = document.createElement(type);
    item.textContent = text;
    if (className) item.className = className;
    return item;
  };
  async function request(path, body) {
    const response = await fetch(path, body === undefined ? undefined : {
      method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "大厅请求失败。");
    return data;
  }
  function error(message) {
    get("lobby-error").textContent = message;
    get("lobby-error").hidden = !message;
  }
  function draw(data) {
    const lobby = data.lobby;
    if (!get("lobby-choices").children.length) {
      for (const name of data.characters) {
        const label = tag("label", "", "seat");
        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.name = "human";
        checkbox.value = name;
        label.append(checkbox, tag("span", name));
        get("lobby-choices").append(label);
      }
    }
    form.hidden = !!lobby && !lobby.started;
    actions.hidden = !lobby || lobby.started;
    const signature = JSON.stringify(lobby);
    if (signature === localSignature) return;
    localSignature = signature;
    roster.replaceChildren();
    if (!lobby) {
      get("lobby-summary").textContent = "";
      return;
    }
    const humans = lobby.seats.filter(seat => seat.human);
    const ready = humans.filter(seat => seat.ready).length;
    get("lobby-summary").textContent = lobby.started ?
      `已开局 · ${humans.length} 真人 · ${4 - humans.length} AI` :
      `真人读本 ${ready}/${humans.length} · ${4 - humans.length} 个 AI 座位`;
    get("lobby-live").disabled = get("lobby-demo").disabled = ready !== humans.length;
    for (const seat of lobby.seats) {
      const cell = tag("div", "", "seat");
      cell.append(tag("strong", seat.name), tag("span", seat.human ?
        (seat.ready ? "已确认读完" : "等待读本") : "AI 玩家"));
      const link = lobby.links.find(item => item.name === seat.name);
      if (link) {
        const url = `${data.join_base}/play#${encodeURIComponent(link.token)}`;
        const join = tag("a", "打开入座页");
        join.href = url;
        join.target = "_blank";
        join.rel = "noopener noreferrer";
        const copy = document.createElement("input");
        copy.value = url;
        copy.readOnly = true;
        copy.setAttribute("aria-label", `${seat.name}的入座链接`);
        copy.addEventListener("focus", () => copy.select());
        cell.append(join, copy);
      }
      roster.append(cell);
    }
  }
  async function refresh() {
    if (panel.hidden || busy) return;
    try {
      draw(await request("/api/lobby"));
    } catch (failure) {
      error(failure.message);
    }
  }
  async function send(path, body) {
    if (busy) return;
    busy = true;
    error("");
    try {
      const result = await request(path, body);
      if (path === "/api/lobby/start" && result.run_id) {
        window.dispatchEvent(new CustomEvent("wellplay-lobby-started", {detail: result.run_id}));
      }
    } catch (failure) {
      error(failure.message);
    } finally {
      busy = false;
      refresh();
    }
  }
  get("lobby-toggle").addEventListener("click", () => {
    panel.hidden = !panel.hidden;
    get("lobby-toggle").setAttribute("aria-expanded", String(!panel.hidden));
    if (!panel.hidden) refresh();
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    send("/api/lobby", {humans: new FormData(form).getAll("human")});
  });
  get("lobby-live").addEventListener("click", () => send("/api/lobby/start", {mode:"live"}));
  get("lobby-demo").addEventListener("click", () => send("/api/lobby/start", {mode:"demo"}));
  get("lobby-cancel").addEventListener("click", () => send("/api/lobby/cancel", {}));
  setInterval(refresh, 1500);
})();
