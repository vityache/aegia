"use strict";
const $ = id => document.getElementById(id);
const KINDS = ["memory", "manners", "skills", "jobs"];
// Signing in leaves this page and comes back, so the answers live in the tab.
const saved = { step: "where", chat: false, telegram: false, access: "", model: "", amount: "", ...JSON.parse(sessionStorage.answers || "{}") };
const keep = changes => { Object.assign(saved, changes); sessionStorage.answers = JSON.stringify(saved); };
let lang = sessionStorage.lang || "", words = {}, state = {}, list = null, terms = null, plans = null;
let loading = false, loadedPrivate = null, asked = 0, drawnQr = null, unticked = new Set(), profile = null, drawnMove = null, drawnGuide = null, drawnExtra = null;

// Where each way of paying is arranged. The words are in words.yaml under help_<name>_.
const GUIDES = {
  free: { name: "OpenRouter", access: "free" },
  nocard: { name: "DeepSeek", access: "free", link: "https://platform.deepseek.com/top_up" },
  router: { name: "OpenRouter", access: "pay", site: "https://openrouter.ai/settings/credits" },
  chatgpt: { name: "ChatGPT", access: "chatgpt", site: "https://chatgpt.com/pricing",
    link: "https://help.openai.com/en/articles/7947663-chatgpt-supported-countries" },
  grok: { name: "Grok", access: "grok", site: "https://grok.com/plans" },
  mistral: { name: "Mistral", access: "mistral", site: "https://chat.mistral.ai/upgrade/plans", link: "https://admin.mistral.ai/subscription" },
  opencode: { name: "OpenCode Go", access: "opencode", site: "https://opencode.ai/go", link: "https://opencode.ai/console" },
  deepseek: { name: "DeepSeek", access: "deepseek", site: "https://platform.deepseek.com/top_up", link: "https://platform.deepseek.com/usage" },
  qwen: { name: "Qwen", access: "qwen", site: "https://modelstudio.console.alibabacloud.com/subscription/token-plan/personal",
    link: "https://modelstudio.console.alibabacloud.com/subscription/token-plan/personal" },
  nous: { name: "Nous Portal", access: "nous", site: "https://portal.nousresearch.com/", link: "https://portal.nousresearch.com/manage-subscription" },
};
const HELP = { pay: ["nothing", "used", "month"], way: ["card", "wallet", "paypal", "upi", "pix", "crypto", "none"], like: ["known", "x", "europe", "many"] };
// Who takes which money, by the services' own pages. "!" marks the nearest thing when nothing fits the answer exactly.
const WAYS = { used: { card: "router", wallet: "deepseek", paypal: "deepseek", upi: "opencode!", pix: "opencode!", crypto: "router", none: "nocard" },
  month: { card: "", wallet: "opencode", paypal: "deepseek!", upi: "opencode", pix: "opencode", crypto: "router!", none: "nocard" } };
const LIKE = { known: "chatgpt", x: "grok", europe: "mistral", many: "opencode" };
const advised = help => !help?.pay ? "" : help.pay === "nothing" ? "free" : WAYS[help.pay][help.way] || (help.way === "card" && LIKE[help.like]) || "";
const LOCAL = { upi: "IN", pix: "BR" };  // paid with at home only
// Where OpenAI lets people in, by its own list of December 2026: https://help.openai.com/en/articles/7947663
const CHATGPT = ("AD AE AF AG AL AM AO AR AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BR BS BT BW BZ CA CD CF CG CH CI CL CM CO CR CV CY CZ " +
  "DE DJ DK DM DO DZ EC EE EG ER ES ET FI FJ FM FO FR GA GB GD GE GF GH GL GM GN GP GQ GR GT GW GY HN HR HT HU ID IE IL IN IQ IS IT JM " +
  "JO JP KE KG KH KI KM KN KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MQ MR MT MU MV MW MX MY MZ NA " +
  "NC NE NG NI NL NO NP NR NZ OM PA PE PF PG PH PK PL PM PS PT PW PY QA RE RO RS RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST " +
  "SV SZ TD TG TH TJ TL TM TN TO TR TT TV TW TZ UA UG US UY UZ VA VC VN VU WF WS YE YT ZA ZM ZW").split(" ");
const ELSEWHERE = "AI AS BQ BY CC CK CN CU CW CX EH FK GG GI GU HK IM IO IR JE KP MO MP MS NF NU PN PR RU SX SY TC TK VE VG VI XK".split(" ");
// Only these two say in public where they work. The others do not, and the page tells so instead of promising.
const OPEN = { chatgpt: place => CHATGPT.includes(place), mistral: place => !["CU", "IR", "KP", "SY"].includes(place) };
const closed = (guide, place = saved.country) => Boolean(place && OPEN[guide] && !OPEN[guide](place));
const offered = { way: value => !LOCAL[value] || LOCAL[value] === saved.country, like: value => !closed(LIKE[value]), pay: () => true };
// Chosen by somebody before they left the list. They keep working and are shown only to those who use them.
const RETIRED = ["zai", "minimax"];
const DEVICES = { grok: "Grok", nous: "Nous Portal", minimax: "MiniMax" };
// These plans have no sign-in button for other programs, only a key.
const KEYS = { mistral: ["Mistral", "https://admin.mistral.ai/organization/api-keys"], zai: ["Z.ai", "https://z.ai/manage-apikey/apikey-list"],
  opencode: ["OpenCode Go", "https://opencode.ai/console"], deepseek: ["DeepSeek", "https://platform.deepseek.com/api_keys"],
  qwen: ["Qwen", "https://modelstudio.console.alibabacloud.com/subscription/token-plan/personal"] };
const OTHERS = { ...DEVICES, ...Object.fromEntries(Object.entries(KEYS).map(([id, [name]]) => [id, name])) };
const CREDIT = { pay: ["OpenRouter", "https://openrouter.ai/settings/credits"], nous: ["Nous Portal", "https://portal.nousresearch.com/billing"] };

const say = (key, values = {}) => (words["page_" + key] || "").replace(/\{(\w+)\}/g, (_, name) => values[name] ?? "");
const show = (id, on) => { $(id).hidden = !on; };
const tell = (id, text) => { $(id).textContent = text || ""; show(id, Boolean(text)); };
const money = value => new Intl.NumberFormat(lang || undefined, { style: "currency", currency: "USD", currencyDisplay: "narrowSymbol",
  minimumFractionDigits: 2, maximumFractionDigits: value < 0.01 ? 4 : value < 0.1 ? 3 : 2 }).format(value);
const picture = svg => "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);

async function call(path, body) {
  const options = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const response = await fetch(path + "?lang=" + encodeURIComponent(lang), options);
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(answer.trouble || say("lost"));
  return answer;
}

async function speak() {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const answer = await (await fetch("/words?" + new URLSearchParams({ ...(lang && { lang }), zone }))).json();
  if (!saved.country && answer.country) keep({ country: answer.country });
  lang = answer.lang;
  drawnGuide = null; $("country").lang = "";  // both may have been drawn with the words of the former language
  words = answer.words;
  document.documentElement.lang = answer.written.includes(lang) ? lang : "en";
  document.title = say(state.settings ? "over" : "title");
  document.querySelectorAll("[data-w]").forEach(item => { item.textContent = say(item.dataset.w); });
  $("search").placeholder = say("search");
  $("search").setAttribute("aria-label", say("search"));
  $("lang").replaceChildren(...answer.languages.map(([id, name]) => new Option(name, id, false, id === lang)));
  show("untranslated", !answer.written.includes(lang));
  drawnMove = null;
  if (list) {
    const again = !fixed() && saved.model && !terms && !$("model-trouble").hidden;  // the refusal is in the old language
    drawModels();
    if (again) void choose(saved.model);
  }
  if (plans?.length) drawPlans();
  draw();
}

function choice(row, kind, note) {
  const box = document.createElement("label"), radio = document.createElement("input"), text = document.createElement("span");
  const name = document.createElement("b"), cost = document.createElement("span");
  box.className = "choice";
  radio.type = "radio"; radio.name = kind ? "pick" : "any"; radio.value = row.id; radio.checked = row.id === saved.model;
  radio.onchange = () => choose(row.id);
  name.textContent = kind && kind !== "plan" ? say("pick_" + kind) : called(row);
  text.append(name);
  if (note) {
    const more = document.createElement("span");
    more.className = "note"; more.textContent = note;
    text.append(more);
  }
  cost.className = "cost";
  if (kind !== "plan") cost.textContent = row.cost ? say("cost", { cost: money(row.cost * 100) }) : say("cost_free");
  box.append(radio, text, cost);
  return box;
}

const called = row => row.name.replace(/^([^:]+): \1 /, "$1 ");  // "DeepSeek: DeepSeek V4"
const free = () => saved.access === "free";
const fixed = () => saved.access === "chatgpt" || saved.access !== "nous" && saved.access in OTHERS;  // a plan pays, so there are no sums
const talkOnly = access => (state.talk_only || []).includes(access) ? say("talk_only", { service: OTHERS[access] }) : "";  // the plan's own rules
const priced = () => saved.access === "pay" || saved.access === "nous";

function drawModels() {
  const picks = list.picks.filter(row => (row.pick === "free") === free());
  $("picks").replaceChildren(...picks.map(row => choice(row, row.pick, say("pick_" + row.pick + "_for", { model: called(row) }))));
  if (!picks.length && free()) tell("model-trouble", say("free_none"));
  show("all-box", !free());
  $("all-count").textContent = say("all", { count: list.models.length });
  const wanted = $("search").value.trim().toLowerCase();
  $("all").replaceChildren(...list.models.filter(row => (row.id + " " + row.name).toLowerCase().includes(wanted)).map(row => choice(row)));
  if (!saved.model && picks.length) choose(picks[0].id);
}

// The strong model and the helpers. The lists are made again only when they would differ, so a choice in progress stays open.
function fill(select, value, first, rows, advised = []) {
  const option = row => new Option(`${called(row)} · ${row.cost ? money(row.cost * 100) : say("cost_free")}`, row.id);
  const group = (name, items) => { const box = document.createElement("optgroup"); box.label = name; box.append(...items.map(option)); return box; };
  select.replaceChildren(...first.map(([id, name]) => new Option(name, id)), ...(value && value !== "*" && !rows.some(row => row.id === value) ? [new Option(value, value)] : []),
    ...(advised.length ? [group(say("extra_advised"), advised)] : []), group(say("all", { count: rows.length }), rows));
  select.value = value;
}

const helperBoxes = () => [...$("extra-helpers").querySelectorAll("select")];

function drawExtra() {
  const on = Boolean(state.settings && saved.access === "pay" && saved.extra && list?.models.length);
  show("extra", on);
  if (!on) return;
  if (drawnExtra !== list || $("extra").lang !== lang) {
    const { models, picks } = list, { strong, share, helpers } = saved.extra;
    drawnExtra = list; $("extra").lang = lang;
    fill($("extra-strong"), strong, [["", say("extra_none")]], models, picks.filter(row => ["middle", "strong"].includes(row.pick)));
    $("extra-share").replaceChildren(...state.settings.extras.shares.map(part => new Option(new Intl.NumberFormat(lang, { style: "percent" }).format(part), part)));
    $("extra-share").value = share;
    $("extra-helpers").replaceChildren(...Object.entries(helpers).map(([name, model]) => {
      const box = document.createElement("div"), label = document.createElement("label"), select = document.createElement("select");
      label.className = "field"; label.htmlFor = select.id = "helper-" + name; label.textContent = say("helper_" + name);
      select.name = name; select.onchange = keepExtra;
      fill(select, model ?? "*", [["", say("extra_same")], ...(state.settings.extras.helpers[name] === null ? [["*", say("extra_mixed")]] : [])],
        models.filter(row => name !== "pictures" || row.sees));
      box.append(label, select);
      return box;
    }));
  }
  const strong = list.models.find(row => row.id === saved.extra.strong), sum = amount() * Number(saved.extra.share);
  tell("extra-price", strong && say("cost", { cost: money(strong.cost * 100) }));
  show("extra-share-box", Boolean(saved.extra.strong));
  tell("extra-sum", sum > 0 && say("extra_share_sum", { sum: money(sum) }));
}

function keepExtra() {
  keep({ extra: { strong: $("extra-strong").value, share: $("extra-share").value,
    helpers: Object.fromEntries(helperBoxes().map(box => [box.name, box.value === "*" ? null : box.value])) } });
  draw();
}

function drawPlans() {
  const row = (item, name) => choice(item, name, lang === "en" ? item.about : ""), more = plans.filter(item => item.more);
  $("picks").replaceChildren(...plans.filter(item => !item.more).map(item => row(item, "plan")));
  $("more").replaceChildren(...more.map(item => row(item, "plan")));
  $("more-count").textContent = say("more", { count: more.length });
  if (more.some(item => item.id === saved.model)) $("more-box").open = true;
  if (!plans.some(row => row.id === saved.model)) choose(plans[0].id);
}

async function loadModels() {
  if (loading) return;
  const plan = fixed(), only = $("private").checked;
  if (plan ? plans : list && loadedPrivate === only) return;
  loading = true;
  const before = asked;
  show("models-wait", true); show("models", false); tell("model-trouble", "");
  try {
    if (plan) {
      plans = (await call(`/${saved.access}/models`)).models;
      drawPlans();
    } else {
      list = await call("/models", { private: only, access: saved.access });
      loadedPrivate = only;
      if (!list.models.some(row => row.id === saved.model)) { keep({ model: "" }); terms = null; }
      drawModels();
      if (saved.model && !terms && asked === before) await choose(saved.model);
    }
    show("models", true);
  } catch (error) {
    if (plan) plans = [];  // asked once; the card asks again when it is pressed
    loadedPrivate = only;
    if (!plan) list = list || { picks: [], models: [] };
    tell("model-trouble", error.message);
  }
  show("models-wait", false);
  loading = false;
  draw();
}

// Enough for about thirty errands a day, in round sums.
function usual(terms) {
  const wanted = Math.max(terms.floor, terms.cost * 30);
  return [0.5, 1, 2, 3, 5, 10, 15, 20, 30, 50, 100].find(sum => sum >= wanted) || Math.ceil(wanted);
}

async function choose(id) {
  const turn = ++asked;
  keep({ model: id });
  terms = null;
  document.querySelectorAll("#models input[type=radio]").forEach(item => { item.checked = item.value === id; });
  if (fixed()) return draw();
  draw();
  if (free()) { $("free-wait").hidden = false; tell("model-trouble", ""); }
  try {
    const answer = await call("/model", { model: id, private: $("private").checked, access: saved.access });
    if (turn === asked) {
      terms = answer;
      tell("model-trouble", "");
      if (!saved.amount) $("amount").value = usual(answer);
    }
  } catch (error) {
    if (turn === asked) tell("model-trouble", error.message);
  }
  if (turn === asked) $("free-wait").hidden = true;
  draw();
}

const amount = () => Number($("amount").value.trim().replace(",", "."));

function drawMove() {
  const found = state.sources || [];
  if (!found.length) return;
  if (!found.some(item => item.name === profile)) profile = found[0].name;
  const mark = JSON.stringify([found, profile, lang]);
  if (mark === drawnMove) return;
  drawnMove = mark;
  show("profile-box", found.length > 1);
  $("profile").replaceChildren(...found.map(item => new Option(item.name || say("move_main"), item.name, false, item.name === profile)));
  const source = found.find(item => item.name === profile), rows = [];
  for (const kind of KINDS) {
    const value = source[kind], count = Array.isArray(value) ? value.length : Number(value);
    if (!count) continue;
    const box = document.createElement("label"), tick = document.createElement("input"), text = document.createElement("span");
    box.className = "tick"; tick.type = "checkbox"; tick.checked = !unticked.has(kind);
    tick.onchange = () => { tick.checked ? unticked.delete(kind) : unticked.add(kind); };
    text.append(say("move_" + kind, { count }));
    if (Array.isArray(value)) text.append(lines(value));
    box.append(tick, text);
    rows.push(box);
  }
  if (source.staying.length) {
    const box = document.createElement("div"), title = document.createElement("span");
    box.className = "stay small"; box.style.marginTop = "14px";
    title.textContent = say("move_staying");
    box.append(title, lines(source.staying.map(([, name, why]) => `${name} — ${why}`)));
    rows.push(box);
  }
  $("kinds").replaceChildren(...rows);
}

function lines(names) {
  const box = document.createElement("ul");
  box.append(...names.slice(0, 40).map(name => { const row = document.createElement("li"); row.textContent = name; return row; }));
  if (names.length > 40) { const row = document.createElement("li"); row.textContent = `… +${names.length - 40}`; box.append(row); }
  return box;
}

// What a visit to the settings may lead through. Before there is anything to set, the questions of the setup.
const GOALS = { over: ["over"], brain: ["brain", "model"], telegram: ["bot"], sure: ["sure"] };
const steps = () => state.settings ? GOALS[saved.goal] || GOALS.over : ["where", ...(saved.telegram ? ["bot"] : []), "brain", "model", ...((state.sources || []).length ? ["move"] : []), "last"];
let renew = "";  // the service whose sign-in or key the owner wants to replace
const signed = () => saved.access !== renew && (saved.access === "chatgpt" ? Boolean(state.plan) : DEVICES[saved.access] ? state.devices?.[saved.access].signed === true
  : KEYS[saved.access] ? state.keys?.includes(saved.access) === true
  : Boolean(saved.access) && state.key === true);

function goodSum() {
  const sum = amount();
  return Number.isFinite(sum) && sum > 0 && terms !== null && sum >= terms.floor;
}

// May the owner go on from this step?
const ready = {
  where: () => saved.chat || saved.telegram, bot: () => state.owner === true, brain: signed,
  model: () => Boolean(saved.model) && (fixed() ? Boolean(plans?.length) : terms !== null && (free() || goodSum())),
  over: () => true, sure: () => true, move: () => true, last: () => ["where", "bot", "brain", "model"].every(step => !steps().includes(step) || ready[step]()),
};

function go(step) {
  keep({ step });
  tell("failed", "");
  draw();
  scrollTo(0, 0);
}

function modelName() {
  const row = (fixed() ? plans : list?.models)?.find(item => item.id === saved.model);
  return row ? called(row) : saved.model;
}

function drawSummary() {
  const source = (state.sources || []).find(item => item.name === profile);
  const taken = source ? KINDS.filter(kind => !unticked.has(kind) && Number(Array.isArray(source[kind]) ? source[kind].length : source[kind])) : [];
  const rows = [["where", [saved.chat && say("chat"), saved.telegram && "Telegram, @" + state.bot].filter(Boolean).join("; "), "where"],
    ["model", `${modelName()}. ${say({ chatgpt: "plan" }[saved.access] || saved.access)}`, "model"]];
  if (priced()) rows.push(["ceiling", say("last_sum", { sum: money(amount()) }), "model"]);
  if (talkOnly(saved.access)) rows.push(["timetable", talkOnly(saved.access), "brain"]);
  if (source) rows.push(["move", taken.map(kind => say("move_" + kind, { count: source[kind].length }).split(/[:.(]/)[0]).join(", ") || say("last_nothing"), "move"]);
  $("summary").replaceChildren(...rows.map(([key, value, step]) => {
    const row = document.createElement("div"), name = document.createElement("dt"), text = document.createElement("dd"), change = document.createElement("button");
    name.textContent = say("last_" + key); text.textContent = value;
    change.className = "link small"; change.textContent = say("change"); change.onclick = () => go(step);
    row.append(name, text, change);
    return row;
  }));
}

function ask(goal, step, more = {}) {
  keep({ goal, ...more });
  tell("check-trouble", "");
  go(step);
}

function sure(task, how, action, grave = false) {
  ask("sure", "sure", { sure: { task, how, action, grave } });
}

const place = name => name === "telegram" ? "Telegram" : say("chat");

function drawOver() {
  const now = state.settings;
  const how = now.well === null ? "asking" : now.well ? "well" : "ill";
  $("well").textContent = say(how);
  $("well-dot").className = "dot" + (now.well === null ? "" : now.well ? " good" : " bad");
  tell("well-how", now.well === false ? say(now.back ? "ill_back" : "ill_how") : "");
  show("over-chat", state.chat && now.well === true);
  $("over-restart").className = now.well === false ? "" : "quiet";
  const name = { openrouter: "OpenRouter", chatgpt: "ChatGPT", ...OTHERS }[now.access];
  $("over-model").textContent = [now.model, name, now.free ? say("cost_free") : now.per_day && say("last_sum", { sum: money(Number(now.per_day)) })].filter(Boolean).join(" · ");
  tell("over-timetable", talkOnly(now.access));
  tell("over-strong", now.extras.strong && say("extra_now", { model: now.extras.strong }));
  $("over-places").replaceChildren(...["aegia_chat", "telegram"].map(id => {
    const on = id === "telegram" ? state.telegram : state.chat, last = !(state.telegram && state.chat);
    const row = document.createElement("div"), title = document.createElement("dt"), text = document.createElement("dd"), button = document.createElement("button");
    title.textContent = place(id); text.textContent = say(on ? "place_on" : "place_off");
    button.className = "link small"; button.textContent = say(on ? "place_drop" : "place_add");
    button.onclick = () => on ? sure({ name: "drop", channel: id }, ["drop", { place: place(id) }], "place_drop")
      : id === "telegram" ? ask("telegram", "bot") : begin("chat");
    row.append(title, text);
    if (!on || !last) row.append(button);
    return row;
  }));
  $("over-now").textContent = [say("version_now", { version: now.version }), now.offer && !now.offer.version ? say("version_last") : ""].join(" ");
  const offered = now.offer?.version;
  show("over-offer", Boolean(offered));
  show("over-update", Boolean(offered));
  show("over-check", !offered);
  if (offered) {
    $("offer-name").textContent = say("version_new", { version: offered });
    tell("offer-news", now.offer.news);
    $("over-update").textContent = say("update", { version: offered });
  }
  show("over-back", Boolean(now.back));
  $("over-back").textContent = say("version_back", { version: now.back });
}

function drawSure() {
  const asked = saved.sure, [key, values] = asked.how;
  $("sure-name").textContent = say(key + "_sure", values);
  $("sure-how").textContent = say(key + "_how", values);
  const removing = asked.task.name === "remove";
  show("sure-data", removing);
  if (removing) $("data-keep-how").textContent = say("remove_keep_how", { folder: state.settings.folder });
}

async function begin(name, body = {}) {
  await press("next", name === "check" ? "check-trouble" : "failed", () => call("/task/" + name, body));
  if (name !== "check" && $("failed").hidden) { keep({ goal: "over", step: "over" }); draw(); }
}

function drawSettings() {
  const now = state.settings;
  show("gone", now.removed);
  show("ask", !now.busy && !now.removed);
  show("work", now.busy && !now.removed);
  if (now.removed) return $("gone-how").textContent = say("gone_how");
  if (now.busy) {
    tell("work-how", { update: say("work_update"), back: say("work_back"), return: say("work_return") }[now.doing]);
    return $("steps").replaceChildren(...Object.entries(state.steps).map(([name, mark]) => {
      const row = document.createElement("li"); row.className = mark;
      row.textContent = say("step_" + name) + (mark === "now" && now.part !== null ? ` ${now.part} %` : ""); return row; }));
  }
  tell("told", now.told && say("told_" + now.told, { version: now.version }));
  drawOver();
  if (saved.step === "sure") drawSure();
}

function draw() {
  const inside = state.settings, started = Object.keys(state.steps || {}).length > 0, busy = inside ? inside.busy || inside.removed : started && !state.failed && !state.done;
  if (state.failed || !inside) tell("failed", state.failed);
  if (inside) drawSettings();
  else {
    show("ask", !busy && !state.done);
    show("work", started && !state.done);
  }
  show("done", state.done === true);
  if (!inside) $("steps").replaceChildren(...Object.entries(state.steps || {}).map(([name, mark]) => {
    const row = document.createElement("li"); row.className = mark; row.textContent = say("step_" + name); return row; }));
  $("count").textContent = "";
  if (state.done) {
    show("done-chat", state.chat);
    show("done-link", state.telegram);
    $("done-link").href = "https://t.me/" + state.bot;
    $("done-how").textContent = [state.chat && say("done_chat_how"), state.telegram && say("done_telegram_how"),
      state.chat ? say("done_settings_chat") : say("done_settings_icon")].filter(Boolean).join(" ");
    show("logout", state.lingers === false);
    show("missed", state.missed.length > 0);
    $("missed-list").replaceChildren(...state.missed.map(([, name]) => { const row = document.createElement("li"); row.textContent = name; return row; }));
    return;
  }
  if (busy) return;
  const all = steps();
  if (!all.includes(saved.step) && saved.step !== "help") keep({ step: all[0] });
  // Nobody lands on a later question while an earlier one has lost its answer.
  if (saved.step === "model" && !signed()) keep({ step: "brain" });
  const step = saved.step, at = all.indexOf(step);
  document.querySelectorAll(".screen").forEach(item => { item.hidden = item.dataset.step !== step; });
  $("count").textContent = step === "help" || inside ? "" : say("count", { now: at + 1, all: all.length });
  document.querySelectorAll(".unsure").forEach(item => { item.hidden = Boolean(inside); });
  $("pick-chat").setAttribute("aria-pressed", saved.chat);
  $("pick-telegram").setAttribute("aria-pressed", saved.telegram);
  for (const name of ["chat", "telegram"]) $("pick-" + name).querySelector(".go").textContent = say(saved[name] ? "chosen" : "choose");

  show("bot-none", !state.bot);
  show("bot-found", Boolean(state.bot) && !state.owner);
  show("bot-change", Boolean(state.bot));
  tell("bot-ready", state.owner ? say("bot_ready", { bot: state.bot, name: state.name }).replace(/[,，]\s*\./, ".") : "");
  $("bot-start").textContent = say("bot_start", { bot: state.bot });
  if (state.link) $("bot-link").href = state.link;

  const plan = fixed();
  if (state.key) $("brain-free").querySelector(".go").textContent = say(free() ? "chosen" : "choose");
  const own = Boolean(saved.own || saved.access && !free());
  show("own", own);
  $("brain-own").setAttribute("aria-expanded", own);
  $("brain-own").setAttribute("aria-pressed", own);
  for (const name of RETIRED) show("brain-" + name, inside?.access === name);
  for (const access of ["chatgpt", "pay", "free", ...Object.keys(OTHERS)]) $("brain-" + access).setAttribute("aria-pressed", saved.access === access && signed());
  const waits = DEVICES[saved.access] && state.devices?.[saved.access];
  show("device-wait", Boolean(waits && waits.code && !waits.signed));
  if (waits?.code) {
    $("device-how").textContent = say("device_wait", { service: DEVICES[saved.access], code: waits.code });
    $("device-again").href = "/device/" + saved.access;
  }
  const wanted = !signed() && KEYS[saved.access];
  show("plan-key", Boolean(wanted));
  if (wanted) {
    $("plan-key-name").textContent = say("plan_key", { service: wanted[0] });
    $("plan-key-label").textContent = say("plan_key_field", { service: wanted[0] });
    $("plan-key-page").textContent = say("plan_key_open", { service: wanted[0] });
    $("plan-key-page").href = wanted[1];
    tell("plan-key-timetable", talkOnly(saved.access));
    $("plan-key-none").textContent = say("plan_key_none", { service: wanted[0] });
    show("plan-key-none", Boolean(GUIDES[saved.access]));
  }
  tell("device-trouble", waits && !waits.signed ? waits.trouble : "");
  if (step === "help") drawHelp();
  if (step === "model") {
    loadModels();
    tell("model-timetable", talkOnly(saved.access));
    $("model-lead").hidden = plan && plans?.length === 0;
    $("model-lead").textContent = OTHERS[saved.access] && plan ? say(saved.access === "deepseek" ? "balance_ready" : "direct_ready", { service: OTHERS[saved.access] }) : plan ? say("plan_ready", { email: state.plan?.email || "ChatGPT" }) : say(free() ? "free_ready" : "pay_ready");
    show("key-empty", saved.access === "pay" ? state.account?.empty === true : saved.access === "nous" && state.nous_empty === true);
    if (priced()) {
      $("key-empty-how").textContent = say("key_empty", { service: CREDIT[saved.access][0] });
      $("key-credit").href = CREDIT[saved.access][1];
    }
    show("private-box", saved.access !== "nous");
    show("cost-note", priced());
    show("renew-box", Boolean(inside) || !$("model-trouble").hidden);
    show("model-none", !$("model-trouble").hidden && Boolean(GUIDES[saved.access === "pay" ? "router" : saved.access]));
    $("model-none").textContent = say(free() ? "help_else" : "model_none");  // a free model that is silent: another way, not the same one again
    show("usage", saved.access === "chatgpt" && plans?.length !== 0);
    if (plan) show("all-box", false);
    drawExtra();
    show("more-box", plan && Boolean(plans?.some(item => item.more)));
    show("ceiling", priced() && Boolean(terms));
    const sum = amount(), low = sum > 0 && terms && sum < terms.floor;
    tell("amount-low", low ? say("ceiling_low", { floor: money(terms.floor) }) : "");
    tell("amount-hint", goodSum() && terms.cost ? say("ceiling_hint", { count: new Intl.NumberFormat(lang).format(Math.max(1, Math.floor(sum / terms.cost))) }) : "");
  }
  drawMove();
  if (step === "last") { loadModels(); drawSummary(); }
  $("back").style.visibility = at || step === "help" || inside && step !== "over" ? "visible" : "hidden";
  show("next", step !== "help" && step !== "over");
  $("next").className = step === "sure" && saved.sure.grave ? "grave" : "";
  $("next").textContent = say(step === "last" ? "finish" : step === "sure" ? saved.sure.action : inside && at === all.length - 1 ? "save" : "next", { version: inside?.offer?.version || inside?.back });
  $("next").disabled = step !== "help" && !ready[step]();
}

function drawHelp() {
  const pick = (question, value) => {
    const help = question === "pay" ? { pay: value } : question === "way" ? { pay: saved.help.pay, way: value } : { ...saved.help, like: value };
    const [guide, instead] = advised(help).split(/(?=!)/);
    keep({ help, guide, instead: Boolean(instead), done: 0 });
    draw();
    $(guide ? "guide" : help.way ? "help-like-box" : "help-way-box").scrollIntoView({ block: "nearest" });
  };
  if ($("country").lang !== lang) {
    const called = new Intl.DisplayNames([lang, "en"], { type: "region" }), known = [...CHATGPT, ...ELSEWHERE].map(place => [called.of(place), place]);
    known.sort((one, other) => one[0].localeCompare(other[0], lang));
    $("country").replaceChildren(new Option(say("help_where_pick"), ""), ...known.map(([name, place]) => new Option(name, place)));
    $("country").lang = lang;
  }
  $("country").value = saved.country || "";
  show("help-pay-box", Boolean(saved.country));
  for (const question of Object.keys(HELP)) {
    if (!$("help-" + question).childElementCount) $("help-" + question).append(...HELP[question].map(value => {
      const box = document.createElement("label"), radio = document.createElement("input"), text = document.createElement("span");
      box.className = "choice"; radio.type = "radio"; radio.name = "help-" + question; radio.value = value;
      radio.onchange = () => pick(question, value);
      box.append(radio, text);
      return box;
    }));
    $("help-" + question).querySelectorAll("input").forEach(radio => {
      radio.checked = saved.help?.[question] === radio.value;
      radio.nextSibling.textContent = say(`help_${question}_${radio.value}`);
      radio.parentNode.hidden = !offered[question](radio.value);
    });
  }
  show("help-way-box", ["used", "month"].includes(saved.help?.pay));
  show("help-like-box", saved.help?.pay === "month" && saved.help.way === "card");
  show("guide-instead", Boolean(saved.instead));
  const guide = GUIDES[saved.guide], at = saved.done || 0, mark = [saved.guide, lang, saved.country, saved.help?.way, at].join();
  show("guide", Boolean(guide));
  if (!guide || mark === drawnGuide) return;
  drawnGuide = mark;
  const told = part => say(`help_${saved.guide}_${part}`);
  $("guide-name").textContent = title(saved.guide);
  for (const part of ["why", "price", "end"]) $("guide-" + part).textContent = told(part);
  const here = saved.country && $("country").selectedOptions[0].textContent, shut = closed(saved.guide);
  tell("guide-place", here && say(shut ? "help_place_no" : OPEN[saved.guide] && saved.guide === "chatgpt" ? "help_place_yes" : "help_place_unknown", { country: here, service: guide.name }));
  $("guide-place").className = shut ? "warn" : "small soft";
  // The way to pay was asked, so only that way is told.
  const steps = say(`help_${saved.guide}_steps`, { pay: told("by_" + saved.help?.way) || told("by") }).split("\n");
  $("guide").insertBefore($("guide-do"), $("guide-more"));
  const rows = steps.map((text, number) => {
    const row = document.createElement("li"), words = document.createElement("span");
    words.textContent = text;
    row.append(words);
    // On the service's site there is something to do at every step. Without it all is done by one button.
    if (guide.site) { row.className = number < at ? "done" : number === at ? "now" : "later"; if (number === at) row.setAttribute("aria-current", "step"); }
    return row;
  });
  $("guide-steps").replaceChildren(...rows);
  if (guide.site) rows[at].append($("guide-do"));
  const last = !guide.site || at === steps.length - 1;
  show("guide-steps", !shut);
  show("guide-do", !shut);
  show("guide-next", !last);
  // First comes the site, then the word that it is done.
  $("guide-site").classList.toggle("quiet", at > 0);
  $("guide-next").classList.toggle("quiet", at === 0);
  $("guide-next").before(...at === 0 ? [$("guide-site")] : []);
  if (at > 0) $("guide-go").after($("guide-site"));
  show("guide-undo", Boolean(guide.site) && at > 0);
  show("guide-go", last);
  show("guide-else", saved.guide !== "free");
  tell("guide-timetable", talkOnly(guide.access));
  show("guide-more", Boolean(guide.link));
  if (guide.link) { $("guide-link").href = guide.link; $("guide-link").textContent = told("link"); }
  show("guide-site", Boolean(guide.site) && !last);
  if (guide.site) { $("guide-site").href = guide.site; $("guide-site").textContent = say("help_site", { service: guide.name }); }
  $("guide-others").replaceChildren(...Object.keys(GUIDES).filter(name => name !== saved.guide && !closed(name)).map(name => {
    const button = document.createElement("button");
    button.className = "quiet"; button.type = "button"; button.textContent = title(name);
    button.onclick = () => { lead(name); };
    return button;
  }));
}

const title = name => say({ free: "free", router: "pay", chatgpt: "plan", }[name] || name);

let opened = false;

/* The first look at an installed Aegia: open what was asked for and see whether there is something newer. */
function enter() {
  opened = true;
  if (!saved.goal) keep({ goal: "over", step: "over" });
  $("private").checked = state.settings.private;
  document.title = say("over");
  if (location.hash === "#remove") {
    history.replaceState(null, "", "/");
    askRemove();
  }
  call("/task/check", {}).then(() => call("/state")).then(answer => { state = answer; draw(); }, () => {});
}

const askRemove = () => sure({ name: "remove" }, ["remove", {}], "remove_go", true);

async function look() {
  let pause = 1500;
  try {
    state = await call("/state");
    if (state.settings && !opened) enter();
    show("lost", false);
    if (state.bot_trouble) tell("bot-trouble", state.bot_trouble); else if (state.owner || state.bot) tell("bot-trouble", "");
    tell("plan-trouble", state.plan_trouble);
    if (state.key_trouble) tell("key-trouble", state.key_trouble);
    if (renew && (state.devices[renew]?.code || state.devices[renew]?.trouble)) renew = "";
    // Back from a sign-in that worked: the next question.
    if (saved.leaving && signed()) keep({ leaving: false, step: "model" });
    else if (saved.leaving && (state.plan_trouble || state.key_trouble || state.devices[saved.access]?.trouble)) keep({ leaving: false });
    if (state.link && !state.owner && drawnQr !== state.link) {
      drawnQr = state.link;
      const code = (await call("/bot/code")).qr;
      if (code) $("bot-qr").src = picture(code);
    }
    draw();
    if (state.settings?.removed) return;  // the program behind this page is going away too
  } catch {
    if (!state.done) show("lost", true);
    pause = 4000;
  }
  // While this page is open the installer stays to open the chat; silence tells it to leave.
  setTimeout(look, state.done ? 8000 : pause);
}

async function press(button, trouble, work) {
  $(button).disabled = true;
  tell(trouble, "");
  try { await work(); state = await call("/state"); } catch (error) { tell(trouble, error.message); }
  $(button).disabled = false;
  draw();
}

$("lang").onchange = () => { lang = sessionStorage.lang = $("lang").value; speak(); };
$("token-go").onclick = () => press("token-go", "bot-trouble", async () => { await call("/bot", { token: $("token").value }); $("token").value = ""; });
$("token").onkeydown = event => { if (event.key === "Enter") $("token-go").click(); };
$("easy-go").onclick = () => press("easy-go", "bot-trouble", async () => {
  const made = await call("/bot/new", {});
  $("easy-qr").src = picture(made.qr); $("easy-link").href = made.link; show("easy-scan", true);
});
$("bot-change").onclick = () => press("bot-change", "bot-trouble", async () => { await call("/bot/forget", {}); show("easy-scan", false); });
for (const name of ["chat", "telegram"]) $("pick-" + name).onclick = () => { keep({ [name]: !saved[name] }); draw(); };
for (const access of ["chatgpt", "pay", "free", ...Object.keys(OTHERS)]) $("brain-" + access).onclick = event => {
  if (saved.access !== access) { keep({ access, model: "", amount: "" }); terms = null; $("models").hidden = true; list = plans = null; }
  if (!signed()) {
    if (KEYS[access]) {
      tell("plan-key-trouble", ""); $("plan-key-value").value = "";
      draw();
      $("plan-key").scrollIntoView({ block: "nearest" });
      return $("plan-key-value").focus({ preventScroll: true });
    }
    if (DEVICES[access]) state.devices[access].trouble = null;  // the other tab asks for a new code
    return keep({ leaving: true });
  }
  event.preventDefault();
  if (!plans?.length) plans = null;
  go("model");
};
$("over-restart").onclick = () => begin("restart");
$("over-check").onclick = () => press("over-check", "check-trouble", () => call("/task/check", {}));
$("over-update").onclick = () => sure({ name: "update" }, ["update", { version: state.settings.offer.version }], "update");
$("over-back").onclick = () => sure({ name: "back" }, [state.settings.forgets ? "back_forgets" : "back", { version: state.settings.back,
  since: state.settings.since ? new Intl.DateTimeFormat(lang, { dateStyle: "long", timeStyle: "short" }).format(state.settings.since * 1000) : "" }], "version_back");
$("over-remove").onclick = askRemove;
$("over-brain").onclick = () => {
  const now = state.settings, access = now.access === "openrouter" ? now.free ? "free" : "pay" : now.access;
  list = plans = terms = null; loadedPrivate = null;
  $("amount").value = now.free ? "" : now.per_day;
  ask("brain", "model", { access, model: now.model, amount: now.free ? "" : now.per_day, extra: now.extras });
};
$("brain-own").onclick = () => { keep({ own: $("own").hidden || Boolean(saved.access && !free()) }); draw(); if (saved.own) $("own").scrollIntoView({ block: "nearest" }); };
$("help-open").onclick = () => go("help");
// Straight to the steps of one service, without the questions.
function lead(guide) {
  keep({ guide, help: {}, instead: false, done: 0 });
  go("help");
  $("guide").scrollIntoView({ block: "start" });
}
const walk = step => { keep({ done: (saved.done || 0) + step }); draw(); $("guide-steps").querySelector("[aria-current]").scrollIntoView({ block: "center" }); };
$("country").onchange = () => {
  keep({ country: $("country").value });
  // An answer that does not exist in this country is asked again.
  if (!offered.way(saved.help?.way) || !offered.like(saved.help?.like)) keep({ help: { pay: saved.help.pay }, guide: "", done: 0 });
  draw();
};
$("own-none").onclick = () => go("help");
$("plan-key-none").onclick = () => lead(saved.access);
$("model-none").onclick = () => {
  if (!free()) return lead(saved.access === "pay" ? "router" : saved.access);
  keep({ guide: "", help: {}, done: 0 });
  go("help");
};
$("guide-next").onclick = () => walk(1);
$("guide-undo").onclick = () => walk(-1);
$("guide-else").onclick = () => {
  const pay = saved.help?.pay;
  keep({ help: pay && pay !== "nothing" ? { pay } : {}, guide: "", instead: false, done: 0 });
  draw();
  $(saved.help.pay ? "help-way-box" : "help-pay-box").scrollIntoView({ block: "center" });
};
$("guide-go").onclick = () => { const access = GUIDES[saved.guide].access; go("brain"); $("brain-" + access).click(); };
$("renew").onclick = () => {
  renew = saved.access;
  go("brain");
  $("brain-" + renew).click();
};
$("key-go").onclick = () => press("key-go", "key-trouble", async () => {
  await call("/key", { key: $("key").value });
  $("key").value = renew = "";
  list = null;
  if (saved.access !== "free") keep({ access: "pay" });
  keep({ step: "model" });
});
$("key").onkeydown = event => { if (event.key === "Enter") $("key-go").click(); };
$("plan-key-go").onclick = () => press("plan-key-go", "plan-key-trouble", async () => {
  await call("/key/" + saved.access, { key: $("plan-key-value").value });
  $("plan-key-value").value = renew = "";
  plans = null;
  keep({ step: "model" });
});
$("plan-key-value").onkeydown = event => { if (event.key === "Enter") $("plan-key-go").click(); };
$("private").onchange = () => loadModels();
$("extra-strong").onchange = $("extra-share").onchange = keepExtra;
$("search").oninput = () => list && drawModels();
$("amount").value = saved.amount;
$("amount").oninput = () => { keep({ amount: $("amount").value }); draw(); };
$("profile").onchange = () => { profile = $("profile").value; draw(); };
$("back").onclick = () => {
  if (saved.step === "help") return go("brain");
  const all = steps(), before = all[all.indexOf(saved.step) - 1];
  before ? go(before) : ask("over", "over");
};
const thinking = () => ({ access: fixed() || saved.access === "nous" ? saved.access : "openrouter", model: saved.model, private: $("private").checked,
  per_day: $("amount").value, ...(state.settings && saved.access === "pay" && saved.extra && { extras: saved.extra }) });
$("next").onclick = () => {
  const all = steps(), following = all[all.indexOf(saved.step) + 1];
  if (following) return go(following);
  if (state.settings) {
    const { name, ...body } = { brain: { name: "brain", ...thinking() }, telegram: { name: "telegram" }, sure: saved.sure?.task }[saved.goal];
    return begin(name, name === "remove" ? { data: $("data-gone").checked } : body);
  }
  press("next", "failed", () => call("/finish", {
    chat: saved.chat, telegram: saved.telegram, ...thinking(), language: lang,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone, source: profile, move: KINDS.filter(kind => !unticked.has(kind)) }));
};

speak().then(look);
