"use strict";

const el = id => document.getElementById(id);
const labels = {
  opening: "开场", discuss: "组织讨论", open_floor: "自由交流", advance: "推进", private_chat: "开放私聊",
  card: "发布证据", ask_player: "盘问", ask_dm: "私下询问", ask_dm_public: "询问主持",
  answer: "主持答复", whisper: "私聊", vote: "选票", lock_ballots: "进入作答",
  ballots_locked: "已锁票", collect_ballots: "收票", reveal: "复盘", finish: "结束",
};
const feed = el("feed");
const cards = el("cards");
const selector = el("matches");
let selected = "";
let previousList = "";
let previousEvents = "";
let pending = false;
let priorIds = null;
let refreshToken = 0;
let requestError = "";
let lobbyRun = "";

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text) element.textContent = text;
  if (className) element.className = className;
  return element;
}

async function api(path, options) {
  const response = await fetch(path, options);
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || "请求失败。");
  return body;
}

function draw(events, complete) {
  const signature = events.map(event => event.id).join(",") + ":" + complete;
  if (signature === previousEvents) return;
  const follow = !previousEvents || feed.scrollHeight - feed.clientHeight - feed.scrollTop < 75;
  previousEvents = signature;
  feed.replaceChildren();
  cards.replaceChildren();
  let lastAct = 0;
  let cardCount = 0;
  for (const event of events) {
    lastAct = event.kind === "finish" || (event.kind === "reveal" && complete) ? 4 : event.act;
    const item = node("article", "", "message");
    if (event.sender === "DM") item.classList.add("host");
    if (event.target !== "all") item.classList.add("private");
    const byline = node("header", "", "byline");
    const sender = event.sender === "DM" ? "主持人" : event.sender;
    byline.append(node("strong", sender), node("span", `第 ${event.act} 幕 · 第 ${event.round} 轮`));
    if (labels[event.kind]) byline.append(node("span", labels[event.kind]));
    if (event.target !== "all") {
      byline.append(node("span", `仅 ${event.target === "DM" ? "主持人" : event.target} 可见`));
    }
    const text = event.text || (event.kind === "advance" ? `进入第 ${event.act} 幕第 ${event.round} 轮。` :
      event.kind === "finish" ? "主持人结束了对局。" : "");
    item.append(byline);
    if (text) item.append(node("p", text));
    feed.append(item);
    if (event.kind === "card") {
      const match = /^【([^】]+)】([\s\S]*)$/.exec(event.text);
      const card = node("article", "", "card");
      const header = node("header");
      header.append(node("strong", match ? match[1] : "证据"),
                    node("span", event.card));
      card.append(header, node("p", match ? match[2] : event.text));
      cards.append(card);
      cardCount += 1;
    }
  }
  if (!events.length) feed.append(node("p", selected ? "等待第一条对局消息。" :
    "开始一局，或在「对局记录」中选择已有对局。", "empty"));
  if (!cardCount) cards.append(node("p", "主持人发卡后，原文会出现在这里。", "empty"));
  el("count").textContent = `${events.length} 条消息`;
  el("card-count").textContent = `${cardCount} 张`;
  [...el("steps").children].forEach((step, index) => {
    const stage = index + 1;
    step.classList.toggle("current", stage === lastAct);
    step.classList.toggle("done", stage < lastAct || (complete && stage === lastAct));
    if (stage === lastAct) step.setAttribute("aria-current", "step");
    else step.removeAttribute("aria-current");
  });
  if (follow) feed.scrollTop = feed.scrollHeight;
}

function showError(message) {
  el("error").textContent = message;
  el("error").hidden = !message;
}

function selectMatch(id) {
  if (selected !== id) {
    selected = id;
    previousEvents = "";
    draw([], false);
  }
  selector.value = id;
}

async function refresh() {
  const token = ++refreshToken;
  try {
    const state = await api("/api/matches");
    if (token !== refreshToken) return;
    const list = JSON.stringify(state.matches);
    if (list !== previousList) {
      if (state.matches.length) {
        selector.replaceChildren();
        for (const match of state.matches) {
          const displayTime = match.id.slice(9, 15).match(/../g).join(":");
          const option = node("option", `${match.id.slice(4, 6)}/${match.id.slice(6, 8)} ${displayTime} · ${match.mode === "live" ? "真实模型" : "离线演示"}`);
          option.value = match.id;
          selector.append(option);
        }
      }
      previousList = list;
    }
    const newMatch = state.matches.find(match => match.id === lobbyRun) ||
      (priorIds && state.matches.find(match => !priorIds.has(match.id)));
    if (newMatch) {
      priorIds = null;
      lobbyRun = "";
      selectMatch(newMatch.id);
    } else if (!state.matches.some(match => match.id === selected)) {
      selectMatch(state.matches[0]?.id || "");
    } else {
      selector.value = selected;
    }
    if (state.error && !state.running) priorIds = null;
    el("demo").disabled = el("live").disabled = pending || state.running || state.lobby_waiting;
    el("stop").hidden = !state.running;
    el("stop").disabled = pending;
    showError(requestError || state.error);
    if (!selected) {
      el("status").textContent = state.running ? "对局启动中" : "等待开局";
      return;
    }
    const observer = el("observer").checked;
    const result = await api(`/api/matches/${selected}?observer=${observer ? 1 : 0}`);
    if (token !== refreshToken) return;
    draw(result.events, result.complete);
    const mode = state.matches.find(match => match.id === selected)?.mode;
    const caption = mode === "live" ? "真实模型" : "离线演示";
    const latest = result.events.at(-1);
    const stage = latest ? `第 ${latest.act} 幕 · 第 ${latest.round} 轮` : "等待开局";
    el("status").textContent = `${caption} · ${result.complete ? "已结束" : state.running ? stage : "未完成"}`;
  } catch (error) {
    if (token === refreshToken) showError(error.message);
  }
}

async function start(mode) {
  pending = true;
  requestError = "";
  el("demo").disabled = el("live").disabled = true;
  try {
    const state = await api("/api/matches");
    priorIds = new Set(state.matches.map(match => match.id));
    await api("/api/matches", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({mode}),
    });
  } catch (error) {
    priorIds = null;
    requestError = error.message;
  } finally {
    pending = false;
    refresh();
  }
}

selector.addEventListener("change", () => {
  selectMatch(selector.value);
  refresh();
});
el("observer").addEventListener("change", () => {
  previousEvents = "";
  if (!el("observer").checked) draw([], false);
  refresh();
});
el("demo").addEventListener("click", () => start("demo"));
el("live").addEventListener("click", () => start("live"));
window.addEventListener("wellplay-lobby-started", event => {
  lobbyRun = event.detail;
  refresh();
});
el("stop").addEventListener("click", async () => {
  el("stop").disabled = true;
  requestError = "";
  try {
    await api("/api/matches/stop", {method: "POST"});
  } catch (error) {
    requestError = error.message;
  }
  refresh();
});
refresh();
setInterval(refresh, 1500);
