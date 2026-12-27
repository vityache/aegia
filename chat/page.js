"use strict";
const $ = id => document.getElementById(id);
const rows = new Map(), chosen = new Map();
let words = {}, lang = "en", files = [], reply = null, recorder = null, unread = 0, first = 0;

const show = (id, on) => { $(id).hidden = !on; };
const make = (tag, text, name) => { const item = document.createElement(tag); if (text) item.textContent = text; if (name) item.className = name; return item; };
const tell = text => { $("trouble").textContent = text || ""; show("trouble", Boolean(text)); };

// --- Markdown, built from nodes: nothing Aegia writes can become markup of this page.

const SPANS = /(`+)(.+?)\1|\*\*(.+?)\*\*|__(.+?)__|~~(.+?)~~|(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])|(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)|\[([^\]]+)\]\((https?:\/\/[^\s)]+|mailto:[^\s)]+)\)|(https?:\/\/[^\s<>"'`]*[^\s<>"'`.,;:!?)\]»”])/gsu;

function spans(text, into) {
  let from = 0;
  for (const found of text.matchAll(SPANS)) {
    into.append(text.slice(from, found.index));
    from = found.index + found[0].length;
    const [, , code, bold, bold2, struck, slanted, slanted2, title, link, bare] = found;
    if (code !== undefined) into.append(make("code", code));
    else if (link || bare) {
      const item = make("a"); item.href = link || bare; item.target = "_blank"; item.rel = "noreferrer";
      if (title) spans(title, item); else item.textContent = bare;
      into.append(item);
    } else {
      const item = make(bold || bold2 ? "strong" : struck ? "s" : "em");
      spans(bold || bold2 || struck || slanted || slanted2, item);
      into.append(item);
    }
  }
  into.append(text.slice(from));
  return into;
}

function paragraph(lines, tag = "p") {
  const item = make(tag);
  lines.forEach((line, index) => { if (index) item.append(make("br")); spans(line, item); });
  return item;
}

function markdown(text) {
  const out = make("div", "", "text"), lines = text.split("\n");
  const cells = line => line.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map(cell => cell.trim().replaceAll("\\|", "|"));
  for (let at = 0; at < lines.length;) {
    const line = lines[at], fence = line.match(/^\s*(```+|~~~+)/);
    if (fence) {
      const body = [];
      for (at++; at < lines.length && !lines[at].trim().startsWith(fence[1]); at++) body.push(lines[at]);
      at++;
      const block = make("pre"); block.append(make("code", body.join("\n"))); out.append(block);
    } else if (!line.trim()) at++;
    else if (/^#{1,6}\s/.test(line)) { out.append(paragraph([line.replace(/^#+\s*/, "")], "h3")); at++; }
    else if (line.includes("|") && /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(lines[at + 1] || "")) {
      const table = make("table"), wrap = make("div", "", "table");
      const add = (values, tag) => { const row = make("tr"); values.forEach(value => row.append(spans(value, make(tag)))); table.append(row); };
      add(cells(line), "th");
      for (at += 2; at < lines.length && lines[at].includes("|"); at++) add(cells(lines[at]), "td");
      wrap.append(table); out.append(wrap);
    } else if (/^\s*>/.test(line)) {
      const body = [];
      for (; at < lines.length && /^\s*>/.test(lines[at]); at++) body.push(lines[at].replace(/^\s*>\s?/, ""));
      out.append(paragraph(body, "blockquote"));
    } else if (/^\s*([-*•+]|\d+[.)])\s+/.test(line)) {
      const numbered = /^\s*\d/.test(line), list = make(numbered ? "ol" : "ul");
      if (numbered) list.start = parseInt(line, 10);
      for (; at < lines.length; at++) {
        const item = lines[at].match(/^(\s*)([-*•+]|\d+[.)])\s+(.*)$/);
        const inner = item && item[1].length > 1 && list.lastChild;
        if (inner) {
          const kind = /\d/.test(item[2]) ? "OL" : "UL";
          if (list.lastChild.lastElementChild?.tagName !== kind) list.lastChild.append(make(kind));
          list.lastChild.lastElementChild.append(spans(item[3], make("li")));
        } else if (item && /\d/.test(item[2]) === numbered) {
          list.append(spans(item[3], make("li")));
        } else if (!item && /^\s{2,}\S/.test(lines[at]) && list.lastChild) { list.lastChild.append(make("br")); spans(lines[at].trim(), list.lastChild); }
        else break;
      }
      out.append(list);
    } else {
      const body = [];
      for (; at < lines.length && lines[at].trim() && !/^\s*(```|~~~|#{1,6}\s|>|[-*•+]\s|\d+[.)]\s)/.test(lines[at]); at++) body.push(lines[at]);
      if (!body.length) body.push(lines[at++]);
      out.append(paragraph(body));
    }
  }
  return out;
}

// --- Messages

function attached(message) {
  const address = "/file/" + message.id;
  if (message.kind === "picture") {
    const link = make("a"), picture = make("img");
    link.href = address; link.target = "_blank"; picture.src = address; picture.alt = message.name; picture.onload = follow;
    link.append(picture);
    return link;
  }
  if (message.kind === "sound" || message.kind === "video") {
    const player = make(message.kind === "sound" ? "audio" : "video");
    player.controls = true; player.src = address; player.preload = "metadata";
    return player;
  }
  const link = make("a", "📄 " + message.name);
  link.href = address + "?save"; link.download = message.name;
  return link;
}

async function press(id, picked) {
  try { await fetch("/press", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id, picked }) }); } catch { /* the card stays */ }
  if (picked[0] === "other") $("text").focus();
}

function card(message) {
  const { buttons, many } = message.card, box = make("div", "", "cards"), ticked = chosen.get(message.id) || new Set();
  if (many || buttons.some(([, label]) => label.length > 28)) box.classList.add("tall");
  for (const [name, label, style] of buttons) {
    const button = make("button", label, style);
    if (many && name !== "other") {
      button.setAttribute("aria-pressed", ticked.has(name));
      button.onclick = () => { ticked.has(name) ? ticked.delete(name) : ticked.add(name); chosen.set(message.id, ticked); draw(message); };
    } else button.onclick = () => { box.querySelectorAll("button").forEach(item => { item.disabled = name !== "other"; }); press(message.id, [name]); };
    box.append(button);
  }
  if (many) {
    const done = make("button", words.done, "primary");
    done.disabled = !ticked.size;
    done.onclick = () => press(message.id, [...ticked].sort((a, b) => a - b));
    box.append(done);
  }
  return box;
}

function draw(message) {
  const known = rows.get(message.id);
  if (message.gone) { known?.item.remove(); rows.delete(message.id); return; }
  const item = make("article", "", message.mine ? "row mine" : "row");
  const quoted = message.reply && rows.get(message.reply);
  // Aegia answers the last thing said; only the owner's own quotes are worth showing.
  if (quoted && message.mine) item.append(make("div", (quoted.message.text || quoted.message.name || "").slice(0, 160), "quote"));
  if (message.file) item.append(attached(message));
  const plain = message.mine || message.kind === "plain";
  if (message.text) item.append(plain ? make("div", message.text, "text") : markdown(message.text));
  if (plain && message.text) item.lastChild.style.whiteSpace = "pre-wrap";
  if (message.card) item.append(card(message));
  const time = make("time", new Intl.DateTimeFormat(lang, { hour: "2-digit", minute: "2-digit",
    ...(new Date(message.at * 1000).toDateString() === new Date().toDateString() ? {} : { day: "numeric", month: "short" }) }).format(message.at * 1000));
  const answer = make("button", words.answer, "small answer");
  answer.onclick = () => { reply = message; drawBox(); $("text").focus(); };
  item.append(time, answer);
  if (known) known.item.replaceWith(item);
  else {
    const after = [...rows.keys()].filter(id => id > message.id).sort((a, b) => a - b)[0];
    after ? rows.get(after).item.before(item) : $("rows").append(item);
  }
  rows.set(message.id, { item, message });
}

let atEnd = true;
const follow = () => { if (atEnd) $("list").scrollTop = $("list").scrollHeight; };
$("list").onscroll = () => { atEnd = $("list").scrollHeight - $("list").scrollTop - $("list").clientHeight < 80; };

function take(messages, old = false) {
  for (const message of messages) {
    if (!old && !message.mine && !rows.has(message.id) && !message.gone && document.hidden) unread++;
    draw(message);
  }
  document.title = (unread ? `(${unread}) ` : "") + words.title;
  show("hello", !rows.size);
  if (!old) follow();
}
document.onvisibilitychange = () => { if (!document.hidden) { unread = 0; document.title = words.title; } };

function status(text, lost = false) { $("state").textContent = text; $("state").classList.toggle("lost", lost); }

function listen(after) {
  // The browser opens it again by itself and names the last number it has seen.
  const feed = new EventSource("/feed?after=" + after);
  let typing = false;
  feed.onmessage = event => {
    const news = JSON.parse(event.data);
    typing = news.typing;
    take(news.messages);
    status(typing ? words.typing : "");
    show("stop", typing);
  };
  feed.onopen = () => status(typing ? words.typing : "");
  feed.onerror = () => { status(words.lost, true); if (feed.readyState === EventSource.CLOSED) setTimeout(() => location.reload(), 4000); };
}

async function earlier() {
  const list = $("list"), height = list.scrollHeight;
  const found = await (await fetch("/earlier?before=" + first)).json();
  take(found, true);
  if (found.length) first = found[0].id;
  if (found.length < 100) $("earlier").remove();
  list.scrollTop += list.scrollHeight - height;
}

// --- Writing

function drawBox() {
  $("files").replaceChildren(...files.map(file => {
    const box = make("span", file.name + " "), drop = make("button", "✕", "small");
    drop.setAttribute("aria-label", words.drop); drop.onclick = () => { files = files.filter(item => item !== file); drawBox(); };
    box.append(drop); return box; }));
  show("files", files.length > 0);
  show("quote", Boolean(reply));
  if (reply) {
    const drop = make("button", "✕", "small");
    drop.setAttribute("aria-label", words.drop); drop.onclick = () => { reply = null; drawBox(); };
    $("quote").replaceChildren(make("span", "↩ " + (reply.text || reply.name || "").slice(0, 120)), drop);
  }
  $("text").style.height = "auto";
  $("text").style.height = $("text").scrollHeight + "px";
}

function attach(list) {
  const fresh = [...list];
  tell(fresh.some(file => file.size > 50 * 1024 * 1024) ? words.too_big : "");
  files.push(...fresh.filter(file => file.size <= 50 * 1024 * 1024));
  files = files.slice(0, 10);
  drawBox();
}

async function send(text, attachments = [], voice = false) {
  const form = new FormData();
  form.set("text", text);
  if (reply) form.set("reply", reply.id);
  if (voice) form.set("voice", "1");
  attachments.forEach(file => form.append("file", file, file.name));
  tell("");
  try {
    const answer = await fetch("/message", { method: "POST", body: form });
    if (answer.ok) { atEnd = true; return true; }
    tell((await answer.json().catch(() => ({}))).trouble || words.lost);
  } catch { tell(words.lost); }
  return false;
}

async function submit() {
  const text = $("text").value.trim();
  if (!text && !files.length || $("send").disabled) return;
  $("send").disabled = true;
  if (await send(text, files)) { $("text").value = ""; files = []; reply = null; drawBox(); }
  $("send").disabled = false;
  $("text").focus();
}

$("send").onclick = submit;
$("text").oninput = drawBox;
$("text").onkeydown = event => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); submit(); } };
$("text").onpaste = event => { if (event.clipboardData.files.length) { event.preventDefault(); attach(event.clipboardData.files); } };
$("attach").onclick = () => $("pick").click();
$("pick").onchange = () => { attach($("pick").files); $("pick").value = ""; };
document.ondragover = event => { event.preventDefault(); $("box").classList.add("over"); };
document.ondragleave = () => $("box").classList.remove("over");
document.ondrop = event => { event.preventDefault(); $("box").classList.remove("over"); attach(event.dataTransfer.files); };
$("stop").onclick = () => send("/stop");
$("fresh").onclick = () => send("/new");
$("settings").onclick = async () => {
  $("settings").disabled = true;
  tell(words.opening);
  const answer = await fetch("/settings", { method: "POST" }).then(response => response.json()).catch(() => ({ trouble: words.lost }));
  $("settings").disabled = false;
  tell(answer.trouble);
  if (answer.url) location.href = answer.url;
};

$("voice").onclick = async () => {
  if (recorder) { recorder.stop(); return; }
  let stream;
  try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); } catch { tell(words.no_microphone); return; }
  const parts = [];
  recorder = new MediaRecorder(stream);
  recorder.ondataavailable = event => parts.push(event.data);
  recorder.onstop = () => {
    const type = recorder.mimeType;
    stream.getTracks().forEach(track => track.stop());
    recorder = null;
    drawVoice();
    send("", [new File(parts, type.includes("ogg") ? "voice.ogg" : type.includes("mp4") ? "voice.m4a" : "voice.weba", { type })], true);
  };
  recorder.start();
  drawVoice();
};
function drawVoice() {
  $("voice").title = recorder ? words.voice_stop : words.voice;
  $("voice").setAttribute("aria-label", $("voice").title);
  $("voice").setAttribute("aria-pressed", Boolean(recorder));
}

(async () => {
  const start = await (await fetch("/start")).json();
  words = start.words; lang = start.language;
  document.documentElement.lang = lang;
  document.documentElement.dir = ["ar", "he", "fa", "ur"].includes(lang) ? "rtl" : "ltr";
  document.querySelectorAll("[data-w]").forEach(item => { item.textContent = words[item.dataset.w]; });
  $("text").placeholder = words.write; $("text").setAttribute("aria-label", words.write);
  $("attach").title = words.attach; $("attach").setAttribute("aria-label", words.attach);
  drawVoice();
  const hello = make("p", words.hello); hello.id = "hello";
  $("rows").append(hello);
  first = start.messages[0]?.id || 0;
  if (start.messages.length === 100) { const more = make("button", words.earlier, "small"); more.id = "earlier"; more.onclick = earlier; $("rows").prepend(more); }
  take(start.messages, true);
  follow();
  listen(start.seq);
  $("text").focus();
})();
