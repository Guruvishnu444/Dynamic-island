"use strict";
const byId = id => document.getElementById(id);
const panes = [...document.querySelectorAll(".pane")];
const tabs = byId("tabs");
const colors = ["#FF915C","#FFCF67","#78CEFF","#FF8382","#58DFBB","#BAA6FF","#BADF75"];
const names = ["Now Playing","Sticky Notes","Timer","Calendar","System Info","Clipboard","File Tray"];
const demo = byId("demo");
const blade = document.querySelector(".blade");

function showPreview(expanded) {
  demo.hidden = !expanded;
  blade.setAttribute("aria-expanded",String(expanded));
  byId("hint").textContent = expanded ? "Try the tabs in the island" : (matchMedia("(hover: hover)").matches ? "Hover over the black line to open" : "Tap the black line to open");
}
byId("minimize").onclick = event => {
  showPreview(false);
  if (event.detail === 0) blade.focus();
};
blade.onclick = () => {
  showPreview(true);
  tabs.querySelector('[aria-selected=true]').focus({preventScroll:true});
};
blade.onpointerenter = event => {
  if (event.pointerType === "mouse") showPreview(true);
};
demo.onkeydown = event => {
  if (event.key === "Escape") {
    showPreview(false);
    blade.focus();
  }
};
const icons = ["music","note","timer","calendar","system","clipboard","folder"];

function selectTab(index) {
  panes.forEach((pane,i) => {
    pane.hidden = i !== index;
    const tab = tabs.children[i];
    tab.setAttribute("aria-selected", i === index);
    tab.tabIndex = i === index ? 0 : -1;
  });
  byId("section").textContent = names[index];
  document.querySelector(".bar use").setAttribute("href","#"+icons[index]);
  demo.style.setProperty("--accent", colors[index]);
}

panes.forEach((pane,index) => {
  const tab = document.createElement("button");
  tab.setAttribute("role","tab");
  tab.setAttribute("aria-controls",pane.id);
  tab.id = "tab"+index;
  pane.setAttribute("aria-labelledby",tab.id);
  tab.title = pane.getAttribute("aria-label");
  tab.setAttribute("aria-label",tab.title);
  tab.innerHTML = '<svg aria-hidden="true"><use href="#' + icons[index] + '"/></svg>';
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
selectTab(0);
document.querySelector('nav a[href="#preview"]').onclick = () => {
  showPreview(true);
  tabs.querySelector('[aria-selected=true]').focus({preventScroll:true});
};

byId("date").textContent = new Intl.DateTimeFormat("en", {weekday:"long",month:"long",day:"numeric"}).format(new Date());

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
  seek.style.setProperty("--done", (position/length)*100 + "%");
  wave.classList.toggle("paused",!playing);
  byId("toggle").setAttribute("aria-label", playing ? "Pause preview" : "Play preview");
  byId("toggle").querySelector("use").setAttribute("href",playing ? "#pause" : "#play");
}
const active = id => byId(id).getAttribute("aria-pressed") === "true";
for (const name of ["shuffle","repeat"]) {
  byId(name).onclick = () => byId(name).setAttribute("aria-pressed", String(!active(name)));
}
function skip(offset) {
  if (active("shuffle") && offset > 0) offset = 1 + Math.floor(Math.random()*(tracks.length-1));
  track = (track + offset + tracks.length) % tracks.length;
  position = 0;
  drawTrack();
}
byId("previous").onclick = () => skip(-1);
byId("forward").onclick = () => skip(1);
byId("toggle").onclick = () => {playing = !playing; drawTrack();};
seek.oninput = () => {position = Number(seek.value); drawTrack();};
drawTrack();

let deadline = 0;
let remaining = 1500;
function drawTime() {
  if (deadline) remaining = Math.max(0,Math.ceil((deadline-Date.now())/1000));
  if (!remaining) deadline = 0;
  byId("time").textContent = clock(remaining).padStart(5,"0");
  byId("start").textContent = deadline ? "Pause" : "Start";
}
byId("start").onclick = () => {
  if (!remaining) remaining = 1500;
  deadline = deadline ? 0 : Date.now() + 1000*remaining;
  drawTime();
};
byId("reset").onclick = () => {deadline = 0; remaining = 1500; drawTime();};
setInterval(() => {
  if (playing && !document.hidden && !demo.hidden && !panes[0].hidden) {
    if (++position >= tracks[track][2]) skip(active("repeat") ? 0 : 1);
    else drawTrack();
  }
  if (deadline) drawTime();
},1000);
