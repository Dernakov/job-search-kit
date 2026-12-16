// Job Desk UI. All vacancy data is foreign text: it is only ever put on the page
// through textContent (the el() helper), never as HTML.
"use strict";

const TABS = [
  {key: "new", name: "Новые", icon: "i-inbox"},
  {key: "applied", name: "Отклики", dot: "var(--c-applied)"},
  {key: "talk", name: "Общение", dot: "var(--c-talk)"},
  {key: "interview", name: "Интервью", dot: "var(--c-interview)"},
  {key: "reserve", name: "Резерв", dot: "var(--c-reserve)"},
  {key: "rejected", name: "Отказы", dot: "var(--c-reject)"},
  {key: "archive", name: "Архив", dot: "var(--c-skip)"},
  {key: "analytics", name: "Аналитика", icon: "i-chart"},
];
const STATUS_LOOK = {
  "Новая": ["var(--c-new)", "i-inbox"], "Откликнулся": ["var(--c-applied)", "i-check"],
  "Общение": ["var(--c-talk)", "i-send"],
  "В резерв": ["var(--c-reserve)", "i-bookmark"], "Пропустил": ["var(--c-skip)", "i-skip"],
  "Интервью": ["var(--c-interview)", "i-chat"], "Оффер": ["var(--c-offer)", "i-trophy"],
  "Отказ": ["var(--c-reject)", "i-x"], "Не актуально": ["var(--c-skip)", "i-archive"],
  "Закрыта": ["var(--c-skip)", "i-x"],
};
const BUTTON_LABEL = {"Новая": "Вернуть в Новые"};
const REASONS = ["не мой профиль", "зарплата", "формат", "компания", "другое"];
const AVATAR_COLORS = ["#7c86ff", "#3fb950", "#d4a72c", "#f0605a", "#58a6ff", "#b083f0", "#e8794a", "#2bb5a5"];

const S = {
  token: "", tab: "new", state: null, version: null, seenVersion: null,
  queue: [], queueTotal: 0, minScore: 0, cur: null, detail: null,
  list: [], listTotal: 0, drawer: null, filters: {role: "", min: ""}, q: "",
  busy: false, seq: {queue: 0, detail: 0, list: 0, drawer: 0, analytics: 0},
};
// Each loader remembers its latest request; an older answer arriving late is dropped.
const ticket = name => ++S.seq[name];
const stale = (name, t) => t !== S.seq[name];
const quiet = p => p.catch(() => {});  // errors are already shown as a toast or banner

// ---------------------------------------------------------------- helpers

function el(tag, attrs, ...kids) {
  const svg = tag === "svg" || tag === "use";
  const e = svg ? document.createElementNS("http://www.w3.org/2000/svg", tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "style") e.style.cssText = v;  // CSSOM, allowed by the CSP
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false && k !== "") e.append(k);
  return e;
}
const $ = id => document.getElementById(id);
const icon = id => el("svg", {class: "i"}, el("use", {href: "#" + id}));
const fmtScore = s => (typeof s === "number" ? (Math.round(s * 10) / 10).toString() : "—");
const scoreColor = s => s >= 8 ? "var(--c-applied)" : s >= 6.5 ? "#8bc34a" : s >= 5 ? "var(--c-reserve)" : "var(--c-reject)";
const scoreRing = (s, big) => el("div", {class: "score" + (big ? " big" : ""),
  style: `--v:${typeof s === "number" ? s : 0};--sc:${scoreColor(s ?? 0)}`}, el("span", {}, fmtScore(s)));
function statusChip(s, pending) {
  const [c, ic] = STATUS_LOOK[s] || ["var(--muted)", "i-inbox"];
  return el("span", {class: "status", style: `color:${c};border-color:color-mix(in srgb, ${c} 40%, var(--border))`},
    icon(ic), s || "Новая", pending ? el("span", {class: "pending-dot", title: "ожидает записи"}) : "");
}
function verdictChip(v) {
  const c = scoreColor(v.score ?? 0);
  return v.verdict ? el("span", {class: "verdict", style: `color:${c};background:color-mix(in srgb, ${c} 14%, transparent)`}, v.verdict) : "";
}
function avatarColor(name) {
  let h = 0;
  for (const ch of name || "?") h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return AVATAR_COLORS[h % AVATAR_COLORS.length];
}
const safeUrl = u => typeof u === "string" && /^https?:\/\//i.test(u);
const splitList = t => String(t || "").split(/\n|;\s*/).map(x => x.trim()).filter(Boolean);

let toastTimer;
function toast(...kids) {
  const t = $("toast");
  t.replaceChildren(...kids);
  t.classList.add("on");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("on"), 10000);
}
const toastMsg = (m, ms = 2500) => { toast(icon("i-check"), m); clearTimeout(toastTimer); toastTimer = setTimeout(() => $("toast").classList.remove("on"), ms); };

// ---------------------------------------------------------------- API

async function api(path, body) {
  const opts = body === undefined ? {} : {method: "POST", headers: {"Content-Type": "application/json", "X-Token": S.token},
                                           body: JSON.stringify(body)};
  let r;
  try { r = await fetch(path, opts); } catch (e) { showError("Сервер не отвечает. Попросите ассистента запустить приложение."); throw e; }
  const data = await r.json().catch(() => ({}));
  if (r.status === 403) { showError("Сессия устарела: обновите страницу (F5)."); throw new Error("403"); }
  if (!r.ok) { toastMsg("Ошибка: " + (data.error || r.status), 5000); throw new Error(data.error || r.status); }
  return data;
}
function showError(text) { const b = $("b-err"); b.replaceChildren(icon("i-alert"), text); b.classList.add("on"); }

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { return false; }
}
async function openAndCopy(v) {
  const link = primaryLink(v);
  if (v.cover_letter) {
    const ok = await copyText(v.cover_letter);
    toastMsg(ok ? "Письмо скопировано" + (link ? ", вакансия открыта" : "") : "Не удалось скопировать письмо");
  } else toastMsg("Письма нет" + (link ? ", вакансия открыта" : ""));
  if (link) window.open(link.url, "_blank", "noopener,noreferrer");
}
const allLinks = v => [...(v.links || []), ...(v.extra_links || [])].filter(l => safeUrl(l.url));
const primaryLink = v => allLinks(v)[0];

// ---------------------------------------------------------------- sidebar and state

// Sheet names come from the settings (config/defaults.json "sheets"); the built-in names are the fallback.
const tabName = t => (S.state && S.state.sheets && S.state.sheets[t.key]) || t.name;
// Role codes (ACC) and source ids (trudvsem) are shown by their human names when the settings have them.
const roleName = c => (S.state && S.state.role_names && S.state.role_names[c]) || c;
const sourceName = s => (S.state && S.state.source_names && S.state.source_names[s]) || s;
// "Ссылка" (the "Другие" column) reads badly in "Открыть Ссылка": name the target instead.
const linkLabel = (l, v) => l.name === "Ссылка" && v && v.source ? sourceName(v.source) : l.name;
const openLabel = link => `Открыть ${link.name === "Ссылка" ? "вакансию" : link.name.split(" ")[0]} и скопировать письмо`;

function renderSide() {
  const counts = S.state ? S.state.counts : {};
  const nav = t => el("button", {class: "nav" + (S.tab === t.key ? " on" : ""), onclick: () => go(t.key)},
    t.dot ? el("span", {class: "dot", style: `background:${t.dot}`}) : icon(t.icon), tabName(t),
    el("span", {class: "count"}, t.key in counts ? String(counts[t.key]) : ""));
  $("side").replaceChildren(
    el("div", {class: "brand"}, el("div", {class: "logo"}, "J"), "Job Desk"),
    nav(TABS[0]), el("div", {class: "sep"}), ...TABS.slice(1, -1).map(nav), el("div", {class: "sep"}), nav(TABS[TABS.length - 1]),
    el("div", {class: "grow"}),
    el("div", {class: "hint faint"}, "База: vacancies.xlsx"));
}

async function refreshState(first) {
  let st;
  try { st = await api("/api/state"); } catch { return; }
  S.state = st;
  $("today").textContent = String(st.applied_today);
  const sync = $("sync");
  sync.classList.toggle("pending", st.pending > 0);
  $("synctext").textContent = st.pending > 0 ? `ожидает записи: ${st.pending}` : "всё сохранено";
  const err = $("b-err");
  if (st.write_error) { err.replaceChildren(icon("i-alert"), `Не удаётся записать: ${st.write_error} Клики не потеряются, ждут записи: ${st.pending}.`); err.classList.add("on"); }
  else err.classList.remove("on");
  const conf = $("b-conf");
  if (st.conflicts.length) {
    const last = st.conflicts[st.conflicts.length - 1];
    const more = st.conflicts.length > 1 ? ` (и ещё ${st.conflicts.length - 1})` : "";
    const what = last.current ? `статус уже «${last.current}»` : (last.reason || "строка не найдена");
    conf.replaceChildren(icon("i-alert"), `№${last.id ?? "?"}: ${what}, ваш клик «${last.to ?? "отмена"}» не применён${more}.`,
      el("button", {onclick: async () => { await api("/api/dismiss-conflicts", {}); conf.classList.remove("on"); }}, "Понятно"));
    conf.classList.add("on");
  } else conf.classList.remove("on");
  const warn = $("b-warn");
  if (st.warnings.length) { warn.replaceChildren(icon("i-alert"), st.warnings.join(" ")); warn.classList.add("on"); }
  else warn.classList.remove("on");
  if (first) S.seenVersion = st.version;
  else if (st.version !== S.seenVersion) {
    if (st.own_version) S.seenVersion = st.version;  // our own batch was written: nothing new to show
    else $("b-new").classList.add("on");
  }
  renderSide();
}

// ---------------------------------------------------------------- navigation

function go(key) {
  S.tab = key;
  history.replaceState(null, "", "#" + key);
  $("title").textContent = tabName(TABS.find(t => t.key === key));
  $("v-triage").classList.toggle("on", key === "new");
  $("v-list").classList.toggle("on", key !== "new" && key !== "analytics");
  $("v-analytics").classList.toggle("off", key !== "analytics");
  renderSide();
  if (key === "new") quiet(loadQueue());
  else if (key === "analytics") quiet(renderAnalytics());
  else { S.drawer = null; quiet(loadList()); }
}

async function reloadAll() {
  $("b-new").classList.remove("on");
  S.seenVersion = S.state ? S.state.version : null;
  await refreshState(false);
  if (S.tab === "new") await loadQueue(true);
  else if (S.tab !== "analytics") await loadList(true);
}

// ---------------------------------------------------------------- "Новые": queue + card

async function loadQueue(keepCurrent, append) {
  const t = ticket("queue");
  const params = new URLSearchParams({sheet: "new", q: S.q, limit: "200", offset: append ? String(S.queue.length) : "0"});
  if (S.minScore) params.set("min_score", String(S.minScore));
  const data = await api("/api/vacancies?" + params);
  if (stale("queue", t) || S.tab !== "new") return;
  S.queue = append ? S.queue.concat(data.items) : data.items;
  S.queueTotal = data.total;
  const still = keepCurrent && S.cur && S.queue.some(v => v.id === S.cur);
  if (!still) S.cur = S.queue.length ? S.queue[0].id : null;
  renderQueue();
  await loadDetail();
}

function renderQueue() {
  const sel = el("select", {onchange: e => { S.minScore = +e.target.value; loadQueue(); }},
    ...[["0", "все"], ["5", "от 5"], ["6.5", "от 6.5"], ["8", "от 8"]].map(([v, t]) =>
      el("option", {value: v, selected: +v === S.minScore}, t)));
  const rows = S.queue.map(v => el("div", {class: "qrow" + (v.id === S.cur ? " sel" : ""), onclick: () => { S.cur = v.id; renderQueue(); loadDetail(); }},
    scoreRing(v.score),
    el("div", {class: "qtext"}, el("div", {class: "t"}, v.title || "—"), el("div", {class: "c"}, [v.company, v.format_location].filter(Boolean).join(" · "))),
    el("div", {class: "qicons"}, v.warn ? el("span", {class: "warn-ic", title: v.notes}, icon("i-alert")) : "", v.pending ? el("span", {class: "pending-dot", title: "ожидает записи"}) : "")));
  $("queue").replaceChildren(
    el("div", {class: "qhead"}, el("b", {}, "Очередь"), el("span", {class: "muted"}, `${S.queueTotal}`), el("span", {class: "grow"}), "Оценка", sel),
    ...rows,
    S.queue.length < S.queueTotal ? el("button", {class: "more", onclick: () => loadQueue(true, true)}, `Показать ещё (${S.queueTotal - S.queue.length})`) : "",
    !S.queue.length ? el("div", {class: "empty"}, el("b", {}, "Очередь пуста"), "Новых вакансий нет — попросите ассистента провести волну.") : "");
}

async function loadDetail() {
  if (S.cur === null) { $("detail").replaceChildren(); $("full").replaceChildren(); S.detail = null; return; }
  const id = S.cur, t = ticket("detail");
  const v = await api(`/api/vacancy/${id}`);
  if (S.cur !== id || stale("detail", t)) return;  // the user moved on meanwhile
  S.detail = v;
  renderDetail();
}

function cardBody(v, compact) {
  const letter = v.cover_letter || "";
  return [
    el("div", {class: "chips"},
      el("span", {class: "chip chip-id", title: "Номер вакансии"}, "№" + v.id),
      v.salary ? el("span", {class: "chip"}, "💰 " + v.salary) : "",
      v.format_location ? el("span", {class: "chip"}, "📍 " + v.format_location) : "",
      v.source ? el("span", {class: "chip"}, "Источник: " + sourceName(v.source)) : "",
      v.priority ? el("span", {class: "chip"}, "Приоритет: " + v.priority) : ""),
    v.notes ? el("div", {class: "attn"}, el("span", {class: "lbl"}, icon("i-alert")), el("div", {}, el("b", {class: "lbl"}, "Обратить внимание. "), v.notes)) : "",
    (v.pros || v.cons) ? el("div", {class: "ai"}, el("div", {class: "lbl"}, icon("i-spark"), "Разбор ассистента"),
      el("div", {class: "cols"},
        el("div", {}, el("h3", {class: "pros-h"}, "Плюсы"), el("ul", {}, splitList(v.pros).map(p => el("li", {}, p)))),
        el("div", {}, el("h3", {class: "cons-h"}, "Минусы и чего не хватает"), el("ul", {}, splitList(v.cons).map(p => el("li", {}, p)))))) : "",
    el("div", {class: "box"}, el("div", {class: "kv"},
      el("span", {class: "k"}, "Резюме"), el("b", {}, v.resume || "—"),
      el("span", {class: "k"}, "Как откликаться"), el("span", {}, v.how_to_apply || "—"),
      el("span", {class: "k"}, "Контакт"), el("span", {}, v.recruiter || "—"),
      el("span", {class: "k"}, "Ссылки"), el("div", {class: "links"}, allLinks(v).map(l =>
        el("button", {onclick: () => window.open(l.url, "_blank", "noopener,noreferrer")}, icon("i-ext"), linkLabel(l, v)))))),
    letter ? el("div", {class: "box"}, el("h3", {}, icon("i-file"), "Сопроводительное письмо",
        el("span", {class: "faint grow-r"}, letter.length + " зн."),
        el("button", {onclick: async () => toastMsg(await copyText(letter) ? "Письмо скопировано" : "Не удалось скопировать")}, icon("i-copy"), " Копировать")),
      el("div", {class: "letter"}, letter)) : "",
    v.text ? el("details", {class: "inline-full box", open: compact ? true : undefined}, el("summary", {}, "Полный текст вакансии"), el("div", {class: "txt"}, v.text)) : "",
    noteBox(v),
    v.history && v.history.length ? el("div", {class: "box hist"}, el("h3", {}, "История"), el("div", {class: "kv"},
      v.history.flatMap(h => [el("span", {class: "k"}, (h.time || "").replace("T", " ").slice(0, 16)),
        el("span", {}, (h.from ? h.from + " → " : "") + (h.to || "") + (h.note ? ` (${h.note})` : ""))]))) : "",
  ];
}

function noteBox(v) {
  const area = el("textarea", {class: "note-area", maxlength: "5000", placeholder: "Например: писал HR в Telegram 15.12"});
  area.value = v.notes || "";
  let timer;
  const save = async () => {
    clearTimeout(timer);
    if (area.value === (v.notes || "")) return;
    const text = area.value;
    v.notes = text;  // set before the request: timer and blur must not send it twice
    try { await api("/api/note", {id: v.id, text}); toastMsg("Заметка сохранена"); refreshState(false); }
    catch { v.notes = null; }
  };
  area.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(save, 1500); });
  area.addEventListener("blur", save);
  return el("div", {class: "box"}, el("h3", {}, "Заметка (видна и как «Обратить внимание»)"), area);
}

function renderDetail() {
  const v = S.detail;
  if (!v) return;
  const link = primaryLink(v);
  $("detail").replaceChildren(el("div", {class: "card fade-in"},
    el("div", {class: "head"},
      el("div", {class: "avatar", style: `background:${avatarColor(v.company)}`}, (v.company || "?").trim()[0] || "?"),
      el("div", {}, el("h2", {}, v.title || "—"), el("div", {class: "co"}, v.company || "")),
      el("div", {class: "right"}, scoreRing(v.score, true), verdictChip(v))),
    ...cardBody(v, false)),
    el("div", {class: "actions"}, el("div", {class: "inner"},
      el("button", {class: "btn-primary", onclick: () => openAndCopy(v)}, icon("i-ext"),
        link ? openLabel(link) : "Скопировать письмо"),
      ...S.state.actions.new.map(s => statusButton(v, s, true)))));
  $("full").replaceChildren(el("h3", {}, "Полный текст вакансии"),
    el("div", {class: "txt fade-in"}, v.text || "Полного текста нет: он сохраняется для вакансий из новых волн."));
}

function statusButton(v, s, triage) {
  const cls = {"Откликнулся": "applied", "В резерв": "reserve", "Пропустил": "skip", "Не актуально": "skip"}[s] || "";
  const [c, ic] = STATUS_LOOK[s] || ["var(--accent)", "i-undo"];
  return el("button", {class: "st " + cls, style: cls ? undefined : `color:${c}`, onclick: () => setStatus(v, s, triage)},
    icon(s === "Новая" ? "i-undo" : ic), BUTTON_LABEL[s] || s);
}

async function setStatus(v, to, triage) {
  if (S.busy) return;  // a double click must not send two clicks
  S.busy = true;
  document.querySelectorAll(".actions .st, .drawer .grid2 .st").forEach(b => { b.disabled = true; });
  const from = v.status || "Новая";
  let event_id;
  try { ({event_id} = await api("/api/status", {id: v.id, from, to})); ticket("queue"); }
  catch { S.busy = false; document.querySelectorAll(".st").forEach(b => { b.disabled = false; }); return; }
  S.busy = false;
  if (triage) {
    const i = S.queue.findIndex(x => x.id === v.id);
    if (i >= 0) {
      S.queue.splice(i, 1);
      S.queueTotal = Math.max(0, S.queueTotal - 1);
    }
    const next = S.queue[Math.min(Math.max(i, 0), S.queue.length - 1)];
    S.cur = next ? next.id : null;
    renderQueue();
    loadDetail();
  } else {
    S.drawer = null;
    $("drawer").replaceChildren();
    loadList(true);
  }
  const reasons = to === "Пропустил" ? el("div", {class: "reasons"}, el("span", {class: "muted"}, "Причина:"),
    REASONS.map(r => el("button", {onclick: async e => {
      const group = e.target.parentElement.querySelectorAll("button");
      group.forEach(b => { b.disabled = true; });  // one reason per skip
      try { await api("/api/reason", {event_id, reason: r}); e.target.classList.add("on"); }
      catch { group.forEach(b => { b.disabled = false; }); }
    }}, r))) : "";
  toast(statusChip(to), el("span", {}, `№${v.id} · ${v.company || ""}`), reasons,
    el("button", {class: "undo", onclick: async () => {
      await api("/api/undo", {event_id});
      $("toast").classList.remove("on");
      if (triage) { S.cur = v.id; await loadQueue(true); } else await loadList(true);
      refreshState(false);
    }}, icon("i-undo"), " Отменить"));
  refreshState(false);
}

// ---------------------------------------------------------------- other tabs: table + drawer

async function loadList(keepDrawer, append) {
  const t = ticket("list"), tab = S.tab;
  const params = new URLSearchParams({sheet: S.tab, q: S.q, limit: "200", offset: append ? String(S.list.length) : "0"});
  if (S.filters.role) params.set("role", S.filters.role);
  if (S.filters.min) params.set("min_score", S.filters.min);
  const data = await api("/api/vacancies?" + params);
  if (stale("list", t) || S.tab !== tab) return;
  S.list = append ? S.list.concat(data.items) : data.items;
  S.listTotal = data.total;
  if (!keepDrawer) S.drawer = null;
  renderList();
  if (S.drawer) openDrawer(S.drawer.id);
}

// Source column: links to the platforms, so a row can be checked without opening the card.
function rowLinks(v) {
  const links = (v.links || []).filter(l => safeUrl(l.url));
  if (!links.length) return sourceName(v.source || "");
  return el("span", {class: "rowlinks"}, links.map(l => el("button", {title: "Открыть " + l.name,
    onclick: e => { e.stopPropagation(); window.open(l.url, "_blank", "noopener,noreferrer"); }}, icon("i-ext"), linkLabel(l, v))));
}

function renderList() {
  const roleBtn = r => el("button", {class: S.filters.role === r ? "on" : "", onclick: () => { S.filters.role = S.filters.role === r ? "" : r; loadList(); }}, roleName(r));
  const minInput = el("input", {type: "number", step: "0.5", min: "0", max: "10", placeholder: "оценка от", value: S.filters.min || undefined,
    onchange: e => { S.filters.min = e.target.value; loadList(); }});
  const filters = el("div", {class: "filters"}, ((S.state && S.state.roles) || []).map(roleBtn), minInput,
    el("span", {class: "muted grow-r"}, `${S.listTotal} вакансий · по оценке`));
  const table = el("table", {}, el("thead", {}, el("tr", {}, ["", "Должность", "Компания", "Статус", "Зарплата", "Формат", "Источник", "Дата"].map((h, i) =>
      el("th", {class: i >= 4 && i <= 6 ? "hide-p" : undefined}, h)))),
    el("tbody", {}, S.list.map(v => el("tr", {class: "r" + (S.drawer && S.drawer.id === v.id ? " sel" : ""), onclick: () => openDrawer(v.id)},
      el("td", {}, scoreRing(v.score)), el("td", {class: "title"}, v.title || "—"), el("td", {}, v.company || ""),
      el("td", {}, statusChip(v.status, v.pending)), el("td", {class: "hide-p"}, v.salary || ""),
      el("td", {class: "hide-p"}, v.format_location || ""), el("td", {class: "hide-p"}, rowLinks(v)),
      el("td", {class: "muted"}, (v.published || "").slice(5).split("-").reverse().join("."))))));
  $("tablewrap").replaceChildren(filters,
    S.list.length ? table : (S.q || S.filters.role || S.filters.min)
      ? el("div", {class: "empty"}, el("b", {}, "Ничего не найдено"), "Измените поиск или фильтры.")
      : el("div", {class: "empty"}, el("b", {}, "Здесь пока пусто"), "Вакансии появятся, когда вы поменяете их статус."),
    S.list.length < S.listTotal ? el("button", {class: "more", onclick: () => loadList(true, true)}, `Показать ещё (${S.listTotal - S.list.length})`) : "");
  $("v-list").classList.toggle("has-drawer", !!S.drawer);
}

async function openDrawer(id) {
  const t = ticket("drawer"), tab = S.tab;
  const v = await api(`/api/vacancy/${id}`);
  if (stale("drawer", t) || S.tab !== tab) return;
  S.drawer = v;
  renderList();
  const link = primaryLink(v);
  $("drawer").replaceChildren(
    el("button", {class: "close", onclick: () => { S.drawer = null; $("drawer").replaceChildren(); renderList(); }}, icon("i-x")),
    statusChip(v.status, v.pending), el("h2", {}, v.title || "—"),
    el("div", {class: "muted"}, [v.company, v.format_location, v.salary].filter(Boolean).join(" · ")),
    el("div", {class: "grid2"}, (S.state.actions[S.tab] || []).filter(s => s !== v.status).map(s => statusButton(v, s, false))),
    el("div", {class: "box"}, el("h3", {}, "Вакансия и контакты"),
      el("div", {class: "links"}, el("button", {class: "btn-primary", onclick: () => openAndCopy(v)}, icon("i-ext"),
        link ? openLabel(link) : "Скопировать письмо"))),
    ...cardBody(v, true));
}

// ---------------------------------------------------------------- analytics (stage 5)

const PERIOD_NAMES = [["today", "Сегодня"], ["7", "7 дней"], ["30", "30 дней"], ["all", "Всё время"]];
S.period = "30";

async function renderAnalytics() {
  const t = ticket("analytics");
  const a = await api("/api/analytics?period=" + S.period);
  if (stale("analytics", t) || S.tab !== "analytics") return;
  const box = (title, cls, ...kids) => el("div", {class: "box " + (cls || "")}, el("h3", {}, title), ...kids);
  const kpi = (v, l, d) => el("div", {class: "kpi"}, el("div", {class: "v"}, String(v)), el("div", {class: "l"}, l), d ? el("div", {class: "d"}, d) : "");
  const hbar = (label, n, total, color) => el("div", {class: "hbar"}, el("span", {}, label),
    el("div", {class: "track"}, el("div", {class: "fill", style: `width:${total ? n / total * 100 : 0}%;background:${color}`})), el("span", {class: "n"}, String(n)));
  const max = Math.max(1, ...a.per_day.map(d => d.n));
  const found = a.funnel[0].n || 0;
  const processed = Object.values(a.outcomes).reduce((x, y) => x + y, 0);
  const breakdown = (rows, color, label = n => n) => rows.length ? rows.map(r => hbar(label(r.name), r.found, found, color)) : [el("div", {class: "muted"}, "Нет данных")];
  const sal = a.salary;
  // Scale from the data itself: salaries may be in any currency (rubles, tenge, dollars).
  const lo0 = sal.length ? Math.min(...sal.map(s => s.q1)) : 0, hi0 = sal.length ? Math.max(...sal.map(s => s.q3)) : 1;
  const pad = Math.max((hi0 - lo0) * 0.15, hi0 * 0.05, 1), lo = Math.max(lo0 - pad, 0), hi = hi0 + pad;
  const x = n => (n - lo) / (hi - lo) * 100;
  const salaryRows = sal.length ? sal.map(s => el("div", {class: "row"}, el("span", {}, s.group === "role" ? roleName(s.name) : s.name),
    el("div", {class: "rng"}, el("div", {class: "line"}), el("div", {class: "iqr", style: `left:${x(s.q1)}%;width:${Math.max(x(s.q3) - x(s.q1), 1)}%`}),
      el("div", {class: "med", style: `left:${x(s.median)}%`})),
    el("span", {class: "muted"}, `медиана ${Math.round(s.median).toLocaleString("ru")} ${a.salary_sign} · ${s.n}`))) : [el("div", {class: "muted"}, "Зарплата не указана ни в одной вакансии периода")];
  const q = a.quality, rp = a.replies;
  $("v-analytics").replaceChildren(
    el("div", {class: "periods"}, PERIOD_NAMES.map(([k, n]) => el("button", {class: S.period === k ? "on" : "", onclick: () => { S.period = k; renderAnalytics(); }}, n))),
    el("div", {class: "kpis"}, kpi(a.kpi.applied_total, "откликов за период"), kpi(a.kpi.applied_today, "сегодня", a.kpi.streak > 1 ? `${a.kpi.streak} дн. подряд` : ""),
      kpi(a.kpi.applied_7, "за 7 дней"), kpi(a.kpi.found, "найдено вакансий"), kpi(a.kpi.processed_pct + "%", "разобрано"), kpi(a.kpi.interviews, "интервью"),
      kpi(a.kpi.rejected, "отказов", `${a.kpi.reject_pct}% от откликов периода`)),
    el("div", {class: "agrid"},
      box("Отклики по дням", "wide", el("div", {class: "bars"}, a.per_day.map(d => el("div", {class: "b", style: `height:${d.n / max * 100}%`, title: d.day}, d.n ? el("span", {}, String(d.n)) : ""))),
        el("div", {class: "xlabels"}, a.per_day.map((d, i) => el("span", {}, i % 2 ? "" : d.day.slice(8, 10) + "." + d.day.slice(5, 7))))),
      box("Воронка вакансий, найденных за период", "funnel", ...a.funnel.map(f => el("div", {class: "step"}, el("span", {}, f.name),
        el("div", {}, el("div", {class: "fb", style: `width:${found ? Math.max(f.n / found * 100, 1.5) : 0}%`})),
        el("span", {class: "pct"}, `${f.n} · ${found ? Math.round(f.n / found * 1000) / 10 : 0}%`)))),
      box("Исходы разбора", "", ...Object.entries(a.outcomes).map(([k, n]) => hbar(k, n, processed, (STATUS_LOOK[k] || ["var(--muted)"])[0])),
        Object.keys(a.reasons).length ? el("div", {class: "faint reasons-line"}, "Причины пропуска: " + Object.entries(a.reasons).map(([k, n]) => `${k} (${n})`).join(", ")) : ""),
      box("Ответы на отклики периода", "", ...(rp.applied ? [
          ...[["Ждут ответа", rp.waiting, "Откликнулся"], ["Общение (анкета, вопросы)", rp.talk, "Общение"], ["Отказ", rp.rejected, "Отказ"], ["Интервью", rp.interview, "Интервью"],
              ["Оффер", rp.offer, "Оффер"], ["Закрыта / снята после отклика", rp.closed, "Закрыта"]]
            .map(([k, n, st]) => hbar(k, n, rp.applied, (STATUS_LOOK[st] || ["var(--muted)"])[0])),
          el("div", {class: "kv"}, el("span", {class: "k"}, "Ответили"), el("b", {}, `${rp.reply_pct}%`),
            el("span", {class: "k"}, "Доля отказов"), el("b", {}, `${rp.reject_pct}%`)),
          el("div", {class: "faint reasons-line"}, "По ролям:"),
          ...rp.roles.map(r => el("div", {class: "faint"}, `${r.name === "?" ? "роль не указана" : roleName(r.name)}: откликов ${r.applied}, отказов ${r.rejected} (${r.reject_pct}%), интервью ${r.interview}`))]
        : [el("div", {class: "muted"}, "Откликов за период нет")])),
      box("Роли", "", ...breakdown(a.roles, "var(--c-new)", roleName)),
      box("Формат и гео", "", ...breakdown(a.formats, "var(--accent)"), el("div", {class: "spacer"}), ...breakdown(a.geos, "#2bb5a5")),
      box(`Зарплата, верх вилки (${a.salary_sign} на руки)`, "wide salary", ...salaryRows,
        el("div", {class: "faint reasons-line"}, `Полоса — от 25% до 75% вакансий, черта — медиана. Без зарплаты: ${a.salary_missing_pct}%.`)),
      box("Качество подбора", "", el("div", {class: "kv"},
          el("span", {class: "k"}, "Ср. оценка откликов"), el("b", {}, q.avg_applied ?? "—"),
          el("span", {class: "k"}, "Ср. оценка пропусков"), el("b", {}, q.avg_skipped ?? "—"),
          el("span", {class: "k"}, "Пропущено «8+»"), el("b", {}, `${q.high_skipped} из ${q.high_total}`),
          el("span", {class: "k"}, "Отклик на «ниже 5»"), el("b", {}, String(q.low_applied))),
        ...a.hints.map(h => el("div", {class: "insight"}, h)))),
    a.estimated_added ? el("div", {class: "faint reasons-line"}, `Для ${a.estimated_added} старых вакансий (до появления «Истории») дата добавления взята по первому действию с ними или по дате публикации.`) : "");
}

// ---------------------------------------------------------------- start

function applyTheme(t) {
  document.documentElement.dataset.theme = t;
  $("theme").replaceChildren(icon(t === "dark" ? "i-moon" : "i-sun"));
  localStorage.setItem("jobdesk-theme", t);
}

async function start() {
  applyTheme(localStorage.getItem("jobdesk-theme") || "dark");
  $("theme").addEventListener("click", () => applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"));
  $("b-new-btn").addEventListener("click", reloadAll);
  let searchTimer;
  $("search").addEventListener("input", e => { clearTimeout(searchTimer); searchTimer = setTimeout(() => { S.q = e.target.value.trim(); S.tab === "new" ? loadQueue() : S.tab !== "analytics" && loadList(); }, 300); });
  const session = await api("/api/session");
  S.token = session.token;
  $("demo").hidden = !session.demo;
  await refreshState(true);
  // A tab can be opened by link: .../#analytics, #reserve, ... (handy for bookmarks).
  const fromHash = location.hash.slice(1);
  go(TABS.some(t => t.key === fromHash) ? fromHash : "new");
  window.addEventListener("hashchange", () => { const k = location.hash.slice(1); if (k !== S.tab && TABS.some(t => t.key === k)) go(k); });
  setInterval(() => refreshState(false), 5000);
}
quiet(start());
