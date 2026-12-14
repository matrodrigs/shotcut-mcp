(() => {
  "use strict";

  const $ = selector => document.querySelector(selector);
  const $$ = selector => Array.from(document.querySelectorAll(selector));
  const menu = $("#menu");
  const nav = $("#links");
  const setMenu = open => {
    nav.classList.toggle("open", open);
    menu.setAttribute("aria-expanded", String(open));
    if (open) nav.querySelector("a").focus({ preventScroll: true });
  };
  menu.addEventListener("click", () => setMenu(!nav.classList.contains("open")));
  document.addEventListener("click", event => {
    if (!menu.contains(event.target)) setMenu(false);
  });
  document.addEventListener("focusin", event => {
    if (!event.target.closest(".navbar")) setMenu(false);
  });
  window.matchMedia("(max-width: 900px)").addEventListener("change", () => setMenu(false));

  const timeline = $(".theater");
  const seek = $("#seek");
  const sequence = $(".sequence");
  const score = $("#score");
  const status = $("#reel-status");
  const counter = $("#now");
  const skimmer = $(".skimmer");
  const thumbnail = $(".frame-preview img");
  const [previewName, previewTime] = $$(".frame-preview span");
  const clips = $$(".stills div");
  const pictures = $$(".film img");
  const photo = $("#photo");
  const fps = 24;
  const starts = [0, 96, 168, 288, 384];
  const names = ["Launch", "Eagle", "Visor", "Footprint", "Earthrise"];
  const last = Number(seek.max);
  const pad = value => String(value).padStart(2, "0");
  const timecode = value => "00:00:" + pad(Math.floor(value / fps)) + ":" + pad(value % fps);
  const shotAt = value => starts.filter(start => value >= start).length - 1;
  let frame = Number(seek.value);
  let shot = pictures.findIndex(image => image.classList.contains("showing"));
  let raf = 0;

  function creditPhoto() {
    const id = pictures[shot].dataset.photo;
    photo.textContent = "NASA / " + id.toUpperCase();
    photo.href = `https://images-assets.nasa.gov/image/${id}/${id}~orig.jpg`;
    photo.setAttribute("aria-label", "Original NASA photograph, " + pictures[shot].alt);
  }
  creditPhoto();

  function state(button, active, label) {
    button.classList.toggle("active", active);
    button.title = label;
    button.setAttribute("aria-label", label);
  }

  function draw(value, dissolve = false) {
    frame = Math.max(0, Math.min(last, value));
    const next = shotAt(frame);
    if (shot !== next) {
      timeline.classList.toggle("dissolve", dissolve);
      pictures[shot].classList.remove("showing");
      clips[shot].classList.remove("current");
      shot = next;
      pictures[shot].classList.add("showing");
      clips[shot].classList.add("current");
      creditPhoto();
    }
    const seconds = Math.floor(frame / fps);
    const remainder = frame % fps;
    counter.textContent = timecode(frame);
    seek.value = frame;
    seek.setAttribute("aria-valuetext", names[shot] + ", " + seconds + " seconds, " + remainder + " frames");
    sequence.style.setProperty("--position", (100 * frame / (last + 1)) + "%");
  }

  function cue(value, dissolve = true) {
    draw(value, dissolve && !timeline.classList.contains("wide"));
    if (!score.paused && score.readyState) score.currentTime = frame / fps;
  }

  function tick() {
    const current = Math.floor(score.currentTime * fps);
    if (current !== frame) draw(current);
    if (!score.paused) raf = requestAnimationFrame(tick);
  }

  function togglePlayback() {
    if (!score.paused) {
      score.pause();
      return;
    }
    status.textContent = "";
    timeline.classList.remove("dissolve");
    if (frame === last) draw(0);
    if (score.readyState) score.currentTime = frame / fps;
    score.play().catch(error => {
      if (error.name !== "AbortError") status.textContent = "Playback unavailable. Download the project to play it in Shotcut.";
    });
  }

  score.addEventListener("loadedmetadata", () => {
    if (!score.paused) score.currentTime = frame / fps;
  });
  score.addEventListener("playing", () => {
    state($("#play"), true, "Pause timeline");
    cancelAnimationFrame(raf);
    tick();
  });
  score.addEventListener("pause", () => {
    cancelAnimationFrame(raf);
    state($("#play"), false, "Play timeline");
  });
  score.addEventListener("ended", () => draw(last));

  const dragThreshold = 8;
  let pressX = null;
  let dragging = false;
  function preview(event) {
    const bounds = seek.getBoundingClientRect();
    const ratio = Math.max(0, Math.min(1, (event.clientX - bounds.left - 1) / (bounds.width - 2)));
    const value = Math.round(ratio * last);
    const index = shotAt(value);
    if (thumbnail.src !== pictures[index].src) {
      thumbnail.src = pictures[index].src;
      previewName.textContent = names[index];
    }
    previewTime.textContent = timecode(value);
    skimmer.style.setProperty("--point", ratio * 100 + "%");
    skimmer.hidden = false;
  }
  function endSeek() {
    pressX = null;
    dragging = false;
  }
  function hidePreview() {
    skimmer.hidden = true;
    endSeek();
  }
  seek.addEventListener("pointerdown", event => {
    pressX = event.clientX;
    preview(event);
  });
  seek.addEventListener("pointermove", event => {
    if (!dragging && pressX !== null && Math.abs(event.clientX - pressX) >= dragThreshold) {
      dragging = true;
      timeline.classList.remove("dissolve");
    }
    preview(event);
  });
  seek.addEventListener("pointerup", event => {
    endSeek();
    if (event.pointerType === "touch") skimmer.hidden = true;
  });
  seek.addEventListener("pointerleave", hidePreview);
  seek.addEventListener("pointercancel", hidePreview);
  seek.addEventListener("input", () => cue(Number(seek.value), !dragging));
  seek.addEventListener("keydown", event => {
    hidePreview();
    if (event.key === " ") {
      event.preventDefault();
      togglePlayback();
    }
  });
  $("#play").addEventListener("click", togglePlayback);
  $("#prev").addEventListener("click", () => cue(starts[Math.max(0, shot - 1)]));
  $("#next").addEventListener("click", () => cue(starts[(shot + 1) % starts.length]));
  $("#volume").addEventListener("click", () => {
    score.muted = !score.muted;
    state($("#volume"), score.muted, score.muted ? "Unmute audio" : "Mute audio");
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) score.pause();
  });
  if ("IntersectionObserver" in window) {
    new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) score.pause();
    }).observe(timeline);
  }

  const expand = $("#expand");
  let previousScroll;
  function setWide(wide) {
    hidePreview();
    timeline.classList.remove("dissolve");
    timeline.classList.toggle("wide", wide);
    state(expand, wide, wide ? "Exit full screen" : "Full screen");
    if (wide && !document.fullscreenElement) {
      timeline.setAttribute("role", "dialog");
      timeline.setAttribute("aria-modal", "true");
      expand.focus({ preventScroll: true });
    } else {
      timeline.removeAttribute("role");
      timeline.removeAttribute("aria-modal");
    }
    if (!wide && previousScroll !== undefined) {
      window.scrollTo({ top: previousScroll, behavior: "instant" });
      previousScroll = undefined;
    }
    for (const element of $$(".mast, main > section:not(.theater), footer, .skip")) element.inert = wide;
  }
  expand.addEventListener("click", async () => {
    if (!timeline.classList.contains("wide")) previousScroll = window.scrollY;
    if (document.fullscreenElement === timeline) {
      await document.exitFullscreen();
    } else if (timeline.classList.contains("wide")) {
      setWide(false);
    } else if (timeline.requestFullscreen) {
      try {
        await timeline.requestFullscreen();
      } catch {
        setWide(true);
      }
    } else {
      setWide(true);
    }
  });
  document.addEventListener("fullscreenchange", () => setWide(document.fullscreenElement === timeline));
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    hidePreview();
    if (nav.classList.contains("open")) {
      setMenu(false);
      menu.focus();
    } else if (!document.fullscreenElement && timeline.classList.contains("wide")) {
      setWide(false);
      expand.focus({ preventScroll: true });
    }
  });

  const dialog = $("dialog");
  const demo = $("dialog video");
  if (dialog.showModal) {
    for (const link of $$("[data-demo]")) {
      link.addEventListener("click", event => {
        if (event.ctrlKey || event.shiftKey || event.metaKey) return;
        event.preventDefault();
        score.pause();
        dialog.showModal();
        demo.play().catch(() => demo.focus());
      });
    }
    dialog.addEventListener("close", () => demo.pause());
    dialog.addEventListener("click", event => {
      if (event.target === dialog) dialog.close();
    });
  }

  $("#first-edit").addEventListener("click", () => {
    $("#first-title").open = true;
  });

  const tabs = $$(".tabs a");
  function select(active) {
    for (const tab of tabs) {
      const selected = tab === active;
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
      $(tab.hash).hidden = !selected;
    }
  }
  $(".tabs").setAttribute("role", "tablist");
  tabs.forEach((tab, index) => {
    const panel = $(tab.hash);
    tab.setAttribute("role", "tab");
    tab.setAttribute("aria-controls", panel.id);
    panel.setAttribute("role", "tabpanel");
    panel.setAttribute("aria-labelledby", tab.id);
    panel.tabIndex = 0;
    tab.addEventListener("click", event => {
      event.preventDefault();
      select(tab);
    });
    tab.addEventListener("keydown", event => {
      const keys = { ArrowRight: index + 1, ArrowLeft: index - 1, ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: tabs.length - 1 };
      if (!Object.hasOwn(keys, event.key)) return;
      event.preventDefault();
      const next = tabs[(keys[event.key] + tabs.length) % tabs.length];
      select(next);
      next.focus();
    });
  });
  select(tabs.find(tab => tab.hash === location.hash) || tabs[0]);
  window.addEventListener("hashchange", () => {
    const tab = tabs.find(item => item.hash === location.hash);
    if (tab) {
      select(tab);
      $(tab.hash).scrollIntoView();
    }
  });

  if ("ResizeObserver" in window) {
    const title = $("#faq h2");
    const questions = $$("#faq summary");
    const resize = new ResizeObserver(() => {
      const closedHeight = questions.reduce((height, question) => {
        const border = getComputedStyle(question.parentElement).borderBottomWidth;
        return height + question.getBoundingClientRect().height + parseFloat(border);
      }, 0);
      const offset = (closedHeight - title.getBoundingClientRect().height) / 2;
      title.style.setProperty("--faq-offset", Math.max(0, offset) + "px");
    });
    resize.observe(title);
    for (const question of questions) resize.observe(question);
  }

  for (const button of $$(".copy")) {
    const label = button.querySelector("span");
    const target = button.parentElement.querySelector("code, blockquote");
    let reset;
    button.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(target.textContent.trim());
        label.textContent = "Copied";
      } catch {
        const range = document.createRange();
        range.selectNodeContents(target);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        label.textContent = "Text selected";
      }
      clearTimeout(reset);
      reset = setTimeout(() => { label.textContent = "Copy"; }, 2200);
    });
  }
  document.documentElement.classList.remove("no-js");
})();
