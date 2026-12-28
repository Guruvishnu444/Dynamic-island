"use strict";

const byId = id => document.getElementById(id);
const menu = document.querySelector(".menu-toggle");
const nav = byId("navigation");
const setMenu = open => menu.setAttribute("aria-expanded", String(open));

menu.onclick = () => setMenu(menu.getAttribute("aria-expanded") !== "true");
nav.onclick = () => setMenu(false);
document.addEventListener("click", event => {
  if (!menu.contains(event.target)) setMenu(false);
});
document.addEventListener("focusin", event => {
  if (!nav.contains(event.target) && !menu.contains(event.target)) setMenu(false);
});
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && menu.getAttribute("aria-expanded") === "true") {
    setMenu(false);
    menu.focus();
  }
});
matchMedia("(max-width: 640px)").addEventListener("change", () => setMenu(false));

const panes = [...document.querySelectorAll(".pane")];
const tabs = byId("tabs");
const demo = byId("demo");
const blade = document.querySelector(".blade");
const tools = [
  ["music", "#FF915C", "Try the tabs in this silent preview"],
  ["note", "#FFCF67", "Try a note. It clears on reload."],
  ["timer", "#78CEFF", "Try a 25-minute focus timer"],
  ["calendar", "#FF8382", "A sample schedule for today"],
  ["system", "#58DFBB", "Sample CPU, memory and disk readings"],
  ["clipboard", "#BAA6FF", "Sample text from clipboard history"],
  ["folder", "#BADF75", "Sample file and folder shortcuts"],
];
let selected = 0;
let openedByHover = false;

function showPreview(expanded, hover = false) {
  openedByHover = hover;
  demo.hidden = !expanded;
  blade.setAttribute("aria-expanded", String(expanded));
  byId("hint").textContent = expanded ? tools[selected][2] :
    (matchMedia("(hover: hover)").matches ? "Hover over the black line to open" : "Tap the black line to open");
  syncPlayback();
}

function openPreview() {
  showPreview(true);
  tabs.children[selected].focus({preventScroll: true});
}

function minimizePreview() {
  showPreview(false);
  blade.focus({preventScroll: true});
}

byId("minimize").onclick = minimizePreview;
blade.onclick = openPreview;
blade.onpointerenter = event => {
  if (event.pointerType === "mouse") showPreview(true, true);
};
document.querySelector(".wallpaper").onpointerleave = () => {
  if (openedByHover && !demo.contains(document.activeElement)) showPreview(false);
};
demo.onkeydown = event => {
  if (event.key === "Escape") minimizePreview();
};
nav.querySelector('a[href="#preview"]').onclick = event => {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  // Focus after the browser finishes navigating to the section.
  requestAnimationFrame(openPreview);
};

function selectTab(index) {
  selected = index;
  panes.forEach((pane, i) => {
    pane.hidden = i !== index;
    const tab = tabs.children[i];
    tab.setAttribute("aria-selected", String(i === index));
    tab.tabIndex = i === index ? 0 : -1;
  });
  const [icon, accent, hint] = tools[index];
  byId("section").textContent = tabs.children[index].title;
  document.querySelector(".bar use").setAttribute("href", "#" + icon);
  demo.style.setProperty("--accent", accent);
  byId("hint").textContent = hint;
  syncPlayback();
}

panes.forEach((pane, index) => {
  const tab = document.createElement("button");
  tab.setAttribute("role", "tab");
  tab.setAttribute("aria-controls", pane.id);
  tab.id = "tab" + index;
  pane.setAttribute("aria-labelledby", tab.id);
  if (!pane.querySelector("button, input, textarea")) pane.tabIndex = 0;
  tab.title = pane.getAttribute("aria-label");
  tab.setAttribute("aria-label", tab.title);
  tab.innerHTML = '<svg aria-hidden="true"><use href="#' + tools[index][0] + '"/></svg>';
  tab.onclick = () => selectTab(index);
  tab.onkeydown = event => {
    const count = panes.length;
    const next = {ArrowRight:(index+1)%count, ArrowLeft:(index+count-1)%count, Home:0, End:count-1}[event.key];
    if (next === undefined) return;
    event.preventDefault();
    selectTab(next);
    tabs.children[next].focus();
  };
  tabs.append(tab);
});

// Only the preview header handles scrolling. Leave browser zoom and page scrolling elsewhere intact.
let wheelDelta = 0;
let lastWheel = -Infinity;
let lastSwitch = -Infinity;
demo.querySelector(".bar").addEventListener("wheel", event => {
  if (event.ctrlKey || event.metaKey) return;
  const delta = Math.abs(event.deltaX) > Math.abs(event.deltaY) ? event.deltaX : event.deltaY;
  if (!delta) return;
  event.preventDefault();
  if (event.timeStamp - lastWheel > 160) wheelDelta = 0;
  lastWheel = event.timeStamp;
  if (lastWheel - lastSwitch < 220) return;
  wheelDelta += event.deltaMode === 0 ? delta : delta * 32;
  if (Math.abs(wheelDelta) < 25) return;
  const moveFocus = tabs.contains(document.activeElement) || panes[selected].contains(document.activeElement);
  selectTab((selected + Math.sign(wheelDelta) + panes.length) % panes.length);
  if (moveFocus) tabs.children[selected].focus({preventScroll: true});
  wheelDelta = 0;
  lastSwitch = lastWheel;
}, {passive: false});

const dateFormat = new Intl.DateTimeFormat("en", {weekday:"long", month:"long", day:"numeric"});
const timeFormat = new Intl.DateTimeFormat("en", {hour:"numeric", minute:"2-digit"});
function updateDesktop() {
  const now = new Date();
  byId("date").textContent = dateFormat.format(now);
  byId("desktop-time").textContent = timeFormat.format(now);
  setTimeout(updateDesktop, 60000 - now.getTime() % 60000);
}
updateDesktop();

const wave = document.querySelector(".wave");
[12,22,32,21,13,25,34,17,27,21,12,17,8].forEach((h,index) => {
  const bar = document.createElement("i");
  bar.style.height = h + "px";
  bar.style.animationDelay = -(index * 0.31) + "s";
  wave.append(bar);
});

const tracks = [["Afterglow","Sora Vale",224],["Blue Hour","Juniper Sea",196],["On the Lake","Eden Lane",258]];
const seek = document.querySelector(".seek input");
let track = 0;
let position = 88;
let playing = !matchMedia("(prefers-reduced-motion: reduce)").matches;
const clock = s => Math.floor(s/60) + ":" + String(s%60).padStart(2,"0");

function drawTrack() {
  const [title,artist,length] = tracks[track];
  byId("title").textContent = title;
  byId("artist").textContent = artist;
  byId("elapsed").textContent = clock(position);
  byId("length").textContent = clock(length);
  document.querySelector(".cover").style.filter = "hue-rotate(" + (track*70) + "deg)";
  seek.max = length;
  seek.value = position;
  seek.setAttribute("aria-valuetext", clock(position) + " of " + clock(length));
  seek.style.setProperty("--done", (position/length)*100 + "%");
  wave.classList.toggle("paused",!playing);
  byId("toggle").setAttribute("aria-label", playing ? "Pause preview" : "Play preview");
  byId("toggle").querySelector("use").setAttribute("href",playing ? "#pause" : "#play");
}
const active = id => byId(id).getAttribute("aria-pressed") === "true";
for (const name of ["shuffle","repeat"]) {
  byId(name).onclick = () => byId(name).setAttribute("aria-pressed", String(!active(name)));
}
let playbackTick;
function syncPlayback() {
  clearTimeout(playbackTick);
  if (!playing || document.hidden || demo.hidden || selected !== 0) return;
  playbackTick = setTimeout(() => {
    if (++position >= tracks[track][2]) skip(active("repeat") ? 0 : 1);
    else {
      drawTrack();
      syncPlayback();
    }
  }, 1000);
}

function skip(offset) {
  if (active("shuffle") && offset > 0) offset = 1 + Math.floor(Math.random()*(tracks.length-1));
  track = (track + offset + tracks.length) % tracks.length;
  position = 0;
  drawTrack();
  syncPlayback();
}
byId("previous").onclick = () => skip(-1);
byId("forward").onclick = () => skip(1);
byId("toggle").onclick = () => {
  playing = !playing;
  drawTrack();
  syncPlayback();
};
seek.oninput = () => {
  position = Number(seek.value);
  drawTrack();
  syncPlayback();
};
document.addEventListener("visibilitychange", syncPlayback);
drawTrack();
selectTab(0);

const duration = 25 * 60 * 1000;
let remaining = duration;
let deadline = 0;
let timerTick;

function drawTime() {
  clearTimeout(timerTick);
  if (deadline) remaining = Math.max(0, deadline - Date.now());
  if (!remaining) deadline = 0;
  byId("time").textContent = clock(Math.ceil(remaining / 1000)).padStart(5, "0");
  let label = "Start";
  if (deadline) label = "Pause";
  else if (!remaining) label = "Restart";
  else if (remaining < duration) label = "Resume";
  byId("start").textContent = label;
  if (deadline) timerTick = setTimeout(drawTime, remaining % 1000 || 1000);
}

byId("start").onclick = () => {
  if (deadline) {
    remaining = Math.max(0, deadline - Date.now());
    deadline = 0;
  } else {
    deadline = Date.now() + (remaining || duration);
  }
  drawTime();
};
byId("reset").onclick = () => {
  deadline = 0;
  remaining = duration;
  drawTime();
};
document.addEventListener("visibilitychange", drawTime);
