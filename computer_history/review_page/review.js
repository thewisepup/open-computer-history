"use strict";
const keymap = JSON.parse(document.getElementById("keymap").textContent);
const queue = document.body.dataset.queue;
const fields = ["project", "work_type"];
let focus = 0;
let asking = null;

function showFocus() {
  document.querySelectorAll(".field").forEach((el) => {
    el.classList.toggle("focus", el.dataset.field === fields[focus]);
  });
}

function flash(text, kind) {
  const el = document.getElementById("flash");
  el.textContent = text;
  el.className = kind;
  el.hidden = false;
  clearTimeout(flash.timer);
  flash.timer = setTimeout(() => { el.hidden = true; }, kind === "ok" ? 400 : 2500);
}

let pending = Promise.resolve();

function send(body, done) {
  pending = pending.then(() => post(body, done)).catch((error) => flash(String(error), "refused"));
  return pending;
}

async function post(body, done) {
  const response = await fetch(`/${queue}/key`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || !data.html) {
    const detail = Array.isArray(data.detail) ? data.detail.map((d) => d.msg).join("; ") : data.detail;
    flash(data.error || detail || `refused (${response.status})`, "refused");
    return;
  }
  document.getElementById("item").innerHTML = data.html;
  showFocus();
  if (done) flash(done, "ok");
}

function ask(label, values, submit) {
  const dialog = document.getElementById("ask");
  const input = document.getElementById("ask-input");
  document.getElementById("ask-label").textContent = label;
  document.getElementById("ask-list").replaceChildren(...values.map((value) => {
    const option = document.createElement("option");
    option.value = value;
    return option;
  }));
  input.value = "";
  dialog.returnValue = "";
  asking = submit;
  dialog.showModal();
  input.focus();
}

document.getElementById("ask").addEventListener("close", () => {
  const value = document.getElementById("ask-input").value;
  const submit = asking;
  asking = null;
  if (submit && document.getElementById("ask").returnValue !== "cancel") submit(value);
});
document.getElementById("ask-input").addEventListener("keydown", (event) => {
  if (event.key === "Escape") document.getElementById("ask").returnValue = "cancel";
});

function projects() {
  const el = document.getElementById("projects");
  return el ? JSON.parse(el.textContent) : [];
}

const commands = {
  "accept": () => send({ action: "accept" }, "accepted"),
  "accept-run": () => send({ action: "accept-run" }, "run accepted"),
  "focus-up": () => { focus = (focus + fields.length - 1) % fields.length; showFocus(); },
  "focus-down": () => { focus = (focus + 1) % fields.length; showFocus(); },
  "step-back": () => send({ action: "step", field: fields[focus], delta: -1 }),
  "step-forward": () => send({ action: "step", field: fields[focus], delta: 1 }),
  "search": () => {
    focus = 0;
    showFocus();
    ask("Project (pick or type a new name, Enter to set)", projects(), (value) =>
      send({ action: "set", field: "project", value }, "set"));
  },
  "previous": () => send({ action: "previous", field: fields[focus] }, "copied"),
  "undo": () => send({ action: "undo" }, "undone"),
  "unsure": () => send({ action: "unsure" }),
  "mark-1": () => send({ action: "mark", number: 1 }),
  "mark-2": () => send({ action: "mark", number: 2 }),
  "mark-3": () => send({ action: "mark", number: 3 }),
  "mark-4": () => send({ action: "mark", number: 4 }),
  "note": () => ask("Note (Enter to save, empty clears it)", [], (value) =>
    send({ action: "note", value }, "noted")),
  "go-to": () => ask("Go to window number", [], (value) => {
    const number = Number(value);
    if (Number.isInteger(number) && number >= 1) send({ action: "go", number: number - 1 });
    else flash(`not a window number: ${value}`, "refused");
  }),
  "progress": () => { const el = document.getElementById("progress"); if (el) el.hidden = false; },
  "pause": () => { window.location.href = "/"; },
};

function keyName(event) {
  return event.key.length === 1 ? event.key.toLowerCase() : event.key;
}

document.addEventListener("keydown", (event) => {
  if (asking || event.metaKey || event.ctrlKey || event.altKey) return;
  const binding = keymap.find((b) => b.key === keyName(event) && b.shift === event.shiftKey);
  if (!binding) return;
  event.preventDefault();
  if (event.repeat) return;
  commands[binding.command]();
});

document.addEventListener("keyup", (event) => {
  if (event.key !== "Tab") return;
  const el = document.getElementById("progress");
  if (el) el.hidden = true;
});

document.addEventListener("click", (event) => {
  const target = event.target.closest("[data-command], [data-go], [data-set], .field");
  if (!target) return;
  if (target.dataset.command) commands[target.dataset.command]();
  else if (target.dataset.go !== undefined) send({ action: "go", number: Number(target.dataset.go) });
  else if (target.dataset.set) {
    send({ action: "set", field: target.dataset.set, value: target.dataset.value }, "set");
  } else {
    focus = fields.indexOf(target.dataset.field);
    showFocus();
  }
});

showFocus();
