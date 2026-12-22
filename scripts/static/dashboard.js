"use strict";

const byId = id => document.getElementById(id);
const clone = id => byId(id).content.firstElementChild.cloneNode(true);
const delay = byId("turnOffDelay");
const refreshButton = byId("refresh-button");
const toggle = byId("toggle");
const updated = byId("last-update");
let reloadRevision = 0;
let reloadKey = "";
let loaded = false;
let edited = false;
let paused = false;
let saving = false;
let revision = 0;
let noticeTimer;

function printerName(queue) {
  return queue.replaceAll("_", " ").replace(/laserjet/i, "LaserJet").replace(/OptraN$/, "Optra N");
}

function duration(seconds) {
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds % 3600 / 60);
  const pad = n => String(n).padStart(2, "0");
  return (hours ? hours + ":" + pad(minutes) : minutes) + ":" + pad(seconds % 60);
}

function badge(element, label, state) {
  element.textContent = label;
  element.className = "badge " + state;
}

function printerCard(queue, printer, jobs) {
  const card = clone("printer-card");
  const name = printerName(queue);
  const on = printer.plug_status;
  const count = jobs.filter(job => job.printer === queue).length;
  const busy = count > 0 || printer.has_jobs;
  const picture = /cp1525/i.test(queue) ? "cp1525" : /optra/i.test(queue) ? "optra" : "laser";
  card.querySelector("img").src = "/static/" + picture + ".svg";
  card.querySelector("h3").textContent = name;
  card.querySelector("h3").title = queue;
  const status = card.querySelector(".badge");
  if (on == null) badge(status, "Unknown", "paused");
  else if (on && busy) badge(status, "Active", "active");
  else if (on) badge(status, "On", "on");
  else badge(status, "Off", "");

  card.querySelector(".queued").textContent = count
    ? count + (count === 1 ? " job queued" : " jobs queued")
    : printer.has_jobs == null ? "Queue unavailable" : busy ? "Jobs queued" : "No jobs queued";
  const detail = card.querySelector("small");
  if (on == null) detail.textContent = "Power status unavailable";
  else if (on && paused) detail.textContent = "Auto-off paused";
  else if (on && busy) detail.textContent = "Auto-off after jobs finish";
  else if (on && printer.countdown_remaining == null) detail.textContent = "Waiting for timer";
  else if (on) detail.textContent = printer.countdown_remaining > 0
    ? "Off in " + duration(printer.countdown_remaining) : "Shutting down soon";

  const button = card.querySelector("button");
  if (on == null || (on && printer.has_jobs == null)) {
    button.disabled = true;
    button.querySelector("span").textContent = "Unavailable";
    return card;
  }
  const action = on ? "off" : "on";
  button.classList.add(action);
  button.dataset.queue = queue;
  button.querySelector("span").textContent = "Turn " + action;
  button.setAttribute("aria-label", "Turn " + action + " " + name);
  button.addEventListener("click", () => {
    if (on && busy && !confirm("Turn off " + name + " with jobs in the queue?")) return;
    change("/api/plug/" + encodeURIComponent(queue) + "/" + action, name + " turned " + action);
  });
  return card;
}

function renderJobs(jobs, completed) {
  const container = byId(completed ? "recent-jobs-container" : "jobs-container");
  if (!jobs.length) {
    const empty = clone("empty");
    if (completed) {
      empty.querySelector("strong").textContent = "No completed jobs";
      empty.querySelector("span").textContent = "The last three completed jobs will appear here.";
    }
    container.replaceChildren(empty);
    return;
  }
  container.replaceChildren(...jobs.map(job => {
    const item = clone("job");
    const name = printerName(job.printer);
    item.querySelector("strong").textContent = name;
    item.querySelector(".details span").textContent =
      ["Job #" + job.job_id, job.user, job.file].filter(Boolean).join(" · ");
    if (completed) {
      item.querySelector(".cancel").remove();
      // Keep the time and zone together on narrow screens.
      item.querySelector("time").textContent = job.completed_at.replace(/(\d+:\d+:\d+) /, "$1\u00a0");
      const pages = job.pages && job.pages + (job.pages === 1 ? " sheet" : " sheets");
      item.querySelector(".metadata span").textContent = [job.size, pages].filter(Boolean).join(" · ");
    } else {
      item.querySelector(".metadata").remove();
      const cancel = item.querySelector(".cancel");
      cancel.hidden = false;
      cancel.setAttribute("aria-label", "Cancel job #" + job.job_id);
      cancel.addEventListener("click", () => {
        if (confirm("Cancel job #" + job.job_id + " on " + name + "?")) {
          change("/api/jobs/" + encodeURIComponent(job.printer) + "/" +
            encodeURIComponent(job.job_id) + "/cancel", "Job #" + job.job_id + " cancelled");
        }
      });
    }
    return item;
  }));
}

function renderSettings(config) {
  paused = config.auto_off_disabled;
  if (!edited) delay.value = config.actual_turn_off_delay ?? config.turn_off_delay;
  delay.disabled = byId("save").disabled = paused;
  toggle.disabled = false;
  toggle.querySelector("use").setAttribute("href", paused ? "#resume" : "#pause");
  toggle.querySelector("span").textContent = paused
    ? "Resume auto-off" : "Pause for " + config.auto_off_disable_duration_label;
  badge(byId("auto-off-status"), paused ? "Paused" : "Enabled", paused ? "paused" : "on");
  const trigger = config.auto_off_last_trigger;
  const notes = [];
  if (paused) notes.push("Resumes in " + duration(config.auto_off_disabled_remaining));
  if (trigger?.source === "user_job" && trigger.user) {
    notes.push((paused ? "Paused by " : "Last paused by ") + trigger.user);
  }
  byId("trigger").textContent = notes.join(" · ");
}

async function request(url, options) {
  if (options?.method === "POST") {
    const csrf = document.querySelector('meta[name="csrf-token"]').content;
    options.headers = {...options.headers, "X-CSRF-Token": csrf};
  }
  const response = await fetch(url, options);
  if (response.status === 401) {
    window.location.replace("/login");
    throw new Error("Session expired. Please sign in again.");
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || "Server returned " + response.status);
  }
  return response.json();
}

function reloadCard(queue, job) {
  const card = clone("reload-card");
  const name = printerName(queue);
  const sheets = Math.floor(job.pages / 2);
  const color = queue === "HP_LaserJet_CP1525N";
  const longEdge = job.binding === "long";
  const tray = color ? "Tray 2" : "Tray 1 (multipurpose)";
  const edge = longEdge ? "top" : "bottom";
  const copy = job.copies > 1 ? " · Copy " + job.copy + " of " + job.copies : "";
  card.querySelector("h2 span").textContent = "Reload paper · " + name;
  card.querySelector(".reload-meta").textContent = "Job #" + job.job_id + copy + " · " +
    job.pages + " pages · " + (longEdge ? "Long" : "Short") + "-edge binding";
  const instructions = ["Wait until all sheets are out."];
  if (job.pages % 2) instructions.push("Set aside the last sheet. Its back stays blank.");
  instructions.push("Load " + sheets + (sheets === 1 ? " sheet" : " sheets in output order") +
    " in " + tray + ", printed side down, " + edge + " edge " +
    (color ? "toward the back of the tray." : "toward the printer."));
  if (sheets > 1) instructions.push("Keep the top sheet on top.");
  card.querySelector(".directions").textContent = instructions.join(" ");
  const path = "/api/jobs/" + encodeURIComponent(queue) + "/" + job.job_id;
  card.querySelector(".continue").addEventListener("click", () =>
    change(path + "/continue", "Printing the backs on " + name, {token: job.token}));
  card.querySelector(".stop-job").addEventListener("click", () => {
    if (confirm("Cancel job #" + job.job_id + " on " + name + "? Remove reloaded sheets first.")) {
      change(path + "/cancel", "Job #" + job.job_id + " cancelled");
    }
  });
  return card;
}

async function refreshReloads() {
  const id = ++reloadRevision;
  try {
    const waiting = await request("/api/duplex");
    if (id !== reloadRevision) return;
    const key = JSON.stringify(waiting);
    if (key !== reloadKey) {
      byId("reloads").replaceChildren(...Object.entries(waiting).map(([q, job]) => reloadCard(q, job)));
      reloadKey = key;
    }
    for (const button of document.querySelectorAll(".power.off")) {
      button.disabled = saving || Boolean(waiting[button.dataset.queue]);
    }
  } catch (error) {
    if (id === reloadRevision) {
      byId("reloads").textContent = "Reload status unavailable. Retrying…";
      reloadKey = "";
    }
  }
}

async function refresh() {
  const id = ++revision;
  refreshButton.disabled = true;
  try {
    const [status, pending, recent] = await Promise.all([
      request("/api/status"), request("/api/jobs"), request("/api/recent-jobs")
    ]);
    if (id !== revision) return;
    const focus = document.activeElement.getAttribute("aria-label");
    renderSettings(status.config);
    const printers = Object.entries(status.printers);
    byId("printer-count").textContent = printers.length;
    byId("printers-container").replaceChildren(...printers.map(([queue, printer]) =>
      printerCard(queue, printer, pending.jobs)));
    if (!printers.length) byId("printers-container").textContent = "No printers configured.";
    byId("queue-count").textContent = pending.jobs.length;
    renderJobs(pending.jobs, false);
    renderJobs(recent.jobs, true);
    if (focus && document.activeElement === document.body) {
      document.querySelector('button[aria-label="' + CSS.escape(focus) + '"]')?.focus({preventScroll: true});
    }
    loaded = true;
    const time = new Date().toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
    updated.textContent = "Updated " + time.replaceAll(" ", "\u00a0");
    updated.className = "current";
    byId("error").hidden = true;
  } catch (error) {
    if (id !== revision) return;
    updated.className = "stale";
    if (!loaded) {
      updated.textContent = "Unavailable";
      for (const section of ["printers-container", "jobs-container", "recent-jobs-container"]) {
        byId(section).textContent = "Data unavailable";
      }
    }
    byId("error").textContent = "Could not refresh the dashboard. " +
      (loaded ? "Showing the last known status. " : "") + "Will retry automatically.";
    byId("error").hidden = false;
    console.error(error);
  } finally {
    if (id === revision) {
      refreshButton.disabled = false;
      if (!saving) await refreshReloads();
    }
  }
}

async function change(url, message, body) {
  if (saving) return;
  saving = true;
  ++revision; // Ignore an older poll that finishes while the change is in flight.
  refreshButton.disabled = true;
  const buttons = [...document.querySelectorAll("main button:enabled")];
  buttons.forEach(button => button.disabled = true);
  try {
    const options = {method: "POST"};
    if (body) {
      options.headers = {"Content-Type": "application/json"};
      options.body = JSON.stringify(body);
    }
    await request(url, options);
    if (body?.turn_off_delay !== undefined && delay.valueAsNumber === body.turn_off_delay) edited = false;
    clearTimeout(noticeTimer);
    byId("notice").textContent = message;
    noticeTimer = setTimeout(() => byId("notice").textContent = "", 3500);
    await refresh();
  } catch (error) {
    alert("Could not complete the request. " + error.message);
  } finally {
    saving = false;
    buttons.forEach(button => button.disabled = false);
    byId("save").disabled = paused;
    refreshButton.disabled = false;
    await refreshReloads();
  }
}

delay.addEventListener("input", () => edited = true);
byId("delay-form").addEventListener("submit", event => {
  event.preventDefault();
  change("/api/config", "Idle delay saved", {turn_off_delay: delay.valueAsNumber});
});
toggle.addEventListener("click", () => paused
  ? change("/api/enable_auto_off", "Auto-off resumed")
  : change("/api/disable_auto_off", "Auto-off paused"));
refreshButton.addEventListener("click", refresh);
setInterval(() => {
  if (!saving && !document.hidden) refreshReloads();
}, 4000);
document.addEventListener("visibilitychange", () => {
  if (!saving && !document.hidden) refreshReloads();
});
setInterval(() => {
  if (!saving && !refreshButton.disabled) refresh();
}, 30000);
refresh();
