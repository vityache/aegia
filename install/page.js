"use strict";
const $ = id => document.getElementById(id);
const KINDS = ["memory", "manners", "skills", "jobs"];
// Signing in leaves this page and comes back, so the answers live in the tab.
const saved = { step: "where", chat: false, telegram: false, access: "", model: "", amount: "", ...JSON.parse(sessionStorage.answers || "{}") };
const keep = changes => { Object.assign(saved, changes); sessionStorage.answers = JSON.stringify(saved); };
let lang = sessionStorage.lang || "", words = {}, state = {}, list = null, terms = null, plans = null;
let loading = false, loadedPrivate = null, asked = 0, drawnQr = null, unticked = new Set(), profile = null, drawnMove = null, drawnGuide = null;

// Where each way of paying is arranged. The words are in words.yaml under help_<name>_.
const GUIDES = {
  free: { name: "OpenRouter", access: "free" },
  router: { name: "OpenRouter", access: "pay", site: "https://openrouter.ai/settings/credits" },
  chatgpt: { name: "ChatGPT", access: "chatgpt", site: "https://chatgpt.com/pricing",
    link: "https://help.openai.com/en/articles/7947663-chatgpt-supported-countries" },
  grok: { name: "Grok", access: "grok", site: "https://grok.com/plans" },
  mistral: { name: "Mistral", access: "mistral", site: "https://chat.mistral.ai/upgrade/plans", link: "https://admin.mistral.ai/subscription" },
  zai: { name: "Z.ai", access: "zai", site: "https://z.ai/subscribe" },
  minimax: { name: "MiniMax", access: "minimax", site: "https://www.minimax.io/m-plan", link: "https://platform.minimax.io/console/plan" },
  nous: { name: "Nous Portal", access: "nous", site: "https://portal.nousresearch.com/", link: "https://portal.nousresearch.com/manage-subscription" },
};
const HELP = { pay: { nothing: "free", used: "router", month: "" }, like: { known: "chatgpt", x: "grok", europe: "mistral", many: "nous" } };
const DEVICES = { grok: "Grok", nous: "Nous Portal", minimax: "MiniMax" };
// These plans have no sign-in button for other programs, only a key.
const KEYS = { mistral: ["Mistral", "https://admin.mistral.ai/organization/api-keys"], zai: ["Z.ai", "https://z.ai/manage-apikey/apikey-list"] };
const OTHERS = { ...DEVICES, mistral: "Mistral", zai: "Z.ai" };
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
  const answer = await (await fetch("/words" + (lang ? "?lang=" + encodeURIComponent(lang) : ""))).json();
  lang = answer.lang;
  words = answer.words;
  document.documentElement.lang = answer.written.includes(lang) ? lang : "en";
  document.title = say("title");
  document.querySelectorAll("[data-w]").forEach(item => { item.textContent = say(item.dataset.w); });
  $("search").placeholder = say("search");
  $("search").setAttribute("aria-label", say("search"));
  $("lang").replaceChildren(...answer.languages.map(([id, name]) => new Option(name, id, false, id === lang)));
  show("untranslated", !answer.written.includes(lang));
  drawnMove = null;
  if (list) drawModels();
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
const priced = () => saved.access === "pay" || saved.access === "nous";

function drawModels() {
  const picks = list.picks.filter(row => (row.pick === "free") === free());
  $("picks").replaceChildren(...picks.map(row => choice(row, row.pick, say("pick_" + row.pick + "_for", { model: called(row) }))));
  tell("model-trouble", picks.length || !free() ? "" : say("free_none"));
  show("all-box", !free());
  $("all-count").textContent = say("all", { count: list.models.length });
  const wanted = $("search").value.trim().toLowerCase();
  $("all").replaceChildren(...list.models.filter(row => (row.id + " " + row.name).toLowerCase().includes(wanted)).map(row => choice(row)));
  if (!saved.model && picks.length) choose(picks[0].id);
}

function drawPlans() {
  $("picks").replaceChildren(...plans.map(row => choice(row, "plan", lang === "en" ? row.about : "")));
  if (!plans.some(row => row.id === saved.model)) choose(plans[0].id);
}

async function loadModels() {
  if (loading) return;
  const plan = fixed(), only = $("private").checked;
  if (plan ? plans : list && loadedPrivate === only) return;
  loading = true;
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
      if (saved.model && !terms) await choose(saved.model);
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

const steps = () => ["where", ...(saved.telegram ? ["bot"] : []), "brain", "model", ...((state.sources || []).length ? ["move"] : []), "last"];
const signed = () => saved.access === "chatgpt" ? Boolean(state.plan) : DEVICES[saved.access] ? state.devices?.[saved.access].signed === true
  : KEYS[saved.access] ? state.keys?.includes(saved.access) === true
  : Boolean(saved.access) && state.key === true;

function goodSum() {
  const sum = amount();
  return Number.isFinite(sum) && sum > 0 && terms !== null && sum >= terms.floor;
}

// May the owner go on from this step?
const ready = {
  where: () => saved.chat || saved.telegram, bot: () => state.owner === true, brain: signed,
  model: () => Boolean(saved.model) && (fixed() ? Boolean(plans?.length) : terms !== null && (free() || goodSum())),
  move: () => true, last: () => ["where", "bot", "brain", "model"].every(step => !steps().includes(step) || ready[step]()),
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
  if (source) rows.push(["move", taken.map(kind => say("move_" + kind, { count: source[kind].length }).split(/[:.(]/)[0]).join(", ") || say("last_nothing"), "move"]);
  $("summary").replaceChildren(...rows.map(([key, value, step]) => {
    const row = document.createElement("div"), name = document.createElement("dt"), text = document.createElement("dd"), change = document.createElement("button");
    name.textContent = say("last_" + key); text.textContent = value;
    change.className = "link small"; change.textContent = say("change"); change.onclick = () => go(step);
    row.append(name, text, change);
    return row;
  }));
}

function draw() {
  const started = Object.keys(state.steps || {}).length > 0, busy = started && !state.failed && !state.done;
  show("ask", !busy && !state.done);
  show("work", started && !state.done);
  show("done", state.done === true);
  tell("failed", state.failed);
  $("steps").replaceChildren(...Object.entries(state.steps || {}).map(([name, mark]) => {
    const row = document.createElement("li"); row.className = mark; row.textContent = say("step_" + name); return row; }));
  $("count").textContent = "";
  if (state.done) {
    show("done-chat", state.chat);
    show("done-link", state.telegram);
    $("done-link").href = "https://t.me/" + state.bot;
    $("done-how").textContent = [state.chat && say("done_chat_how"), state.telegram && say("done_telegram_how")].filter(Boolean).join(" ");
    show("logout", state.lingers === false);
    show("missed", state.missed.length > 0);
    $("missed-list").replaceChildren(...state.missed.map(([, name]) => { const row = document.createElement("li"); row.textContent = name; return row; }));
    return;
  }
  if (busy) return;
  const all = steps();
  if (!all.includes(saved.step) && saved.step !== "help") keep({ step: "where" });
  // Nobody lands on a later question while an earlier one has lost its answer.
  if (saved.step === "model" && !signed()) keep({ step: "brain" });
  const step = saved.step, place = all.indexOf(step);
  document.querySelectorAll(".screen").forEach(item => { item.hidden = item.dataset.step !== step; });
  $("count").textContent = step === "help" ? "" : say("count", { now: place + 1, all: all.length });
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
  for (const [id, access, there] of [["chatgpt", "chatgpt", state.plan], ["pay", "pay", state.key], ["free", "free", state.key]]) {
    $("brain-" + id).setAttribute("aria-pressed", saved.access === access && signed());
    if (there) $("brain-" + id).querySelector(".go").textContent = say(saved.access === access ? "chosen" : "choose");
  }
  for (const access of Object.keys(OTHERS)) $("brain-" + access).setAttribute("aria-pressed", saved.access === access && signed());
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
  }
  tell("device-trouble", waits && !waits.signed ? waits.trouble : "");
  if (step === "help") drawHelp();
  if (step === "model") {
    loadModels();
    $("model-lead").hidden = plan && plans?.length === 0;
    $("model-lead").textContent = OTHERS[saved.access] && plan ? say("direct_ready", { service: OTHERS[saved.access] }) : plan ? say("plan_ready", { email: state.plan?.email || "ChatGPT" }) : say(free() ? "free_ready" : "pay_ready");
    show("key-empty", saved.access === "pay" ? state.account?.empty === true : saved.access === "nous" && state.nous_empty === true);
    if (priced()) {
      $("key-empty-how").textContent = say("key_empty", { service: CREDIT[saved.access][0] });
      $("key-credit").href = CREDIT[saved.access][1];
    }
    show("private-box", saved.access !== "nous");
    show("cost-note", priced());
    show("usage", saved.access === "chatgpt" && plans?.length !== 0);
    if (plan) show("all-box", false);
    show("ceiling", priced() && Boolean(terms));
    const sum = amount(), low = sum > 0 && terms && sum < terms.floor;
    tell("amount-low", low ? say("ceiling_low", { floor: money(terms.floor) }) : "");
    tell("amount-hint", goodSum() && terms.cost ? say("ceiling_hint", { count: new Intl.NumberFormat(lang).format(Math.max(1, Math.floor(sum / terms.cost))) }) : "");
  }
  drawMove();
  if (step === "last") { loadModels(); drawSummary(); }
  $("back").style.visibility = place || step === "help" ? "visible" : "hidden";
  show("next", step !== "help");
  $("next").textContent = say(step === "last" ? "finish" : "next");
  $("next").disabled = step !== "help" && !ready[step]();
}

function drawHelp() {
  const pick = (question, value) => {
    keep(question === "pay" ? { help: { pay: value }, guide: HELP.pay[value] } : { help: { ...saved.help, like: value }, guide: HELP.like[value] });
    draw();
    $(saved.guide ? "guide" : "help-like-box").scrollIntoView({ block: "nearest" });
  };
  for (const question of Object.keys(HELP)) {
    if (!$("help-" + question).childElementCount) $("help-" + question).append(...Object.keys(HELP[question]).map(value => {
      const box = document.createElement("label"), radio = document.createElement("input"), text = document.createElement("span");
      box.className = "choice"; radio.type = "radio"; radio.name = "help-" + question; radio.value = value;
      radio.onchange = () => pick(question, value);
      box.append(radio, text);
      return box;
    }));
    $("help-" + question).querySelectorAll("input").forEach(radio => {
      radio.checked = saved.help?.[question] === radio.value;
      radio.nextSibling.textContent = say(`help_${question}_${radio.value}`);
    });
  }
  show("help-like-box", saved.help?.pay === "month");
  const guide = GUIDES[saved.guide], mark = saved.guide + lang;
  show("guide", Boolean(guide));
  if (!guide || mark === drawnGuide) return;
  drawnGuide = mark;
  const told = part => say(`help_${saved.guide}_${part}`);
  $("guide-name").textContent = title(saved.guide);
  for (const part of ["why", "price", "end"]) $("guide-" + part).textContent = told(part);
  $("guide-steps").replaceChildren(...told("steps").split("\n").map(text => { const row = document.createElement("li"); row.textContent = text; return row; }));
  show("guide-more", Boolean(guide.link));
  if (guide.link) { $("guide-link").href = guide.link; $("guide-link").textContent = told("link"); }
  show("guide-site", Boolean(guide.site));
  if (guide.site) { $("guide-site").href = guide.site; $("guide-site").textContent = say("help_site", { service: guide.name }); }
  $("guide-others").replaceChildren(...Object.keys(GUIDES).filter(name => name !== saved.guide).map(name => {
    const button = document.createElement("button");
    button.className = "quiet"; button.type = "button"; button.textContent = title(name);
    button.onclick = () => { keep({ guide: name, help: {} }); draw(); $("guide").scrollIntoView({ block: "start" }); };
    return button;
  }));
}

const title = name => say({ free: "free", router: "pay", chatgpt: "plan", }[name] || name);

async function look() {
  let pause = 1500;
  try {
    state = await call("/state");
    show("lost", false);
    if (state.bot_trouble) tell("bot-trouble", state.bot_trouble); else if (state.owner || state.bot) tell("bot-trouble", "");
    tell("plan-trouble", state.plan_trouble);
    if (state.key_trouble) tell("key-trouble", state.key_trouble);
    // Back from a sign-in that worked: the next question.
    if (saved.leaving && signed()) keep({ leaving: false, step: "model" });
    else if (saved.leaving && (state.plan_trouble || state.key_trouble || state.devices[saved.access]?.trouble)) keep({ leaving: false });
    if (state.link && !state.owner && drawnQr !== state.link) {
      drawnQr = state.link;
      const code = (await call("/bot/code")).qr;
      if (code) $("bot-qr").src = picture(code);
    }
    draw();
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
$("help-open").onclick = () => go("help");
$("guide-go").onclick = () => { const access = GUIDES[saved.guide].access; go("brain"); $("brain-" + access).click(); };
$("key-go").onclick = () => press("key-go", "key-trouble", async () => {
  await call("/key", { key: $("key").value });
  $("key").value = "";
  if (saved.access !== "free") keep({ access: "pay" });
  keep({ step: "model" });
});
$("key").onkeydown = event => { if (event.key === "Enter") $("key-go").click(); };
$("plan-key-go").onclick = () => press("plan-key-go", "plan-key-trouble", async () => {
  await call("/key/" + saved.access, { key: $("plan-key-value").value });
  $("plan-key-value").value = "";
  plans = null;
  keep({ step: "model" });
});
$("plan-key-value").onkeydown = event => { if (event.key === "Enter") $("plan-key-go").click(); };
$("private").onchange = () => loadModels();
$("search").oninput = () => list && drawModels();
$("amount").value = saved.amount;
$("amount").oninput = () => { keep({ amount: $("amount").value }); draw(); };
$("profile").onchange = () => { profile = $("profile").value; draw(); };
$("back").onclick = () => {
  if (saved.step === "help") return go("brain");
  const all = steps(); go(all[all.indexOf(saved.step) - 1]); };
$("next").onclick = () => {
  const all = steps(), following = all[all.indexOf(saved.step) + 1];
  if (following) return go(following);
  press("next", "failed", () => call("/finish", {
    chat: saved.chat, telegram: saved.telegram, access: fixed() || saved.access === "nous" ? saved.access : "openrouter",
    model: saved.model, private: $("private").checked, per_day: $("amount").value, language: lang,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone, source: profile, move: KINDS.filter(kind => !unticked.has(kind)) }));
};

speak().then(look);
